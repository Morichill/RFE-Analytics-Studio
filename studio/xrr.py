"""Specular XRR profiles and the per-scan scale/background projection."""
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.optimize import nnls
from scipy.signal import fftconvolve

from .diffraction_io import MAX_BYTES, Scan, _text, load_scan
from .energy_calibration import EnergyScale, EnergyTrace, Timeline, calibrated_wave
from .gixrd_optics import _fields, _photon_optics
from .xray_dispersion import energy_nodes, photon_batches


AXES = ("two_theta", "theta", "qz")


@dataclass(frozen=True)
class XrrInput:
    name: str
    scan: Scan
    uncertainty: np.ndarray | None = None
    axis: str = "two_theta"
    normalized: bool = False
    resolution_deg: float = 0.0  # FWHM in incidence angle
    footprint_deg: float = 0.0   # incidence angle where the beam first fits on the sample
    wavelength: float | None = None  # optional override of file metadata
    energy_fwhm_ev: float = 0.
    calibration: EnergyScale | None = None
    time_min: float | None = None
    timeline: Timeline | None = None

    def __post_init__(self):
        if self.timeline is not None:
            object.__setattr__(self, "time_min", self.timeline.midpoint)

    def effective_wavelength(self, reference):
        return self.wavelength or self.scan.wavelength or reference

    def coordinates(self, wavelength):
        x = self.scan.angle
        if self.axis == "theta":
            alpha = x
        elif self.axis == "two_theta":
            alpha = x / 2
        elif self.axis == "qz" and np.all(x < 4 * np.pi / wavelength):
            alpha = np.rad2deg(np.arcsin(x * wavelength / (4 * np.pi)))
        else:
            raise ValueError("Проверьте координату XRR и длину волны.")
        if not np.all((alpha > 0) & (alpha < 90)):
            raise ValueError("Проверьте диапазон XRR. Нужен угол падения между 0 и 90°.")
        return alpha

    def sigma(self):
        y = self.scan.intensity
        if len(y) < 20 or np.ptp(y) <= 0 or y.min() < 0:
            raise ValueError("Для XRR нужно не менее 20 точек с неотрицательным переменным сигналом.")
        if self.uncertainty is not None:
            sigma = np.asarray(self.uncertainty, dtype=float)
            if sigma.shape != y.shape or not np.all(np.isfinite(sigma) & (sigma > 0)):
                raise ValueError("В третьем столбце XRR нужны положительные конечные 1σ.")
            return sigma
        if self.normalized:
            # Approximate reflectivity error for a two-column export without error bars.
            return np.hypot(0.03 * y, 1e-6)
        return np.sqrt(np.maximum(y, 1))


@dataclass(frozen=True)
class XrrFit:
    angle: np.ndarray
    observed: np.ndarray
    calculated: np.ndarray
    reflectivity: np.ndarray
    scale: float
    background: float
    rwp: float
    trace: EnergyTrace | None = None
    timing_sigma: np.ndarray | None = None
    effective_sigma: np.ndarray | None = None
    clock_response: np.ndarray | None = None

    @property
    def difference(self):
        return self.observed - self.calculated


@dataclass(frozen=True)
class XrrComparison:
    data: XrrInput
    fit: XrrFit
    wavelength: float
    sigma: np.ndarray
    initial_curve: np.ndarray
    initial_rwp: float
    raw_wavelength: float | None = None


def load_xrr(path):
    path = Path(path)
    if path.suffix.lower() in (".xml", ".xrdml", ".brml", ".raw", ".uxd"):
        return XrrInput(path.name, load_scan(path))
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("Скан превышает 64 МиБ.")
    scan, sigma = _text(path.read_bytes(), False, xrr=True)
    return XrrInput(path.name, scan, sigma)


class XrrProfile:
    def __init__(self, data, primary, max_depth_nm=None, dispersion=None, *, nominal_primary=None, perturbation=0.):
        self.data = data
        self.primary = primary
        nominal = data.effective_wavelength(nominal_primary if nominal_primary is not None else primary)
        self.raw_wavelength = nominal
        self.wavelength = calibrated_wave(nominal, data.calibration, perturbation, minutes=data.time_min)
        if not 0 < self.wavelength <= 10:
            raise ValueError("Проверьте длину волны в ангстремах.")
        self.dispersion = dispersion
        if dispersion is not None:
            dispersion.ratios(self.wavelength, primary)
        # Qz files encode angles using the originally assigned energy.
        self.alpha = data.coordinates(nominal)
        minutes = data.timeline.acquisition(len(self.alpha)) if data.timeline is not None else None
        self.trace = EnergyTrace.for_line(nominal, data.calibration, minutes, perturbation)
        self.sigma = data.sigma()
        self.weight = 1 / self.sigma
        if not (0 <= data.resolution_deg <= 1 and 0 <= data.footprint_deg <= 10):
            raise ValueError("Проверьте ширину разрешения и угол полного освещения в XRR.")
        self.resolution = self._grid(max_depth_nm) if data.resolution_deg and max_depth_nm is not None else None

    def _grid(self, depth_nm):
        sigma = self.data.resolution_deg / np.sqrt(8 * np.log(2))
        fringe_step = np.rad2deg(self.wavelength / (20 * depth_nm)) / 10
        step = min(fringe_step, sigma / 4)
        first = max(1e-7, self.alpha[0] - 5 * sigma)
        last = min(90 - 1e-7, self.alpha[-1] + 5 * sigma)
        if not step > (last - first) / 200_000:
            raise ValueError("Слишком плотная сетка XRR. Сократите диапазон или задайте измеренное разрешение.")
        angles = np.linspace(first, last, int(np.ceil((last - first) / step)) + 1)
        dx = angles[1] - angles[0]
        half = min(int(np.ceil(5 * sigma / dx)), len(angles))
        kernel = np.exp(-0.5 * (np.arange(-half, half + 1) * dx / sigma)**2)
        kernel /= kernel.sum()
        # Near zero incidence, normalize by the part of the resolution function in range.
        return angles, kernel, fftconvolve(np.ones_like(angles), kernel, mode="same")

    def reflectivity(self, stack, repeats, *, dispersion=None, cancel=None):
        return self._response(stack, repeats, dispersion, cancel)[0]

    def _response(self, stack, repeats, dispersion, cancel):
        if not stack.interference:
            raise ValueError("Для XRR включите многократные отражения в настройках слоёв.")
        layers = stack.repeated(repeats)
        resolution = self.resolution
        if resolution is None and self.data.resolution_deg:
            resolution = self._grid(sum(layer.thickness_nm for layer in layers))
        angles = resolution[0] if resolution else self.alpha
        optics = dispersion if dispersion is not None else self.dispersion
        if optics is not None:
            optics = optics.for_stack(stack)
        footprint = 1.
        if self.data.footprint_deg:
            footprint = np.minimum(1, np.sin(np.deg2rad(angles)) / np.sin(np.deg2rad(self.data.footprint_deg)))

        def instrument(values):
            values *= footprint
            if resolution:
                _, kernel, norm = resolution
                blurred = np.maximum(0, fftconvolve(values, kernel, mode="same") / norm)
                return np.interp(self.alpha, angles, blurred)
            return values

        # Qz files specify the nominal angle. All photons see that same angle.
        nodes = (self.trace.photon_weights(self.data.energy_fwhm_ev, optics) if self.trace is not None
                 else ((w, p, None) for w, p in energy_nodes(self.wavelength, self.data.energy_fwhm_ev, optics)))
        signal = np.zeros_like(self.alpha if self.trace is not None else angles, dtype=float)
        response = None
        for waves, batch in photon_batches(nodes, len(angles), len(layers), cancel):
            offsets, _ = _photon_optics(stack, waves, self.primary, optics)
            k0 = 20 * np.pi / waves[:, None]
            block = 200_000 // (len(layers) * len(waves))
            raw = np.empty((len(waves), len(angles)))
            for start in range(0, len(angles), block):
                part = slice(start, start + block)
                fields = _fields(stack, angles[part], offsets, k0, repeats)
                raw[:, part] = abs(fields.reflection)**2
            for values, (_, weight, clock) in zip(raw, batch, strict=True):
                part = instrument(values) if self.trace is not None else values
                signal += weight * part
                if clock is not None:
                    if response is None:
                        response = np.zeros_like(clock)
                    response += clock * part
        signal = np.maximum(0, signal) if self.trace is not None else instrument(signal)
        return signal, response

    def fit(self, stack, repeats, *, dispersion=None, cancel=None):
        reflectivity, response = self._response(stack, repeats, dispersion, cancel)
        y = self.data.scan.intensity
        peak = reflectivity.max()
        if not np.isfinite(peak) or peak <= 1e-20:
            raise ValueError("Нет сигнала XRR. Проверьте оптические параметры и диапазон углов.")
        design = np.column_stack((reflectivity / peak, np.ones_like(y)))
        scale, background = nnls(design * self.weight[:, None], y * self.weight)[0]
        calc = design @ [scale, background]
        rwp = np.linalg.norm((calc - y) * self.weight) / np.linalg.norm(y * self.weight)
        return XrrFit(self.alpha, y, calc, reflectivity, float(scale / peak), float(background), float(rwp), self.trace,
                      np.linalg.norm(response, axis=0) * (scale / peak) if response is not None else None,
                      1 / self.weight if response is not None else None, response)
