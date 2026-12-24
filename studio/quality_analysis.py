from math import sqrt
from statistics import NormalDist

import numpy as np


def numeric(values):
    row = np.asarray([float(value) for value in values if value is not None], dtype=float)
    row = row[np.isfinite(row)]
    if not len(row):
        raise ValueError("В выбранном ряду нет действительных чисел")
    return row


def histogram(values, bins):
    values = numeric(values)
    if type(bins) is not int or not 1 <= bins <= 500:
        raise ValueError("Допустимо от 1 до 500 интервалов")
    bounds = None
    note = ""
    if np.ptp(values) == 0:
        center = values[0]
        width = max(abs(center) * 0.001, 0.001)
        bounds = center - width, center + width
        bins, note = 1, "Все действительные отсчёты совпадают"
    counts, edges = np.histogram(values, bins=bins, range=bounds)
    return list(zip(edges[:-1], edges[1:], counts, counts / len(values), strict=True)), note


def confidence(values, level, statistic, method, trials, seed):
    values = numeric(values)
    if len(values) < 2:
        raise ValueError("Доверительный интервал требует не менее двух отсчётов")
    if not 0.5 < level < 1 or statistic not in ("mean", "median"):
        raise ValueError("Укажите статистику mean/median и уровень доверия между 0,5 и 1")
    reducer = np.mean if statistic == "mean" else np.median
    estimate = float(reducer(values))
    if method == "normal":
        if statistic != "mean" or len(values) < 30:
            raise ValueError("Нормальное приближение применяется к среднему при n ≥ 30")
        span = NormalDist().inv_cdf((1 + level) / 2) * float(np.std(values, ddof=1)) / sqrt(len(values))
        return (estimate, estimate - span, estimate + span), "Асимптотический интервал для независимых отсчётов"
    if method != "bootstrap" or type(trials) is not int or not 200 <= trials <= 5000 or len(values) * trials > 40_000_000:
        raise ValueError("Для bootstrap укажите 200–5000 повторов и уменьшите объём для крупных рядов")
    random = np.random.default_rng(seed)
    scores = []
    for batch in range(0, trials, 16):
        samples = random.choice(values, (min(16, trials - batch), len(values)), replace=True)
        scores.extend(reducer(samples, axis=1))
    lower, upper = np.quantile(scores, [(1 - level) / 2, (1 + level) / 2])
    return (estimate, float(lower), float(upper)), "Процентильный bootstrap для независимых отсчётов"


def stability(values, window, sigma, consecutive, cuts=()):
    values = np.asarray([np.nan if value is None else value for value in values], dtype=float)
    if not 2 <= window <= len(values) or sigma <= 0 or consecutive < 2:
        raise ValueError("Для карты нужен опорный интервал от двух отсчётов и допустимый порог")
    boundaries = [0, *sorted(set(cuts)), len(values)]
    if any(first < 0 or last - first < window for first, last in zip(boundaries, boundaries[1:])):
        raise ValueError("Каждый участок методики должен содержать своё опорное окно")
    rows = []
    for start, stop in zip(boundaries, boundaries[1:]):
        base = numeric(values[start:start + window])
        if len(base) < 2:
            raise ValueError("В опорном окне меньше двух действительных отсчётов")
        center, width = float(base.mean()), float(np.std(base, ddof=1)) * sigma
        run = side = 0
        for index in range(start, stop):
            number = values[index]
            event = "Смена методики" if index == start and start else ""
            if not np.isfinite(number):
                event, run, side = "Пропуск", 0, 0
            else:
                new_side = 1 if number > center else -1 if number < center else 0
                run = run + 1 if new_side == side and new_side else int(bool(new_side))
                side = new_side
                if abs(number - center) > width:
                    event = "Вне границ" if not event else event + " · вне границ"
                elif run == consecutive:
                    event = "Серия по одну сторону среднего"
            rows.append((index + 1, number, center - width, center, center + width, event))
    return rows
