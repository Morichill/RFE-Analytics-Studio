from dataclasses import dataclass
from math import isfinite
import re


# Powers of volts, amperes, seconds, metres and radians.
SCALAR = (0, 0, 0, 0, 0)
UNITS = (
    (("В", "V"), (1, 0, 0, 0, 0)),
    (("А", "A"), (0, 1, 0, 0, 0)),
    (("с", "s"), (0, 0, 1, 0, 0)),
    (("м", "m"), (0, 0, 0, 1, 0)),
    (("рад", "rad"), (0, 0, 0, 0, 1)),
    (("Гц", "Hz"), (0, 0, -1, 0, 0)),
    (("Ом", "Ω", "ohm"), (1, -1, 0, 0, 0)),
    (("См", "S"), (-1, 1, 0, 0, 0)),
    (("Ф", "F"), (-1, 1, 1, 0, 0)),
    (("Гн", "H"), (1, -1, 1, 0, 0)),
    (("Вт", "W"), (1, 1, 0, 0, 0)),
)
PREFIXES = {prefix: 10.0**power for power, symbols in (
    (-15, ("f", "ф")), (-12, ("p", "п")), (-9, ("n", "н")),
    (-6, ("u", "µ", "μ", "мк")), (-3, ("m", "м")),
    (3, ("k", "к")), (6, ("M", "М")), (9, ("G", "Г")),
) for prefix in symbols}
UNITS_BY_SYMBOL = {symbol: dimension for aliases, dimension in UNITS for symbol in aliases}
NUMBER = r"[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[eE][+-]?\d+)?"


@dataclass(frozen=True)
class Unit:
    dimension: tuple[int, ...]
    factor: float = 1.0


def parse_unit(text):
    text = text.strip()
    if text in ("", "1"):
        return Unit(SCALAR)
    if text == "%":
        return Unit(SCALAR, 0.01)
    if text in ("°", "deg"):
        return Unit(UNITS_BY_SYMBOL["рад"], 0.017453292519943295)
    if text in UNITS_BY_SYMBOL:
        return Unit(UNITS_BY_SYMBOL[text])
    for symbol in sorted(UNITS_BY_SYMBOL, key=len, reverse=True):
        if text.endswith(symbol):
            prefix = text[:-len(symbol)]
            if prefix in PREFIXES:
                return Unit(UNITS_BY_SYMBOL[symbol], PREFIXES[prefix])
    raise ValueError(f"Неизвестная единица «{text}»")


@dataclass(frozen=True)
class Quantity:
    value: float
    dimension: tuple[int, ...] = SCALAR

    def __post_init__(self):
        if not isfinite(self.value):
            raise ValueError("Требуется конечное число")

    @classmethod
    def from_unit(cls, value, text):
        unit = parse_unit(text)
        return cls(float(value) * unit.factor, unit.dimension)

    def to_unit(self, text):
        unit = parse_unit(text)
        if unit.dimension != self.dimension:
            raise ValueError(f"Несовместимая размерность для единицы «{text or 'без единицы'}»")
        value = self.value / unit.factor
        if not isfinite(value):
            raise ValueError("Преобразованное значение вышло за числовой диапазон")
        return value


def parse_setting(value, target_unit):
    if not isinstance(value, str):
        return value
    match = re.fullmatch(rf"\s*({NUMBER})\s*(\D.*?)?\s*", value)
    if not match:
        return value
    number, unit = match.groups()
    if not unit:
        return float(number.replace(",", "."))
    return Quantity.from_unit(number.replace(",", "."), unit).to_unit(target_unit)


def has_unit(value):
    if not isinstance(value, str):
        return False
    return re.fullmatch(rf"\s*{NUMBER}\s*", value) is None
