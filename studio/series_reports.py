from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from .file_io import atomic_json, file_digest
from .archive_links import resolve_archive_link
from .lab_history import CheckHistoryRow, load_check_history, run_start
from .lab_history_export import export_history_pdf, export_samples_xlsx
from .localization import tr
from .resource_lock import resource_lease
from .results import describe_run
from .run_queue import SeriesJob


IDENTIFIER = re.compile(r"[0-9a-f]{32}")
FILES = ("samples.xlsx", "trends.pdf")
INPUT_FILES = ("results.csv", "journal.jsonl", "analysis-check.json", "analysis-template.json")


@dataclass(frozen=True)
class SeriesReport:
    series: str
    revision: str
    folder: Path
    generated: datetime
    status: str
    jobs: tuple[SeriesJob, ...]
    inputs: dict = field(default_factory=dict)
    outputs: dict = field(default_factory=dict)


def report_status(jobs):
    states = {job.state for job in jobs}
    if states & {"interrupted", "skipped"}:
        states.add("cancelled")
    return next((state for state in ("failed", "out_of_limit", "cancelled") if state in states), "completed")


def read_series_report(folder, series, revision=""):
    manifest = folder / "series.json"
    data = json.loads(manifest.read_text(encoding="utf-8-sig"))
    if data["schema"] not in (1, 2) or data["series"] != series or tuple(data["reports"]) != FILES:
        raise ValueError("Неизвестный формат отчёта серии")
    jobs = tuple(SeriesJob(**job) for job in data["jobs"])
    if not jobs or any(job.state not in {"completed", "failed", "out_of_limit", "cancelled", "interrupted", "skipped"}
                       for job in jobs):
        raise ValueError("Неизвестный статус задания серии")
    generated = (datetime.fromisoformat(data["generated"]).astimezone() if data.get("generated")
                 else datetime.fromtimestamp(manifest.stat().st_mtime).astimezone())
    inputs, outputs = (data.get("inputs", {}), data.get("outputs", {})) if data["schema"] == 2 else ({}, {})
    if not isinstance(inputs, dict) or not isinstance(outputs, dict):
        raise ValueError("Неизвестный формат отчёта серии")
    if data["schema"] == 2:
        def hashes_valid(hashes, allowed):
            return isinstance(hashes, dict) and all(name in allowed and isinstance(digest, str)
                                                   and re.fullmatch(r"[a-f0-9]{64}", digest)
                                                   for name, digest in hashes.items())

        if (set(outputs) != set(FILES) or not hashes_valid(outputs, FILES)
                or set(inputs) - {str(job.position) for job in jobs if job.result}
                or any(not isinstance(item, dict) or not hashes_valid(item.get("files"), INPUT_FILES)
                       or "results.csv" not in item["files"] for item in inputs.values())):
            raise ValueError("Неизвестный формат отчёта серии")
    return SeriesReport(series, revision, folder, generated, report_status(jobs), jobs, inputs, outputs)


def series_report_history(archive):
    root = Path(archive).resolve() / "series-reports"
    reports = []
    errors = []
    for folder in root.iterdir() if root.is_dir() else ():
        if not IDENTIFIER.fullmatch(folder.name) or not folder.is_dir():
            continue
        revisions = folder / "revisions"
        entries = [(folder, "")]
        if revisions.is_dir():
            entries.extend((path, path.name) for path in revisions.iterdir() if IDENTIFIER.fullmatch(path.name))
        for path, revision in entries:
            try:
                reports.append(read_series_report(path, folder.name, revision))
            except (OSError, ValueError, KeyError, TypeError) as error:
                errors.append(f"{path.name} · {error}")
    return tuple(sorted(reports, key=lambda report: (report.generated, report.series, report.revision), reverse=True)), errors


def resolve_series_run(archive, stored):
    root = Path(archive).resolve()
    value = Path(resolve_archive_link(root, stored))
    path = (root / value).resolve()
    if not value.is_absolute() and not path.is_relative_to(root):
        raise ValueError("Путь прогона выходит за пределы архива")
    return path


def report_search_entries(archive, report, cache):
    entries = []
    for job in report.jobs:
        captured = report.inputs.get(str(job.position), {})
        if "operator" not in captured and job.result:
            try:
                path = resolve_series_run(archive, job.result)
                if path not in cache:
                    run = describe_run(path)
                    checks = load_check_history((run,))
                    cache[path] = (run.operator, checks[0].template if checks else "",
                                   checks[0].digest if checks else "")
                operator, template, digest = cache[path]
            except (OSError, ValueError):
                operator = template = digest = ""
        else:
            operator, template, digest = (captured.get(key, "") for key in ("operator", "template", "template_sha256"))
        values = (job.sample, operator, template, digest, job.title, job.result)
        entries.append(tuple(value if isinstance(value, str) else "" for value in values))
    return tuple(entries)


def rebuild_series_report(archive, report):
    jobs = []
    for job in report.jobs:
        if job.result:
            path = resolve_series_run(archive, job.result)
            if not (path / "results.csv").is_file():
                raise ValueError(f"{tr('Исходный прогон недоступен')} · {path}")
            job = replace(job, result=str(path))
        jobs.append(job)
    return save_series_reports(archive, report.series, jobs, revision=uuid4().hex)


def input_hashes(folder):
    return {name: file_digest(folder / name) for name in INPUT_FILES
            if name == "results.csv" or (folder / name).is_file()}


def verify_series_report(archive, report):
    def compare(folder, expected, names):
        rows = {}
        for name in names:
            reference = expected.get(name)
            path = folder / name
            try:
                actual = file_digest(path) if path.is_file() else None
                status = ("unrecorded" if reference is None else "missing" if actual is None else
                          "verified" if actual == reference else "changed")
            except OSError:
                actual, status = None, "unreadable"
            rows[name] = {"status": status, "expected_sha256": reference, "actual_sha256": actual}
        return rows

    return {"series": report.series, "revision": report.revision or "original",
            "outputs": compare(report.folder, report.outputs, FILES),
            "inputs": [{"position": job.position, "run": job.result,
                        "files": compare(resolve_series_run(archive, job.result),
                                         report.inputs.get(str(job.position), {}).get("files", {}),
                                         INPUT_FILES)}
                       for job in report.jobs if job.result]}


def compare_series_reports(before, after):
    if before.series != after.series or before.revision == after.revision:
        raise ValueError("Выберите две редакции одной серии")

    def delta(left, right):
        return {key: {"before": left.get(key), "after": right.get(key)}
                for key in dict.fromkeys((*left, *right)) if left.get(key) != right.get(key)}

    old = {job.position: job for job in before.jobs}
    new = {job.position: job for job in after.jobs}
    changes = []
    for position in sorted(old.keys() | new.keys()):
        jobs = delta(asdict(old[position]) if position in old else {}, asdict(new[position]) if position in new else {})
        inputs = delta(before.inputs.get(str(position), {}), after.inputs.get(str(position), {}))
        if jobs or inputs:
            changes.append({"position": position, "job": jobs, "input": inputs})
    return {"series": before.series, "before": before.revision or "original", "after": after.revision or "original",
            "status": delta({"status": before.status}, {"status": after.status}),
            "changed_runs": changes, "output_hashes": delta(before.outputs, after.outputs)}


def save_series_reports(archive, series, jobs, *, revision=""):
    if not IDENTIFIER.fullmatch(series) or (revision and not IDENTIFIER.fullmatch(revision)):
        raise ValueError("Неизвестный формат отчёта серии")
    root = Path(archive).resolve() / "series-reports"
    base = root / series
    destination = base / "revisions" / revision if revision else base
    if (destination / "series.json").is_file():
        return None
    with resource_lease(str(destination), "Отчёты серии", root / ".locks"):
        if (destination / "series.json").is_file():
            return None
        runs = []
        snapshots = {}
        for job in jobs:
            if job.result and (Path(job.result) / "results.csv").is_file():
                path = Path(job.result).resolve()
                snapshots[path] = input_hashes(path)
                runs.append(describe_run(path))
        checks = {row.run.directory: row for row in load_check_history(runs)}
        by_path = {run.directory: run for run in runs}
        rows = []
        for run in runs:
            if run.directory in checks:
                rows.append(checks[run.directory])
            else:
                rows.append(CheckHistoryRow(run, run_start(run, run.directory / "results.csv"), "skipped",
                                            detail=tr("В архиве нет проверки по шаблону")))
        rows.sort(key=lambda row: (row.started, str(row.run.directory)))
        filters = ((tr("Серия образцов"), series), (tr("Задания серии"), str(len(jobs))))
        with TemporaryDirectory(dir=root, prefix=".series-") as work:
            stage = Path(work) / series
            stage.mkdir()
            export_samples_xlsx(stage / "samples.xlsx", rows, rows, filters, rows, series_jobs=jobs)
            export_history_pdf(stage / "trends.pdf", rows, filters, rows, allow_empty=True)
            entries = []
            for job in jobs:
                path = Path(job.result).resolve() if job.result else None
                stored = str(path.relative_to(root.parent)) if path and path.is_relative_to(root.parent) else job.result
                entries.append(asdict(replace(job, result=stored)))
            for path, hashes in snapshots.items():
                if hashes != input_hashes(path):
                    raise ValueError("Исходные файлы изменились во время формирования отчёта")
            inputs = {}
            for job in jobs:
                path = Path(job.result).resolve() if job.result else None
                if path in snapshots:
                    check = checks.get(path)
                    inputs[str(job.position)] = {"files": snapshots[path], "analysis_status": check.status if check else None,
                                                 "operator": by_path[path].operator, "template": check.template if check else "",
                                                 "template_sha256": check.digest if check else "",
                                                 "rmse": check.rmse if check else None, "max_abs": check.max_abs if check else None,
                                                 "rmse_limit": check.rmse_limit if check else None,
                                                 "max_abs_limit": check.max_abs_limit if check else None}
            atomic_json(stage / "series.json", {"schema": 2, "series": series, "jobs": entries, "inputs": inputs,
                                                "outputs": {name: file_digest(stage / name) for name in FILES},
                                                "reports": FILES, "generated": datetime.now().astimezone().isoformat()})
            if revision:
                destination.parent.mkdir(exist_ok=True)
            stage.rename(destination)
        return destination
