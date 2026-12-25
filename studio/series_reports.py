from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from .file_io import atomic_json
from .lab_history import CheckHistoryRow, load_check_history, run_start
from .lab_history_export import export_history_pdf, export_samples_xlsx
from .localization import tr
from .resource_lock import resource_lease
from .results import describe_run


def save_series_reports(archive, series, jobs):
    root = Path(archive).resolve() / "series-reports"
    destination = root / series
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
                                                "reports": ["samples.xlsx", "trends.pdf"]})
            stage.rename(destination)
        return destination
