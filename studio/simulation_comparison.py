from __future__ import annotations

from bisect import bisect_left
from dataclasses import asdict, dataclass
import json
from math import fsum, hypot, isfinite, sqrt
from statistics import mean
from typing import TYPE_CHECKING

from .datasets import file_digest

if TYPE_CHECKING:
    from .results import Run, Series

EXACT_LIMIT = 250_000
FIT_MODES = {"affine": "Масштаб и смещение", "gain": "Только масштаб", "offset": "Только смещение"}


@dataclass(frozen=True)
class ComparisonRequest:
    model: Run
    model_series: Series
    model_cycle: int
    reference: Run
    reference_series: Series
    reference_cycle: int
    mode: str = "affine"
    region: tuple[float, float] | None = None
    allow_virtual_reference: bool = False


@dataclass(frozen=True)
class SimulationFit:
    report: dict
    x: list[float]
    original: list[float]
    reference: list[float]
    corrected: list[float]
    outside_x: list[float]
    outside_y: list[float]


def points(data, check_cancel):
    pairs = []
    for index, (x, y) in enumerate(zip(data.x, data.y, strict=True)):
        if index % 4096 == 0:
            check_cancel()
        if (type(x) in (float, int) and type(y) in (float, int) and isfinite(x) and isfinite(y)):
            pairs.append((float(x), float(y)))
    return pairs, max(len(data.x), getattr(data, "total", 0)) - len(pairs)


def fit_parameters(model, reference, mode):
    if mode == "offset":
        return 1.0, mean(actual - original for original, actual in zip(model, reference, strict=True))
    center_x = mean(model) if mode == "affine" else 0
    center_y = mean(reference) if mode == "affine" else 0
    relative_x = [x - center_x for x in model]
    scale = max(map(abs, relative_x))
    if scale == 0:
        raise ValueError("Для выбранной калибровки модель должна содержать различающиеся или ненулевые значения")
    # Scale the centered signal before squaring it to preserve the units of small readings.
    normalized_x = [x / scale for x in relative_x]
    gain = (fsum(x * (y - center_y) for x, y in zip(normalized_x, reference, strict=True))
            / fsum(x * x for x in normalized_x) / scale)
    return gain, center_y - gain * center_x


def errors(estimated, reference):
    differences = [estimate - actual for estimate, actual in zip(estimated, reference, strict=True)]
    return {"rmse": hypot(*differences) / sqrt(len(differences)),
            "mae": mean(map(abs, differences)), "bias": mean(differences),
            "max_abs": max(map(abs, differences))}


def apply_simulation_fit(report, coordinate, modeled):
    lo, hi = report["valid_input_range"]
    if not isfinite(coordinate) or not isfinite(modeled) or not lo <= coordinate <= hi:
        return None
    result = report["gain"] * modeled + report["offset"]
    if not isfinite(result):
        raise ValueError("Калибровка вышла за числовой диапазон")
    return result


def fit_reference(model, reference, axis, unit, mode="affine", *, check_cancel=lambda: None):
    if not axis or not unit or mode not in FIT_MODES:
        raise ValueError("Требуются общие оси, единицы и известный тип калибровки")
    by_x = {}
    model_points, invalid_model = points(model, check_cancel)
    for x, y in model_points:
        by_x.setdefault(x, []).append(y)
    if len(by_x) < 2:
        raise ValueError("Модель должна содержать минимум две различные координаты X")
    xs = sorted(by_x)
    ys = [mean(by_x[x]) for x in xs]
    reference_points, invalid_reference = points(reference, check_cancel)
    reference_points.sort()
    xs_fit, estimates, actual, outside_x, outside_y = [], [], [], [], []
    for index, (x, y) in enumerate(reference_points):
        if index % 4096 == 0:
            check_cancel()
        if not xs[0] <= x <= xs[-1]:
            outside_x.append(x)
            outside_y.append(y)
            continue
        edge = bisect_left(xs, x)
        if xs[edge] == x:
            estimated = ys[edge]
        else:
            ratio = (x - xs[edge - 1]) / (xs[edge] - xs[edge - 1])
            estimated = (1 - ratio) * ys[edge - 1] + ratio * ys[edge]
        xs_fit.append(x)
        estimates.append(estimated)
        actual.append(y)
    if len(set(xs_fit)) < 3:
        raise ValueError(f"В общей области нужно минимум три различные координаты X · "
                         f"вне диапазона модели: {len(outside_x)}")
    try:
        gain, offset = fit_parameters(estimates, actual, mode)
        report = {"schema": 2, "model": "gain*model_y + offset", "fit_mode": mode, "gain": gain, "offset": offset,
                  "axis": axis, "unit": unit, "points": len(xs_fit), "outside": len(outside_x),
                  "valid_input_range": [xs_fit[0], xs_fit[-1]], "model_range": [xs[0], xs[-1]],
                  "reference_range": [reference_points[0][0], reference_points[-1][0]],
                  "invalid_model": invalid_model, "invalid_reference": invalid_reference,
                  "merged_model_points": len(model_points) - len(xs),
                  "assumptions": {"interpolation": "linear", "extrapolation": "disabled",
                                  "model_duplicates": "mean_at_equal_x", "reference_weights": "equal_per_observation",
                                  "alignment": "as_recorded", "calibration_target": "signal_values",
                                  "metrics": "in_sample"}}
        corrected = [apply_simulation_fit(report, x, y) for x, y in zip(xs_fit, estimates, strict=True)]
        report["before"] = errors(estimates, actual)
        report["after"] = errors(corrected, actual)
        report["rmse"] = report["after"]["rmse"]
        if not all(isfinite(value) for value in (gain, offset, *report["before"].values(), *report["after"].values())):
            raise ValueError("Калибровка вышла за числовой диапазон")
    except ArithmeticError as error:
        raise ValueError("Не удалось вычислить калибровку в числовом диапазоне") from error
    return SimulationFit(report, xs_fit, estimates, actual, corrected, outside_x, outside_y)


def read_comparison_source(run, series, cycle, region, check_cancel):
    from .results import read_series

    results = run.directory / "results.csv"
    journal = run.directory / "journal.jsonl"
    content = file_digest(results)
    journal_hash = file_digest(journal) if journal.is_file() else None
    simulation = None
    if journal_hash:
        with journal.open(encoding="utf-8-sig") as file:
            try:
                start = json.loads(file.readline())
                simulation = start.get("simulation") if isinstance(start, dict) and start.get("event") == "start" else None
            except ValueError:
                pass
    if simulation is not None and not isinstance(simulation, dict):
        raise ValueError("Некорректный снимок симулятора в журнале")
    data = read_series(run.directory, series, cycle, region=region, exact_limit=EXACT_LIMIT, check_cancel=check_cancel)
    check_cancel()
    current_journal = file_digest(journal) if journal.is_file() else None
    if file_digest(results) != content or current_journal != journal_hash:
        raise ValueError("Архив изменился во время чтения · откройте сравнение повторно")
    source = {"run": run.directory.name, "title": run.title, "demo": run.demo, "cycle": cycle,
              "series": asdict(series), "results_sha256": content, "journal_sha256": journal_hash,
              "simulation": simulation}
    return data, source


def compare_simulation(request, check_cancel=lambda: None):
    left, right = request.model_series, request.reference_series
    if (not request.model.demo or (request.reference.demo and not request.allow_virtual_reference)
            or request.model.directory.resolve() == request.reference.directory.resolve()):
        raise ValueError("Выберите отдельные прогоны модели и эталона")
    if not left.trace or left.axes_key != right.axes_key:
        raise ValueError("Сравнение требует трассы с совпадающими осями и единицами")
    region = request.region
    if region is not None and (len(region) != 2 or not all(isfinite(value) for value in region) or region[0] >= region[1]):
        raise ValueError("Укажите две возрастающие границы X")
    model, model_source = read_comparison_source(request.model, left, request.model_cycle, region, check_cancel)
    if (model_source["simulation"] or {}).get("replay"):
        raise ValueError("Выберите синтетическую модель · воспроизведённые ответы принадлежат записи обмена")
    reference, reference_source = read_comparison_source(request.reference, right, request.reference_cycle, region, check_cancel)
    result = fit_reference(model, reference, left.axis_x, left.axis_y, request.mode, check_cancel=check_cancel)
    result.report.update(region=list(region) if region else None, reference_kind="virtual" if request.reference.demo else "measured",
                         sources={"model": model_source, "reference": reference_source})
    return result
