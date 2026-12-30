"""Energy-dependent optical constants from the Henke atomic scattering tables."""
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from periodictable import elements, formula
from periodictable.xsf import xray_energy
from pyparsing import ParseBaseException


@dataclass(frozen=True)
class Dispersion:
    """Atomic fractions in stack order, followed by the substrate."""

    compositions: tuple[tuple[tuple[str, float], ...], ...]
    substrate_formula: str

    @classmethod
    def from_stack(cls, stack, phases, substrate_formula):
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
        return cls((*compositions, substrate), substrate_formula)

    @lru_cache(maxsize=128)
    def factors(self, wavelength):
        if not (0 < wavelength <= 10 and xray_energy(wavelength) <= 30):
            raise ValueError("Табличная дисперсия доступна до 30 кэВ при λ не более 10 Å.")
        result = []
        for composition in self.compositions:
            f1 = f2 = 0.
            for symbol, fraction in composition:
                try:
                    atom = elements.symbol(symbol)
                    real, imag = atom.xray.scattering_factors(wavelength=wavelength)
                    if not (np.isfinite(real) and np.isfinite(imag) and imag > 0):
                        raise ValueError
                except (TypeError, ValueError, KeyError, FileNotFoundError) as exc:
                    raise ValueError("Нет табличных факторов для состава при заданной энергии.") from exc
                f1 += fraction * real
                f2 += fraction * imag
            result.append((f1, f2) if composition else (1., 1.))
        return tuple(result)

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
