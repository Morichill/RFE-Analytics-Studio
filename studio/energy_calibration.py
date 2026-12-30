"""An external energy reference shared by selected scans of a single series."""
import csv
from dataclasses import dataclass
from math import hypot, isfinite
from pathlib import Path

import numpy as np
from periodictable.xsf import xray_wavelength
from scipy.signal import savgol_filter

from .xray_dispersion import MAX_EV, MIN_EV, line_energy


@dataclass(frozen=True)
class EnergyCalibration:
    name: str
    measured_ev: float
    reference_ev: float
    measured_sigma_ev: float
    reference_sigma_ev: float
    source: str = ""

    def __post_init__(self):
        if not self.name.strip() or not all(MIN_EV <= x <= MAX_EV for x in (self.measured_ev, self.reference_ev)):
            raise ValueError("Укажите эталон и две энергии в диапазоне модели.")
        if not all(isfinite(x) and x >= 0 for x in (self.measured_sigma_ev, self.reference_sigma_ev)):
            raise ValueError("Погрешности энергий должны быть конечными и неотрицательными.")

    @property
    def offset(self):
        return self.reference_ev - self.measured_ev

    @property
    def sigma(self):
        return hypot(self.measured_sigma_ev, self.reference_sigma_ev)


def calibrated_wave(wave, calibration, perturbation=0.):
    """The photon energy changes, unlike a chemical shift of the atomic table."""
    if calibration is None or wave is None:
        return wave
    energy = line_energy(wave) + calibration.offset + perturbation
    if not MIN_EV <= energy <= MAX_EV:
        raise ValueError("После калибровки энергия выходит за пределы модели. Проверьте эталон и выбранные сканы.")
    return float(xray_wavelength(energy / 1000))


def read_reference(path):
    """Read an increasing energy scan of absorption, never raw transmission."""
    path = Path(path)
    if path.stat().st_size > 8 * 1024**2:
        raise ValueError("Спектр эталона превышает 8 МиБ.")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        first = stream.readline()
        sep = ";" if ";" in first else ","
        header = [part.strip().lower() for part in first.split(sep)]
        if len(header) != 2 or header[0] not in ("energy_ev", "energy_kev") or header[1] not in ("mu", "absorption"):
            raise ValueError("Нужны столбцы energy_eV,mu или energy_keV,mu.")
        try:
            rows = [(float(e.replace(",", ".")), float(y.replace(",", ".")))
                    for e, y in csv.reader(stream, delimiter=sep, strict=True)]
        except (ValueError, csv.Error) as exc:
            raise ValueError("Проверьте числовые столбцы энергии и поглощения.") from exc
    if len(rows) < 9 or not np.isfinite(rows).all():
        raise ValueError("В спектре эталона нужны хотя бы 9 точек с конечными значениями.")
    energy, mu = np.array(rows).T
    if header[0] == "energy_kev":
        energy *= 1000
    if np.any(np.diff(energy) <= 0) or energy[0] < MIN_EV or energy[-1] > MAX_EV:
        raise ValueError("Энергии эталона должны возрастать и оставаться в диапазоне модели.")
    return energy, mu


def locate_edge(energy, mu, low, high):
    """Suggest the strongest rising inflection within the operator's window."""
    keep = (energy >= low) & (energy <= high)
    x, y = energy[keep], mu[keep]
    if len(x) < 9 or np.ptp(y) == 0:
        raise ValueError("Выделите участок роста поглощения минимум из 9 точек.")
    # Sample on a uniform grid before applying a five-point derivative.
    grid = np.linspace(x[0], x[-1], len(x))
    slope = savgol_filter(np.interp(grid, x, y), 5, 2, deriv=1, delta=grid[1] - grid[0])
    i = int(np.argmax(slope))
    if not 2 <= i < len(grid) - 2 or slope[i] <= 0 or np.ptp(slope) < 1e-8 * slope[i]:
        raise ValueError("Внутри окна не найден максимум производной. Измените границы.")
    a, b, c = slope[i-1:i+2]
    fraction = .5 * (a - c) / (a - 2 * b + c)
    return float(grid[i] + fraction * (grid[1] - grid[0]))
