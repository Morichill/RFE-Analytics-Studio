from dataclasses import dataclass, field, replace
from datetime import date
from math import isfinite, sqrt

import numpy as np

from .quantities import Quantity, parse_unit


@dataclass(frozen=True)
class Reference:
    observed: float
    nominal: float
    unit: str


@dataclass(frozen=True)
class Calibration:
    device: str
    date: str
    expires: str
    reference: str
    parameter: str = ""
    unit: str = ""
    points: tuple[Reference, ...] = ()
    drift_limit: float | None = None

    @classmethod
    def from_data(cls, data):
        return cls(**{**data, "points": tuple(Reference(**point) for point in data.get("points", ()))})

    def normalized(self):
        if not all(isinstance(value, str) for value in (self.device, self.date, self.expires, self.reference,
                                                         self.parameter, self.unit)):
            raise ValueError("Поля паспорта калибровки должны быть строками")
        if not self.device.strip() or not self.reference.strip():
            raise ValueError("Укажите экземпляр и эталон калибровки")
        first, last = date.fromisoformat(self.date), date.fromisoformat(self.expires)
        if first > last:
            raise ValueError("Дата окончания предшествует калибровке")
        if (self.points or self.drift_limit is not None) and not self.parameter.strip():
            raise ValueError("Для поправки или дрейфа укажите параметр")
        parse_unit(self.unit)
        if self.drift_limit is not None and (type(self.drift_limit) not in (int, float)
                                             or not isfinite(self.drift_limit) or self.drift_limit < 0):
            raise ValueError("Предел дрейфа должен быть неотрицательным числом")
        if len(self.points) > 250:
            raise ValueError("Допустимо до 250 эталонных точек")
        self.coefficients()
        return replace(self, points=tuple(self.points))

    def applies(self, device):
        return self.device in (device.address, device.stable_id, device.identity)

    def check_date(self, today=None):
        today = today or date.today()
        if not date.fromisoformat(self.date) <= today <= date.fromisoformat(self.expires):
            raise ValueError(f"{self.device} · запись «{self.reference}» вне срока действия до {self.expires}")

    def coefficients(self):
        if not self.points:
            return 1.0, 0.0
        x, y = [], []
        for item in self.points:
            if not all(type(value) in (float, int) and isfinite(value) for value in (item.observed, item.nominal)):
                raise ValueError("Эталонные точки должны быть конечными числами")
            x.append(Quantity.from_unit(item.observed, item.unit).to_unit(self.unit))
            y.append(Quantity.from_unit(item.nominal, item.unit).to_unit(self.unit))
        if len(x) == 1:
            return 1.0, y[0] - x[0]
        if len(set(x)) != len(x):
            raise ValueError("Измеренные отметки эталона должны быть различны")
        mean_x, mean_y = sum(x) / len(x), sum(y) / len(y)
        spread = sum((point - mean_x)**2 for point in x)
        if not spread:
            raise ValueError("Эталонные точки неразличимы")
        gain = sum((first - mean_x) * (last - mean_y) for first, last in zip(x, y, strict=True)) / spread
        offset = mean_y - gain * mean_x
        if not all(isfinite(value) for value in (gain, offset)):
            raise ValueError("Невозможно рассчитать поправку по указанным точкам")
        return gain, offset


@dataclass(frozen=True)
class Uncertainty:
    name: str
    unit: str
    components: dict[str, float] = field(default_factory=dict)
    correlations: tuple[tuple[str, str, float], ...] = ()
    coverage: float = 2.0

    def calculate(self):
        parse_unit(self.unit)
        if not self.name or not 1 <= len(self.components) <= 64:
            raise ValueError("Задайте от 1 до 64 составляющих неопределённости")
        if type(self.coverage) not in (int, float) or not isfinite(self.coverage) or self.coverage <= 0:
            raise ValueError("Коэффициент охвата должен быть положительным")
        names = list(self.components)
        values = list(self.components.values())
        if any(not name.strip() for name in names) or any(type(value) not in (int, float)
                or not isfinite(value) or value < 0 for value in values):
            raise ValueError("Составляющие должны быть неотрицательными числами с уникальными именами")
        matrix = np.eye(len(names))
        seen = set()
        for first, second, rho in self.correlations:
            if first not in names or second not in names or first == second:
                raise ValueError("Корреляция ссылается на отсутствующую или ту же составляющую")
            a, b = sorted((names.index(first), names.index(second)))
            if (a, b) in seen or type(rho) not in (int, float) or not -1 <= rho <= 1:
                raise ValueError("Коэффициенты корреляции должны быть уникальны и лежать в диапазоне −1…1")
            seen.add((a, b))
            matrix[a, b] = matrix[b, a] = rho
        if np.linalg.eigvalsh(matrix)[0] < -1e-10:
            raise ValueError("Матрица корреляций не является положительно полуопределённой")
        values = np.asarray(values, dtype=float)
        combined = sqrt(max(0, float(values @ matrix @ values)))
        return {"combined": combined, "expanded": self.coverage * combined, "unit": self.unit,
                "coverage": self.coverage, "assumption": "Некоррелированные пары имеют коэффициент 0"}


def optical_fit(pixels, references, degree):
    if not 2 <= pixels <= 32768 or not 1 <= degree <= 3 or len(references) < degree + 1:
        raise ValueError("Недостаточно опорных линий или неверное число пикселей")
    x, y = zip(*references, strict=True)
    if (len(set(x)) != len(x) or any(not isfinite(value) or not 0 <= value < pixels for value in x)
            or any(not isfinite(value) or value <= 0 for value in y)):
        raise ValueError("Проверьте уникальные номера пикселей и положительные длины волн")
    polynomial = np.polynomial.Polynomial.fit(x, y, degree)
    table = [float(value) for value in polynomial(np.arange(pixels))]
    if any(not isfinite(value) or value <= 0 for value in table) or any(a >= b for a, b in zip(table, table[1:])):
        raise ValueError("Аппроксимация дала немонотонную или физически недопустимую шкалу")
    residuals = [float(value - polynomial(index)) for index, value in references]
    return table, residuals
