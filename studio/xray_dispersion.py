"""One source of anomalous atomic factors for coherent diffraction and XRR."""
import csv
from collections import Counter
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import Path
from types import MappingProxyType

import numpy as np
from periodictable import elements, formula
from periodictable.xsf import xray_energy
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

    def __post_init__(self):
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
        return cls((*compositions, substrate), substrate_formula, anomalous, tuple(curves))

    @cached_property
    def symbols(self):
        return tuple(sorted({s for composition in self.compositions for s, _ in composition}))

    @cached_property
    def _tables(self):
        return {(curve.symbol, curve.layer): curve for curve in self.curves}

    def curve(self, symbol, layer=None):
        return self._tables.get((symbol, layer))

    def source(self, symbol, energy_ev, layer=None):
        if layer is not None:
            local = self.curve(symbol, layer)
            if local is not None and local.covers(energy_ev):
                return local.name
        shared = self.curve(symbol)
        return shared.name if shared is not None and shared.covers(energy_ev) else "Henke"

    def spectrum(self, symbol, energy_ev, layer=None):
        """A layer-specific measurement overrides shared data only within its support."""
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
        energy = line_energy(wavelength)
        shared = MappingProxyType({s: self.spectrum(s, energy) for s in self.symbols})
        tables = {None: shared}
        factors = []
        for i, composition in enumerate(self.compositions):
            local = {s: self.spectrum(s, energy, i) for s, _ in composition if self.curve(s, i) is not None}
            tables[i] = MappingProxyType({**shared, **local}) if local else shared
            mean = self.forward(i, tables[i])
            factors.append((mean.real, mean.imag))
        return tables, tuple(factors)

    def corrections(self, wavelength, layer=None):
        return self._lookup(wavelength)[0][layer]

    def factors(self, wavelength):
        return self._lookup(wavelength)[1]

    def ratios(self, wavelength, reference):
        base = np.array(self.factors(reference))
        if np.any(base <= 0):
            raise ValueError("Выберите опорную длину волны с положительными табличными f₁ и f₂.")
        return np.array(self.factors(wavelength)) / base


def _fractions(counts):
    total = sum(counts.values())
    if not counts or not np.isfinite(total) or total <= 0:
        raise ValueError("Для табличной дисперсии нужен известный химический состав.")
    return tuple(sorted((symbol, count / total) for symbol, count in counts.items() if count > 0))
