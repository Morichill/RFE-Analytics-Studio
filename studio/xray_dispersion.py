"""One source of anomalous atomic factors for coherent diffraction and XRR."""
import csv
from collections import Counter
from dataclasses import dataclass, replace
from functools import cached_property, lru_cache
from itertools import islice
from pathlib import Path
from types import MappingProxyType

import numpy as np
from periodictable import elements, formula
from periodictable.xsf import xray_energy, xray_wavelength
from pyparsing import ParseBaseException


MIN_EV = float(xray_energy(10.) * 1000)
MAX_EV = 30000.


def line_energy(wavelength):
    """Resolve scan energy, allowing for rounding to nine decimal places in Å."""
    if not 0 < wavelength <= 10:
        raise ValueError("Проверьте длину волны в ангстремах.")
    energy = float(xray_energy(wavelength) * 1000)
    if energy > MAX_EV + .00005:
        raise ValueError("Табличная дисперсия доступна до 30 кэВ при λ не более 10 Å.")
    return min(MAX_EV, energy)


_ABSCISSA, _WEIGHTS = np.polynomial.legendre.leggauss(48)


def _normal_interval(a, b):
    """Gaussian quadrature for the normal density restricted to [a, b] in σ.

    Orthogonalize on an inexpensive dense reference rule, then diagonalize the
    coordinate operator. Only the reduced nodes need full multilayer profiles.
    """
    half = .5 * (b - a)
    z = .5 * (a + b) + half * _ABSCISSA
    weight = half * _WEIGHTS * np.exp(-.5 * z**2)
    # Even sub-eV intervals may contain a steep log-interpolated f″ jump.
    order = 6 if half < 3 else 9
    basis = np.polynomial.legendre.legvander(_ABSCISSA, order - 1)
    q, _ = np.linalg.qr(np.sqrt(weight[:, None]) * basis)
    nodes, vectors = np.linalg.eigh(q.T @ (z[:, None] * q))
    return nodes, weight.sum() * vectors[0]**2


def _spectral_bounds(lo, hi, dispersion):
    if lo < MIN_EV or hi > MAX_EV:
        raise ValueError("Диапазон энергии ±5σ выходит за пределы таблицы.")
    cuts = {lo, hi}
    for i, composition in enumerate(dispersion.compositions):
        for symbol, _ in composition:
            shift = dispersion.shift(symbol, i)
            if hi - shift > MAX_EV:
                raise ValueError("С учётом химического сдвига энергия выходит за пределы таблицы.")
            # Do not let a moving absorption edge slip between two fixed nodes.
            tables = [elements.symbol(symbol).xray.sftable[0] * 1000]
            for key in (None, i):
                curve = dispersion.curve(symbol, key)
                if curve is not None:
                    tables.append(curve.energy)
            for knots in tables:
                left, right = np.searchsorted(knots, [lo - shift, hi - shift])
                cuts.update(knots[left:right] + shift)
    bounds = np.array(sorted(cuts))
    if len(bounds) > 257:
        raise ValueError("В полосе разрешения более 256 интервалов. Проредите таблицу поправок вне резких скачков.")
    return bounds


def energy_nodes(wavelength, fwhm_ev, dispersion):
    """Incoherent photon distribution, split at shifted table knots near each edge."""
    if not fwhm_ev:
        return ((wavelength, 1.),)
    if dispersion is None or not 0 < fwhm_ev <= 100:
        raise ValueError("Для энергетического разрешения включите дисперсию и задайте FWHM от 0 до 100 эВ.")
    center = line_energy(wavelength)
    sigma = fwhm_ev / np.sqrt(8 * np.log(2))
    lo, hi = center - 5 * sigma, center + 5 * sigma
    if lo == hi:
        return ((wavelength, 1.),)
    bounds = (_spectral_bounds(lo, hi, dispersion) - center) / sigma
    nodes, weights = [], []
    for a, b in zip(bounds, bounds[1:]):
        if b - a > 1e-10:
            x, w = _normal_interval(a, b)
            nodes.extend(x)
            weights.extend(w)
    waves = xray_wavelength((center + sigma * np.array(nodes)) / 1000)
    return tuple(zip(waves, np.array(weights) / sum(weights)))


_GL_X, _GL_W = np.polynomial.legendre.leggauss(10)


def photon_batches(nodes, n_angles, n_layers, cancel):
    """Keep energy × angle × layer products small, streaming large scans one line at a time."""
    size = max(1, min(16, 40_000 // (n_angles * n_layers)))
    iterator = iter(nodes)
    while True:
        if cancel is not None and cancel.is_set():
            raise ValueError("Уточнение остановлено. Исходная структура сохранена.")
        batch = tuple(islice(iterator, size))
        if not batch:
            return
        yield np.array([item[0] for item in batch]), batch


def scan_nodes(centers, fwhm_ev, dispersion):
    """Yield scalar photons with one intensity weight per detector point.

    Apply weights *after* angular resolution, so neighbouring acquisition
    times never get mixed by the angular kernel. Stream vectors to bound RAM.
    """
    lo, hi = float(centers.min()), float(centers.max())
    if dispersion is None or not 0 <= fwhm_ev <= 100:
        raise ValueError("Для энергетического разрешения включите дисперсию и задайте FWHM от 0 до 100 эВ.")
    if hi - lo < 1e-10:
        yield from energy_nodes(float(xray_wavelength(lo / 1000)), fwhm_ev, dispersion)
        return
    sigma = fwhm_ev / np.sqrt(8 * np.log(2))
    if sigma < 1e-10:
        yield from _mono_nodes(centers, _spectral_bounds(lo, hi, dispersion))
        return
    bounds = _spectral_bounds(lo - 5 * sigma, hi + 5 * sigma, dispersion)
    # The union covers at least ±5σ at every point, including a turning point.
    grid = _subdivide(bounds, 5 * sigma)
    half = .5 * np.diff(grid)[:, None]
    nodes = (grid[:-1, None] + half * (1 + _GL_X)).ravel()
    weights = (half * _GL_W).ravel()

    def density(e, w):
        return w * np.exp(-.5 * ((centers - e) / sigma)**2)

    norm = sum(density(e, w) for e, w in zip(nodes, weights))
    for e, w in zip(nodes, weights):
        yield float(xray_wavelength(e / 1000)), density(e, w) / norm


def _subdivide(bounds, step):
    counts = np.ceil(np.diff(bounds) / step).astype(int)
    if counts.sum() > 512:
        raise ValueError("Слишком большой дрейф внутри скана. Разделите его на более короткие интервалы.")
    return np.concatenate([*(np.linspace(a, b, n, endpoint=False)
                             for a, b, n in zip(bounds, bounds[1:], counts)), bounds[-1:]])


def _mono_nodes(centers, bounds):
    # Interpolate profiles only within a smooth piece of the atomic tables.
    # Use interior Chebyshev nodes to avoid sampling the opposite side of a jump.
    grid = _subdivide(bounds, .12)
    for a, b in zip(grid, grid[1:]):
        mask = (centers >= a) & ((centers < b) if b < grid[-1] else (centers <= b))
        values = centers[mask]
        if not len(values):
            continue
        if values.max() - values.min() < 1e-8:
            yield float(xray_wavelength(values.mean() / 1000)), mask.astype(float)
            continue
        if len(values) <= 6:
            for e in np.unique(values):
                yield float(xray_wavelength(e / 1000)), (centers == e).astype(float)
            continue
        x = (values - a) * (2 / (b - a)) - 1
        nodes = np.cos(np.pi * (np.arange(6) + .5) / 6)
        for u in nodes:
            w = np.ones_like(values)
            for v in nodes:
                if u != v:
                    w *= (x - v) / (u - v)
            weight = np.zeros_like(centers, dtype=float)
            weight[mask] = w
            yield float(xray_wavelength((a + (u + 1) * (b - a) / 2) / 1000)), weight


@dataclass(frozen=True, eq=False)
class CorrectionCurve:
    """Experimental f′ and f″ for one element, in eV and electrons."""

    symbol: str
    name: str
    energy: np.ndarray
    correction: np.ndarray
    layer: int | None = None  # optional zero-based layer in the motif

    def __post_init__(self):
        x = np.array(self.energy, dtype=float, copy=True)
        y = np.array(self.correction, dtype=complex, copy=True)
        if (x.ndim != 1 or len(x) < 2 or x.shape != y.shape or not np.isfinite(x).all()
                or not np.isfinite(y).all() or np.any(y.imag <= 0) or np.any(np.diff(x) <= 0)
                or x[0] <= 0 or x[0] > MAX_EV or x[-1] < MIN_EV):
            raise ValueError("Нужны возрастающие энергии в рабочем диапазоне, конечные f′ и положительные f″.")
        x.flags.writeable = y.flags.writeable = False
        object.__setattr__(self, "energy", x)
        object.__setattr__(self, "correction", y)

    def covers(self, energy_ev):
        # Allow half a displayed energy unit for the eV → Å → eV conversion.
        return (energy_ev >= self.energy[0] - .00005) & (energy_ev <= self.energy[-1] + .00005)

    @classmethod
    def from_csv(cls, path, symbol, *, layer=None):
        path = Path(path)
        if path.stat().st_size > 8 * 1024**2:
            raise ValueError("Размер таблицы поправок превышает 8 МиБ.")
        with path.open(encoding="utf-8-sig", newline="") as stream:
            lines = (s for s in stream if s.strip() and not s.lstrip().startswith("#"))
            header = next(lines, "").strip().lower()
            sep = ";" if ";" in header else ","
            columns = [s.strip().strip('"') for s in header.split(sep)]
            if (columns[0] not in ("energy_ev", "energy_kev")
                    or columns[1:] != ["f_prime", "f_double_prime"]):
                raise ValueError("Ожидаются столбцы energy_eV, f_prime, f_double_prime. Допустима также energy_keV.")
            scale = 1000. if columns[0] == "energy_kev" else 1.
            energy, factors = [], []
            try:
                for row in csv.reader(lines, delimiter=sep, strict=True):
                    e, fp, fpp = (float(field.replace(",", ".")) for field in row)
                    energy.append(e * scale)
                    factors.append(complex(fp, fpp))
            except (ValueError, csv.Error) as exc:
                raise ValueError("Проверьте три числовых столбца таблицы поправок.") from exc
        return cls(symbol, path.name, energy, factors, layer)


def atomic_correction(symbol, energy_ev):
    """Return f′ + i f″ in electrons, for a scalar or vector of photon energies.

    Henke tabulates the *forward* real factor. Only its departure from Z
    is added to the Q-dependent form factor in the crystallographic sum.
    """
    try:
        atom = elements.symbol(symbol)
        real, imag = atom.xray.scattering_factors(energy=np.asarray(energy_ev) / 1000)
        if not (np.all(np.isfinite(real)) and np.all(np.isfinite(imag)) and np.all(imag > 0)):
            raise ValueError
    except (TypeError, ValueError, KeyError, FileNotFoundError) as exc:
        raise ValueError("Нет табличных факторов для состава при заданной энергии.") from exc
    return (real - atom.number) + 1j * imag


@dataclass(frozen=True)
class Dispersion:
    """Atomic fractions in stack order, followed by the substrate."""

    compositions: tuple[tuple[tuple[str, float], ...], ...]
    substrate_formula: str
    anomalous: bool = True
    curves: tuple[CorrectionCurve, ...] = ()
    shifts: tuple[tuple[str, float], ...] = ()

    def __post_init__(self):
        if self.shifts and (len(self.shifts) != len(self.compositions) - 1 or any(
                symbol and symbol not in dict(self.compositions[i])
                for i, (symbol, _) in enumerate(self.shifts))):
            raise ValueError("Элемент химического сдвига отсутствует в составе слоя.")
        if len(self._tables) != len(self.curves):
            raise ValueError("Задайте по одной таблице поправок для элементов образца.")
        for symbol, layer in self._tables:
            if symbol not in self.symbols or (layer is not None and
                    (not 0 <= layer < len(self.compositions) - 1 or symbol not in dict(self.compositions[layer]))):
                raise ValueError("Состав изменился. Сбросьте таблицы поправок и проверьте назначение слоёв.")

    @classmethod
    def from_stack(cls, stack, phases, substrate_formula, *, anomalous=True, curves=()):
        stack.hosts(len(phases))
        compositions = []
        for layer in stack.layers:
            if layer.phase in (None, -1):
                raise ValueError("Для расчёта по энергиям назначьте каждому слою одну фазу CIF.")
            crystal = phases[layer.phase]
            counts = Counter()
            for symbol, occupancy in zip(crystal.symbols, crystal.occupancy, strict=True):
                counts[symbol] += float(occupancy)
            compositions.append(_fractions(counts))
        substrate_formula = substrate_formula.strip()
        if substrate_formula:
            try:
                counts = Counter()
                for atom, count in formula(substrate_formula).atoms.items():
                    element = getattr(atom, "element", atom)
                    counts[element.symbol] += float(count)
                substrate = _fractions(counts)
            except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError, ParseBaseException) as exc:
                raise ValueError("Проверьте химическую формулу подложки, например Si или Al2O3.") from exc
        else:
            if stack.substrate_critical_deg or stack.substrate_mu_cm:
                raise ValueError("Для расчёта по энергиям укажите химическую формулу подложки.")
            substrate = ()
        return cls((*compositions, substrate), substrate_formula, anomalous, tuple(curves)).for_stack(stack)

    def for_stack(self, stack):
        targets = tuple((layer.edge_symbol, layer.edge_shift_ev) for layer in stack.layers)
        return self if targets == self.shifts else replace(self, shifts=targets)

    def shift(self, symbol, layer):
        if layer is not None and 0 <= layer < len(self.shifts):
            target, delta = self.shifts[layer]
            if symbol == target:
                return delta
        return 0.

    @cached_property
    def symbols(self):
        return tuple(sorted({s for composition in self.compositions for s, _ in composition}))

    @cached_property
    def _tables(self):
        return {(curve.symbol, curve.layer): curve for curve in self.curves}

    def curve(self, symbol, layer=None):
        return self._tables.get((symbol, layer))

    def source(self, symbol, energy_ev, layer=None):
        energy_ev -= self.shift(symbol, layer)
        if layer is not None:
            local = self.curve(symbol, layer)
            if local is not None and local.covers(energy_ev):
                return local.name
        shared = self.curve(symbol)
        return shared.name if shared is not None and shared.covers(energy_ev) else "Henke"

    def spectrum(self, symbol, energy_ev, layer=None):
        """A layer-specific measurement overrides shared data only within its support."""
        shift = self.shift(symbol, layer)
        if shift:
            # A positive chemical shift moves a feature to higher photon energy.
            # Only the atomic response moves, never the incident wavelength.
            energy_ev = np.asarray(energy_ev) - shift
            if np.any(energy_ev > MAX_EV):
                raise ValueError("С учётом химического сдвига энергия выходит за пределы таблицы.")
        values = atomic_correction(symbol, energy_ev)
        for key in ((None,) if layer is None else (None, layer)):
            curve = self.curve(symbol, key)
            if curve is not None:
                values = np.where(curve.covers(np.asarray(energy_ev)),
                                  np.interp(energy_ev, curve.energy, curve.correction), values)
        return complex(values) if np.isscalar(energy_ev) else values

    def forward(self, medium, corrections):
        """Composition-weighted f1 + i f2, before normalization at the reference line."""
        composition = self.compositions[medium]
        if not composition:
            return 1. + 1j
        return sum(fraction * (elements.symbol(s).number + corrections[s]) for s, fraction in composition)

    @cached_property
    def _lookup(self):
        # A fit revisits the same lines at every step. Keep the cache local to
        # this specimen, so closing the specimen releases all its spectra.
        return lru_cache(maxsize=128)(self._at_wavelength)

    def _at_wavelength(self, wavelength):
        return self._at_energy(line_energy(wavelength))

    def _at_energy(self, energy):
        """Forward factors and corrections at a single energy or a short vector."""
        shared = MappingProxyType({s: self.spectrum(s, energy) for s in self.symbols})
        tables = {None: shared}
        factors = []
        for i, composition in enumerate(self.compositions):
            local = {s: self.spectrum(s, energy, i) for s, _ in composition
                     if self.curve(s, i) is not None or self.shift(s, i)}
            tables[i] = MappingProxyType({**shared, **local}) if local else shared
            mean = self.forward(i, tables[i])
            if not composition and not np.isscalar(energy):
                mean = np.full_like(energy, mean, dtype=complex)
            factors.append((mean.real, mean.imag))
        return tables, tuple(factors)

    def corrections(self, wavelength, layer=None):
        return self._lookup(wavelength)[0][layer]

    def factors(self, wavelength):
        return self._lookup(wavelength)[1]

    def _reference_factors(self, reference):
        base = np.array(self.factors(reference))
        if np.any(base <= 0):
            raise ValueError("Выберите опорную длину волны с положительными табличными f₁ и f₂.")
        return base

    def ratios(self, wavelength, reference):
        return np.array(self.factors(wavelength)) / self._reference_factors(reference)

    def band(self, wavelengths, reference):
        """Evaluate an energy band in one interpolation per element and layer."""
        energy = np.array([line_energy(w) for w in wavelengths])
        tables, factors = self._at_energy(energy)
        ratios = np.array(factors) / self._reference_factors(reference)[:, :, None]
        return tables, ratios.transpose(1, 0, 2)


def _fractions(counts):
    total = sum(counts.values())
    if not counts or not np.isfinite(total) or total <= 0:
        raise ValueError("Для табличной дисперсии нужен известный химический состав.")
    return tuple(sorted((symbol, count / total) for symbol, count in counts.items() if count > 0))
