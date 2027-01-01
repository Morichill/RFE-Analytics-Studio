"""Compare fitted point estimates with a reference from the same batch."""
from dataclasses import dataclass
from math import isclose, isfinite

from .localization import tr


CHECK_STATUS = {"reference": "Опорная серия", "within": "В допуске", "outside": "Вне допуска",
                "unavailable": "Нет оценки для сравнения", "disabled": "Допуски не заданы"}
CHECK_HEAD = ("№ серии", "Файл серии", "Контроль допуска", "Параметр", "Область", "Фаза", "Элемент",
              "Единица", "Опорное значение", "Оценка", "Отклонение", "Допуск ±", "Опорный файл")


def parameter_key(estimate):
    return estimate.target, estimate.parameter, estimate.phase, estimate.element, estimate.unit


@dataclass(frozen=True)
class Tolerance:
    key: tuple | None  # None denotes overall Rwp in percentage points
    maximum: float

    def __post_init__(self):
        if not isfinite(self.maximum) or self.maximum < 0:
            raise ValueError("Допуск должен быть конечным неотрицательным числом.")


@dataclass(frozen=True)
class Comparison:
    reference: int
    limits: tuple[Tolerance, ...]

    def evaluate(self, results):
        reference = results[self.reference]
        expected = _values(reference)
        statuses, rows = [], []
        for i, series in enumerate(results):
            if i == self.reference:
                statuses.append("reference")
                continue
            actual = _values(series)
            checks = set()
            for limit in self.limits:
                a, b = expected.get(limit.key), actual.get(limit.key)
                diff = b - a if a is not None and b is not None else None
                if diff is None:
                    status = "unavailable"
                elif abs(diff) <= limit.maximum or isclose(abs(diff), limit.maximum, rel_tol=1e-12):
                    status = "within"
                else:
                    status = "outside"
                checks.add(status)
                target, field, phase, element, unit = limit.key or ("series", "Rwp", "", "", "п.п.")
                target = {"series": "Вся серия", "substrate": "Подложка"}.get(target, target)
                rows.append((i+1, series.path, tr(CHECK_STATUS[status]), field, tr(target), phase, element,
                             tr(unit), a, b, diff, limit.maximum, reference.path))
            statuses.append(next((status for status in ("outside", "unavailable", "within") if status in checks),
                                 "disabled"))
        return tuple(statuses), tuple(rows)


def _values(result):
    values = {parameter_key(p): p.value for p in result.parameters}
    if result.rwp is not None:
        values[None] = result.rwp * 100
    return values
