"""Single-reflection kinematical diffraction from a coherent (001) superlattice.

The optical fields include the entire stack. Only the crystalline Fourier
component near the selected hkl is retained, with a continuous lattice phase.
Distances in the integrals are nm. User-facing reciprocal coordinates are Å⁻¹.
"""
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
from periodictable.xsf import xray_wavelength
from scipy.signal import fftconvolve

from .clock_noise import TimingCovariance
from .crystal import read_cif, strained_reflection
from .diffraction_io import CU_KA, Doublet, Scan
from .energy_calibration import (POINT_COLUMNS, ClockSettings, EnergyCalibration, EnergyScale, EnergyTrace, MultiPointCalibration,
                                 Timeline, calibrated_wave, point_values, read_points)
from .epitaxy_refinement import (OPTICAL_FIELDS, ParameterSpace, StructureReport, optimize_stack, refinement_rows,
                                  update_stack)
from .file_io import csv_text
from .gixrd_optics import Layer, Stack, _fields, _index_offsets, _mean_exp, _photon_optics, electron_density
from .localization import tr
from .xrr import XrrComparison, XrrFit, XrrInput, XrrProfile
from .xray_dispersion import Dispersion, energy_nodes, line_energy, photon_batches


class _NoReflection(ValueError):
    """A missing reference reflection need not invalidate a resonant fit."""


@dataclass(frozen=True)
class Superlattice:
    hkl: tuple[int, int, int] = (1, 1, 3)
    repeats: int = 8
    sigma_parallel: float = 0.12  # Gaussian intensity acceptance in Å⁻¹

    def __post_init__(self):
        if (len(self.hkl) != 3 or not all(isinstance(v, int) for v in self.hkl)
                or self.hkl[2] <= 0):
            raise ValueError("Для роста по (001) задайте целые h, k и положительный l.")
        if not isinstance(self.repeats, int) or not 1 <= self.repeats <= 256:
            raise ValueError("С учётом повторов нужно от 1 до 256 слоёв.")
        if not 0 < self.sigma_parallel <= 10:
            raise ValueError("Задайте ширину σ∥ от 0 до 10 Å⁻¹, исключая ноль.")


@dataclass(frozen=True)
class EpitaxialWave:
    wavelength: float
    reflectivity: float
    q_parallel: np.ndarray
    q_normal: np.ndarray
    order: np.ndarray
    coherent: np.ndarray
    independent: np.ndarray
    trace: EnergyTrace | None = None
    clock_response: np.ndarray | None = None


@dataclass(frozen=True)
class EpitaxialFit:
    angle: np.ndarray
    observed: np.ndarray
    calculated: np.ndarray
    background: np.ndarray
    independent: np.ndarray
    scale: float
    rwp: float
    geometry: Stack
    model: Superlattice
    waves: tuple[EpitaxialWave, ...]
    emission: np.ndarray | None
    zero: float
    fwhm: float
    eta: float
    ratio: float
    refinement: StructureReport | None = None
    scans: tuple["ScanComparison", ...] = ()
    xrr: tuple[XrrComparison, ...] = ()
    dispersion: Dispersion | None = None
    ordinary_curve: np.ndarray | None = None
    ordinary_rwp: float | None = None
    energy_fwhm_ev: float = 0.
    calibration: EnergyScale | None = None
    time_min: float | None = None
    raw_waves: tuple[float, ...] = ()
    timing_sigma: np.ndarray | None = None
    effective_sigma: np.ndarray | None = None
    point_times_min: np.ndarray | None = None
    joint_rwp: float | None = None

    @property
    def difference(self):
        return self.observed - self.calculated

    @property
    def period_nm(self):
        return sum(layer.thickness_nm for layer in self.geometry.layers)

    @property
    def clock_response(self):
        responses = [w.clock_response for w in self.waves if w.clock_response is not None]
        return sum(responses) if responses else None


@dataclass(frozen=True)
class ScanInput:
    name: str
    scan: Scan
    incidence_deg: float
    wavelength: float | None = None
    use_file_doublet: bool = False
    limits: tuple[float, float] | None = None
    energy_fwhm_ev: float = 0.
    calibration: EnergyScale | None = None
    time_min: float | None = None
    timeline: Timeline | None = None

    def __post_init__(self):
        if self.timeline is not None:
            object.__setattr__(self, "time_min", self.timeline.midpoint)

    def effective_wavelength(self, reference):
        return self.wavelength or self.scan.wavelength or reference

    def emission(self, reference):
        wave = self.effective_wavelength(reference)
        if not self.use_file_doublet:
            return wave, None, 0.
        source = self.scan.doublet
        if source is None or not np.isclose(wave, source.alpha1, rtol=0, atol=1e-6):
            raise ValueError("Для дублета из файла задайте его табличную λ₁.")
        return wave, source.alpha2, source.ratio


@dataclass(frozen=True)
class ScanComparison:
    name: str
    fit: EpitaxialFit
    initial_curve: np.ndarray
    initial_rwp: float


@dataclass(frozen=True)
class _SeriesEvaluation:
    fits: tuple[EpitaxialFit | XrrFit, ...]
    rwp: float
    weighted: np.ndarray

    @property
    def calculated(self):
        return np.concatenate([fit.calculated for fit in self.fits])

    @property
    def difference(self):
        return np.concatenate([fit.difference for fit in self.fits])

    @property
    def has_signal(self):
        return any(fit.scale > 0 for fit in self.fits)


def layer_reflections(stack, phases, hkl):
    """Common in-plane cell metric and strained reciprocal vector for each CIF."""
    if any(layer.phase in (None, -1) for layer in stack.layers):
        raise ValueError("Для сверхрешётки назначьте каждому слою одну фазу CIF.")
    stack.hosts(len(phases))
    result = []
    first = phases[stack.layers[0].phase].cell[:2]
    for layer in stack.layers:
        phase = phases[layer.phase]
        plane = phase.cell[:2]
        if not np.allclose(plane @ plane.T, first @ first.T, rtol=1e-4, atol=1e-6):
            raise ValueError("Для когерентной эпитаксии нужны согласованные векторы a и b в CIF.")
        result.append(strained_reflection(phase, hkl, layer.strain_pct))
    return tuple(result)


def _slab_mean(a, b, d, top, bottom):
    """Integral on the unit interval with Gaussian smoothing of the two ends.

    a and b include propagation phases and attenuation at the bottom and top.
    Smooth only the oscillating part, assuming constant fields over each width.
    """
    if not top and not bottom:
        return _mean_exp(a, b)
    delta = a - b
    half_q2 = .5 * (delta.imag / d)**2
    if top == bottom:
        return _mean_exp(a, b) * np.exp(-half_q2 * top**2)
    # Fold Gaussian smoothing into the endpoints before exponentiation.
    # _mean_exp divides by the modified difference, so restore the original
    # denominator. At exact phase match the correction vanishes quadratically.
    low, high = half_q2 * bottom**2, half_q2 * top**2
    ratio = np.divide(high - low, delta, out=np.zeros_like(delta), where=delta != 0)
    return _mean_exp(a - low, b - high) * (1 + ratio)


def _slab_integrals(inc, out, j, k0, gz, layer, lower, interference):
    """Depth integrals repeat within a period. The field amplitudes do not."""
    d = layer.thickness_nm
    vi = 1j * k0 * inc.normal[j] * d
    vo = 1j * k0 * out.normal[j] * d
    phase = -1j * gz * d
    branches = [(vi + vo, 0)]
    if interference:
        branches += [(vi, vo), (vo, vi), (0, vi + vo)]
    return [d * _slab_mean(a + phase, b, d, layer.roughness_nm, lower) for a, b in branches]


def coherent_wave(stack, phases, model, angles, wavelength, primary=None, dispersion=None, *, reflections=None):
    """One wavelength, before resolution convolution and instrument zero shift."""
    x = np.asarray(angles, dtype=float)
    if reflections is None:
        reflections = layer_reflections(stack, phases, model.hkl)
    if dispersion is not None:
        dispersion = dispersion.for_stack(stack)
    primary = wavelength if primary is None else primary
    r, qx, qz, order, coherent, independent = _coherent_photons(
        stack, model, x, np.array([wavelength]), primary, dispersion, reflections)
    return EpitaxialWave(wavelength, float(r[0]), qx[0], qz[0], order[0], coherent[0], independent[0])


def _coherent_photons(stack, model, x, wavelengths, primary, dispersion, reflections):
    """Same detector and lattice for a small block of photon energies."""
    alpha = stack.incidence_deg
    beta = x - alpha
    if x.ndim != 1 or not x.size or not np.all((beta > 0) & (x <= 180)):
        raise ValueError("Для GIXRD нужен положительный угол выхода во всём интервале.")
    layers = stack.repeated(model.repeats)
    anomalous = dispersion is not None and dispersion.anomalous
    target = reflections[0].parallel
    offsets, corrections = _photon_optics(stack, wavelengths, primary, dispersion)
    motif = []
    for i, cell in enumerate(reflections):
        factor = cell.amplitude(corrections[i] if anomalous else None) / cell.volume
        motif.append((cell.normal * 10, np.asarray(factor).reshape(-1, 1)))
    if np.any(np.max([abs(f) for _, f in motif], axis=0) < 1e-12):
        raise _NoReflection("Выбранное отражение погашено во всех слоях. Измените hkl.")
    k0 = 20 * np.pi / wavelengths[:, None]
    inc = _fields(stack, alpha, offsets, k0, model.repeats)
    q_parallel = k0 * (np.cos(np.deg2rad(alpha)) - np.cos(np.deg2rad(beta))) / 10
    q_normal = k0 * (np.sin(np.deg2rad(alpha)) + np.sin(np.deg2rad(beta))) / 10
    envelope = np.exp(-0.5 * ((q_parallel - target) / model.sigma_parallel)**2)
    envelope *= 0.5 * (1 + np.cos(np.deg2rad(x))**2)
    order = np.zeros_like(envelope)
    total = np.zeros_like(envelope, dtype=complex)
    independent = np.zeros_like(envelope)
    # Bound temporary matrix size, including for large repeat counts.
    block = min(8192, 200_000 // (len(layers) * len(wavelengths)))
    for start in range(0, len(x), block):
        part = slice(start, start + block)
        out = _fields(stack, beta[part], offsets, k0, model.repeats)
        lattice_phase = 0.
        integrals = {}
        for j, layer in enumerate(layers):
            index = j % len(motif)
            gz, f = motif[index]
            lower = layers[j + 1].roughness_nm if j + 1 < len(layers) else stack.substrate_roughness_nm
            key = (index, lower)
            if key not in integrals:
                integrals[key] = _slab_integrals(inc, out, j, k0, gz, layer, lower, stack.interference)
            terms = integrals[key]
            fi, bi = inc.forward[j], inc.backward[j]
            fo, bo = out.forward[j], out.backward[j]
            integral = fi * fo * terms[0]
            if stack.interference:
                integral += fi * bo * terms[1] + bi * fo * terms[2] + bi * bo * terms[3]
            amplitude = f * np.exp(-1j * lattice_phase) * integral
            total[:, part] += amplitude
            independent[:, part] += abs(amplitude)**2
            lattice_phase += gz * layer.thickness_nm
            if j < len(motif):
                internal = k0 * (inc.normal[j].real + out.normal[j].real)
                order[:, part] += (internal - gz) * layer.thickness_nm / (2 * np.pi)
    return (abs(inc.reflection[:, 0])**2, q_parallel, q_normal, order,
            envelope * abs(total)**2, envelope * independent)


def _resolution_grid(x, stack, model, fwhm, eta, wavelength):
    if not 0.01 <= fwhm <= 3 or not 0 <= eta <= 1:
        raise ValueError("Проверьте начальные параметры профиля.")
    depth = sum(layer.thickness_nm for layer in stack.layers) * model.repeats
    if not 0 < wavelength <= 10:
        raise ValueError("Проверьте длину волны в ангстремах.")
    step = min(np.median(np.diff(x)), fwhm / 5, np.rad2deg(wavelength / (10 * depth)) / 6)
    margin = (12 if eta else 3) * fwhm
    first = max(stack.incidence_deg + 1e-9, x[0] - margin)
    last = min(180, x[-1] + margin)
    if not step > (last - first) / 200_000:
        raise ValueError("Сузьте интервал 2θ или уменьшите число периодов для расчёта сверхрешётки.")
    count = int(np.ceil((last - first) / step)) + 1
    if count > 200_000 or count * len(stack.repeated(model.repeats)) > 6_000_000:
        raise ValueError("Сузьте интервал 2θ или уменьшите число периодов для расчёта сверхрешётки.")
    grid = np.linspace(first, last, count)
    step = grid[1] - grid[0]
    half = min(int(np.ceil(margin / step)), count)
    u = np.arange(-half, half + 1) * step / fwhm
    gaussian = np.sqrt(4 * np.log(2) / np.pi) * np.exp(-4 * np.log(2) * u**2)
    kernel = (1 - eta) * gaussian + eta * 2 / (np.pi * (1 + 4 * u**2))
    return grid, kernel / kernel.sum()


def _corrected_angles(x, stack, zero):
    angles = np.asarray(x, dtype=float) - zero
    if (angles.ndim != 1 or len(angles) < 3 or not np.all(np.diff(angles) > 0)
            or not abs(zero) <= 1 or angles[0] <= stack.incidence_deg or angles[-1] > 180):
        raise ValueError("Проверьте диапазон 2θ и сдвиг для сверхрешётки.")
    return angles


def simulate_profile(x, stack, phases, model, wavelength, *, fwhm, eta, zero=0, wavelength2=None, ratio=0.5,
                     resolution=None, primary=None, dispersion=None, reflections=None, energy_fwhm_ev=0., cancel=None,
                     traces=(None, None)):
    angles = _corrected_angles(x, stack, zero)
    grid, kernel = resolution if resolution is not None else _resolution_grid(angles, stack, model, fwhm, eta, wavelength)
    components = [(wavelength, 1.)]
    if wavelength2 is not None:
        source = Doublet(wavelength, wavelength2, ratio)
        components = [(wavelength, 1 / (1 + ratio)), (source.alpha2, ratio / (1 + ratio))]

    def project(values):
        return np.interp(angles, grid, values)

    def broaden(values, share):
        return share * np.maximum(0, project(fftconvolve(values, kernel, mode="same")))

    waves = []
    if reflections is None:
        reflections = layer_reflections(stack, phases, model.hkl)
    if dispersion is not None:
        dispersion = dispersion.for_stack(stack)
    for k, (wave, share) in enumerate(components):
        trace = traces[k]
        if trace is not None:
            coherent, independent, order = np.zeros((3, len(x)))
            reflectivity = 0.
            response = None
            photons = trace.photon_weights(energy_fwhm_ev, dispersion)
            depth = len(stack.repeated(model.repeats))
            for samples, batch in photon_batches(photons, len(grid), depth, cancel):
                reflected, _, _, orders, signals, incoherent = _coherent_photons(
                    stack, model, grid, samples, primary or wavelength, dispersion, reflections)
                profiles = fftconvolve(np.stack((signals, incoherent)), kernel[None, None, :],
                                       mode="same", axes=-1)
                # The acquisition time belongs to the detector point. Only apply the
                # per-point weights after angular convolution, in quadrature order.
                for j, (_, weight, clock) in enumerate(batch):
                    signal = share * np.maximum(0, project(profiles[0, j]))
                    coherent += weight * signal
                    if clock is not None:
                        if response is None:
                            response = np.zeros_like(clock)
                        response += clock * signal
                    independent += weight * (share * np.maximum(0, project(profiles[1, j])))
                    order += weight * project(orders[j])
                    reflectivity += float(np.mean(weight)) * reflected[j]
            # Reciprocal coordinates follow the actual line centre at every detector point.
            q = 2 * np.pi / xray_wavelength(trace.energy / 1000)
            alpha = np.deg2rad(stack.incidence_deg)
            beta = np.deg2rad(angles) - alpha
            waves.append(EpitaxialWave(wave, reflectivity, q * (np.cos(alpha) - np.cos(beta)),
                                       q * (np.sin(alpha) + np.sin(beta)), order,
                                       np.maximum(0, coherent), np.maximum(0, independent), trace, response))
            continue
        # Keep the reciprocal axes and satellite positions at the nominal line.
        center = coherent_wave(stack, phases, model, grid, wave, primary or wavelength, dispersion,
                               reflections=reflections)
        if energy_fwhm_ev:
            coherent, independent = np.zeros_like(grid), np.zeros_like(grid)
            reflectivity = 0.
            photons = energy_nodes(wave, energy_fwhm_ev, dispersion)
            depth = len(stack.repeated(model.repeats))
            for samples, batch in photon_batches(photons, len(grid), depth, cancel):
                reflected, _, _, _, signals, incoherent = _coherent_photons(
                    stack, model, grid, samples, primary or wavelength, dispersion, reflections)
                for j, (_, weight) in enumerate(batch):
                    coherent += weight * signals[j]
                    independent += weight * incoherent[j]
                    reflectivity += weight * reflected[j]
        else:
            coherent, independent, reflectivity = center.coherent, center.independent, center.reflectivity
        waves.append(EpitaxialWave(wave, reflectivity, project(center.q_parallel), project(center.q_normal),
                                   project(center.order), broaden(coherent, share), broaden(independent, share)))
    return tuple(waves)


def fit_epitaxy(scan, phases, geometry, model, wavelength, *, fwhm, eta, zero=0,
                wavelength2=None, ratio=0.5, poisson=True, limits=None, variables=(), progress=None, cancel=None,
                dispersion=None, energy_fwhm_ev=0., calibration=None, time_min=None, timeline=None,
                capture_profile=False):
    entry = ScanInput("", scan, geometry.incidence_deg, energy_fwhm_ev=energy_fwhm_ev, calibration=calibration,
                      time_min=time_min, timeline=timeline)
    return fit_epitaxy_series((entry,), phases, geometry, model, wavelength,
                              fwhm=fwhm, eta=eta, zero=zero, wavelength2=wavelength2, ratio=ratio, poisson=poisson,
                              limits=limits, variables=variables, progress=progress, cancel=cancel, dispersion=dispersion,
                              capture_profile=capture_profile)


def fit_epitaxy_series(scans, phases, geometry, model, wavelength, *, fwhm, eta, zero=0,
                       wavelength2=None, ratio=0.5, poisson=True, limits=None, variables=(), progress=None,
                       cancel=None, xrr=(), dispersion=None, capture_profile=False):
    """Fit shared geometry with independent scales and backgrounds for GIXRD and specular XRR."""
    scans = tuple(scans)
    xrr = tuple(xrr)
    if not scans:
        raise ValueError("Добавьте хотя бы один GIXRD-скан.")
    references = {s.calibration for s in (*scans, *xrr) if s.calibration is not None}
    if len(references) > 1:
        raise ValueError("Для одной серии выберите один общий эталон.")
    calibration = next(iter(references), None)
    clock = getattr(calibration, "clock", ClockSettings())
    if clock.refine and max(abs(calibration.rate), abs(calibration.time_curvature)*calibration.duration) < 1e-12:
        raise ValueError("При нулевом дрейфе энергии сдвиг часов не определяется.")
    if clock.refine:
        for entry in (*scans, *xrr):
            if entry.calibration and entry.timeline is None and entry.time_min is not None:
                clock.validate_times(calibration, entry.time_min)
    if calibration and dispersion is None:
        raise ValueError("Для калибровки по эталону включите табличную дисперсию.")
    nominal_primary = wavelength
    wavelength = calibrated_wave(nominal_primary, scans[0].calibration, minutes=scans[0].time_min)
    joint = len(scans) > 1 or bool(xrr)
    for entry in scans:
        if not 0 < entry.incidence_deg < 90:
            raise _scan_error(entry, ValueError("Проверьте угол падения в градусах."))
    angles_deg = [s.incidence_deg for s in scans]
    if len(scans) > 1 and dispersion is None and not xrr and np.isclose(max(angles_deg), min(angles_deg), rtol=0, atol=0.00005):
        raise ValueError("Для совместного уточнения нужны разные углы падения.")
    variables = tuple(variables)
    if dispersion is None and (any(v.field == "edge_shift_ev" for v in variables)
                               or any(layer.edge_shift_ev for layer in geometry.layers)):
        raise ValueError("Для химического сдвига включите табличную дисперсию.")
    if dispersion is not None:
        dispersion = dispersion.for_stack(geometry)
    if not xrr and any(variable.field in OPTICAL_FIELDS for variable in variables):
        raise ValueError("Для уточнения электронной плотности и поглощения добавьте скан XRR.")
    space = (ParameterSpace(geometry, variables, model.repeats, wavelength, clock)
             if variables or clock.refine else None)
    envelope = space.thickest if space else geometry
    prepared = []
    for i, entry in enumerate(scans):
        try:
            assigned = entry.effective_wavelength(nominal_primary)
            if dispersion is None and i and not np.isclose(assigned, wavelength, rtol=0, atol=1e-8):
                raise ValueError("Длина волны скана отличается от заданной λ₁.")
            raw, raw2, scan_ratio = nominal_primary, wavelength2, ratio
            fit_limits = limits
            scan_wave = raw
            if dispersion is not None:
                if i:
                    raw, raw2, scan_ratio = entry.emission(nominal_primary)
                    fit_limits = entry.limits
                scan_wave = calibrated_wave(raw, entry.calibration, minutes=entry.time_min)
                scan_wave2 = calibrated_wave(raw2, entry.calibration, minutes=entry.time_min)
                dispersion.ratios(scan_wave, wavelength)
                if scan_wave2 is not None:
                    dispersion.ratios(scan_wave2, wavelength)
            stack = replace(envelope, incidence_deg=entry.incidence_deg)
            x, y = entry.scan.angle, entry.scan.intensity
            # Apply the fit window only after reconstructing the acquisition clock.
            minutes = entry.timeline.acquisition(len(x)) if entry.timeline is not None else None
            if minutes is not None:
                for line in (raw, raw2):
                    EnergyTrace.for_line(line, entry.calibration, minutes)
            if fit_limits is not None:
                select = (x >= fit_limits[0]) & (x <= fit_limits[1])
                x, y = x[select], y[select]
                if minutes is not None:
                    minutes = minutes[select]
            if len(x) < 40 or np.ptp(y) <= 0 or y.max() <= 0:
                raise ValueError("Для уточнения нужен непостоянный скан минимум из 40 точек.")
            angles = _corrected_angles(x, stack, zero)
            # Use the same resolution grid at every step of the numerical Jacobian.
            grid = _resolution_grid(angles, stack, model, fwhm, eta, scan_wave)
        except ValueError as exc:
            raise _scan_error(entry, exc) from exc
        weight = 1 / np.sqrt(np.maximum(y, 1)) if poisson else np.ones_like(y)
        prepared.append((entry, x, y, weight, grid, raw, raw2, scan_ratio, minutes))

    xrr_profiles = []
    max_depth = model.repeats * sum(layer.thickness_nm for layer in envelope.layers)
    fit_absorption = any(variable.field == "mu_cm" for variable in variables)
    for data in xrr:
        try:
            profile = XrrProfile(data, wavelength, max_depth, dispersion, nominal_primary=nominal_primary)
            if dispersion is None and fit_absorption and not np.isclose(profile.wavelength, wavelength, rtol=0.01, atol=0):
                raise ValueError("Для общего μ используйте близкие длины волн XRR и GIXRD. Допустимое отличие 1 %.")
            xrr_profiles.append(profile)
        except ValueError as exc:
            raise ValueError(f"{data.name} · XRR · {tr(str(exc))}") from exc

    weights = np.concatenate([item[3] for item in prepared] + [p.weight for p in xrr_profiles])
    observations = np.concatenate([item[2] for item in prepared] + [p.data.scan.intensity for p in xrr_profiles])
    times_s = None
    if clock.rho:
        # Use the surviving original positions, not a resampled clock on the
        # angular window. A common time origin and fitted offset cancel in lags.
        gates = [(item[-1] if item[0].calibration else None, len(item[1])) for item in prepared]
        gates.extend((p.trace.acquisition if p.trace else None, len(p.alpha)) for p in xrr_profiles)
        clock.check_uncertainties(g for g, _ in gates)
        if clock.correlation_time_s:
            times_s = np.concatenate([g.minutes * 60 if g else np.zeros(n) for g, n in gates])
    norm = np.linalg.norm(observations * weights)
    covariance = None

    def check_cancelled(stop=cancel):
        if stop is not None and stop.is_set():
            raise ValueError("Уточнение остановлено. Исходная структура сохранена.")

    def scan_profile(item, stack, reflections, optics, primary, scale, perturbation=0., stop=cancel):
        entry, x, y, weight, grid, raw, raw2, share, minutes = item
        if entry.calibration is not None:
            entry = replace(entry, calibration=scale)
        wave = calibrated_wave(raw, entry.calibration, perturbation, minutes=entry.time_min)
        wave2 = calibrated_wave(raw2, entry.calibration, perturbation, minutes=entry.time_min)
        optical = replace(stack, incidence_deg=entry.incidence_deg)
        traces = tuple(EnergyTrace.for_line(w, entry.calibration, minutes, perturbation) for w in (raw, raw2))
        waves = simulate_profile(x, optical, phases, model, wave, fwhm=fwhm, eta=eta, zero=zero,
                                 wavelength2=wave2, ratio=share, resolution=grid, primary=primary,
                                 dispersion=optics, reflections=reflections,
                                 energy_fwhm_ev=entry.energy_fwhm_ev, cancel=stop, traces=traces)
        fit = _project_profile(x, y, weight, waves, optical, model, zero, fwhm, eta, share)
        return replace(fit, energy_fwhm_ev=entry.energy_fwhm_ev, calibration=entry.calibration,
                       point_times_min=minutes.minutes if minutes is not None else None,
                       time_min=entry.time_min, raw_waves=(raw, raw2) if raw2 else (raw,))

    def shifted(offset_s):
        if offset_s is None or offset_s == clock.offset_s:
            return calibration
        return replace(calibration, clock=replace(clock, offset_s=offset_s))

    def evaluate(stack, perturbation=0., *, offset_s=None, stop=cancel):
        fits = []
        check_cancelled(stop)
        scale = shifted(offset_s)
        primary = wavelength
        if (perturbation or clock.refine) and scans[0].calibration:
            primary = calibrated_wave(nominal_primary, scale, perturbation, minutes=scans[0].time_min)
            density = [v for v in variables if v.field == "density_e_a3"]
            if density:
                stack = update_stack(stack, density, [v.value(stack, wavelength) for v in density], primary)
        # All incidence angles, doublet lines and energies share this set of
        # strained cells, including their site phases and Debye–Waller weights.
        reflections = layer_reflections(stack, phases, model.hkl)
        optics = dispersion.for_stack(stack) if dispersion is not None else None
        for item in prepared:
            check_cancelled(stop)
            try:
                fits.append(scan_profile(item, stack, reflections, optics, primary, scale, perturbation, stop))
            except ValueError as exc:
                raise _scan_error(item[0], exc) from exc
        for profile in xrr_profiles:
            check_cancelled(stop)
            try:
                if perturbation or clock.refine:
                    fixed_weight, resolution = profile.weight, profile.resolution
                    data = replace(profile.data, calibration=scale) if profile.data.calibration else profile.data
                    profile = XrrProfile(data, primary, dispersion=optics, nominal_primary=nominal_primary,
                                         perturbation=perturbation)
                    profile.weight = fixed_weight
                    profile.resolution = resolution
                fits.append(profile.fit(stack, model.repeats, dispersion=optics, cancel=stop))
            except ValueError as exc:
                raise ValueError(f"{profile.data.name} · XRR · {tr(str(exc))}") from exc
        if covariance is not None:
            fits = _correlated_profiles(fits, observations, weights, covariance)
        residual = np.concatenate([fit.difference for fit in fits])
        weighted = covariance.whiten(residual) if covariance else residual * weights
        return _SeriesEvaluation(tuple(fits), float(np.linalg.norm(weighted) / norm), weighted)

    def timing_weights(result):
        # Freeze the predicted clock variance from the preliminary solution.
        # This prevents the optimizer from improving the objective by inflating σ.
        nonlocal norm, covariance
        if not any(f.timing_sigma is not None for f in result.fits):
            return None
        sigma = np.concatenate([f.timing_sigma if f.timing_sigma is not None else np.zeros_like(f.observed)
                                for f in result.fits])
        if clock.rho:
            responses = [f.clock_response * f.scale if f.timing_sigma is not None else np.zeros((5, len(f.observed)))
                         for f in result.fits]
            covariance = TimingCovariance(1 / weights, responses, clock.rho, clock.per_scan,
                                          times_s=times_s, correlation_time_s=clock.correlation_time_s)
        weights[:] = 1 / np.hypot(1 / weights, sigma)
        norm = np.linalg.norm(covariance.whiten(observations) if covariance else observations * weights)
        start = 0
        for w in [item[3] for item in prepared] + [p.weight for p in xrr_profiles]:
            w[:] = weights[start:start+len(w)]
            start += len(w)
        return covariance if covariance else sigma * weights

    def profile_residual(unit, stop):
        # Reuse the exact angular grids and frozen noise model of the final
        # fit. Reconstructing the series here would re-estimate the weights.
        offset = float(space.decode(unit)[-1]) if space.refine_clock else None
        result = evaluate(space.geometry(unit), offset_s=offset, stop=stop)
        if any(f.scale <= 0 for f in result.fits):
            raise ValueError("При этом значении один из сканов теряет положительный вклад сигнала.")
        return -result.weighted

    if space:
        linear_count = 3 * len(scans) + 2 * len(xrr)
        final, initial, report = optimize_stack(space, evaluate, weights, progress, cancel, linear_count, calibration,
                                                timing_weights, profile_residual=profile_residual if capture_profile else None)
        cuts = np.cumsum([len(f.observed) for f in final.fits[:-1]], dtype=int)
        report = replace(report, residuals=tuple(np.split(final.weighted, cuts)))
    else:
        final = initial = evaluate(geometry)
        if timing_weights(final) is not None:
            final = initial = evaluate(geometry)
        report = None
    n = len(scans)
    final_scale = shifted(report.clock.value if report and report.clock else None)
    final_primary = calibrated_wave(nominal_primary, final_scale if scans[0].calibration else None,
                                    minutes=scans[0].time_min)
    for entry, fit in zip(scans, final.fits[:n], strict=True):
        if fit.scale <= 0:
            error = ValueError("Нет положительного вклада сверхрешётки. Проверьте период, hkl и положение пика.")
            raise _scan_error(entry, error)
    if dispersion is not None:
        dispersion = dispersion.for_stack(final.fits[0].geometry)
    fitted = [replace(f, dispersion=dispersion) for f in final.fits[:n]]
    if dispersion is not None and dispersion.anomalous:
        # Compare f0 at the *same* geometry and δ, β. Re-project the nuisance
        # scale and background, so a change in total flux alone is not a gain.
        reference = replace(dispersion, anomalous=False)
        stack = fitted[0].geometry
        cells = layer_reflections(stack, phases, model.hkl)
        for i, item in enumerate(prepared):
            check_cancelled()
            try:
                ordinary = scan_profile(item, stack, cells, reference, final_primary, final_scale)
            except _NoReflection:
                # An anomalous reflection can be extinct for ordinary scattering.
                continue
            if ordinary.scale > 0:
                fitted[i] = replace(fitted[i], ordinary_curve=ordinary.calculated, ordinary_rwp=ordinary.rwp)
    primary = fitted[0]
    if not joint:
        return replace(primary, refinement=report, joint_rwp=final.rwp)
    details = tuple(ScanComparison(entry.name, fit, start.calculated, start.rwp)
                    for entry, fit, start in zip(scans, fitted, initial.fits[:n], strict=True))
    reflections = []
    for profile, fit, start in zip(xrr_profiles, final.fits[n:], initial.fits[n:], strict=True):
        if fit.scale <= 0:
            raise ValueError(tr("В скане XRR {0} не найден положительный вклад отражения.").format(profile.data.name))
        data = replace(profile.data, calibration=final_scale) if profile.data.calibration else profile.data
        wave = calibrated_wave(profile.raw_wavelength, data.calibration, minutes=data.time_min)
        reflections.append(XrrComparison(data, fit, wave, profile.sigma,
                                         start.calculated, start.rwp, profile.raw_wavelength))
    return replace(primary, refinement=report, scans=details, xrr=tuple(reflections), joint_rwp=final.rwp)


def _correlated_profiles(fits, observed, weights, covariance):
    """Re-fit all scale and background coefficients in the joint noise model."""
    designs, bounds, peaks = [], [], []
    for f in fits:
        gi = isinstance(f, EpitaxialFit)
        signal = sum(w.coherent for w in f.waves) if gi else f.reflectivity
        peaks.append(signal.max())
        columns = [signal / peaks[-1], np.ones_like(signal)]
        if gi:
            columns.append((f.angle - f.angle.mean()) / np.ptp(f.angle))
        designs.append(np.column_stack(columns))
        bounds.append([0., -np.inf, -np.inf] if gi else [0., 0.])
    coefficients = covariance.project(designs, observed, bounds)
    projected = []
    col = start = 0
    for f, design, peak in zip(fits, designs, peaks, strict=True):
        beta = coefficients[col:col+design.shape[1]]
        col += len(beta)
        weight = weights[start:start+len(design)]
        start += len(design)
        calc = design @ beta
        scale = beta[0] / peak
        rwp = np.linalg.norm(weight * (calc - f.observed)) / np.linalg.norm(weight * f.observed)
        timing = scale * np.linalg.norm(f.clock_response, axis=0) if f.timing_sigma is not None else None
        if isinstance(f, EpitaxialFit):
            emission = np.array([w.coherent * scale for w in f.waves]) if len(f.waves) == 2 else None
            f = replace(f, background=design[:, 1:] @ beta[1:], emission=emission,
                        independent=scale * sum(w.independent for w in f.waves))
        else:
            f = replace(f, background=float(beta[1]))
        projected.append(replace(f, scale=scale, calculated=calc, rwp=rwp, timing_sigma=timing))
    return projected


def _scan_error(entry, error):
    if entry.name:
        return ValueError(f"{entry.name} · α {entry.incidence_deg:g}° · {tr(str(error))}")
    return ValueError(str(error))


def _project_profile(x, y, weight, waves, geometry, model, zero, fwhm, eta, ratio):
    signal = sum(w.coherent for w in waves)
    peak = signal.max()
    if not np.isfinite(peak) or peak < 1e-20:
        raise _NoReflection("Нет сигнала сверхрешётки. Проверьте угол, hkl, σ∥ и диапазон 2θ.")
    design = np.column_stack((signal / peak, np.ones_like(x), (x - x.mean()) / np.ptp(x)))
    coeff, _, rank, _ = np.linalg.lstsq(design * weight[:, None], y * weight, rcond=1e-10)
    if rank < 3 or coeff[0] <= 0:
        coeff[0] = 0
        coeff[1:] = np.linalg.lstsq(design[:, 1:] * weight[:, None], y * weight, rcond=None)[0]
    calc = design @ coeff
    scale = coeff[0] / peak
    background = design[:, 1:] @ coeff[1:]
    independent = sum(w.independent for w in waves) * scale
    rwp = np.linalg.norm(weight * (calc - y)) / np.linalg.norm(weight * y)
    emission = np.array([w.coherent * scale for w in waves]) if len(waves) == 2 else None
    # Both doublet components see the same timestamp error, so sum the signed responses first.
    responses = [w.clock_response for w in waves if w.clock_response is not None]
    timing = scale * np.linalg.norm(sum(responses), axis=0) if responses else None
    return EpitaxialFit(x, y, calc, background, independent, scale, rwp, geometry, model, waves,
                        emission, zero, fwhm, eta, ratio if emission is not None else 0,
                        timing_sigma=timing, effective_sigma=1 / weight if timing is not None else None)


def satellite_positions(x, order):
    """Direct-branch predictions. A finite layer form factor can extinguish an order."""
    # The normal wavevector can turn over at a 90° exit. Walk crossings in detector order.
    left, right = order[:-1], order[1:]
    rising = right > left
    first = np.where(rising, np.ceil(left), np.floor(left)).astype(int)
    stop = np.where(rising, np.ceil(right), np.floor(right)).astype(int)
    for j in np.flatnonzero(first != stop):
        for m in range(first[j], stop[j], 1 if rising[j] else -1):
            yield m, x[j] + (x[j + 1] - x[j]) * (m - left[j]) / (right[j] - left[j])
    if order[-1] == round(order[-1]):
        yield round(order[-1]), x[-1]


def epitaxy_rows(result, phases, poisson):
    stack, model = result.geometry, result.model
    yield ("geometry", "GIXRD_epitaxy_001", "incidence_deg", stack.incidence_deg,
           "period_nm", result.period_nm, "repeats", model.repeats, "h", model.hkl[0], "k", model.hkl[1],
           "l", model.hkl[2], "sigma_parallel_A-1", model.sigma_parallel, "interference", stack.interference,
           "substrate_critical_deg", stack.substrate_critical_deg, "substrate_mu_cm-1", stack.substrate_mu_cm,
           "substrate_roughness_nm", stack.substrate_roughness_nm)
    yield ("zero_deg", result.zero, "FWHM_deg", result.fwhm, "eta", result.eta, "scale", result.scale,
           "Rwp", result.rwp, "weights", "1/max(I,1)" if poisson else "uniform", "I2/I1", result.ratio)
    reference = result.waves[0].wavelength
    yield ("layer_top_down", "phase", "thickness_nm", "critical_deg", "mu_cm-1", "density_e_A-3",
           "top_roughness_nm", "strain_pct")
    for j, layer in enumerate(stack.layers, 1):
        yield (j, csv_text(phases[layer.phase].label), layer.thickness_nm, layer.critical_deg,
               layer.mu_cm, electron_density(layer.critical_deg, reference), layer.roughness_nm, layer.strain_pct)
    yield ()
    if result.refinement:
        yield from refinement_rows(result.refinement)
        yield ()
    if result.scans:
        yield ("scan_count", len(result.scans))
        yield ("scan", "incidence_deg", "points", "initial_Rwp", "refined_Rwp", "scale",
               "background_first", "background_last")
        for entry in result.scans:
            fit = entry.fit
            yield (csv_text(entry.name), fit.geometry.incidence_deg, len(fit.angle), entry.initial_rwp,
                   fit.rwp, fit.scale, fit.background[0], fit.background[-1])
        for entry in result.scans:
            yield ()
            yield ("scan", csv_text(entry.name), "incidence_deg", entry.fit.geometry.incidence_deg)
            yield from _profile_rows(entry.fit, entry.initial_curve)
    else:
        yield from _profile_rows(result, result.refinement.initial_curve if result.refinement else None)
    if result.xrr:
        yield ()
        yield ("xrr_count", len(result.xrr))
        yield ("XRR", "wavelength_A", "input_axis", "error_model", "FWHM_alpha_deg", "footprint_alpha_deg",
               "points", "initial_Rwp", "refined_Rwp", "scale", "background")
        for entry in result.xrr:
            data, fit = entry.data, entry.fit
            errors = "supplied_1sigma" if data.uncertainty is not None else "relative_floor" if data.normalized else "counting"
            yield (csv_text(data.name), entry.wavelength, data.axis, errors, data.resolution_deg, data.footprint_deg,
                   len(fit.angle), entry.initial_rwp, fit.rwp, fit.scale, fit.background)
        for entry in result.xrr:
            fit = entry.fit
            yield ()
            yield ("XRR", csv_text(entry.data.name))
            extra = {}
            wave = entry.wavelength
            if fit.trace is not None:
                extra = {"time_min": fit.trace.minutes, "energy_eV": fit.trace.energy,
                         "energy_1sigma_eV": fit.trace.sigma}
                extra.update(_exposure_columns(fit.trace, fit))
                if _has_clock(entry.data.calibration):
                    extra["corrected_time_min"] = fit.trace.minutes + entry.data.calibration.clock.offset_s / 60
                wave = xray_wavelength(fit.trace.energy / 1000)
            yield ("alpha_deg", "qz_A-1", "observed", "sigma", "calculated", "initial_calculated", "obs_minus_calc",
                   "instrument_reflectivity", *extra)
            qz = 4 * np.pi * np.sin(np.deg2rad(fit.angle)) / wave
            yield from zip(fit.angle, qz, fit.observed, entry.sigma, fit.calculated, entry.initial_curve, fit.difference,
                           fit.reflectivity, *extra.values(), strict=True)
    if result.dispersion is not None:
        yield ()
        dispersion = result.dispersion
        yield ("dispersion", "Henke+CSV" if dispersion.curves else "Henke", "reference_wavelength_A", reference,
               "substrate_formula", csv_text(result.dispersion.substrate_formula))
        yield ("shift_layer", "element", "edge_shift_eV", "convention")
        for i, layer in enumerate(stack.layers, 1):
            if layer.edge_symbol:
                yield (i, layer.edge_symbol, layer.edge_shift_ev, "f(E-dE)")
        profiles = [(s.name, s.fit) for s in result.scans] or [("", result)]
        lines = []
        for name, fit in profiles:
            for k, component in enumerate(fit.waves, 1):
                lines.append(("GIXRD", csv_text(name), k, fit.raw_waves[k-1], component.wavelength, fit))
        for entry in result.xrr:
            lines.append(("XRR", csv_text(entry.data.name), 1, entry.raw_wavelength, entry.wavelength, entry.data))
        cal = next((data.calibration for *_, data in lines if data.calibration), None)
        if cal:
            yield from _calibration_rows(cal, result.refinement)
            corrected_time = ("corrected_time_min",) if _has_clock(cal) else ()
            yield ("calibration", "scan_name", "component", "raw_energy_eV", "corrected_energy_eV", "applied",
                   "time_min", "offset_eV", "offset_1sigma_eV", *corrected_time)
            for kind, name, k, raw, wave, data in lines:
                energy = line_energy(raw)
                offset, sigma = cal.correction(energy, data.time_min) if data.calibration else (0., 0.)
                corrected = data.time_min + cal.clock.offset_s / 60 if corrected_time and data.calibration else ""
                yield (kind, name, k, energy, line_energy(wave), int(bool(data.calibration)), data.time_min,
                       offset, sigma, *((corrected,) if corrected_time else ()))
        yield ("spectrum", "scan_name", "component", "nominal_energy_eV", "energy_FWHM_eV", "distribution")
        for kind, name, k, raw, wave, data in lines:
            width = data.energy_fwhm_ev
            yield (kind, name, k, line_energy(wave), width, "Gaussian" if width else "mono")
        wavelengths = {w.wavelength for entry in result.scans for w in entry.fit.waves}
        wavelengths.update(w.wavelength for w in result.waves)
        yield ("GIXRD_atomic_factor", "f0+f_prime+i*f_double_prime" if dispersion.anomalous else "f0")
        yield ("layer", "wavelength_A", "energy_eV", "Re_F_hkl", "Im_F_hkl", "abs_F_hkl_squared",
               "phase_deg", "abs_F0_hkl_squared")
        cells = layer_reflections(stack, phases, model.hkl)
        for wave in sorted(wavelengths):
            for j, cell in enumerate(cells, 1):
                correction = dispersion.corrections(wave, j-1) if dispersion.anomalous else None
                f = cell.amplitude(correction)
                yield (j, wave, line_energy(wave), f.real, f.imag, abs(f)**2,
                       np.angle(f, deg=True) if abs(f) > 1e-12 else "", abs(cell.ordinary)**2)
        wavelengths.update(entry.wavelength for entry in result.xrr)
        yield ("element", "wavelength_A", "energy_eV", "f_prime", "f_double_prime", "source", "medium")
        for wave in sorted(wavelengths):
            energy = line_energy(wave)
            for i, composition in enumerate(dispersion.compositions):
                for symbol, _ in composition:
                    f = dispersion.corrections(wave, i)[symbol]
                    yield (symbol, wave, energy, f.real, f.imag, csv_text(dispersion.source(symbol, energy, i)),
                           i + 1 if i < len(stack.layers) else "substrate")
        yield ("optical_medium", "wavelength_A", "energy_keV", "delta", "beta", "mu_cm-1")
        for wave in sorted(wavelengths):
            for j, index in enumerate(_index_offsets(stack, wave, reference, result.dispersion)):
                yield (j + 1 if j < len(stack.layers) else "substrate", wave, line_energy(wave) / 1000,
                       -index.real, index.imag, 4 * np.pi * index.imag / (wave * 1e-8))


def _has_clock(cal):
    return isinstance(cal, MultiPointCalibration) and (cal.clock.refine or cal.clock.offset_s or cal.clock.rho)


def _calibration_rows(cal, report):
    if isinstance(cal, EnergyCalibration):
        yield ("energy_reference", "measured_eV", "reference_eV", "measured_1sigma_eV", "reference_1sigma_eV",
               "offset_eV", "offset_1sigma_eV", "source")
        yield (csv_text(cal.name), cal.measured_ev, cal.reference_ev, cal.measured_sigma_ev,
               cal.reference_sigma_ev, cal.offset, cal.sigma, csv_text(cal.source))
        return
    yield ("energy_scale", csv_text(cal.name), "source", csv_text(cal.source), "chi2", cal.chi2,
           "dof", len(cal.points)-len(cal.terms), "drift_eV_per_min", cal.rate, "quadratic_per_eV", cal.curvature,
           "drift_quadratic_eV_per_min2", cal.time_curvature)
    yield ("center_eV", cal.center, "half_range_eV", cal.span, "center_min", cal.epoch, "half_range_min", cal.duration)
    if _has_clock(cal):
        clock = cal.clock
        estimate = report.clock if report else None
        yield ("clock_offset_s", clock.offset_s, "clock_1sigma_s", estimate.stderr if estimate else "",
               "clock_status", estimate.status if estimate else "fixed", "timestamp_correlation", clock.rho,
               "correlation_scope", "scan" if clock.per_scan else "series", "time_rule", "recorded + offset",
               "correlation_model", "exponential" if clock.correlation_time_s else "constant",
               "correlation_time_s", clock.correlation_time_s)
    yield (*POINT_COLUMNS, "residual_eV")
    for point, residual in zip(cal.points, cal.residuals, strict=True):
        yield (*point_values(point), residual)
    yield ("coefficient", "value_eV", "1sigma_eV")
    for name, value, variance in zip(cal.terms, cal.coefficients, cal.covariance.diagonal(), strict=True):
        yield (name, value, np.sqrt(variance))
    yield ("coefficient_covariance_eV2", *cal.terms)
    for name, row in zip(cal.terms, cal.covariance, strict=True):
        yield (name, *row)
    if report and report.estimates[0].sensitivities:
        yield ("layer_top_down", "variable", *(f"sensitivity_{name}_per_eV" for name in cal.terms))
        for e in report.estimates:
            yield (e.variable.target, e.variable.field, *e.sensitivities)


def _exposure_columns(trace, fit, prefix="energy"):
    if not trace.resolved:
        return {}
    columns = {"exposure_s": trace.acquisition.exposure_s,
               "time_1sigma_s": trace.acquisition.time_sigma_s,
               f"{prefix}_scale_1sigma_eV": trace.scale_sigma,
               f"{prefix}_timing_1sigma_eV": trace.clock_sigma}
    if fit.timing_sigma is not None:
        columns.update(signal_timing_1sigma=fit.timing_sigma, effective_1sigma=fit.effective_sigma)
    return columns


def _profile_rows(result, initial_curve):
    extra = {}
    for k, wave in enumerate(result.waves, 1):
        yield ("component", k, "wavelength_A", wave.wavelength, "reflectivity", wave.reflectivity)
        yield ("order", "predicted_two_theta_deg")
        yield from satellite_positions(result.angle, wave.order)
        extra[f"q_parallel_{k}_A-1"] = wave.q_parallel
        extra[f"q_normal_{k}_A-1"] = wave.q_normal
        extra[f"order_{k}"] = wave.order
        extra[f"signal_{k}"] = result.scale * wave.coherent
        if wave.trace is not None:
            extra["time_min"] = wave.trace.minutes
            if _has_clock(result.calibration):
                extra["corrected_time_min"] = wave.trace.minutes + result.calibration.clock.offset_s / 60
            extra[f"energy_{k}_eV"] = wave.trace.energy
            extra[f"energy_{k}_1sigma_eV"] = wave.trace.sigma
            extra.update(_exposure_columns(wave.trace, result, f"energy_{k}"))
    yield ()
    if initial_curve is not None:
        extra["initial_calculated"] = initial_curve
    if result.ordinary_curve is not None:
        yield ("f0_same_geometry_Rwp", result.ordinary_rwp, "anomalous_Rwp", result.rwp)
        extra["f0_same_geometry"] = result.ordinary_curve
    yield ("two_theta_deg", "observed", "calculated", "obs_minus_calc", "background",
           "coherent", "independent_layers", "cross_term", *extra)
    signal = result.calculated - result.background
    yield from zip(result.angle, result.observed, result.calculated, result.difference, result.background,
                   signal, result.independent, signal - result.independent, *extra.values())


def simulated_superlattice(seed=42, *, incidence_deg=2.5, wavelength=CU_KA.alpha1, energy_model=False):
    phases = read_cif(Path(__file__).resolve().parents[1] / "examples/diffraction/Si-SiGe.cif")
    stack = Stack(incidence_deg, (Layer(5, 0.22, 150, 0, 0.25), Layer(4, 0.265, 300, 1, 0.35, 1.8)),
                  0.22, 150, substrate_roughness_nm=0.2)
    model = Superlattice()
    if wavelength == CU_KA.alpha1:
        x = np.linspace(51, 60, 1801)
        doublet = CU_KA
    else:
        # A detector window about the asymmetric (113) reflection of the example lattice.
        center = incidence_deg + np.rad2deg(np.arcsin(3 * wavelength / 5.431 - np.sin(np.deg2rad(incidence_deg))))
        x = np.linspace(center - 4, center + 4, 1401)
        doublet = None
    dispersion = Dispersion.from_stack(stack, phases, "Si") if energy_model else None
    waves = simulate_profile(x, stack, phases, model, wavelength, fwhm=0.045, eta=0.15,
                             wavelength2=doublet.alpha2 if doublet else None, ratio=CU_KA.ratio,
                             primary=CU_KA.alpha1, dispersion=dispersion)
    signal = sum(w.coherent for w in waves)
    y = 35 + (x - x[0]) * 2 + 30000 * signal / signal.max()
    counts = np.random.default_rng(seed).poisson(y).astype(float)
    return Scan(x, counts, wavelength, doublet, stack.incidence_deg), phases, stack, model


def simulated_xrr(seed=45, *, wavelength=CU_KA.alpha1, energy_model=False):
    _, phases, stack, model = simulated_superlattice()
    alpha = np.linspace(0.10, 4.2, 601)
    data = XrrInput("Si-SiGe-XRR", Scan(2 * alpha, np.linspace(1., 0., len(alpha)), wavelength),
                    resolution_deg=0.012, footprint_deg=0.15)
    # Use the same angle resolution as the fit, on the true stack.
    dispersion = Dispersion.from_stack(stack, phases, "Si") if energy_model else None
    signal = XrrProfile(data, CU_KA.alpha1, dispersion=dispersion).reflectivity(stack, model.repeats)
    counts = np.random.default_rng(seed).poisson(1.2e6 * signal + 9).astype(float)
    return replace(data, scan=replace(data.scan, intensity=counts))


def simulated_energy_series():
    primary, phases, stack, model = simulated_superlattice(energy_model=True)
    detector, *_ = simulated_superlattice(43, incidence_deg=0.24, wavelength=1.1, energy_model=True)
    xrr = tuple(replace(simulated_xrr(i, wavelength=wave, energy_model=True), name=f"Si-SiGe-XRR {wave:g} Å")
                for i, wave in ((45, 1.16), (46, 1.10)))
    return primary, phases, stack, model, ScanInput("Si-SiGe-GIXRD", detector, detector.incidence_deg), xrr


def simulated_edge_series():
    """Cu reference plus matched GIXRD and XRR pairs around the Ge K edge."""
    primary, phases, stack, model = simulated_superlattice(energy_model=True)
    detectors, xrr = [], []
    for seed, energy in enumerate((11101., 11105.), 51):
        wave = float(xray_wavelength(energy / 1000))
        scan, *_ = simulated_superlattice(seed, incidence_deg=0.24, wavelength=wave, energy_model=True)
        name = f"Si / SiGe · Ge K · {energy:g} eV"
        detectors.append(ScanInput(name, scan, scan.incidence_deg))
        xrr.append(replace(simulated_xrr(seed + 2, wavelength=wave, energy_model=True), name=name))
    return primary, phases, stack, model, tuple(detectors), tuple(xrr)


def simulated_shift_series(seed=91, *, timed=False, exposure=False, clock_demo=False, decay_demo=False):
    """Two distinct Ge environments, illuminated below, between and above their edges."""
    clock_demo = clock_demo or decay_demo
    exposure = exposure or clock_demo
    timed = timed or exposure
    _, phases, stack, _ = simulated_superlattice()
    alloy = phases[1]
    phases[0] = replace(alloy, label="SiGe · Si0.85Ge0.15",
                        occupancy=np.where(np.array(alloy.symbols) == "Ge", .15, .85),
                        mass=phases[0].mass + (.15 / .35) * (alloy.mass - phases[0].mass))
    stack = replace(stack, layers=(Layer(5, .24, 215, 0, .25, edge_symbol="Ge", edge_shift_ev=-1.35),
                                   replace(stack.layers[1], edge_symbol="Ge", edge_shift_ev=1.75)))
    model = Superlattice(repeats=3)
    dispersion = Dispersion.from_stack(stack, phases, "Si")
    rng = np.random.default_rng(seed)
    flux = 100 if clock_demo else 1

    def diffraction(x, angle, wave, width, doublet=None, trace=None):
        waves = simulate_profile(x, replace(stack, incidence_deg=angle), phases, model, wave,
                                 fwhm=.045, eta=.15, wavelength2=doublet.alpha2 if doublet else None,
                                 primary=CU_KA.alpha1, dispersion=dispersion, energy_fwhm_ev=width,
                                 traces=(trace, None))
        intensity = sum(w.coherent for w in waves)
        y = rng.poisson(flux * (60 + 90000 * intensity / intensity.max())).astype(float)
        return Scan(x, y, wave, doublet, angle)

    primary = diffraction(np.linspace(51, 60, 601), 2.5, CU_KA.alpha1, 0, CU_KA)
    scans, xrr = [], []
    cal = None
    if timed:
        path = Path(__file__).resolve().parents[1] / "examples/diffraction/Ge-time-drift.csv"
        cal = MultiPointCalibration("Ge · simulator", read_points(path), source=path.name, quadratic_drift=True)
    if clock_demo:
        # A high-count experiment with precise standards, a shared clock and independent jitter.
        points = tuple(replace(p, measured_sigma_ev=p.measured_sigma_ev/20, reference_sigma_ev=p.reference_sigma_ev/20)
                       for p in cal.points)
        settings = ClockSettings(0., True, -45., 45., .8 if decay_demo else .6,
                                 correlation_time_s=60. if decay_demo else 0.)
        cal = replace(cal, points=points, source="", clock=settings)
        shared = rng.normal()
        last_time = None

    def readings(energy, timeline, size):
        nonlocal shared, last_time
        # Generate the detector clock and true photon energies independently of the fitted scale.
        if timeline is None:
            return float(xray_wavelength(energy / 1000)), None
        t = timeline.sample(size)
        mid = timeline.midpoint - 20
        delta = energy - 11103.6 - .012 * mid - .001 * mid**2
        raw = 11103 + 2 * delta / (1.015 + np.sqrt(1.015**2 + .032 * delta))
        actual = energy + .012 * (t - 20 - mid) + .001 * ((t - 20)**2 - mid**2)
        if exposure:
            # One random clock displacement per observation. Integrate the true
            # exposure at that displacement, independently of the estimated scale.
            gate = timeline.acquisition(size)
            nodes, _ = np.polynomial.legendre.leggauss(5)
            jitter = rng.normal(0., gate.time_sigma_s)
            if clock_demo:
                common = shared
                if decay_demo:
                    # The simulator visits scans in acquisition order. XRR 1
                    # is stored in reverse. Continue the same clock through gaps.
                    common = np.empty_like(t)
                    for j in np.argsort(t):
                        if last_time is not None:
                            factor = np.exp(-(t[j]-last_time)*60 / settings.correlation_time_s)
                            shared = factor * shared + np.sqrt(1-factor**2) * rng.normal()
                        common[j] = shared
                        last_time = t[j]
                jitter = 24. + np.sqrt(settings.rho) * gate.time_sigma_s * common + np.sqrt(1-settings.rho) * jitter
            elapsed = (jitter + nodes[:, None] * gate.exposure_s / 2) / 60
            energies = actual + (.012 + .002*(t-20)) * elapsed + .001 * elapsed**2
            trace = EnergyTrace(t, actual, np.zeros_like(t), gate, energies[None, :, :])
            return float(xray_wavelength(raw / 1000)), trace
        return float(xray_wavelength(raw / 1000)), EnergyTrace(t, actual, np.zeros_like(t))

    energies = (11101.8, 11104.9) if timed else (11101.8, 11103.1, 11104.9)
    for i, energy in enumerate(energies):
        wave = float(xray_wavelength(energy / 1000))
        name = f"SiGe · Ge K · {energy:.1f} eV"
        clock = Timeline(((1., 8.), (22., 30.))[i]) if timed else None
        if decay_demo and i == 0:
            clock = Timeline(tuple(np.r_[np.linspace(1., 4., 61), np.linspace(5.05, 8., 60)]))
        if exposure:
            clock = replace(clock, exposure_s=2.4, time_sigma_s=1.5 if clock_demo else .35)
        x = np.linspace(36, 40, 121 if exposure else 301)
        reading, trace = readings(energy, clock, len(x))
        scan = diffraction(x, .24, wave, 1.6, trace=trace)
        scans.append(ScanInput(name, replace(scan, wavelength=reading), .24, energy_fwhm_ev=1.6,
                               calibration=cal, timeline=clock))
        clock = Timeline(((19., 9.), (31., 39.))[i]) if timed else None
        if exposure:
            clock = replace(clock, exposure_s=3., time_sigma_s=2. if clock_demo else .4)
        x = np.linspace(.18, 3.4, 121 if exposure else 321)
        reading, trace = readings(energy, clock, len(x))
        data = XrrInput(name, Scan(x, np.linspace(1., 0., len(x)), reading),
                        footprint_deg=.15, energy_fwhm_ev=1.2)
        profile = XrrProfile(data, CU_KA.alpha1, dispersion=dispersion)
        profile.trace = trace
        signal = profile.reflectivity(stack, model.repeats)
        y = rng.poisson(flux * (3e6 * signal + 10)).astype(float)
        xrr.append(replace(data, scan=replace(data.scan, intensity=y), calibration=cal, timeline=clock))
    return primary, phases, stack, model, tuple(scans), tuple(xrr)


def simulated_calibration_series(seed=91):
    """A monochromator reading 0.8 eV low. The independent Cu tube is excluded."""
    primary, phases, stack, model, scans, xrr = simulated_shift_series(seed)
    calibration = EnergyCalibration("Ge · simulator", 11102.3, 11103.1, .04, .03)

    def raw(entry):
        energy = line_energy(entry.scan.wavelength) - .8
        scan = replace(entry.scan, wavelength=float(xray_wavelength(energy / 1000)))
        return replace(entry, scan=scan, name=f"SiGe · Ge K · {energy:.1f} eV", calibration=calibration)

    return primary, phases, stack, model, tuple(map(raw, scans)), tuple(map(raw, xrr))


def simulated_drift_series(seed=91):
    """Three reference lines measured at 0, 20 and 40 min. Cu is independent."""
    primary, phases, stack, model, scans, xrr = simulated_shift_series(seed)
    path = Path(__file__).resolve().parents[1] / "examples/diffraction/Ge-drift.csv"
    cal = MultiPointCalibration("Ge · simulator", read_points(path), source=path.name)

    def raw(entry, minutes):
        # Invert the simulator's scale independently of the fitted coefficients.
        delta = line_energy(entry.scan.wavelength) - 11103.6 - .012 * (minutes - 20)
        energy = 11103 + 2 * delta / (1.015 + np.sqrt(1.015**2 + .032 * delta))
        scan = replace(entry.scan, wavelength=float(xray_wavelength(energy / 1000)))
        return replace(entry, scan=scan, name=f"SiGe · Ge K · {energy:.4f} eV", calibration=cal, time_min=minutes)

    return (primary, phases, stack, model, tuple(map(raw, scans, (4., 16., 28.))),
            tuple(map(raw, xrr, (10., 22., 36.))))
