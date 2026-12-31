"""An external energy reference shared by selected scans of a single series."""
import csv
from dataclasses import dataclass, field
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

    @property
    def covariance(self):
        return np.array([[self.sigma**2]])

    def correction(self, energy, minutes=None, perturbation=0.):
        return self.offset + perturbation, self.sigma


@dataclass(frozen=True)
class ReferencePoint:
    measured_ev: float
    reference_ev: float
    measured_sigma_ev: float
    reference_sigma_ev: float
    minutes: float

    def __post_init__(self):
        if not all(MIN_EV <= x <= MAX_EV for x in (self.measured_ev, self.reference_ev)):
            raise ValueError("Проверьте энергии калибровочных точек.")
        if not (0 < self.measured_sigma_ev <= MAX_EV and 0 <= self.reference_sigma_ev <= MAX_EV):
            raise ValueError("Для каждой точки нужна положительная 1σ измерения и неотрицательная 1σ эталона.")
        if not 0 <= self.minutes <= 1e7:
            raise ValueError("Задайте время калибровочной точки в минутах от начала серии.")


@dataclass(frozen=True)
class ClockSettings:
    """Reference time = recorded midpoint + offset_s. References themselves never move."""
    offset_s: float = 0.
    refine: bool = False
    lower_s: float = -30.
    upper_s: float = 30.
    rho: float = 0.
    per_scan: bool = False
    correlation_time_s: float = 0.

    def __post_init__(self):
        if not 0 <= self.rho <= 1:
            raise ValueError("Корреляция меток должна быть от 0 до 1.")
        if not 0 <= self.correlation_time_s <= 6e8:
            raise ValueError("Задайте время корреляции от 0 до 600 000 000 с.")
        if not isfinite(self.offset_s) or (self.refine and not (
                isfinite(self.lower_s) and isfinite(self.upper_s) and self.lower_s < self.upper_s
                and self.lower_s <= self.offset_s <= self.upper_s)):
            raise ValueError("Проверьте границы сдвига часов и начальное значение в секундах.")

    def correlation_at(self, lag_s):
        """Pairwise correlation of distinct timestamps in the same clock group."""
        lag = np.asarray(lag_s, dtype=float)
        if self.correlation_time_s:
            with np.errstate(over="ignore"):
                return self.rho * np.exp(-np.abs(lag) / self.correlation_time_s)
        return np.full_like(lag, self.rho) if lag.ndim else self.rho

    @property
    def limits(self):
        return (self.lower_s, self.upper_s) if self.refine else (self.offset_s, self.offset_s)

    def validate_times(self, scale, minutes, margin_s=0.):
        low, high = self.limits
        if (np.any(minutes + (low - margin_s)/60 < scale.epoch - scale.duration - 1e-9)
                or np.any(minutes + (high + margin_s)/60 > scale.epoch + scale.duration + 1e-9)):
            if self.refine:
                raise ValueError("Сузьте границы сдвига часов. Экспозиция с запасом ±3σ должна оставаться внутри интервала эталонов.")
            raise ValueError("Интервал экспозиции с запасом ±3σ времени выходит за диапазон эталонов.")

    def check_uncertainties(self, timelines):
        if self.rho and not any(t is not None and t.has_uncertainty for t in timelines):
            raise ValueError("Укажите положительную 1σ метки хотя бы в одном выбранном интервале или задайте ρ = 0.")


@dataclass(frozen=True)
class MultiPointCalibration:
    """Fit E_true − E_raw in a centered basis, with a common error per certified line."""
    name: str
    points: tuple[ReferencePoint, ...]
    quadratic: bool = True
    drift: bool = True
    source: str = ""
    quadratic_drift: bool = False
    clock: ClockSettings = ClockSettings()
    center: float = field(init=False)
    span: float = field(init=False)
    epoch: float = field(init=False)
    duration: float = field(init=False)
    coefficients: np.ndarray = field(init=False, compare=False, repr=False)
    covariance: np.ndarray = field(init=False, compare=False, repr=False)
    residuals: np.ndarray = field(init=False, compare=False, repr=False)
    chi2: float = field(init=False, compare=False)

    @property
    def terms(self):
        return (("offset", "x") + (("x2",) if self.quadratic else ())
                + (("t",) if self.drift else ()) + (("t2",) if self.quadratic_drift else ()))

    @property
    def rate(self):
        return float(self.coefficients[self.terms.index("t")] / self.duration) if self.drift else 0.

    @property
    def time_curvature(self):
        return float(self.coefficients[-1] / self.duration**2) if self.quadratic_drift else 0.

    @property
    def curvature(self):
        return float(self.coefficients[2] / self.span**2) if self.quadratic else 0.

    def __post_init__(self):
        object.__setattr__(self, "points", tuple(self.points))
        if not self.drift and (self.clock.refine or self.clock.offset_s or self.clock.rho):
            raise ValueError("Для поправки часов включите дрейф во времени.")
        if not self.name.strip():
            raise ValueError("Укажите название набора эталонов.")
        if not len(self.terms) <= len(self.points) <= 256:
            raise ValueError("Нужно не меньше точек, чем коэффициентов шкалы, и не больше 256.")
        raw, ref, measured_u, ref_u, minutes = np.array([point_values(p) for p in self.points], dtype=float).T
        if len(np.unique(ref)) < 2 + self.quadratic or np.ptp(raw) == 0:
            raise ValueError("Для линейной шкалы нужны две разные эталонные энергии, для квадратичной — три.")
        if self.drift and np.ptp(minutes) == 0:
            raise ValueError("Для оценки дрейфа нужны эталоны в разные моменты времени.")
        if self.quadratic_drift and (not self.drift or len(np.unique(minutes)) < 3):
            raise ValueError("Для квадратичного дрейфа нужны измерения эталонов минимум в три момента времени.")
        center = float((raw.max() + raw.min()) / 2)
        span = float(np.ptp(raw) / 2)
        epoch = float((minutes.max() + minutes.min()) / 2)
        duration = float(np.ptp(minutes) / 2)
        x = (raw - center) / span
        cols = [np.ones_like(x), x]
        if self.quadratic:
            cols.append(x*x)
        if self.drift:
            cols.append((minutes - epoch) / duration)
            if self.quadratic_drift:
                cols.append(cols[-1]**2)
        design = np.column_stack(cols)
        # Repeated observations of one certified energy share the reference
        # error. Independent peak-location errors are in raw-energy units.
        shared = np.equal.outer(ref, ref) * np.outer(ref_u, ref_u)
        slope = np.ones_like(raw)
        for _ in range(30):
            try:
                root = np.linalg.cholesky(shared + np.diag((measured_u * slope)**2))
                weighted = np.linalg.solve(root, design)
                target = np.linalg.solve(root, ref - raw)
                u, s, vt = np.linalg.svd(weighted, full_matrices=False)
            except np.linalg.LinAlgError as exc:
                raise ValueError("Проверьте погрешности и набор калибровочных точек.") from exc
            if s[-1] <= s[0] * 1e-8:
                raise ValueError("Коэффициенты не разделяются. Повторите одну линию в разное время или упростите модель.")
            inverse = vt.T / s
            coeff = inverse @ (u.T @ target)
            gradient = coeff[1] + (2 * x * coeff[2] if self.quadratic else 0.)
            new_slope = 1 + gradient / span
            if not np.all(np.isfinite(new_slope) & (new_slope > 0)):
                raise ValueError("Калибровка нарушает порядок энергий. Проверьте точки или выключите квадратичный член.")
            if np.allclose(slope, new_slope, rtol=1e-10, atol=1e-12):
                break
            slope = new_slope
        else:
            raise ValueError("Калибровка не сошлась. Проверьте точки и их погрешности.")
        residuals = ref - raw - design @ coeff
        chi2 = float(np.linalg.norm(target - weighted @ coeff)**2)
        cov = inverse @ inverse.T
        for array in (coeff, residuals, cov):
            array.setflags(write=False)
        for key, value in (("center", center), ("span", span), ("epoch", epoch), ("duration", duration),
                           ("coefficients", coeff), ("covariance", cov), ("residuals", residuals), ("chi2", chi2)):
            object.__setattr__(self, key, value)

    def correction(self, energy, minutes=None, perturbation=0.):
        offset, sigma = self.corrections(energy, minutes, perturbation)
        return float(offset), float(sigma)

    def corrections(self, energy, minutes, perturbation=0., *, time_variance=0.):
        """One raw reading, evaluated at one instant or a vector of acquisition times."""
        if not abs(energy - self.center) <= self.span + .00005:
            raise ValueError("Энергия скана вне диапазона эталонов. Добавьте точки или исключите скан.")
        x = (energy - self.center) / self.span
        basis = [1., x]
        if self.quadratic:
            basis.append(x*x)
        if self.drift:
            if minutes is not None:
                minutes = minutes + self.clock.offset_s / 60
            if minutes is None or not np.all(abs(minutes - self.epoch) <= self.duration + 1e-9):
                raise ValueError("Задайте время скана внутри интервала измерений эталонов.")
            basis.append((minutes - self.epoch) / self.duration)
            if self.quadratic_drift:
                # Average the basis first. All instants share the same fitted coefficients.
                basis.append(basis[-1]**2 + time_variance / self.duration**2)
        b = np.stack(np.broadcast_arrays(*basis), axis=-1)
        offset = b @ self.coefficients
        if isinstance(perturbation, tuple):
            index, step = perturbation
            offset += b[..., index] * step
        else:
            offset += perturbation
        variance = np.sum((b @ self.covariance) * b, axis=-1)
        return offset, np.sqrt(np.maximum(0., variance))


EnergyScale = EnergyCalibration | MultiPointCalibration
POINT_COLUMNS = ("measured_eV", "reference_eV", "measured_1sigma_eV", "reference_1sigma_eV", "time_min")


@dataclass(frozen=True)
class Timeline:
    """Minutes in file order. Two endpoints imply equal time steps over the full scan."""
    times: tuple[float, ...]
    exposure_s: float | tuple[float, ...] = 0.
    time_sigma_s: float | tuple[float, ...] = 0.

    def __post_init__(self):
        object.__setattr__(self, "times", tuple(self.times))
        t = np.asarray(self.times)
        if (len(t) < 2 or t.ndim != 1 or not np.all((0 <= t) & (t <= 1e7))
                or not (np.all(np.diff(t) > 0) or np.all(np.diff(t) < 0))):
            raise ValueError("Метки времени должны строго возрастать или убывать и быть неотрицательными.")
        for field in ("exposure_s", "time_sigma_s"):
            values = np.asarray(getattr(self, field), dtype=float)
            if (values.ndim and values.shape != t.shape) or not np.all((0 <= values) & (values <= 6e8)):
                raise ValueError("Задайте неотрицательные экспозиции и 1σ времени для всех точек в секундах.")
            object.__setattr__(self, field, tuple(values) if values.ndim else float(values))

    @property
    def has_uncertainty(self):
        return bool(np.any(self.time_sigma_s))

    @property
    def midpoint(self):
        return (self.times[0] + self.times[-1]) / 2

    def sample(self, size):
        if len(self.times) == 2:
            return np.linspace(*self.times, size)
        if len(self.times) != size:
            raise ValueError("Число меток времени должно совпадать с числом точек полного скана.")
        return np.asarray(self.times, dtype=float)

    def acquisition(self, size):
        t = self.sample(size)
        def seconds(value):
            if isinstance(value, tuple) and len(value) != size:
                raise ValueError("Число меток времени должно совпадать с числом точек полного скана.")
            return np.broadcast_to(np.asarray(value, dtype=float), t.shape)
        return Acquisition(t, seconds(self.exposure_s), seconds(self.time_sigma_s))

    @classmethod
    def from_csv(cls, path, size):
        path = Path(path)
        if path.stat().st_size > 16 * 1024**2:
            raise ValueError("Файл меток времени превышает 16 МиБ.")
        with path.open(encoding="utf-8-sig") as stream:
            header = stream.readline().strip().lower()
            sep = "," if "," in header else ";"
            columns = [s.strip() for s in header.split(sep)]
            if columns not in (["time_min"], ["time_min", "exposure_s"], ["time_min", "time_1sigma_s"],
                               ["time_min", "exposure_s", "time_1sigma_s"]):
                raise ValueError("Используйте заголовок time_min,exposure_s,time_1sigma_s или один столбец time_min.")
            try:
                values = {name: [] for name in columns}
                for row in csv.reader(stream, delimiter=sep, strict=True):
                    if len(values["time_min"]) == size or len(row) != len(columns):
                        raise ValueError
                    for name, value in zip(columns, row):
                        values[name].append(float(value.replace(",", ".")))
                if len(values["time_min"]) != size:
                    raise ValueError
            except (ValueError, csv.Error) as exc:
                raise ValueError("Для каждой точки полного скана укажите одну метку времени в минутах.") from exc
        return cls(tuple(values["time_min"]), values.get("exposure_s", 0.), values.get("time_1sigma_s", 0.))


_EXPOSURE_X, _EXPOSURE_W = np.polynomial.legendre.leggauss(5)
_CLOCK_X, _CLOCK_W = np.polynomial.hermite_e.hermegauss(5)
_CLOCK_W /= _CLOCK_W.sum()


@dataclass(frozen=True)
class Acquisition:
    minutes: np.ndarray
    exposure_s: np.ndarray
    time_sigma_s: np.ndarray

    @property
    def has_uncertainty(self):
        return bool(self.time_sigma_s.any())

    def __getitem__(self, selection):
        return Acquisition(self.minutes[selection], self.exposure_s[selection], self.time_sigma_s[selection])

    @property
    def active(self):
        return self.exposure_s.any() or self.time_sigma_s.any()

    def check_range(self, scale):
        scale.clock.validate_times(scale, self.minutes, self.exposure_s / 2 + 3 * self.time_sigma_s)

    def offsets(self):
        # Axis order: possible clock errors, times in the shutter interval, detector points.
        clock = (_CLOCK_X[:, None, None] * (self.time_sigma_s / 60) if self.time_sigma_s.any()
                 else np.zeros((1, 1, 1)))
        shutter = (_EXPOSURE_X[None, :, None] * (self.exposure_s / 120) if self.exposure_s.any()
                   else np.zeros((1, 1, 1)))
        return clock + shutter


@dataclass(frozen=True)
class EnergyTrace:
    minutes: np.ndarray
    energy: np.ndarray
    sigma: np.ndarray
    acquisition: Acquisition | None = None
    samples: np.ndarray | None = None
    clock_sigma: np.ndarray | None = None
    scale_sigma: np.ndarray | None = None

    @property
    def resolved(self):
        return self.samples is not None

    def photon_weights(self, fwhm, dispersion):
        """Integrate exposure weights, retaining each clock realisation until after intensity summation."""
        from .xray_dispersion import scan_nodes
        if not self.resolved:
            for wave, weight in scan_nodes(self.energy, fwhm, dispersion):
                yield wave, weight, None
            return
        shape = self.samples.shape
        for wave, weight in scan_nodes(self.samples.ravel(), fwhm, dispersion):
            if np.isscalar(weight):
                yield wave, weight, None
                continue
            w = weight.reshape(shape)
            integrated = (np.einsum("ijk,j->ik", w, _EXPOSURE_W / 2) if shape[1] > 1 else w[:, 0])
            if shape[0] == 1:
                yield wave, integrated[0], None
            else:
                mean = _CLOCK_W @ integrated
                yield wave, mean, np.sqrt(_CLOCK_W[:, None]) * (integrated - mean)

    @classmethod
    def for_line(cls, wave, calibration, minutes, perturbation=0.):
        if wave is None or minutes is None or not getattr(calibration, "drift", False):
            return None
        raw = line_energy(wave)
        acquisition = minutes if isinstance(minutes, Acquisition) else None
        if acquisition is not None:
            minutes = acquisition.minutes
            acquisition.check_range(calibration)
        if acquisition is not None and acquisition.active:
            u = acquisition.time_sigma_s / 60
            variance = (acquisition.exposure_s / 60)**2 / 12 + u**2
            delta, scale_sigma = calibration.corrections(raw, minutes, perturbation, time_variance=variance)
            relative = minutes + calibration.clock.offset_s / 60 - calibration.epoch
            slope = calibration.rate + 2 * calibration.time_curvature * relative
            curvature = calibration.time_curvature
            if isinstance(perturbation, tuple):
                index, step = perturbation
                if calibration.terms[index] == "t":
                    slope = slope + step / calibration.duration
                elif calibration.terms[index] == "t2":
                    q = step / calibration.duration**2
                    curvature += q
                    slope = slope + 2 * q * relative
            # The quadratic variance term survives at a stationary point of the clock curve.
            clock_sigma = np.hypot(slope * u, np.sqrt(2.) * curvature * u**2)
            mean = raw + delta
            dt = acquisition.offsets()
            samples = mean + slope * dt + curvature * (dt**2 - variance)
            if not np.all((MIN_EV <= samples) & (samples <= MAX_EV)):
                raise ValueError("После калибровки энергия выходит за пределы модели. Проверьте эталон и выбранные сканы.")
            return cls(minutes, mean, np.hypot(scale_sigma, clock_sigma), acquisition, samples, clock_sigma, scale_sigma)
        delta, sigma = calibration.corrections(raw, minutes, perturbation)
        energy = raw + delta
        if not np.all((MIN_EV <= energy) & (energy <= MAX_EV)):
            raise ValueError("После калибровки энергия выходит за пределы модели. Проверьте эталон и выбранные сканы.")
        return cls(minutes, energy, sigma)


def point_values(p):
    return p.measured_ev, p.reference_ev, p.measured_sigma_ev, p.reference_sigma_ev, p.minutes


def read_points(path):
    path = Path(path)
    if path.stat().st_size > 1024**2:
        raise ValueError("Таблица эталонов превышает 1 МиБ.")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        header = stream.readline()
        sep = ";" if ";" in header else ","
        if tuple(c.strip().lower() for c in header.split(sep)) != tuple(c.lower() for c in POINT_COLUMNS):
            raise ValueError("Проверьте заголовок таблицы эталонов. Используйте образец CSV.")
        points = []
        try:
            for row in csv.reader(stream, delimiter=sep, strict=True):
                if len(row) != 5 or len(points) >= 256:
                    raise ValueError
                points.append(ReferencePoint(*(float(v.replace(",", ".")) for v in row)))
        except (ValueError, csv.Error) as exc:
            raise ValueError("Проверьте пять числовых столбцов, погрешности и число точек в CSV.") from exc
    if not points:
        raise ValueError("В таблице эталонов нет точек.")
    return tuple(points)


def calibrated_wave(wave, calibration, perturbation=0., *, minutes=None):
    """The photon energy changes, unlike a chemical shift of the atomic table."""
    if calibration is None or wave is None:
        return wave
    raw = line_energy(wave)
    energy = raw + calibration.correction(raw, minutes, perturbation)[0]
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
