from dataclasses import dataclass, field
from math import isfinite

import numpy as np


@dataclass
class Analysis:
    columns: tuple
    rows: list
    curves: list
    x_label: str
    y_label: str
    note: str = ""
    settings: dict = field(default_factory=dict)


def samples(x, y):
    a, b = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    if a.ndim != 1 or a.size < 3 or a.shape != b.shape or not np.isfinite(a).all() or not np.isfinite(b).all():
        raise ValueError("Для обработки нужен ряд как минимум из трёх конечных отсчётов")
    if np.any(np.diff(a) <= 0):
        raise ValueError("Координаты ряда должны строго возрастать")
    return a, b


def spectrum_peaks(x, y, height, width, distance):
    x, y = samples(x, y)
    if width < 0 or distance < 0:
        raise ValueError("Ширина и расстояние должны быть неотрицательными")
    candidates = []
    i = 1
    while i < len(y) - 1:
        if y[i] <= y[i - 1] or y[i] < height:
            i += 1
            continue
        end = i
        while end + 1 < len(y) and y[end + 1] == y[i]:
            end += 1
        if end + 1 < len(y) and y[end + 1] < y[i]:
            candidates.append((i, end))
        i = end + 1
    found = []
    for k, (start, end) in enumerate(candidates):
        left_edge = candidates[k - 1][1] if k else 0
        right_edge = candidates[k + 1][0] if k + 1 < len(candidates) else len(y) - 1
        base = max(float(y[left_edge:start + 1].min()), float(y[end:right_edge + 1].min()))
        half = (y[start] + base) / 2
        left, right = start, end
        while left > left_edge and y[left] > half:
            left -= 1
        while right < right_edge and y[right] > half:
            right += 1
        if left == start or right == end or y[left] > half or y[right] > half:
            continue
        a = float(np.interp(half, y[left:left + 2], x[left:left + 2]))
        b = float(np.interp(half, y[right - 1:right + 1][::-1], x[right - 1:right + 1][::-1]))
        if b - a >= width:
            found.append((float((x[start] + x[end]) / 2), float(y[start]), b - a))
    selected, merged = [], 0
    for peak in sorted(found, key=lambda row: -row[1]):
        if any(abs(peak[0] - kept[0]) < distance for kept in selected):
            merged += 1
        else:
            selected.append(peak)
    return sorted(selected), merged


def baseline(x, y, bins, quantile, degree):
    x, y = samples(x, y)
    if not 2 <= bins <= len(x) or not 1 <= degree <= 5 or bins <= degree or not 0 <= quantile <= 0.5:
        raise ValueError("Для базовой линии нужны интервалы, степень 1–5 и квантиль 0–0,5")
    parts = np.array_split(np.arange(len(x)), bins)
    anchors = [np.mean(x[part]) for part in parts]
    tails = [np.quantile(y[part], quantile) for part in parts]
    trend = np.polynomial.Polynomial.fit(anchors, tails, degree)(x)
    warning = "Сильный дрейф оценённой базовой линии" if np.ptp(trend) > 0.4 * np.ptp(y) else ""
    return trend, y - trend, warning


def window(x, y, low, high):
    x, y = samples(x, y)
    if not x[0] <= low < high <= x[-1]:
        raise ValueError("Окно должно находиться внутри диапазона ряда")
    inside = (x > low) & (x < high)
    return np.r_[low, x[inside], high], np.r_[np.interp(low, x, y), y[inside], np.interp(high, x, y)]


def normalize(x, y, low, high, method):
    x, y = samples(x, y)
    axis, data = window(x, y, low, high)
    if method == "peak":
        scale = np.max(np.abs(data))
    elif method == "area":
        scale = np.sum((np.abs(data[1:]) + np.abs(data[:-1])) * np.diff(axis) / 2)
    elif method == "center":
        scale = np.interp((low + high) / 2, axis, data)
    else:
        raise ValueError("Неизвестный метод нормирования")
    if not scale:
        raise ValueError("Выбранный референс равен нулю")
    return y / scale, float(scale)


def intersection(frames):
    arrays = [samples(x, y) for _, x, y in frames]
    if len(arrays) < 2:
        raise ValueError("Для сравнения нужны два или более кадров")
    low, high = max(x[0] for x, _ in arrays), min(x[-1] for x, _ in arrays)
    if low >= high:
        raise ValueError("Диапазоны выбранных кадров не пересекаются")
    base = arrays[0][0]
    grid = np.r_[low, base[(base > low) & (base < high)], high]
    return grid, [np.interp(grid, x, y) for x, y in arrays]


def track_line(frames, center, half_width, height):
    if half_width <= 0:
        raise ValueError("Ширина окна должна быть положительной")
    rows = []
    for cycle, x, y in frames:
        x, y = samples(x, y)
        mask = (x >= center - half_width) & (x <= center + half_width)
        found, _ = spectrum_peaks(x[mask], y[mask], height, 0, 0) if np.count_nonzero(mask) >= 3 else ([], 0)
        nearest = min(found, key=lambda peak: (abs(peak[0] - center), -peak[1])) if found else None
        rows.append((cycle, nearest[0], nearest[1], "найдена") if nearest else (cycle, None, None, "нет подходящей линии"))
    return rows


def impedance_points(entries):
    rows = []
    skipped = 0
    for item in entries:
        values, units = item["values"], item.get("units", {})
        frequency = values.get("f", values.get("Частота теста"))
        real, imaginary = values.get("Исходный Re(Z)"), values.get("Исходный Im(Z)")
        if type(real) not in (int, float) or type(imaginary) not in (int, float):
            mode = values.get("Режим", "")
            if mode.upper().startswith("Z-"):
                names = mode.split("-", 1)
                magnitude, phase = values.get(names[0]), values.get(names[1])
            else:
                magnitude, phase, names = values.get("|Z|"), values.get("θ"), ("|Z|", "θ")
            if type(magnitude) in (int, float) and type(phase) in (int, float):
                angle = phase if units.get(names[1]) == "рад" else np.deg2rad(phase)
                real, imaginary = magnitude * np.cos(angle), magnitude * np.sin(angle)
        if any(value is None or not isfinite(value) for value in (frequency, real, imaginary)) or frequency <= 0:
            skipped += 1
            continue
        rows.append((float(frequency), float(real), float(imaginary),
                     values.get("Модель расчёта", values.get("Схема прибора", ""))))
    if not rows:
        raise ValueError(f"В ряду нет комплексных значений импеданса · пропущено {skipped}")
    return sorted(rows, key=lambda row: row[0]), skipped


def impedance_fit(rows, topology):
    f = np.asarray([row[0] for row in rows])
    z = np.asarray([complex(row[1], row[2]) for row in rows])
    if len(set(f)) < 3 or topology not in ("series_RC", "series_RL", "series_RLC", "parallel_RLC"):
        raise ValueError("Для подгонки нужны три частоты и известная топология")
    parallel = topology == "parallel_RLC"
    if parallel and np.any(z == 0):
        raise ValueError("Для параллельной модели требуется ненулевой Z")
    signal = 1 / z if parallel else z
    omega = 2 * np.pi * f
    columns = []
    if topology in ("series_RL", "series_RLC", "parallel_RLC"):
        columns.append(omega)
    if topology in ("series_RC", "series_RLC", "parallel_RLC"):
        columns.append(-1 / omega)
    basis = np.column_stack(columns)
    norms = np.linalg.norm(basis, axis=0)
    coefficients, _, rank, singular = np.linalg.lstsq(basis / norms, signal.imag, rcond=None)
    coefficients = coefficients / norms
    real = float(np.mean(signal.real))
    if rank != len(columns) or singular[-1] / singular[0] < 1e-5 or real <= 0 or np.any(coefficients <= 0):
        raise ValueError("Пассивные компоненты не идентифицируются для выбранной топологии и диапазона")
    result = {"R, Ом": 1 / real if parallel else real}
    if topology == "series_RC":
        result["C, Ф"] = 1 / coefficients[0]
    elif topology == "series_RL":
        result["L, Гн"] = coefficients[0]
    elif parallel:
        result.update({"C, Ф": coefficients[0], "L, Гн": 1 / coefficients[1]})
    else:
        result.update({"L, Гн": coefficients[0], "C, Ф": 1 / coefficients[1]})
    fitted = real + 1j * (basis @ coefficients)
    if parallel:
        fitted = 1 / fitted
    return f, z, fitted, result


def resonance(rows, low, high):
    found = []
    for first, last in zip(rows, rows[1:]):
        f1, _, x1, _ = first
        f2, _, x2, _ = last
        if f2 == f1 or x1 == x2 or x1 * x2 > 0:
            continue
        frequency = f1 - x1 * (f2 - f1) / (x2 - x1)
        if low <= frequency <= high and (not found or abs(frequency - found[-1][0]) > 1e-8):
            found.append((frequency, f1, f2, "ёмкостный → индуктивный" if x2 > x1 else "индуктивный → ёмкостный"))
    return found


def compare_impedance(first, second):
    schemes = [set(row[3] for row in rows) for rows in (first, second)]
    if len(schemes[0]) != 1 or schemes[0] != schemes[1] or "" in schemes[0]:
        raise ValueError("Для сравнения нужна одна и та же явно записанная схема замещения")

    def collapse(rows):
        grouped = {}
        for frequency, real, imaginary, _ in rows:
            grouped.setdefault(frequency, []).append(abs(complex(real, imaginary)))
        points = sorted(grouped)
        mean = [np.mean(grouped[point]) for point in points]
        standard = [np.std(grouped[point], ddof=1) / sqrt(len(grouped[point])) if len(grouped[point]) > 1 else np.nan
                    for point in points]
        return points, mean, standard

    from math import sqrt
    linear = [collapse(rows) for rows in (first, second)]
    low, high = max(row[0][0] for row in linear), min(row[0][-1] for row in linear)
    if low >= high:
        raise ValueError("Частотные диапазоны не пересекаются")
    grid = np.asarray(sorted({value for row in linear for value in row[0] if low <= value <= high}))
    left, right = [np.interp(grid, x, y) for x, y, _ in linear]
    left_error, right_error = [np.interp(grid, x, error) for x, _, error in linear]
    return grid, left, right, right - left, 1.96 * np.hypot(left_error, right_error)


def fft_trace(x, y, window_kind):
    x, y = samples(x, y)
    dt = np.diff(x)
    step = float(np.median(dt))
    if not np.allclose(dt, step, rtol=1e-3, atol=step * 1e-6):
        raise ValueError("FFT требует равномерной сетки отсчётов")
    windows = {"hann": np.hanning, "hamming": np.hamming, "rect": np.ones}
    if window_kind not in windows:
        raise ValueError("Неизвестный тип окна FFT")
    weights = windows[window_kind](len(y))
    values = np.abs(np.fft.rfft((y - y.mean()) * weights)) * (2 / weights.sum())
    values[0] /= 2
    if len(y) % 2 == 0:
        values[-1] /= 2
    return np.fft.rfftfreq(len(y), step), values, 1 / step


def edge_times(x, y, level, hysteresis, direction):
    x, y = samples(x, y)
    if hysteresis < 0 or direction not in ("rising", "falling", "both"):
        raise ValueError("Проверьте гистерезис и направление фронта")
    edges = []
    for sign, tag in ((1, "rising"), (-1, "falling")):
        if direction not in (tag, "both"):
            continue
        threshold = sign * level
        low, high = threshold - hysteresis / 2, threshold + hysteresis / 2
        armed = y[0] * sign <= low
        candidate = None
        for index in range(1, len(y)):
            previous, current = y[index - 1] * sign, y[index] * sign
            if current <= low:
                armed, candidate = True, None
            if armed and previous < threshold <= current:
                candidate = x[index - 1] + (x[index] - x[index - 1]) * (threshold - previous) / (current - previous)
            if armed and candidate is not None and current >= high:
                edges.append((float(candidate), tag))
                armed, candidate = False, None
    return sorted(edges)


def jitter(edges, direction, deviations):
    times = [time for time, edge in edges if edge == direction]
    if len(times) < 3 or deviations < 0:
        raise ValueError("Нужно не менее трёх однотипных фронтов и неотрицательный порог")
    periods = np.diff(times)
    center = np.median(periods)
    mad = np.median(np.abs(periods - center))
    tolerance = max(deviations * 1.4826 * mad, abs(center) * 1e-9)
    valid = np.abs(periods - center) <= tolerance
    return periods, valid, {"Средний период, с": float(periods[valid].mean()),
                            "СКО, с": float(periods[valid].std()), "Выбросов": int((~valid).sum())}
