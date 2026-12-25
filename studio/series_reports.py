from dataclasses import asdict, dataclass, replace
from datetime import datetime
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from .file_io import atomic_json
from .lab_history import CheckHistoryRow, load_check_history, run_start
from .lab_history_export import export_history_pdf, export_samples_xlsx
from .localization import tr
from .resource_lock import resource_lease
from .results import describe_run
from .run_queue import SeriesJob


IDENTIFIER = re.compile(r"[0-9a-f]{32}")
FILES = ("samples.xlsx", "trends.pdf")


@dataclass(frozen=True)
class SeriesReport:
    series: str
    revision: str
    folder: Path
    generated: datetime
    status: str
    jobs: tuple[SeriesJob, ...]


def report_status(jobs):
    states = {job.state for job in jobs}
    return next((state for state in ("failed", "out_of_limit", "cancelled") if state in states), "completed")


def read_series_report(folder, series, revision=""):
    manifest = folder / "series.json"
    data = json.loads(manifest.read_text(encoding="utf-8-sig"))
    if data["schema"] != 1 or data["series"] != series or tuple(data["reports"]) != FILES:
        raise ValueError("Неизвестный формат отчёта серии")
    jobs = tuple(SeriesJob(**job) for job in data["jobs"])
    if not jobs or any(job.state not in {"completed", "failed", "out_of_limit", "cancelled"} for job in jobs):
        raise ValueError("Неизвестный статус задания серии")
    generated = (datetime.fromisoformat(data["generated"]).astimezone() if data.get("generated")
                 else datetime.fromtimestamp(manifest.stat().st_mtime).astimezone())
    return SeriesReport(series, revision, folder, generated, report_status(jobs), jobs)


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


def rebuild_series_report(archive, report):
    archive = Path(archive).resolve()
    jobs = []
    for job in report.jobs:
        if job.result:
            stored = Path(job.result)
            path = stored if stored.is_absolute() else (archive / stored).resolve()
            if not stored.is_absolute() and not path.is_relative_to(archive):
                raise ValueError("Путь прогона выходит за пределы архива")
            if not (path / "results.csv").is_file():
                raise ValueError(f"{tr('Исходный прогон недоступен')} · {path}")
            job = replace(job, result=str(path))
        jobs.append(job)
    return save_series_reports(archive, report.series, jobs, revision=uuid4().hex)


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
        for job in jobs:
            if job.result and (Path(job.result) / "results.csv").is_file():
                runs.append(describe_run(job.result))
        checks = {row.run.directory: row for row in load_check_history(runs)}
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
            atomic_json(stage / "series.json", {"schema": 1, "series": series, "jobs": entries,
                                                "reports": FILES, "generated": datetime.now().astimezone().isoformat()})
            if revision:
                destination.parent.mkdir(exist_ok=True)
            stage.rename(destination)
        return destination
