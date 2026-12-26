from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from math import isfinite

import numpy as np

from .file_io import file_digest
from .lab_math import CHANNEL_INPUTS, MAX_POINTS
from .localization import tr
from .quantities import parse_unit
from .results import CYCLE, RECORD, TIME, UNIT, VALUE, X, Y, Series, result_rows, row_series


TIME_UNIT = parse_unit("s")
COUNT_UNITS = {"отсч.", "counts", "count"}


@dataclass(frozen=True)
class Channel:
    series: Series
    source_unit: str
    formula_unit: str
    offset_ms: float = 0


def recorded_unit(series):
    if not series.trace:
        prefix = f"{series.parameter}, "
        return series.axis_y[len(prefix):] if series.axis_y.startswith(prefix) else ""
    return series.axis_y.rpartition(",")[2].strip() if "," in series.axis_y else ""


def trace_time_unit(series):
    if not series.trace or "," not in series.axis_x:
        return None
    try:
        unit = parse_unit(series.axis_x.rsplit(",", 1)[1])
    except ValueError:
        return None
    return unit if unit.dimension == TIME_UNIT.dimension else None


def conversion(channel):
    source_name, target_name = channel.source_unit.strip(), channel.formula_unit.strip()
    if not source_name or not target_name:
        raise ValueError(tr("Укажите обе единицы канала. Для безразмерных данных используйте 1."))
    if not isfinite(channel.offset_ms):
        raise ValueError(tr("Смещение времени должно быть конечным числом"))
    archived = recorded_unit(channel.series)
    if archived in COUNT_UNITS:
        archived = "1"
    try:
        source = parse_unit(source_name)
        target = parse_unit(target_name)
        known = parse_unit(archived) if archived else source
    except ValueError:
        if source_name == target_name and (not archived or source_name == archived):
            return 1.0
        raise
    if source != known:
        raise ValueError(tr("Исходная единица должна соответствовать архиву: {0}").format(archived))
    if source.dimension != target.dimension:
        raise ValueError(tr("Несовместимые единицы канала {0}").format(channel.series.caption))
    return source.factor / target.factor


def read_time(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    raise ValueError(tr("Для совмещения нужны архивные отметки времени с часовым поясом"))


def sort_channel(times, values, channel, factor):
    x = np.asarray(times, dtype=float) + channel.offset_ms / 1000
    y = np.asarray(values, dtype=float) * factor
    order = np.argsort(x, kind="stable")
    x, y = x[order], y[order]
    if len(x) < 2:
        raise ValueError(tr("В канале {0} нужно не менее двух числовых точек").format(channel.series.caption))
    if not np.all(np.isfinite(x)) or not np.all(np.isfinite(y)):
        raise ValueError(tr("Преобразование канала {0} вышло за числовой диапазон").format(channel.series.caption))
    if np.any(np.diff(x) <= 0):
        raise ValueError(tr("В канале {0} есть повторяющиеся отметки времени").format(channel.series.caption))
    return x, y


def on_reference(reference, x, y, window, method):
    right = np.searchsorted(x, reference).clip(1, len(x) - 1)
    left = right - 1
    left_gap, right_gap = np.abs(reference - x[left]), np.abs(x[right] - reference)
    nearest = np.where(left_gap <= right_gap, left, right)
    distance = np.minimum(left_gap, right_gap)
    inside = (reference >= x[0] - 1e-12) & (reference <= x[-1] + 1e-12)
    if method == "nearest":
        return y[nearest], inside & (distance <= window)
    exact = distance <= 1e-12
    valid = inside & (exact | ((left_gap <= window) & (right_gap <= window)))
    # Interpolate only inside the observed range. Discard gaps wider than the matching window.
    values = np.interp(reference, x, y)
    values[exact] = y[nearest[exact]]
    return values, valid


def align_archive_channels(run, channels, *, mode="archive", cycle=1, measurement=1,
                           method="linear", window_ms=100, check_cancel=lambda: None):
    if not 2 <= len(channels) <= len(CHANNEL_INPUTS) or len({item.series for item in channels}) != len(channels):
        raise ValueError(tr("Выберите от двух до шести разных каналов"))
    if mode not in {"archive", "trigger"} or method not in {"linear", "nearest"} or not 0 < window_ms <= 60000:
        raise ValueError(tr("Проверьте режим совмещения и окно времени"))
    waveforms = mode == "trigger"
    if waveforms and (type(cycle) is not int or type(measurement) is not int or cycle < 1 or measurement < 1):
        raise ValueError(tr("Укажите положительный номер цикла и кадра"))
    factors = tuple(conversion(item) for item in channels)
    axes = tuple(trace_time_unit(item.series) for item in channels)
    if waveforms and any(axis is None for axis in axes):
        raise ValueError(tr("Для общего триггера нужны осциллограммы с осью времени"))
    if not waveforms and any(item.series.trace for item in channels):
        raise ValueError(tr("Для отметок чтения выберите числовые ряды без оси кадра"))

    positions = {channel.series: number for number, channel in enumerate(channels)}
    data = [([], []) for _ in channels]
    frames = {}
    source = run.directory / "results.csv"
    before = source.stat()
    for number, row in enumerate(result_rows(run.directory, strict=True)):
        if number % 4096 == 0:
            check_cancel()
        if waveforms and (row[CYCLE], row[RECORD]) != (str(cycle), str(measurement)):
            continue
        index = positions.get(row_series(row))
        if index is None:
            continue
        times, values = data[index]
        try:
            value = float(row[Y if waveforms else VALUE])
        except ValueError:
            continue
        if not isfinite(value):
            continue
        time = float(row[X]) * axes[index].factor if waveforms else read_time(row[TIME])
        if waveforms and frames.setdefault(index, row[TIME]) != row[TIME]:
            raise ValueError(tr("В выбранном цикле и кадре есть несколько захватов одного канала"))
        if len(values) >= MAX_POINTS:
            raise ValueError(tr("В одном канале допустимо до 200 000 точек"))
        times.append(time)
        values.append(value)
    check_cancel()
    origin = None
    if not waveforms:
        origin = min((min(times) for times, _ in data if times), default=None)
        if origin is not None:
            data = [([(stamp - origin).total_seconds() for stamp in times], values) for times, values in data]
    converted = [sort_channel(times, values, channel, factor) for (times, values), channel, factor
                 in zip(data, channels, factors, strict=True)]
    reference, values = converted[0]
    aligned = [values]
    valid = np.ones(len(reference), dtype=bool)
    for x, y in converted[1:]:
        check_cancel()
        values, matched = on_reference(reference, x, y, window_ms / 1000, method)
        aligned.append(values)
        valid &= matched
    if np.count_nonzero(valid) < 2:
        raise ValueError(tr("В указанном окне меньше двух общих точек"))

    x = reference[valid]
    vectors = {alias: values[valid] for alias, values in zip(CHANNEL_INPUTS[:len(aligned)], aligned, strict=True)}
    digest = file_digest(source)
    after = source.stat()
    check_cancel()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError(tr("Архив изменился во время совмещения каналов"))
    provenance = {
        "title": run.caption, "run": run.directory.name, "results_sha256": digest, "demo": run.demo,
        "x_label": tr("Время, с"), "points": len(x),
        "alignment": {"mode": mode, "method": method, "window_ms": window_ms, "reference": "ch1",
                      "origin_utc": origin.isoformat() if origin is not None else None,
                      "cycle": cycle if waveforms else None, "measurement": measurement if waveforms else None,
                      "unmatched_reference_points": len(reference) - len(x)},
        "channels": {key: {**asdict(ch), "recorded_unit": recorded_unit(ch.series), "source_points": len(times)}
                     for key, ch, (times, _) in zip(vectors, channels, converted, strict=True)},
    }
    return (x, vectors["ch1"], provenance), vectors
