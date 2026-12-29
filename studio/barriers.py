"""Semiconductor barrier analysis. Energies in eV, lengths in cm except for layer stacks."""
from dataclasses import dataclass
import re

import numpy as np
from scipy.constants import Boltzmann, elementary_charge as E, epsilon_0, h, hbar, m_e
from scipy.linalg import eigh_tridiagonal


K = Boltzmann / E
EPS = epsilon_0 / 100  # F/cm
FORMATS = {
    "iv": "V (V); I (A)",
    "cv": "V (V); C (pF)",
    "ivt": "T (K); V (V); I (A)",
    "richardson": "T (K); Is (A)",
    "gaussian": "T (K); Φ (eV)",
    "activation": "T (K); σ (S/cm)",
    "wells": "d (nm); Ec (eV); m*/m₀",
}


@dataclass(frozen=True)
class Analysis:
    metrics: dict
    plots: tuple  # (x title, x, {y title: values})
    series: tuple = ()


def read_rows(text, mode):
    width = 3 if mode in ("ivt", "wells") else 2
    rows = []
    header = False
    for line_no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        if ";" in line or "\t" in line:
            line = line.replace(",", ".").replace(";", " ")
        else:
            line = line.replace(",", " ")
        try:
            values = [float(token) for token in line.split()]
        except ValueError:
            if not rows and not header and re.match(r"[^\W\d_]", line) and not re.match(r"nan|inf", line, re.I):
                header = True
                continue
            raise ValueError(f"Проверьте столбцы данных в строке {line_no}.") from None
        if len(values) != width or not np.isfinite(values).all():
            raise ValueError(f"Проверьте столбцы данных в строке {line_no}.")
        rows.append(values)
    if not rows or len(rows) > 100_000:
        raise ValueError("Введите от 1 до 100 000 строк измерений.")
    return np.array(rows)


def _line(x, y):
    if len(x) < 3 or np.ptp(x) <= 0:
        raise ValueError("Нужно минимум три точки с разными значениями по оси X.")
    fitted = np.polynomial.Polynomial.fit(x, y, 1).convert()
    intercept, slope = fitted(0), fitted.deriv()(0)
    fit = intercept + slope * x
    total = np.sum((y - y.mean())**2)
    r2 = 1 - np.sum((y - fit)**2) / total if total else 0
    return slope, intercept, fit, float(r2)


def _cheung(voltage, current, temperature, area, richardson):
    if (len(voltage) < 5 or np.any(voltage <= 0) or np.any(current <= 0)
            or np.any(np.diff(voltage) <= 0) or np.any(np.diff(current) <= 0)):
        raise ValueError("Для метода Чонга нужны минимум пять возрастающих точек прямой ветви V > 0, I > 0.")
    vt = K * temperature
    log_i = np.log(current)
    # Secant form is exact for V = n Vt ln(I/Is) + Rs I, even at uneven spacing.
    delta = np.diff(log_i)
    mid = np.diff(current) / delta
    derivative = np.diff(voltage) / delta
    rs, intercept, dv_fit, r2 = _line(mid, derivative)
    n = intercept / vt
    prefactor = area * richardson * temperature**2
    cheung = voltage - intercept * (log_i - np.log(prefactor))
    rs_h, b, h_fit, r2_h = _line(current, cheung)
    if n <= 0 or rs < -1e-6 or rs_h < -1e-6 or b <= 0:
        raise ValueError("Нефизичные параметры ВАХ. Уточните интервал термоэлектронной эмиссии.")
    phi = b / n
    saturation = prefactor * np.exp(-phi / vt)
    return Analysis({"Φ IV, eV": phi, "n": n, "Rs dV, Ω": max(0., rs), "Rs H, Ω": max(0., rs_h),
                     "Is, A": saturation, "R² dV": r2, "R² H": r2_h},
                    (("I, A", mid, {"dV/d ln I, V": derivative, "fit": dv_fit}),
                     ("I, A", current, {"H(I), V": cheung, "fit": h_fit})))


def _cv(v, pf, temperature, area, eps_r, nc, thickness, eps_layer):
    if np.any(pf <= 0) or thickness < 0:
        raise ValueError("Ёмкость должна быть положительной, толщина слоя неотрицательной.")
    inverse = 1 / (pf * 1e-12) - thickness * 1e-7 / (EPS * eps_layer * area)
    if np.any(inverse <= 0):
        raise ValueError("Проверьте ёмкость промежуточного слоя и площадь контакта.")
    eps = EPS * eps_r
    slope, intercept, model, r2 = _line(v, inverse**2)
    if slope >= 0 or intercept <= 0 or np.any(model <= 0):
        raise ValueError("Для n-типа нужен отрицательный наклон 1/C² от V и положительное пересечение.")
    donors = -2 / (E * eps * area**2 * slope)
    if donors >= nc:
        raise ValueError("ND ≥ Nc. Модель невырожденного полупроводника неприменима.")
    vt = K * temperature
    vbi = -intercept / slope + vt
    barrier = vbi + vt * np.log(nc / donors)
    return Analysis({"Φ CV, eV": barrier, "Vbi, V": vbi, "ND, cm⁻³": donors,
                     "W(0), µm": eps * area * np.sqrt(intercept) * 1e4, "R²": r2},
                    (("V, V", v, {"1/C², F⁻²": inverse**2, "fit": model}),
                     ("V, V", v, {"W, µm": eps * area * inverse * 1e4})))


def _thermal(mode, t, values, area):
    if len(np.unique(t)) != len(t) or np.any(t <= 0) or np.any(values <= 0):
        raise ValueError("Нужны разные температуры в K и положительные значения.")
    inv = 1 / (K * t)
    axis = "1/(kT), eV⁻¹"
    if mode == "activation":
        slope, intercept, fit, r2 = _line(inv, np.log(values))
        if slope >= 0:
            raise ValueError("Участок не соответствует положительной энергии активации.")
        return Analysis({"Ea, meV": -1000 * slope, "σ₀, S/cm": np.exp(intercept), "R²": r2},
                        ((axis, inv, {"ln σ": np.log(values), "fit": fit}),
                         ("T, K", t, {"σ, S/cm": values, "fit": np.exp(fit)})))
    if mode == "gaussian":
        slope, mean, fit, r2 = _line(inv / 2, values)
        if slope > 0:
            raise ValueError("Получена отрицательная дисперсия барьера. Проверьте диапазон T.")
        return Analysis({"Φ mean, eV": mean, "σ, meV": np.sqrt(-slope) * 1000, "R²": r2},
                        (("1/(2kT), eV⁻¹", inv / 2, {"Φ, eV": values, "fit": fit}),
                         ("T, K", t, {"Φ, eV": values, "fit": fit})))
    if len(t) < 5:
        raise ValueError("Для модифицированного графика Ричардсона нужны минимум пять температур.")
    # ln(Is/T²) = ln(A A*) - mean/(kT) + variance/(2(kT)²).
    raw = np.log(values / t**2)
    polynomial = np.polynomial.Polynomial.fit(inv, raw, 2).convert()
    variance = polynomial.deriv(2)(0)
    if variance < -1e-12:
        raise ValueError("Получена отрицательная дисперсия барьера. Проверьте диапазон T.")
    variance = max(0., variance)
    corrected = raw - variance * inv**2 / 2
    slope, intercept, fit, r2 = _line(inv, corrected)
    if slope >= 0:
        raise ValueError("Нефизичная средняя высота барьера.")
    return Analysis({"Φ mean, eV": -slope, "σ, meV": np.sqrt(variance) * 1000,
                     "A*, A/(cm² K²)": np.exp(intercept) / area, "R²": r2},
                    ((axis, inv, {"ln(Is/T²)": raw, "fit": polynomial(inv)}),
                     (axis, inv, {"ln(Is/T²) corr": corrected, "fit": fit})))


def _wells(layers, field, step):
    width, edge, mass = layers.T
    if len(layers) < 3 or np.any(width < 2 * step) or np.any(mass <= 0):
        raise ValueError("Нужны минимум три слоя, положительные массы и не менее двух шагов на слой.")
    length = width.sum()
    if length / step > 30_000:
        raise ValueError("Увеличьте шаг сетки до 30 000 интервалов или меньше.")
    # BenDaniel–Duke flux, Dirichlet walls at both outer edges. Energies in eV.
    mesh = np.linspace(0, length, int(np.ceil(length / step)) + 1)
    dx = mesh[1]
    z = mesh[1:-1]
    boundaries = np.cumsum(width)
    index = np.searchsorted(boundaries, z, side="right")
    potential = edge[index] - field * 1e-4 * z
    # Integrate the mass over each bond; this also handles interfaces between nodes.
    area_mass = np.interp(mesh, np.r_[0, boundaries], np.r_[0, np.cumsum(mass * width)])
    bond = hbar**2 / (2 * m_e * E * 1e-18 * dx * np.diff(area_mass))
    diagonal = bond[:-1] + bond[1:] + potential
    energies, vectors = eigh_tridiagonal(diagonal, -bond[1:-1], select="i",
                                         select_range=(0, min(len(z), 12) - 1))
    escape = min(potential[0], potential[-1])
    bound = energies[energies < escape]
    if not len(bound):
        raise ValueError("Нет связанных уровней ниже обоих внешних барьеров.")
    metrics = {"ΔEc, eV": np.ptp(edge), "E escape − E1, meV": 1000 * (escape - bound[0]),
               "Δz, nm": dx}
    densities = {}
    for i, energy in enumerate(bound, 1):
        metrics[f"E{i}, eV"] = energy
        if i <= 3:
            densities[f"|ψ{i}|², nm⁻¹"] = vectors[:, i - 1]**2 / dx
        if i >= 2:
            metrics[f"ν{i}→{i-1}, THz"] = (energy - bound[i - 2]) * E / h * 1e-12
    return Analysis(metrics, (("z, nm", z, {"Ec, eV": potential,
                                           **{f"E{i}, eV": np.full_like(z, level)
                                              for i, level in enumerate(bound[:3], 1)}}),
                              ("z, nm", z, densities)))


def analyze(mode, rows, *, temperature=300, area=0.0027, richardson=112, eps_r=11.7, nc=2.8e19,
            thickness=0, eps_layer=9.7, field=0, step=0.1, limits=None):
    data = np.asarray(rows, dtype=float)
    if (mode not in FORMATS or data.ndim != 2 or data.shape[1] != (3 if mode in ("ivt", "wells") else 2)
            or not np.isfinite(data).all() or not len(data)):
        raise ValueError("Проверьте формат измерений.")
    params = [temperature, area, richardson, eps_r, nc, eps_layer, step]
    if min(params) <= 0 or not np.isfinite([*params, field, thickness]).all():
        raise ValueError("Проверьте физические параметры модели.")
    with np.errstate(divide="raise", over="raise", invalid="raise"):
        if mode == "wells":
            return _wells(data, field, step)
        key = 1 if mode == "ivt" else 0
        if limits is not None:
            temperatures = np.unique(data[:, 0]) if mode == "ivt" else None
            data = data[(data[:, key] >= limits[0]) & (data[:, key] <= limits[1])]
            if mode == "ivt" and len(np.unique(data[:, 0])) != len(temperatures):
                raise ValueError("В выбранном интервале недостаточно точек.")
        data = data[np.argsort(data[:, key])]
        if len(data) < 3:
            raise ValueError("В выбранном интервале недостаточно точек.")
        if mode == "ivt":
            series = []
            for t in np.unique(data[:, 0]):
                if t <= 0:
                    raise ValueError("Температура должна быть задана в K.")
                v, current = data[data[:, 0] == t, 1:].T
                result = _cheung(v, current, t, area, richardson)
                series.append((t, result.metrics))
            thermal = _thermal("richardson", np.array([t for t, _ in series]),
                               np.array([row["Is, A"] for _, row in series]), area)
            return Analysis(thermal.metrics, thermal.plots, tuple(series))
        x, y = data.T
        if mode == "iv":
            return _cheung(x, y, temperature, area, richardson)
        if mode == "cv":
            return _cv(x, y, temperature, area, eps_r, nc, thickness, eps_layer)
        return _thermal(mode, x, y, area)


def example(mode):
    """Synthetic teaching data. Ni/SiC/Si parameters from Palonski & Gaiduk, 2025, p. 77."""
    if mode == "wells":
        return np.array([[10, .25, .092], [9, 0, .067], [3, .25, .092],
                         [12, 0, .067], [10, .25, .092]])
    t = np.linspace(286, 448, 10)
    if mode == "activation":
        t = np.linspace(10, 35, 18)
        return np.column_stack((t, 2.5 * np.exp(-0.004 / (K * t))))
    area = 0.0027
    if mode == "cv":
        v = np.linspace(-3, 0, 40)
        c = area * np.sqrt(EPS * 11.7 * E * 5e12 / (2 * (0.75 - K * 300 - v)))
        return np.column_stack((v, c * 1e12))
    if mode == "iv":
        t = np.array([300.])
    phi = 0.82 - 0.086**2 / (2 * K * t)
    saturation = 43.21 * area * t**2 * np.exp(-phi / (K * t))
    if mode in ("gaussian", "richardson"):
        return np.column_stack((t, phi if mode == "gaussian" else saturation))
    rows = []
    for temp, isat in zip(t, saturation):
        current = np.geomspace(max(5e-5, 50 * isat), max(0.004, 200 * isat), 32)
        voltage = 1.15 * K * temp * np.log(current / isat) + 35 * current
        rows.extend((temp, v, i) for v, i in zip(voltage, current))
    result = np.array(rows)
    return result if mode == "ivt" else result[:, 1:]


def report_rows(mode, result, parameters):
    yield ("model", mode)
    for name, value in parameters.items():
        if name == "limits":
            yield ("limits", *value)
        else:
            yield (name, value)
    yield from result.metrics.items()
    if result.series:
        yield ()
        yield ("T, K", *result.series[0][1].keys())
        for t, metrics in result.series:
            yield (t, *metrics.values())
    for axis, x, curves in result.plots:
        yield ()
        yield (axis, *curves.keys())
        yield from zip(x, *curves.values())
