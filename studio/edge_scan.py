"""Sample a single reflection through an absorption edge without re-running the fit."""
from dataclasses import dataclass

import numpy as np
from periodictable import elements
from periodictable.xsf import xray_wavelength

from .energy_calibration import EnergyTrace, calibrated_wave
from .file_io import csv_text
from .gixrd_optics import index_offset
from .xray_dispersion import MAX_EV, MIN_EV, line_energy


@dataclass(frozen=True)
class ScanLine:
    label: str
    wavelength: float
    name: str
    energy_fwhm_ev: float = 0.
    offset_ev: float = 0.
    sigma_ev: float = 0.
    time_min: float | None = None
    drift_band: tuple[float, float] | None = None

    @property
    def energy(self):
        return line_energy(self.wavelength)


def series_lines(scans, xrr, wavelength, wavelength2):
    """Use exactly the same primary, detector and doublet choices as the solver."""
    def line(label, wave, scan):
        cal = scan.calibration
        offset, sigma = cal.correction(line_energy(wave), scan.time_min) if cal else (0., 0.)
        band = None
        if scan.timeline and getattr(cal, "drift", False):
            trace = EnergyTrace.for_line(wave, cal, scan.timeline.acquisition(len(scan.scan.angle)))
            band = (float(trace.energy.min()), float(trace.energy.max()))
        return ScanLine(label, calibrated_wave(wave, cal, minutes=scan.time_min), scan.name, scan.energy_fwhm_ev,
                        offset, sigma, scan.time_min, band)

    for i, scan in enumerate(scans, 1):
        a, b = (wavelength, wavelength2) if i == 1 else scan.emission(wavelength)[:2]
        yield line(f"GIXRD {i}" + (" · λ₁" if b else ""), a, scan)
        if b:
            yield line(f"GIXRD {i} · λ₂", b, scan)
    for i, scan in enumerate(xrr, 1):
        yield line(f"XRR {i}", scan.effective_wavelength(wavelength), scan)


def _table(symbol):
    data = elements.symbol(symbol).xray.sftable
    if data is None:
        raise ValueError("Нет табличных факторов для состава при заданной энергии.")
    return data[0] * 1000, data[2]


def sharp_jumps(symbol):
    """Midpoints of closely sampled upward steps, not absolute edge calibrations."""
    energy, f2 = _table(symbol)
    steps = ((energy[:-1] >= MIN_EV) & (energy[1:] <= MAX_EV) & (np.diff(energy) <= .3)
             & (f2[1:] > 1.1 * f2[:-1]))
    return .5 * (energy[:-1][steps] + energy[1:][steps])


def nearest_jump(symbols, lines):
    energies = np.array([line.energy for line in lines])
    distances = ((float(np.min(abs(energies - edge))), symbol, float(edge))
                 for symbol in symbols for edge in sharp_jumps(symbol))
    return min(distances, default=None)


def _grid(symbols, dispersion, lines, center, half_width, layer):
    lo, hi = max(center - half_width, MIN_EV), min(center + half_width, MAX_EV)
    if not (np.isfinite(center) and np.isfinite(half_width) and hi > lo):
        raise ValueError("Проверьте диапазон энергий.")
    # Include the exact sampling of every sharp edge and every measurement
    # even if a wide plot has a much coarser uniform grid.
    points = [np.linspace(lo, hi, 1201), [center], [line.energy for line in lines]]
    for symbol in symbols:
        shift = dispersion.shift(symbol, layer)
        hi = min(hi, MAX_EV + shift)
        points.append(_table(symbol)[0] + shift)
        for key in (None, layer):
            curve = dispersion.curve(symbol, key)
            if curve is not None:
                points.append(curve.energy + shift)
    if hi <= lo:
        raise ValueError("Проверьте диапазон энергий.")
    grid = np.unique(np.concatenate(points))
    return grid[(grid >= lo) & (grid <= hi)]


@dataclass(frozen=True)
class EdgeSpectrum:
    energy: np.ndarray
    correction: np.ndarray
    amplitude: np.ndarray
    opposite: np.ndarray
    index: np.ndarray

    @property
    def mu(self):
        return 4 * np.pi * self.index.imag / (xray_wavelength(self.energy / 1000) * 1e-8)

    @property
    def intensity(self):
        return np.abs(self.amplitude)**2

    def rows(self, dispersion, symbol, layer, hkl, cell, lines):
        yield ("energy_eV", "wavelength_A", "element", "f_prime", "f_double_prime", "source",
               "layer", "h", "k", "l", "Re_F", "Im_F", "abs_F_squared", "phase_deg",
               "abs_F0_squared", "abs_F_minus_hkl_squared", "delta", "beta", "mu_cm-1",
               "edge_shift_eV", "lookup_energy_eV", "line_FWHM_eV", "energy_offset_eV", "offset_1sigma_eV",
               "time_min", "scan_energy_min_eV", "scan_energy_max_eV", "scan_lines")
        shift = dispersion.shift(symbol, layer - 1)
        markers = {}
        for line in lines:
            markers.setdefault(line.energy, []).append(line)
        for e, f, amp, opposite, n, mu in zip(self.energy, self.correction, self.amplitude, self.opposite,
                                             self.index, self.mu, strict=True):
            yield (e, xray_wavelength(e / 1000), symbol, f.real, f.imag, csv_text(dispersion.source(symbol, e, layer-1)),
                   layer, *hkl, amp.real, amp.imag, abs(amp)**2, np.angle(amp, deg=True) if abs(amp) > 1e-12 else "",
                   abs(cell.ordinary)**2, abs(opposite)**2, -n.real, n.imag, mu, shift, e - shift,
                   ", ".join(str(x.energy_fwhm_ev) for x in markers.get(e, ())),
                   ", ".join(str(x.offset_ev) for x in markers.get(e, ())),
                   ", ".join(str(x.sigma_ev) for x in markers.get(e, ())),
                   ", ".join("" if x.time_min is None else str(x.time_min) for x in markers.get(e, ())),
                   ", ".join(str(x.drift_band[0]) if x.drift_band else "" for x in markers.get(e, ())),
                   ", ".join(str(x.drift_band[1]) if x.drift_band else "" for x in markers.get(e, ())),
                   ", ".join(x.label for x in markers.get(e, ())))


def edge_spectrum(cell, dispersion, symbol, lines, center, half_width, geometry, layer):
    """Both Friedel mates use +i f″. Only the fractional-position phases reverse."""
    symbols = {symbol, *(s for s, _ in cell.sites)}
    grid = _grid(symbols, dispersion, lines, center, half_width, layer)
    corrections = {s: dispersion.spectrum(s, grid, layer) for s in symbols}
    amplitude = cell.amplitude(corrections)
    opposite = cell.ordinary.conjugate() + sum(sites.conjugate() * corrections[s] for s, sites in cell.sites)
    reference = lines[0].wavelength
    base = dispersion.factors(reference)[layer]
    if min(base) <= 0:
        raise ValueError("Выберите опорную длину волны с положительными табличными f₁ и f₂.")
    mean = dispersion.forward(layer, corrections)
    ratios = (mean.real / base[0], mean.imag / base[1])
    medium = geometry.layers[layer]
    index = index_offset(medium.critical_deg, medium.mu_cm, xray_wavelength(grid / 1000), reference, ratios)
    return EdgeSpectrum(grid, corrections[symbol], amplitude, opposite, index)
