"""Constrained whole-pattern refinement of crystalline powder phases."""
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares, nnls

from .crystal import Texture, powder_lines, read_cif, reflections
from .diffraction_io import CU_KA, Doublet, Scan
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
    doublet: Doublet | None
    emission: np.ndarray | None  # Kα1, Kα2 summed over phases, without background
    textures: tuple[Texture | None, ...]
    fraction_sigma: np.ndarray | None
    uncertainty_note: str

    @property
    def difference(self):
        return self.observed - self.calculated


def profile(angle, lines, wavelength, zero, fwhm, eta, expansion=1.0, *, wavelength2=None, ratio=0.5):
    """Share the scale, shape and structure factors across the two radiation components."""
    if wavelength2 is None:
        return _component(angle, lines, wavelength, zero, fwhm, eta, expansion)
    source = Doublet(wavelength, wavelength2, ratio)
    first, second = _doublet_profiles(angle, lines, source, zero, fwhm, eta, expansion)
    return first + second


def _doublet_profiles(angle, lines, source, zero, fwhm, eta, expansion):
    share = 1 / (1 + source.ratio)
    return (_component(angle, lines, source.alpha1, zero, fwhm, eta, expansion) * share,
            _component(angle, lines, source.alpha2, zero, fwhm, eta, expansion) * (source.ratio * share))


def _component(angle, lines, wavelength, zero, fwhm, eta, expansion):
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


def _fraction_errors(profiles, params, background, contributions, scales, dilation,
                     fractions, cells, weights, gof, boundary):
    """Linearized 1σ with relative weights and the full, unprojected Jacobian."""
    if boundary:
        return None, "1σ недоступна. Параметр на границе диапазона или масштаб фазы равен нулю."
    n = len(scales)
    if n == 1:
        return None, "1σ недоступна. Единственная фаза нормирована до 100 %."

    # Columns: log scales, Chebyshev background, profile, cell changes, textures.
    # Differentiate at fixed scales and background, not after the NNLS projection.
    jac = np.empty((len(weights), n + 3 + len(params)))
    jac[:, :n] = contributions
    jac[:, n:n + 3] = background
    for j in range(len(params)):
        step = 1e-7 if cells and 3 <= j < 3 + n else 1e-6
        delta = np.zeros_like(params)
        delta[j] = step
        jac[:, n + 3 + j] = ((profiles(params + delta) - profiles(params - delta)) @ scales) / (2 * step)
    jac *= weights[:, None]
    norms = np.linalg.norm(jac, axis=0)
    unavailable = "1σ недоступна. Параметры плохо различимы. Зафиксируйте текстуру или расширьте диапазон."
    if not np.all(np.isfinite(norms) & (norms > 0)):
        return None, unavailable
    try:
        _, s, vt = np.linalg.svd(jac / norms, full_matrices=False)
    except np.linalg.LinAlgError:
        return None, unavailable
    if s[-1] <= 1e-7 * s[0]:
        return None, unavailable

    # Propagate the normalized Hill–Howard fractions, including V ∝ dilation³.
    grad = np.zeros((n, jac.shape[1]))
    grad[:, :n] = (np.eye(n) - fractions[:, None]) * fractions
    if cells:
        grad[:, n + 6:n + 6 + n] = grad[:, :n] * (3 / dilation)
    # diag(G C Gᵀ) without explicitly inverting the normal matrix.
    projected = ((grad / norms) @ vt.T) / s
    return gof * np.linalg.norm(projected, axis=1), ""


def refine(scan, phases, wavelength, *, fwhm=0.15, zero=0.0, eta=0.5,
           cells=False, limits=None, poisson=True, textures=None, wavelength2=None, ratio=0.5):
    """Variable projection: fit phase scales and quadratic background at every profile step."""
    if not 1 <= len(phases) <= 8 or not 0 < wavelength <= 10:
        raise ValueError("Для уточнения выберите от одной до восьми фаз и задайте λ.")
    source = Doublet(wavelength, wavelength2, ratio) if wavelength2 is not None else None
    textures = tuple(textures) if textures is not None else (None,) * len(phases)
    if len(textures) != len(phases) or any(t is not None and not isinstance(t, Texture) for t in textures):
        raise ValueError("Для каждой фазы задайте одну текстуру или отключите её.")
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
    wavelengths = (wavelength, wavelength2) if source else (wavelength,)
    edges = 2 * np.sin(np.deg2rad(np.clip(x[[0, -1]] - zero, 0, 180) / 2))
    peaks = []
    for phase, texture in zip(phases, textures):
        lines = reflections(phase, wavelength, max(x[0] - 4, 0), min(x[-1] + 4, 179.99), texture, wavelength2)
        inside = np.logical_or.reduce([(lines.g >= edges[0] / wave) & (lines.g <= edges[1] / wave)
                                       for wave in wavelengths])
        if not inside.any():
            raise ValueError("У фазы нет доступных отражений в диапазоне скана.")
        if texture and texture.refine:
            relative = lines.lines(0.8)[1][inside] / lines.lines()[1][inside]
            if np.ptp(relative) < 1e-8:
                raise ValueError("Для уточнения r нужны разные по ориентации линии. Расширьте диапазон или задайте r.")
        peaks.append(lines)
    if sum(len(p.g) for p in peaks) * len(x) * len(wavelengths) > 15_000_000:
        raise ValueError("Слишком много отражений. Уменьшите диапазон 2θ.")
    # sqrt weights for counting statistics or uniform weights for processed scans.
    w = 1 / np.sqrt(np.maximum(y, 1)) if poisson else np.ones_like(y)
    weighted = y * w
    background = np.polynomial.chebyshev.chebvander(2 * (x - x[0]) / np.ptp(x) - 1, 2)
    q, _ = np.linalg.qr(background * w[:, None])
    target = weighted - q @ (q.T @ weighted)

    count = len(phases) if cells else 0
    varying = [i for i, t in enumerate(textures) if t and t.refine]
    fixed_r = np.array([t.r if t else 1.0 for t in textures], dtype=float)

    def unpack(params):
        dilation = 1 + params[3:3 + count] if cells else np.ones(len(phases))
        factors = fixed_r.copy()
        factors[varying] = params[3 + count:]
        return dilation, factors

    def profiles(params):
        dilation, factors = unpack(params)
        return np.column_stack([profile(x, p.lines(r), wavelength, *params[:3], factor,
                                        wavelength2=wavelength2, ratio=ratio)
                                for p, r, factor in zip(peaks, factors, dilation)])

    def evaluate(params):
        design = profiles(params)
        matrix = design * w[:, None]
        projected = matrix - q @ (q.T @ matrix)
        norms = np.linalg.norm(projected, axis=0)
        if not np.all(norms > 0) or np.linalg.cond(projected / norms) > 1e5:
            raise ValueError("Фазы неразличимы. Удалите дубли или расширьте диапазон.")
        coeff, _ = nnls(projected / norms, target)
        scales = coeff / norms
        base = (q @ (q.T @ (weighted - matrix @ scales))) / w
        contributions = design * scales
        return base + contributions.sum(axis=1), base, contributions, scales

    def residual(params):
        return (evaluate(params)[0] - y) * w

    # Cubic families have zero first derivative at isotropy. Seed the parallel-normal branch.
    seeds = [fixed_r[i] if fixed_r[i] != 1 else 0.9 for i in varying]
    initial = [zero, fwhm, eta] + [0.0] * count + seeds
    bounds = ([-1, 0.01, 0] + [-0.005] * count + [0.2] * len(varying),
              [1, 3, 1] + [0.005] * count + [5.0] * len(varying))
    fit = least_squares(residual, initial, bounds=bounds, max_nfev=70, x_scale="jac")
    if not fit.success:
        raise ValueError("Нет сходимости. Проверьте начальный сдвиг и ширину линий.")
    calc, base, contributions, scales = evaluate(fit.x)
    dilation, factors = unpack(fit.x)
    fitted = tuple(replace(t, r=float(r)) if t else None for t, r in zip(textures, factors))
    # Hill–Howard: Sj (Z M)j Vj. The calculated profiles have no per-phase normalization.
    amounts = scales * np.array([p.mass * p.volume for p in phases]) * dilation**3
    if not amounts.sum() > 0:
        raise ValueError("Нулевые масштабы фаз. Проверьте структуры и начальный сдвиг.")
    rp = np.abs(y - calc).sum() / np.abs(y).sum()
    rwp = np.linalg.norm(fit.fun) / np.linalg.norm(weighted)
    dof = len(x) - len(fit.x) - 3 - np.count_nonzero(scales)
    gof = np.linalg.norm(fit.fun) / np.sqrt(dof)
    fractions = amounts / amounts.sum()
    boundary = bool(fit.active_mask.any() or (scales == 0).any())
    sigma, note = _fraction_errors(profiles, fit.x, background, contributions, scales, dilation,
                                   fractions, cells, w, gof, boundary)
    emission = None
    if source:
        emission = np.zeros((2, len(x)))
        for p, r, factor, scale in zip(peaks, factors, dilation, scales):
            first, second = _doublet_profiles(x, p.lines(r), source, *fit.x[:3], factor)
            emission[0] += scale * first
            emission[1] += scale * second
    return Refinement(x, y, calc, base, contributions, scales, fractions, dilation,
                      *fit.x[:3], float(rp), float(rwp), float(gof), boundary, source, emission, fitted, sigma, note)


def refinement_rows(result, phases, wavelength, poisson):
    source = result.doublet
    yield ("wavelength_A", wavelength, "weights", "1/max(I,1)" if poisson else "uniform",
           "wavelength2_A", source.alpha2 if source else "", "I2/I1", source.ratio if source else 0)
    yield ("zero_deg", result.zero, "FWHM_deg", result.fwhm, "eta", result.eta, "at_bound", result.boundary)
    yield ("Rp", result.rp, "Rwp", result.rwp, "weighted_RMS_dof", result.gof,
           "uncertainty", result.uncertainty_note or "linearized_1sigma_relative_weights")
    yield ("phase", "scale", "cell_mass_u", "volume_A3", "cell_change_pct",
           "h", "k", "l", "March_Dollase_r", "r_refined", "wt_sigma_pp", "crystalline_wt_pct")
    for i, phase in enumerate(phases):
        factor = result.cell_scale[i]
        texture = result.textures[i]
        yield (csv_text(phase.label), result.scale[i], phase.mass, phase.volume * factor**3,
               100 * (factor - 1), *(texture.hkl if texture else ("", "", "")),
               texture.r if texture else 1.0, bool(texture and texture.refine),
               result.fraction_sigma[i] * 100 if result.fraction_sigma is not None else "",
               result.fractions[i] * 100)
    yield ()
    yield ("two_theta_deg", "observed", "calculated", "obs_minus_calc", "background",
           *(csv_text(phase.label) for phase in phases), *(("Kalpha1", "Kalpha2") if source else ()))
    yield from zip(result.angle, result.observed, result.calculated, result.difference,
                   result.background, *result.contributions.T, *(result.emission if source else ()))


def simulated_mixture(*, film=False, seed=42):
    phases = read_cif(Path(__file__).resolve().parents[1] / "examples/diffraction/Si-SiC.cif")
    x = np.arange(20., 95., 0.02)
    y = 40 + 0.5 * x
    textures = (Texture((1, 1, 1), 0.68), Texture((0, 0, 1), 0.78)) if film else (None, None)
    wave2 = CU_KA.alpha2 if film else None
    for phase, fraction, dilation, texture in zip(phases, (0.62, 0.38), (1.0003, 0.9996), textures, strict=True):
        lines = powder_lines(phase, CU_KA.alpha1, 16, 99, texture, wave2)
        scale = 500 * fraction / (phase.volume * phase.mass * dilation**3)
        y += scale * profile(x, lines, CU_KA.alpha1, 0.03, 0.175, 0.42, dilation,
                             wavelength2=wave2, ratio=CU_KA.ratio)
    noisy = np.random.default_rng(seed).poisson(y).astype(float)
    return Scan(x, noisy, CU_KA.alpha1, CU_KA if film else None), phases
