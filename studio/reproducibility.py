import csv
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np

from .analysis_tools import baseline, normalize, samples, window
from .datasets import atomic_json, file_digest


ALGORITHM_VERSION = 1
REFERENCE_VERSION = 2
REFERENCE_POINT_LIMIT = 250_000


@dataclass(frozen=True)
class Replay:
    source: str
    series: dict
    cycle: int
    digest: str
    chain: tuple
    version: int = ALGORITHM_VERSION
    region: tuple | None = None
    restore_order: bool = False

    def save(self, path):
        atomic_json(path, asdict(self))

    @classmethod
    def load(cls, path, source, series, cycle):
        replay = cls(**json.loads(Path(path).read_text(encoding="utf-8")))
        if replay.version != ALGORITHM_VERSION:
            raise ValueError(f"Сохранён алгоритм версии {replay.version}; текущая версия {ALGORITHM_VERSION}")
        if replay.series != asdict(series) or replay.cycle != cycle or replay.digest != file_digest(source):
            raise ValueError("Исходный ряд, цикл или содержимое файла не совпадают с настройками обработки")
        return replay

    def process(self, x, y):
        x, y = samples(x, y)
        if len(self.chain) > 30:
            raise ValueError("Допустимо до 30 этапов обработки")
        for operation in self.chain:
            key = operation["kind"]
            if key == "window":
                x, y = window(x, y, operation["low"], operation["high"])
            elif key == "baseline":
                _, y, _ = baseline(x, y, operation["bins"], operation["quantile"], operation["degree"])
            elif key == "normalize":
                y, _ = normalize(x, y, operation["low"], operation["high"], operation["method"])
            else:
                raise ValueError(f"Неизвестный этап обработки «{key}»")
        return x, y


@dataclass(frozen=True)
class ReferenceCurve:
    label: str
    series: dict
    digest: str
    x: tuple
    y: tuple
    tolerance: float
    source: str = ""
    version: int = 1
    cycle: int | None = None
    axis_x: str = ""
    interval: tuple | None = None
    restore_order: bool = False

    def normalized(self):
        from math import isfinite
        x, y = reference_samples(self.x, self.y)
        if self.version not in (1, REFERENCE_VERSION):
            raise ValueError(f"Версия эталона {self.version} не поддерживается")
        if type(self.tolerance) not in (int, float) or not isfinite(self.tolerance) or self.tolerance < 0:
            raise ValueError("Допуск должен быть неотрицательным числом")
        return replace(self, x=tuple(map(float, x)), y=tuple(map(float, y)))

    def compare(self, series, x, y, axis_x=""):
        if ((self.axis_x or self.series.get("axis_x")) != (axis_x or series.axis_x) or
                any(self.series.get(key) != getattr(series, key) for key in ("axis_y", "trace"))):
            raise ValueError("Оси эталона и выбранного ряда несовместимы")
        x, y = reference_samples(x, y)
        valid = (x >= self.x[0]) & (x <= self.x[-1])
        if np.count_nonzero(valid) < 2:
            raise ValueError("Диапазоны эталона и выбранного ряда не пересекаются")
        ref = np.interp(x[valid], self.x, self.y)
        delta = y[valid] - ref
        if not np.isfinite(delta).all():
            raise ValueError("Разность с эталоном вышла за пределы числового диапазона")
        return np.column_stack((x[valid], y[valid], ref, delta))


def reference_samples(x, y):
    a, b = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    if a.ndim != 1 or a.size < 2 or a.shape != b.shape or not np.isfinite(a).all() or not np.isfinite(b).all():
        raise ValueError("Для сравнения нужны хотя бы две конечные точки")
    if len(a) > REFERENCE_POINT_LIMIT:
        raise ValueError(f"В выбранном участке больше {REFERENCE_POINT_LIMIT} точек · сузьте диапазон X")
    order = np.argsort(a, kind="stable")
    a, b = a[order], b[order]
    if np.any(a[1:] == a[:-1]):
        raise ValueError("В ряду есть повторяющиеся координаты X · выберите однозначный ряд")
    return a, b


@dataclass(frozen=True)
class ReferenceComparison:
    metadata: dict
    rows: np.ndarray

    def plot_points(self, limit=12000):
        return self.rows[plot_indices(self.rows[:, 3], limit)]

    def export(self, path, check_cancel=lambda: None):
        path = Path(path)
        if path.suffix.casefold() != ".zip":
            raise ValueError("Для отчёта сравнения выберите файл ZIP")
        temporary = path.with_suffix(f".{uuid4().hex}.tmp")
        try:
            with ZipFile(temporary, "w", compression=ZIP_DEFLATED) as package:
                package.writestr("comparison.json", json.dumps(self.metadata, ensure_ascii=False, indent=2, allow_nan=False))
                with package.open("difference.csv", "w") as stream, io.TextIOWrapper(
                        stream, encoding="utf-8-sig", newline="") as text:
                    writer = csv.writer(text, delimiter=";")
                    writer.writerow(("x", "measured", "reference", "difference", "within_tolerance"))
                    threshold = self.metadata["absolute_tolerance"]
                    for index, row in enumerate(self.rows):
                        if index % 4096 == 0:
                            check_cancel()
                        writer.writerow((*row, int(abs(row[3]) <= threshold)))
            check_cancel()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def plot_indices(values, limit=12000):
    if len(values) <= limit:
        return slice(None)
    buckets = limit // 2
    width = (len(values) + buckets - 1) // buckets
    indices = []
    for start in range(0, len(values), width):
        samples = values[start:start + width]
        indices.extend(sorted({start + int(np.argmin(samples)), start + int(np.argmax(samples))}))
    return indices


def exact_archive_series(run, series, cycle, region, restore_order, check_cancel):
    from .results import read_series

    source = run.directory / "results.csv"
    initial = source.stat()
    data = read_series(run.directory, series, cycle, restore_order, region,
                       exact_limit=REFERENCE_POINT_LIMIT, check_cancel=check_cancel)
    digest = file_digest(source)
    final = source.stat()
    if (initial.st_size, initial.st_mtime_ns, initial.st_ino) != (final.st_size, final.st_mtime_ns, final.st_ino):
        raise ValueError("Файл результатов изменился во время чтения")
    check_cancel()
    return data, source, digest


def archive_reference(operation, run, series, cycle, region, restore_order, path, options, check_cancel):
    data, source, digest = exact_archive_series(run, series, cycle, region, restore_order, check_cancel)
    axis_x = data.axis_x or series.axis_x
    if operation == "save":
        path = Path(path)
        if path.suffix.casefold() != ".json" or path.exists():
            raise ValueError("Для эталона выберите новый файл JSON")
        name, tolerance = options
        row = ReferenceCurve(name.strip() or run.title, asdict(series), digest, data.x, data.y, tolerance, str(source),
                             REFERENCE_VERSION, cycle, axis_x, region, restore_order).normalized()
        atomic_json(path, asdict(row))
        return path
    ref_path = Path(path)
    if ref_path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("Файл эталона превышает 32 МиБ")
    raw = ref_path.read_bytes()
    try:
        reference = ReferenceCurve(**json.loads(raw.decode("utf-8-sig"))).normalized()
    except (AttributeError, TypeError) as error:
        raise ValueError("Некорректный файл эталона") from error
    rows = reference.compare(series, data.x, data.y, axis_x)
    difference = np.abs(rows[:, 3])
    return ReferenceComparison({
        "version": 1, "reference_version": reference.version, "reference_label": reference.label,
        "reference_file_sha256": sha256(raw).hexdigest(), "reference_source_sha256": reference.digest,
        "reference_cycle": reference.cycle, "source_sha256": digest, "run": run.title, "series": asdict(series),
        "cycle": cycle, "interval": region, "restore_order": restore_order, "axis_x": axis_x, "axis_y": series.axis_y,
        "compared": len(rows), "failed": int(np.count_nonzero(difference > reference.tolerance)),
        "outside": data.numeric - len(rows), "non_numeric": data.total - data.numeric,
        "max_absolute_difference": float(np.max(difference)), "absolute_tolerance": reference.tolerance,
    }, rows)


@dataclass(frozen=True)
class ReviewSelection:
    series: object
    cycle: int
    interval: tuple | None
    restore_order: bool = False
    comparison: object = None


def report_bundle(path, run, selections, comment, check_cancel=lambda: None):
    from .localization import tr
    from .results import index_run, match_series
    from .vector_plot import export_vector

    path = Path(path)
    if path.suffix.casefold() != ".zip" or not 1 <= len(selections) <= 8:
        raise ValueError("Выберите от одного до восьми рядов и файл ZIP")
    metadata = {"version": 2, "run": run.title, "comment": comment, "included": [], "skipped": []}
    indexes = {}
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        with TemporaryDirectory() as work, ZipFile(temporary, "w", compression=ZIP_DEFLATED) as package:
            for index, selection in enumerate(selections, 1):
                check_cancel()
                series, cycle, interval = selection.series, selection.cycle, selection.interval
                selected_run = selection.comparison or run
                context = {"run": selected_run.title, "series": asdict(series), "cycle": cycle, "interval": interval,
                           "restore_order": selection.restore_order}
                try:
                    if selection.comparison:
                        if selected_run.directory not in indexes:
                            indexes[selected_run.directory] = index_run(selected_run.directory)
                        index_run_series = indexes[selected_run.directory]
                        matched = match_series(series, index_run_series)
                        if matched is None or matched.trace and cycle not in index_run_series[matched]:
                            raise ValueError("В сравниваемом прогоне нет совместимого ряда или цикла")
                        series = matched
                        context["series"] = asdict(series)
                    data, source, digest = exact_archive_series(selected_run, series, cycle, interval,
                                                               selection.restore_order, check_cancel)
                    if not data.numeric:
                        raise ValueError("Выбранный участок не содержит числовых отсчётов")
                except (OSError, ValueError) as error:
                    metadata["skipped"].append({**context, "reason": str(error)})
                    continue
                filename = f"series-{index:02d}.csv"
                with package.open(filename, "w") as stream, io.TextIOWrapper(
                        stream, encoding="utf-8-sig", newline="") as text:
                    writer = csv.writer(text, delimiter=";")
                    writer.writerow(("x", "y"))
                    for row, pair in enumerate(zip(data.x, data.y, strict=True)):
                        if row % 4096 == 0:
                            check_cancel()
                        writer.writerow(pair)
                axis_x = data.axis_x or series.axis_x
                chart = Path(work) / f"series-{index:02d}.svg"
                points = plot_indices(data.y)
                export_vector(chart, np.asarray(data.x)[points], np.asarray(data.y)[points],
                              (tr(axis_x), tr(series.axis_y)), f"{selected_run.title} · {tr(series.caption)}")
                package.write(chart, chart.name)
                metadata["included"].append({**context, "source": str(source), "source_sha256": digest,
                                             "axis_x": axis_x, "axis_y": series.axis_y, "points": data.numeric,
                                             "data": filename, "illustration": chart.name})
            if not metadata["included"]:
                raise ValueError("Обзор не содержит доступных рядов · " + " · ".join(
                    item["reason"] for item in metadata["skipped"]))
            package.writestr("review.json", json.dumps(metadata, ensure_ascii=False, indent=2, allow_nan=False))
        check_cancel()
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path, len(metadata["included"]), len(metadata["skipped"])
