from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
import json
from math import isfinite

from .file_io import atomic_csv, csv_text
from .lab_analysis import TOLERANCE_LABELS
from .lab_run import ANALYSIS_CHECK_FILE
from .localization import tr
from .results import Run


CHECK_LABELS = {**TOLERANCE_LABELS, "unavailable": "Проверка недоступна", "skipped": "Проверка пропущена",
                "invalid_report": "Повреждён отчёт"}
MAX_REPORT_BYTES = 1024 * 1024


@dataclass(frozen=True)
class CheckHistoryRow:
    run: Run
    started: datetime
    status: str
    template: str = ""
    digest: str = ""
    rmse: float | None = None
    max_abs: float | None = None
    rmse_limit: float | None = None
    max_abs_limit: float | None = None
    detail: str = ""
    lot: str = ""
    stand_id: str = ""
    stand_name: str = ""

    @property
    def template_caption(self):
        return f"{self.template} · {self.digest[:8]}" if self.digest else tr("Неизвестный шаблон")


@dataclass(frozen=True)
class SamplePassCount:
    sample: str
    passed: int
    failed: int
    unscored: int

    @property
    def pass_rate(self):
        evaluated = self.passed + self.failed
        return self.passed / evaluated if evaluated else None


def sample_pass_counts(rows):
    results = defaultdict(Counter)
    for row in rows:
        results[row.run.sample.strip()][row.status] += 1
    counts = []
    for sample, statuses in sorted(results.items(), key=lambda item: (not item[0], item[0].casefold())):
        passed, failed = (statuses[key] for key in ("within_tolerance", "out_of_tolerance"))
        counts.append(SamplePassCount(sample, passed, failed, sum(statuses.values()) - passed - failed))
    return tuple(counts)


def journal_header(directory):
    try:
        with (directory / "journal.jsonl").open(encoding="utf-8-sig") as file:
            data = json.loads(file.readline(MAX_REPORT_BYTES))
        if isinstance(data, dict) and data.get("event") == "start":
            return data
    except (OSError, ValueError):
        pass
    return {}


def quality_context(header):
    sample = header.get("sample")
    lot = sample.get("lot") if isinstance(sample, dict) else None
    stand = header.get("stand")

    def text(record, field):
        value = record.get(field) if isinstance(record, dict) else None
        return value.strip() if isinstance(value, str) else ""

    return {"lot": text(lot, "code"), "stand_id": text(stand, "id"), "stand_name": text(stand, "name")}


def run_start(run, report_path, header=None):
    header = journal_header(run.directory) if header is None else header
    try:
        return datetime.fromisoformat(header["time"]).astimezone()
    except (ValueError, KeyError, TypeError):
        try:
            return datetime.strptime(run.directory.name[:15], "%Y%m%d-%H%M%S").astimezone()
        except ValueError:
            return datetime.fromtimestamp(report_path.stat().st_mtime).astimezone()


def valid_number(value):
    return type(value) in (float, int) and isfinite(value) and value >= 0


def load_check_history(runs, check_cancel=lambda: None, progress=lambda *_: None):
    rows = []
    for index, run in enumerate(runs, 1):
        check_cancel()
        progress(index, len(runs))
        path = run.directory / ANALYSIS_CHECK_FILE
        if not path.is_file():
            continue
        header = journal_header(run.directory)
        context = quality_context(header)
        try:
            started = run_start(run, path, header)
        except (OSError, OverflowError):
            # The report may have been moved or removed during discovery.
            continue
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_REPORT_BYTES + 1)
            if len(raw) > MAX_REPORT_BYTES:
                raise ValueError("Отчёт проверки превышает допустимый размер")
            data = json.loads(raw.decode("utf-8-sig"))
            status, name, digest = (data[key] for key in ("status", "template", "template_sha256"))
            if (data["schema"] != 1 or status not in CHECK_LABELS.keys() - {"invalid_report"}
                    or not isinstance(name, str) or not name.strip()
                    or not isinstance(digest, str) or len(digest) != 64 or digest.strip("0123456789abcdef")):
                raise ValueError("Нераспознанный формат отчёта проверки")
            metrics, limits, detail = data.get("metrics", {}), data["limits"], data.get("detail", "")
            if not isinstance(metrics, dict) or not isinstance(limits, dict) or not isinstance(detail, str):
                raise ValueError("Нераспознанный формат отчёта проверки")
            rmse, max_abs = metrics.get("rmse"), metrics.get("max_abs")
            rmse_limit, max_abs_limit = limits.get("rmse"), limits.get("max_abs")
            if (any(value is not None and not valid_number(value) for value in (rmse_limit, max_abs_limit, rmse, max_abs))
                    or status in TOLERANCE_LABELS and (rmse is None or max_abs is None)):
                raise ValueError("Некорректные метрики или допуски в отчёте проверки")
            rows.append(CheckHistoryRow(run, started, status, name, digest, rmse, max_abs, rmse_limit, max_abs_limit,
                                        detail, **context))
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
            rows.append(CheckHistoryRow(run, started, "invalid_report", detail=tr(str(error)), **context))
    return tuple(sorted(rows, key=lambda row: (row.started, str(row.run.directory))))


def export_check_history(path, rows, all_rows):
    if path.suffix.casefold() != ".csv":
        path = path.with_suffix(".csv")
    destination = path.resolve()
    if any(destination.is_relative_to(row.run.directory.resolve()) for row in all_rows):
        raise ValueError("Выберите папку вне исходного прогона")

    def records():
        yield ("started", "run", "title", "mode", "template", "template_sha256", "status", "status_label",
               "rmse", "max_abs", "rmse_limit", "max_abs_limit", "detail", "sample")
        for row in rows:
            yield (row.started.isoformat(timespec="milliseconds"), csv_text(row.run.directory.name), csv_text(row.run.title),
                   "demo" if row.run.demo else "live", csv_text(row.template), row.digest, row.status,
                   tr(CHECK_LABELS[row.status]), row.rmse, row.max_abs, row.rmse_limit, row.max_abs_limit,
                   csv_text(row.detail), csv_text(row.run.sample))

    atomic_csv(path, records())
