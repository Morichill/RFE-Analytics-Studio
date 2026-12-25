import csv
from dataclasses import asdict, dataclass
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np

from .file_io import atomic_json, file_digest
from .lab_math import MAX_POINTS, LabFunction, compute, input_bindings
from .localization import tr
from .results import Run, Series, index_run, match_series, read_series


MAX_BATCH_RUNS = 16


@dataclass(frozen=True)
class SavedFunction:
    function: LabFunction
    inputs: str = ""
    axis_label: str = ""
    result_label: str = ""

    @classmethod
    def from_record(cls, name, arguments, source, inputs="", axis_label="", result_label=""):
        function = LabFunction(name, arguments, source).normalized()
        if not all(isinstance(value, str) for value in (inputs, axis_label, result_label)):
            raise ValueError("Неверные настройки сохранённой функции")
        if inputs:
            input_bindings(inputs, len(function.arguments))
        return cls(function, inputs, axis_label, result_label)

    def record(self):
        return {**asdict(self.function), "inputs": self.inputs,
                "axis_label": self.axis_label, "result_label": self.result_label}


def read_library(path):
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if (not isinstance(data, dict) or data.get("schema") != 1
            or not isinstance(data.get("functions"), list) or len(data["functions"]) > 64):
        raise ValueError("Неизвестный формат библиотеки функций")
    library = {}
    for row in data["functions"]:
        item = SavedFunction.from_record(**row)
        name = item.function.name
        if name in library:
            raise ValueError(f"Дублируется функция {name}")
        library[name] = item
    return library


@dataclass(frozen=True)
class Analysis:
    preset: SavedFunction
    sources: tuple[str | float, ...]
    functions: tuple[LabFunction, ...]

    @classmethod
    def prepare(cls, preset, library):
        sources = input_bindings(preset.inputs, len(preset.function.arguments))
        functions = tuple(item.function for item in library if item.function.name != preset.function.name)
        return cls(preset, sources, functions)

    def record(self):
        return {"function": asdict(self.preset.function), "functions": [asdict(fn) for fn in self.functions],
                "bindings": dict(zip(self.preset.function.arguments, self.sources, strict=True))}

    def evaluate(self, source):
        x, y, provenance = source
        series = {"x": x, "y": y}
        values, axis, metrics = compute(self.preset.function, [series.get(key, key) for key in self.sources],
                                        self.functions)
        if axis is None and values.ndim == 1:
            axis = np.asarray(x) if len(values) == len(x) else np.arange(len(values))
        if axis is not None and (axis.ndim != 1 or values.shape != axis.shape):
            raise ValueError("axis и out должны быть рядами одинаковой длины")
        default_axis = provenance["x_label"] if axis is not None and np.array_equal(axis, x) else ""
        xlabel = self.preset.axis_label or default_axis or tr("Отсчёт")
        ylabel = self.preset.result_label or tr("Результат")
        return axis, values, xlabel, ylabel, metrics


def archive_source(run, series, cycle, region, restore_order, check_cancel):
    data = read_series(run.directory, series, cycle, restore_order=restore_order,
                       region=region, exact_limit=MAX_POINTS, check_cancel=check_cancel)
    if not data.numeric:
        raise ValueError("Выбранный ряд не содержит числовых значений")
    return data.x, data.y, {
        "title": f"{run.caption} · {series.caption}", "run": run.directory.name,
        "results_sha256": file_digest(run.directory / "results.csv"),
        "series": asdict(series), "cycle": cycle, "region": region, "restore_order": restore_order,
        "x_label": data.axis_x or series.axis_x, "y_label": series.axis_y, "points": data.numeric, "demo": run.demo,
    }


@dataclass(frozen=True)
class BatchRow:
    run: Run
    provenance: dict | None = None
    curve: tuple[np.ndarray, np.ndarray, str, str] | None = None
    scalar: float | None = None
    metrics: dict | None = None
    error: str = ""

    @property
    def result_points(self):
        return len(self.curve[0]) if self.curve is not None else int(self.scalar is not None)


@dataclass(frozen=True)
class BatchResult:
    analysis: Analysis
    series: Series
    cycle: int | None
    region: tuple[float, float] | None
    restore_order: bool
    rows: tuple[BatchRow, ...]

    @property
    def metric_names(self):
        return sorted({name for row in self.rows for name in (row.metrics or {})})


def analyze_batch(analysis, runs, series, cycle, region, restore_order, *, check_cancel, progress):
    if not 2 <= len(runs) <= MAX_BATCH_RUNS or len({run.directory for run in runs}) != len(runs):
        raise ValueError(tr("Выберите от двух до {0} разных прогонов.").format(MAX_BATCH_RUNS))
    rows = []
    for number, run in enumerate(runs, 1):
        check_cancel()
        progress(number, len(runs), run)
        provenance = None
        try:
            index = index_run(run.directory, check_cancel=check_cancel)
            match = match_series(series, index)
            if match is None:
                raise ValueError("Совместимый ряд не найден или неоднозначен")
            if match.trace and cycle not in index[match]:
                raise ValueError("Выбранный цикл отсутствует")
            source = archive_source(run, match, cycle, region, restore_order, check_cancel)
            provenance = source[2]
            axis, values, xlabel, ylabel, metrics = analysis.evaluate(source)
            curve = (axis, values, xlabel, ylabel) if axis is not None else None
            rows.append(BatchRow(run, provenance, curve, float(values) if curve is None else None, metrics))
        except (OSError, ValueError, TypeError) as error:
            rows.append(BatchRow(run, provenance, error=tr(str(error))))
    check_cancel()
    return BatchResult(analysis, series, cycle, region, restore_order, tuple(rows))


def write_analysis_csv(target, rows, metadata, source_directories):
    if target.suffix.lower() != ".csv":
        target = target.with_suffix(".csv")
    sidecar = target.with_suffix(".lab.json")
    protected = [Path(source).resolve() for source in source_directories]
    if any(path.resolve().is_relative_to(source) for path in (target, sidecar) for source in protected):
        raise ValueError("Выберите папку вне исходного прогона")
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="", delete=False,
                                 dir=target.parent, suffix=".tmp") as stream:
            temporary = Path(stream.name)
            csv.writer(stream, delimiter=";").writerows(rows)
        atomic_json(sidecar, {**metadata, "export_sha256": file_digest(temporary)})
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def export_batch(target, result):
    names = result.metric_names
    headers = ("run", "title", "status", "cycle", "input_points", "result_points", "result", "error",
               *(f"metric_{name}" for name in names))

    def csv_text(value):
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")) else value

    rows = [headers]
    details = []
    for row in result.rows:
        run = row.run
        state = "error" if row.error else "ok"
        metrics = row.metrics or {}
        rows.append((csv_text(run.directory.name), csv_text(run.title), state, result.cycle,
                     (row.provenance or {}).get("points"), row.result_points, row.scalar, csv_text(row.error),
                     *(metrics.get(name) for name in names)))
        details.append({"run": run.directory.name, "title": run.title, "status": state, "error": row.error,
                        "input": row.provenance, "result": row.scalar, "result_points": row.result_points,
                        "output_axes": row.curve[2:] if row.curve is not None else None, "metrics": metrics})
    metadata = {"schema": 1, "kind": "lab_batch", **result.analysis.record(), "series": asdict(result.series),
                "cycle": result.cycle, "region": result.region, "restore_order": result.restore_order, "runs": details}
    write_analysis_csv(target, rows, metadata, (row.run.directory for row in result.rows))
