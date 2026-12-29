"""Constrained whole-pattern refinement of crystalline powder phases."""
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares, nnls

from .crystal import powder_lines, read_cif
from .diffraction_io import Scan
from .file_io import csv_text


@dataclass(frozen=True)
class Refinement:
    angle: np.ndarray
    observed: np.ndarray
    calculated: np.ndarray
    background: np.ndarray
    contributions: np.ndarray
    scale: np.ndarray
    fractions: np.ndarray
    cell_scale: np.ndarray
    zero: float
    fwhm: float
    eta: float
    rp: float
    rwp: float
    gof: float
    boundary: bool

    @property
    def difference(self):
        return self.observed - self.calculated


def profile(angle, lines, wavelength, zero, fwhm, eta, expansion=1.0):
    """Normalized pseudo-Voigt in degrees with Bragg-Brentano LP correction."""
    g, strength = lines
    sine = g * wavelength / (2 * expansion)
    keep = (sine > 0) & (sine < 1)
    theta = np.arcsin(sine[keep])
    centers = np.rad2deg(2 * theta) + zero
    lp = (1 + np.cos(2 * theta)**2) / (sine[keep]**2 * np.cos(theta))
    weights = strength[keep] * lp
    result = np.zeros_like(angle, dtype=float)
    # Evaluate all overlapping lines, including Lorentzian tails, in bounded blocks.
    gaussian = (1 - eta) * np.sqrt(4 * np.log(2) / np.pi) / fwhm
    lorentzian = 2 * eta / (np.pi * fwhm)
    for start in range(0, len(centers), 64):
        part = slice(start, start + 64)
        u = ((angle[:, None] - centers[part]) / fwhm)**2
        shape = gaussian * np.exp(-4 * np.log(2) * u) + lorentzian / (1 + 4 * u)
        result += np.sum(shape * weights[part], axis=1)
    return result


def refine(scan, phases, wavelength, *, fwhm=0.15, zero=0.0, eta=0.5,
           cells=False, limits=None, poisson=True):
    """Variable projection: fit phase scales and quadratic background at every profile step."""
    if not 1 <= len(phases) <= 8 or not 0 < wavelength <= 10:
        raise ValueError("Для уточнения выберите от одной до восьми фаз и задайте λ.")
    x, y = scan.angle, scan.intensity
    if limits is not None:
        selected = (x >= limits[0]) & (x <= limits[1])
        x, y = x[selected], y[selected]
    if len(x) < 40 or np.ptp(y) <= 0 or y.max() <= 0:
        raise ValueError("Для уточнения нужен непостоянный скан минимум из 40 точек.")
    if not 0.01 <= fwhm <= 3 or abs(zero) > 1 or not 0 <= eta <= 1:
        raise ValueError("Проверьте начальные параметры профиля.")
    if len(x) > 100_000:
        raise ValueError("Уменьшите диапазон уточнения до 100 000 точек.")
    peaks = [powder_lines(p, wavelength, max(x[0] - 4, 0), min(x[-1] + 4, 179.99)) for p in phases]
    limits_g = 2 * np.sin(np.deg2rad(np.clip(x[[0, -1]] - zero, 0, 180) / 2)) / wavelength
    for g, _ in peaks:
        if not np.any((g >= limits_g[0]) & (g <= limits_g[1])):
            raise ValueError("У фазы нет доступных отражений в диапазоне скана.")
    if sum(len(g) for g, _ in peaks) * len(x) > 15_000_000:
        raise ValueError("Слишком много отражений. Уменьшите диапазон 2θ.")
    # sqrt weights for counting statistics or uniform weights for processed scans.
    w = 1 / np.sqrt(np.maximum(y, 1)) if poisson else np.ones_like(y)
    weighted = y * w
    background = np.polynomial.chebyshev.chebvander(2 * (x - x[0]) / np.ptp(x) - 1, 2)
    q, _ = np.linalg.qr(background * w[:, None])
    target = weighted - q @ (q.T @ weighted)

    def evaluate(params):
        shift, width, ratio = params[:3]
        dilation = 1 + params[3:] if cells else np.ones(len(phases))
        design = np.column_stack([profile(x, lines, wavelength, shift, width, ratio, factor)
                                  for lines, factor in zip(peaks, dilation)])
        matrix = design * w[:, None]
        projected = matrix - q @ (q.T @ matrix)
        norms = np.linalg.norm(projected, axis=0)
        if not np.all(norms > 0) or np.linalg.cond(projected / norms) > 1e5:
            raise ValueError("Фазы неразличимы. Удалите дубли или расширьте диапазон.")
        coeff, _ = nnls(projected / norms, target)
        scales = coeff / norms
        base = (q @ (q.T @ (weighted - matrix @ scales))) / w
        contributions = design * scales
        return base + contributions.sum(axis=1), base, contributions, scales, dilation

    def residual(params):
        return (evaluate(params)[0] - y) * w

    count = len(phases) if cells else 0
    initial = [zero, fwhm, eta] + [0.0] * count
    bounds = ([-1, 0.01, 0] + [-0.005] * count, [1, 3, 1] + [0.005] * count)
    fit = least_squares(residual, initial, bounds=bounds, max_nfev=70, x_scale="jac")
    if not fit.success:
        raise ValueError("Нет сходимости. Проверьте начальный сдвиг и ширину линий.")
    calc, base, contributions, scales, dilation = evaluate(fit.x)
    # Hill–Howard: Sj (Z M)j Vj. The calculated profiles have no per-phase normalization.
    amounts = scales * np.array([p.mass * p.volume for p in phases]) * dilation**3
    if not amounts.sum() > 0:
        raise ValueError("Нулевые масштабы фаз. Проверьте структуры и начальный сдвиг.")
    rp = np.abs(y - calc).sum() / np.abs(y).sum()
    rwp = np.linalg.norm(fit.fun) / np.linalg.norm(weighted)
    dof = len(x) - len(fit.x) - 3 - np.count_nonzero(scales)
    gof = np.linalg.norm(fit.fun) / np.sqrt(dof)
    return Refinement(x, y, calc, base, contributions, scales, amounts / amounts.sum(), dilation,
                      *fit.x[:3], float(rp), float(rwp), float(gof), bool(fit.active_mask.any()))


def refinement_rows(result, phases, wavelength, poisson):
    yield ("wavelength_A", wavelength, "weights", "1/max(I,1)" if poisson else "uniform")
    yield ("zero_deg", result.zero, "FWHM_deg", result.fwhm, "eta", result.eta, "at_bound", result.boundary)
    yield ("Rp", result.rp, "Rwp", result.rwp, "weighted_RMS_dof", result.gof)
    yield ("phase", "scale", "cell_mass_u", "volume_A3", "cell_change_pct", "crystalline_wt_pct")
    for i, phase in enumerate(phases):
        factor = result.cell_scale[i]
        yield (csv_text(phase.label), result.scale[i], phase.mass, phase.volume * factor**3,
               100 * (factor - 1), result.fractions[i] * 100)
    yield ()
    yield ("two_theta_deg", "observed", "calculated", "obs_minus_calc", "background",
           *(csv_text(phase.label) for phase in phases))
    yield from zip(result.angle, result.observed, result.calculated, result.difference,
                   result.background, *result.contributions.T)


def simulated_mixture():
    phases = read_cif(Path(__file__).resolve().parents[1] / "examples/diffraction/Si-SiC.cif")
    x = np.arange(20., 95., 0.02)
    y = 40 + 0.5 * x
    for phase, fraction, dilation in zip(phases, (0.62, 0.38), (1.0003, 0.9996), strict=True):
        lines = powder_lines(phase, 1.5406, 16, 99)
        scale = 500 * fraction / (phase.volume * phase.mass * dilation**3)
        y += scale * profile(x, lines, 1.5406, 0.03, 0.175, 0.42, dilation)
    noisy = np.random.default_rng(42).poisson(y).astype(float)
    return Scan(x, noisy, 1.5406), phases
