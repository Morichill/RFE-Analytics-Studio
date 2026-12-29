"""Constrained whole-pattern refinement of crystalline powder phases."""
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares, nnls

from .crystal import Crystal, Reflections, Texture, powder_lines, read_cif, reflections
from .diffraction_io import CU_KA, Doublet, Scan
from .file_io import csv_text
from .film_geometry import BeamPaths, FilmGeometry
from .gixrd_optics import Layer, Stack, WaveResponse, wave_response


@dataclass(frozen=True)
class Substrate:
    """Bare substrate scan or a thick, randomly oriented polycrystalline phase."""
    data: Scan | Crystal
    label: str
    scale: float | None = None  # None fits an independent nonnegative scale
    fwhm: float | None = None   # optional fixed width for a CIF substrate

    def __post_init__(self):
        if not isinstance(self.data, (Scan, Crystal)):
            raise ValueError("Для подложки нужен скан или одна структура CIF.")
        if self.scale is not None and not (np.isfinite(self.scale) and self.scale > 0):
            raise ValueError("Фиксированный масштаб подложки должен быть положительным.")
        if self.fwhm is not None and (isinstance(self.data, Scan) or not 0.01 <= self.fwhm <= 3):
            raise ValueError("Отдельная FWHM от 0,01 до 3° доступна только для подложки из CIF.")

    def reference(self, x, wavelength, geometry):
        scan = self.data
        if x[0] < scan.angle[0] - 1e-8 or x[-1] > scan.angle[-1] + 1e-8:
            raise ValueError("Скан подложки не покрывает диапазон 2θ. Сузьте интервал уточнения.")
        if scan.wavelength and not np.isclose(scan.wavelength, wavelength, rtol=0.001):
            raise ValueError("Проверьте длину волны скана подложки и образца.")
        if scan.incidence_deg is not None and (geometry.incidence_deg is None or
                not np.isclose(scan.incidence_deg, geometry.incidence_deg, atol=1e-4)):
            raise ValueError("Углы падения для сканов подложки и образца различаются.")
        values = np.interp(x, scan.angle, scan.intensity)
        if values.max() <= 0 or (self.scale is None and np.ptp(values) == 0):
            raise ValueError("Нет сигнала подложки для уточнения масштаба.")
        return values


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
    geometry: FilmGeometry | Stack | None
    paths: BeamPaths | None
    substrate: Substrate | None
    substrate_scale: float | None
    substrate_curve: np.ndarray | None
    waves: tuple[WaveResponse, ...] = ()
    layer_curves: np.ndarray | None = None

    @property
    def difference(self):
        return self.observed - self.calculated


def profile(angle, lines, wavelength, zero, fwhm, eta, expansion=1.0, *, wavelength2=None, ratio=0.5):
    """Unattenuated powder profile with one or two radiation components."""
    source = Doublet(wavelength, wavelength2, ratio) if wavelength2 is not None else None
    return sum(_components(angle, lines, wavelength, source, zero, fwhm, eta, expansion))


def _components(angle, lines, wavelength, source, zero, fwhm, eta, expansion, r=1, incidence=None):
    share = 1 / (1 + source.ratio) if source else 1
    yield _component(angle, lines, wavelength, zero, fwhm, eta, expansion, r, incidence) * share
    if source:
        yield (_component(angle, lines, source.alpha2, zero, fwhm, eta, expansion, r, incidence)
               * (source.ratio * share))


def _component(angle, lines, wavelength, zero, fwhm, eta, expansion, r, incidence, tilt_grid=None):
    """Normalized pseudo-Voigt with unpolarized powder LP and axial texture."""
    if isinstance(lines, Reflections):
        if tilt_grid is None:
            tilt = _tilt(lines.g, wavelength, expansion, incidence)
        else:
            centers = np.rad2deg(2 * np.arcsin(np.minimum(lines.g * wavelength / (2 * expansion), 1)))
            tilt = np.interp(centers, angle, tilt_grid)
        g, strength = lines.lines(r, tilt)
    else:
        g, strength = lines
    sine = g * wavelength / (2 * expansion)
    keep = (sine > 0) & (sine < 1)
    if incidence is not None:
        keep &= sine > np.sin(np.deg2rad(incidence / 2))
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


def _tilt(g, wavelength, expansion, incidence):
    if incidence is None:
        return None
    return np.arcsin(np.minimum(g * wavelength / (2 * expansion), 1)) - np.deg2rad(incidence)


def _stack_profiles(waves, shares, hosts, peaks, fwhm, eta, dilation, factors,
                    substrate, substrate_lines, reference, film_scales=None):
    """Mass-normalized film columns and optional diagnostics for the final fit."""
    layer_count, points = waves[0].layer_path_um.shape
    design = np.zeros((points, len(peaks) + int(substrate is not None)))
    layers = emission = None
    if film_scales is not None:
        layers = np.zeros((layer_count, points))
        if len(waves) == 2:
            emission = np.zeros((2, points))
    for k, (wave, share) in enumerate(zip(waves, shares)):
        for i, (indices, thickness_um) in enumerate(hosts):
            for j in indices:
                signal = _component(wave.internal_angle[j], peaks[i], wave.wavelength, 0,
                                    fwhm, eta, dilation[i], factors[i], None, wave.tilt[j])
                signal *= share * wave.layer_path_um[j] / thickness_um
                design[:, i] += signal
                if layers is not None:
                    layers[j] += signal * film_scales[i]
                    if emission is not None:
                        emission[k] += signal * film_scales[i]
        if substrate_lines is not None:
            bulk = _component(wave.internal_angle[-1], substrate_lines, wave.wavelength, 0,
                              substrate.fwhm or fwhm, eta, 1, 1, None)
            design[:, -1] += share * bulk * wave.paths.bulk_factor * wave.paths.transmission
        elif reference is not None:
            # The measured blank already includes refraction and any unresolved doublet.
            design[:, -1] += share * reference * wave.paths.transmission
    return design, layers, emission


def _fraction_errors(profiles, params, background, contributions, scales, dilation,
                     fractions, cells, weights, gof, boundary, free_count):
    """Linearized 1σ with relative weights and the full, unprojected Jacobian."""
    if boundary:
        return None, "1σ недоступна. Параметр на границе диапазона или масштаб фазы равен нулю."
    n = len(fractions)
    if n == 1:
        return None, "1σ недоступна. Единственная фаза нормирована до 100 %."

    # Columns: log scales, Chebyshev background, profile, cell changes, textures.
    # Differentiate at fixed scales and background, not after the NNLS projection.
    nonlinear = free_count + 3
    jac = np.empty((len(weights), nonlinear + len(params)))
    jac[:, :free_count] = contributions[:, :free_count]
    jac[:, free_count:nonlinear] = background
    for j in range(len(params)):
        step = 1e-7 if cells and 3 <= j < 3 + n else 1e-6
        delta = np.zeros_like(params)
        delta[j] = step
        jac[:, nonlinear + j] = ((profiles(params + delta) - profiles(params - delta)) @ scales) / (2 * step)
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
        grad[:, nonlinear + 3:nonlinear + 3 + n] = grad[:, :n] * (3 / dilation)
    # diag(G C Gᵀ) without explicitly inverting the normal matrix.
    projected = ((grad / norms) @ vt.T) / s
    return gof * np.linalg.norm(projected, axis=1), ""


def _phase_lines(phase, texture, x, zero, wavelength, wavelength2, incidence):
    lines = reflections(phase, wavelength, max(x[0] - 4, 0), min(x[-1] + 4, 179.99), texture, wavelength2)
    edges = 2 * np.sin(np.deg2rad(np.clip(x[[0, -1]] - zero, 0, 180) / 2))
    wavelengths = (wavelength, wavelength2) if wavelength2 else (wavelength,)
    inside = np.logical_or.reduce([(lines.g >= edges[0] / wave) & (lines.g <= edges[1] / wave)
                                   for wave in wavelengths])
    if not inside.any():
        raise ValueError("У фазы нет доступных отражений в диапазоне скана.")
    if texture and texture.refine:
        tilt = _tilt(lines.g, wavelength, 1, incidence)
        relative = lines.lines(0.8, tilt)[1][inside] / lines.lines()[1][inside]
        if np.ptp(relative) < 1e-8:
            raise ValueError("Для уточнения r нужны разные по ориентации линии. Расширьте диапазон или задайте r.")
    return lines


def refine(scan, phases, wavelength, *, fwhm=0.15, zero=0.0, eta=0.5,
           cells=False, limits=None, poisson=True, textures=None, wavelength2=None, ratio=0.5,
           geometry=None, substrate=None):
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
    if substrate and not geometry:
        raise ValueError("Для учёта подложки выберите геометрию плёнки.")
    incidence = geometry.incidence_deg if geometry else None
    low, high = geometry.shift_bounds(x, zero) if geometry else (-1, 1)
    stack = geometry if isinstance(geometry, Stack) else None
    wavelengths = (wavelength, wavelength2) if source else (wavelength,)
    shares = (1 / (1 + ratio), ratio / (1 + ratio)) if source else (1.,)
    hosts = stack.hosts(len(phases)) if stack else None
    if stack and len(x) * len(stack.layers) * len(wavelengths) > 500_000:
        raise ValueError("Для волнового расчёта уменьшите диапазон 2θ или число слоёв.")

    @lru_cache(maxsize=2)
    def optics(offset):
        return tuple(wave_response(stack, x - offset, wave, wavelength) for wave in wavelengths)

    def phase_lines(phase, texture, index):
        if not stack:
            return _phase_lines(phase, texture, x, zero, wavelength, wavelength2, incidence)
        # A peak refracted into a narrow detector window may lie outside its external limits.
        indices = [-1] if index is None else hosts[index][0]
        limits = np.array([response.internal_angle[j, [0, -1]] for response in optics(zero) for j in indices])
        bounds = np.array([limits.min(), limits.max()])
        return _phase_lines(phase, texture, bounds, 0, wavelength, wavelength2, incidence)

    peaks = [phase_lines(p, t, i) for i, (p, t) in enumerate(zip(phases, textures))]
    line_count = sum(len(p.g) * (len(hosts[i][0]) if stack else 1) for i, p in enumerate(peaks))
    reference = substrate_lines = None
    free_count = len(phases)
    if substrate:
        if substrate.scale is None:
            free_count += 1
            transmission = (max(w.paths.transmission.max() for w in optics(zero)) if stack
                            else geometry.paths(x - zero).transmission.max())
            if transmission < 1e-12:
                raise ValueError("Сигнал подложки поглощён. Уберите подложку или задайте её масштаб.")
        if isinstance(substrate.data, Scan):
            reference = substrate.reference(x, wavelength, geometry)
        else:
            substrate_lines = phase_lines(substrate.data, None, None)
            line_count += len(substrate_lines.g)
    if line_count * len(x) * (2 if source else 1) > 15_000_000:
        raise ValueError("Слишком много отражений. Уменьшите диапазон 2θ.")
    # sqrt weights for counting statistics or uniform weights for processed scans.
    w = 1 / np.sqrt(np.maximum(y, 1)) if poisson else np.ones_like(y)
    weighted = y * w
    background = np.polynomial.chebyshev.chebvander(2 * (x - x[0]) / np.ptp(x) - 1, 2)
    q, _ = np.linalg.qr(background * w[:, None])

    count = len(phases) if cells else 0
    varying = [i for i, t in enumerate(textures) if t and t.refine]
    fixed_r = np.array([t.r if t else 1.0 for t in textures], dtype=float)

    def unpack(params):
        dilation = 1 + params[3:3 + count] if cells else np.ones(len(phases))
        factors = fixed_r.copy()
        factors[varying] = params[3 + count:]
        return dilation, factors

    def stacked(params, scales=None):
        return _stack_profiles(optics(params[0]), shares, hosts, peaks, *params[1:3], *unpack(params),
                               substrate, substrate_lines, reference, scales)

    def profiles(params):
        if stack:
            return stacked(params)[0]
        dilation, factors = unpack(params)
        columns = [sum(_components(x, p, wavelength, source, *params[:3], factor, r, incidence))
                   for p, r, factor in zip(peaks, factors, dilation)]
        if geometry:
            paths = geometry.paths(x - params[0])
            for column in columns:
                column *= paths.film_path_um
            if substrate_lines is not None:
                width = substrate.fwhm or params[1]
                bulk = sum(_components(x, substrate_lines, wavelength, source, params[0], width, params[2],
                                       1, incidence=incidence))
                columns.append(bulk * paths.bulk_factor * paths.transmission)
            elif reference is not None:
                # The reference was measured at the same detector coordinates and geometry.
                columns.append(reference * paths.transmission)
        return np.column_stack(columns)

    def evaluate(params):
        design = profiles(params)
        matrix = design * w[:, None]
        free = matrix[:, :free_count]
        projected = free - q @ (q.T @ free)
        norms = np.linalg.norm(projected, axis=0)
        if (not np.all(norms > 1e-10 * np.linalg.norm(free, axis=0))
                or np.linalg.cond(projected / norms) > 1e5):
            if substrate and substrate.scale is None:
                raise ValueError("Не удаётся разделить фазы, фон и подложку. Проверьте диапазон и масштаб подложки.")
            raise ValueError("Фазы неразличимы. Удалите дубли или расширьте диапазон.")
        fixed = substrate is not None and substrate.scale is not None
        target = weighted - matrix[:, -1] * substrate.scale if fixed else weighted
        coeff, _ = nnls(projected / norms, target - q @ (q.T @ target))
        scales = coeff / norms
        if fixed:
            scales = np.append(scales, substrate.scale)
        base = (q @ (q.T @ (weighted - matrix @ scales))) / w
        contributions = design * scales
        return base + contributions.sum(axis=1), base, contributions, scales

    def residual(params):
        return (evaluate(params)[0] - y) * w

    # Cubic families have zero first derivative at isotropy. Seed the parallel-normal branch.
    seeds = [fixed_r[i] if fixed_r[i] != 1 else 0.9 for i in varying]
    initial = [zero, fwhm, eta] + [0.0] * count + seeds
    bounds = ([low, 0.01, 0] + [-0.005] * count + [0.2] * len(varying),
              [high, 3, 1] + [0.005] * count + [5.0] * len(varying))
    fit = least_squares(residual, initial, bounds=bounds, max_nfev=70, x_scale="jac")
    if not fit.success:
        raise ValueError("Нет сходимости. Проверьте начальный сдвиг и ширину линий.")
    calc, base, contributions, scales = evaluate(fit.x)
    dilation, factors = unpack(fit.x)
    fitted = tuple(replace(t, r=float(r)) if t else None for t, r in zip(textures, factors))
    # Hill–Howard: Sj (Z M)j Vj. The calculated profiles have no per-phase normalization.
    film_scales = scales[:len(phases)]
    amounts = film_scales * np.array([p.mass * p.volume for p in phases]) * dilation**3
    if not amounts.sum() > 0:
        raise ValueError("Нулевые масштабы фаз. Проверьте структуры и начальный сдвиг.")
    rp = np.abs(y - calc).sum() / np.abs(y).sum()
    rwp = np.linalg.norm(fit.fun) / np.linalg.norm(weighted)
    dof = len(x) - len(fit.x) - 3 - np.count_nonzero(scales[:free_count])
    gof = np.linalg.norm(fit.fun) / np.sqrt(dof)
    fractions = amounts / amounts.sum()
    boundary = bool(fit.active_mask.any() or (scales == 0).any()
                    or min(fit.x[0] - low, high - fit.x[0]) <= 1e-6)
    sigma, note = _fraction_errors(profiles, fit.x, background, contributions, scales, dilation,
                                   fractions, cells, w, gof, boundary, free_count)
    waves = optics(fit.x[0]) if stack else ()
    paths = waves[0].paths if waves else geometry.paths(x - fit.x[0]) if geometry else None
    emission = layer_curves = None
    if stack:
        _, layer_curves, emission = stacked(fit.x, film_scales)
    elif source:
        emission = np.zeros((2, len(x)))
        for p, r, factor, scale in zip(peaks, factors, dilation, film_scales):
            first, second = _components(x, p, wavelength, source, *fit.x[:3], factor, r, incidence)
            emission[0] += scale * first
            emission[1] += scale * second
        if paths:
            emission *= paths.film_path_um
    return Refinement(x, y, calc, base, contributions[:, :len(phases)], film_scales, fractions, dilation,
                      *fit.x[:3], float(rp), float(rwp), float(gof), boundary, source, emission, fitted, sigma, note,
                      geometry, paths, substrate, float(scales[-1]) if substrate else None,
                      contributions[:, -1] if substrate else None, waves, layer_curves)


def refinement_rows(result, phases, wavelength, poisson):
    source = result.doublet
    geometry, substrate = result.geometry, result.substrate
    layer = []
    if geometry:
        angle = geometry.incidence_deg
        if result.waves:
            layer = ["geometry", "GIXRD_wave", "incidence_deg", angle, "layer_count", len(geometry.layers),
                     "interference", geometry.interference, "substrate_critical_deg", geometry.substrate_critical_deg,
                     "substrate_mu_cm-1", geometry.substrate_mu_cm,
                     "substrate_roughness_nm", geometry.substrate_roughness_nm]
            for k, response in enumerate(result.waves, 1):
                layer.extend((f"reflectivity_{k}", response.reflectivity))
        else:
            layer = ["geometry", "GIXRD" if angle is not None else "symmetric_film",
                     "incidence_deg", angle if angle is not None else "theta",
                     "thickness_nm", geometry.thickness_nm, "mu_cm-1", geometry.mu_cm,
                     "critical_deg", geometry.critical_deg]
        layer.extend(("mass_basis", "crystalline_film"))
        if substrate:
            layer.extend(("substrate", csv_text(substrate.label),
                          "substrate_type", "scan" if isinstance(substrate.data, Scan) else "CIF",
                          "substrate_scale", result.substrate_scale, "substrate_refined", substrate.scale is None,
                          "substrate_FWHM_deg", substrate.fwhm or ""))
    yield ("wavelength_A", wavelength, "weights", "1/max(I,1)" if poisson else "uniform",
           "wavelength2_A", source.alpha2 if source else "", "I2/I1", source.ratio if source else 0, *layer)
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
    extra = {}
    if result.waves:
        yield ("layer_top_down", "thickness_nm", "critical_deg", "mu_cm-1", "top_roughness_nm", "phase_index_1based")
        for j, film in enumerate(geometry.layers, 1):
            phase = "all" if film.phase is None else "spacer" if film.phase == -1 else film.phase + 1
            yield (j, film.thickness_nm, film.critical_deg, film.mu_cm, film.roughness_nm, phase)
            extra[f"layer_{j}"] = result.layer_curves[j - 1]
        yield ()
        for k, response in enumerate(result.waves, 1):
            extra[f"substrate_relative_{k}"] = response.paths.transmission
            for j, path in enumerate(response.layer_path_um, 1):
                extra[f"layer_{j}_path_{k}_um"] = path
                extra[f"layer_{j}_shift_{k}_deg"] = result.angle - result.zero - response.internal_angle[j - 1]
            extra[f"substrate_shift_{k}_deg"] = result.angle - result.zero - response.internal_angle[-1]
    if source:
        extra.update(Kalpha1=result.emission[0], Kalpha2=result.emission[1])
    if geometry:
        extra["film"] = result.contributions.sum(axis=1)
        if substrate:
            extra["substrate"] = result.substrate_curve
        extra.update(alpha_deg=result.paths.incident_deg, beta_deg=result.paths.exit_deg)
        if not result.waves:
            extra.update(effective_film_path_um=result.paths.film_path_um, transmission=result.paths.transmission)
    yield ("two_theta_deg", "observed", "calculated", "obs_minus_calc", "background",
           *(csv_text(phase.label) for phase in phases), *extra)
    yield from zip(result.angle, result.observed, result.calculated, result.difference,
                   result.background, *result.contributions.T, *extra.values())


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


def simulated_gixrd(seed=42):
    """Two textured phases on a synthetic bare reference with narrow lines and a halo."""
    phases = read_cif(Path(__file__).resolve().parents[1] / "examples/diffraction/Si-SiC.cif")
    layer = FilmGeometry(thickness_nm=800, mu_cm=240, incidence_deg=1.5, critical_deg=0.2)
    x = np.arange(20., 95., 0.02)
    zero = 0.03
    paths = layer.paths(x - zero)
    wave = CU_KA.alpha1
    # A bare-substrate scan in the same geometry, on a finer detector grid.
    ref_x = np.arange(19.99, 95.01, 0.01)
    bare = 400 * np.exp(-0.5 * ((ref_x - 30) / 4)**2)
    for center, height in ((38.4, 14000), (44.7, 8000), (65.1, 6200), (78.2, 5200)):
        bare += height * np.exp(-0.5 * ((ref_x - center) / 0.055)**2)
    reference = Scan(ref_x, bare, wave, CU_KA, layer.incidence_deg)
    intensity = 40 + 0.5 * x + 1.25 * np.interp(x, ref_x, bare) * paths.transmission
    textures = (Texture((1, 1, 1), 0.68), Texture((0, 0, 1), 0.78))
    for phase, fraction, dilation, texture in zip(phases, (0.62, 0.38), (1.0003, 0.9996), textures, strict=True):
        peaks = reflections(phase, wave, 16, 99, texture, CU_KA.alpha2)
        scale = 25 * fraction / (phase.volume * phase.mass * dilation**3)
        lines = _components(x, peaks, wave, CU_KA, zero, 0.175, 0.42, dilation, texture.r, layer.incidence_deg)
        intensity += scale * paths.film_path_um * sum(lines)
    noisy = np.random.default_rng(seed).poisson(intensity).astype(float)
    return Scan(x, noisy, wave, CU_KA, layer.incidence_deg), phases, layer, Substrate(reference, "simulated.xy")


def simulated_stack(seed=42):
    """Two distinct crystalline layers separated by an optically active spacer."""
    phases = read_cif(Path(__file__).resolve().parents[1] / "examples/diffraction/Si-SiC.cif")
    stack = Stack(0.255, (Layer(24, 0.22, 150, 0), Layer(4, 0.17, 100, -1),
                          Layer(11, 0.25, 230, 1)), 0.32, 500)
    x = np.arange(20., 95., 0.025)
    y = 40 + 0.5 * x
    primary = CU_KA.alpha1
    for wavelength, power in ((primary, 1.), (CU_KA.alpha2, CU_KA.ratio)):
        response = wave_response(stack, x - 0.03, wavelength, primary)
        for j, phase, fraction, dilation in zip((0, 2), phases, (0.62, 0.38), (1.0003, 0.9996), strict=True):
            lines = powder_lines(phase, primary, 16, 99, wavelength2=CU_KA.alpha2)
            peaks = profile(response.internal_angle[j], lines, wavelength, 0, 0.175, 0.42, dilation)
            scale = fraction / (phase.volume * phase.mass * dilation**3)
            y += power * scale * peaks * response.layer_path_um[j] * 1000 / stack.layers[j].thickness_nm
    noisy = np.random.default_rng(seed).poisson(y).astype(float)
    return Scan(x, noisy, primary, CU_KA, stack.incidence_deg), phases, stack
