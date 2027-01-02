"""Compare fitted point estimates with a batch reference or a portable snapshot."""
from dataclasses import dataclass
import json
from math import isclose, isfinite
from pathlib import Path

from .file_io import atomic_json
from .localization import tr


CHECK_STATUS = {"reference": "Опорная серия", "within": "В допуске", "outside": "Вне допуска",
                "unavailable": "Нет оценки для сравнения", "disabled": "Допуски не заданы"}
CHECK_HEAD = ("№ серии", "Файл серии", "Контроль допуска", "Параметр", "Область", "Фаза", "Элемент",
              "Единица", "Опорное значение", "Оценка", "Отклонение", "Допуск ±", "Опорный файл")
TEMPLATE_FILTER = "RFE Studio (*.rfecompare)"
_FORMAT = "rfe.structure-comparison"
_INVALID = "Файл шаблона сравнения повреждён или имеет неподдерживаемый формат."
_MAX_BYTES = 1024 * 1024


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
class Check:
    target: int | str
    parameter: str
    phase: str
    element: str
    unit: str
    reference: float | None
    value: float | None
    deviation: float | None
    maximum: float
    status: str

    def row(self, index, path, source):
        target = tr({"series": "Вся серия", "substrate": "Подложка"}.get(self.target, self.target))
        return (index, path, tr(CHECK_STATUS[self.status]), "Rwp" if self.parameter == "rwp" else self.parameter,
                target, self.phase, self.element, tr("п.п.") if self.parameter == "rwp" else self.unit,
                self.reference, self.value, self.deviation, self.maximum, source)


@dataclass(frozen=True)
class Comparison:
    reference: int
    limits: tuple[Tolerance, ...]

    def evaluate(self, results):
        reference = results[self.reference]
        statuses, checks = _compare(results, _values(reference), self.limits, self.reference)
        return statuses, _rows(results, reference.path, checks)

    def snapshot(self, results):
        reference = results[self.reference]
        return ComparisonTemplate(reference.path, tuple(_values(reference).items()), self.limits)


@dataclass(frozen=True)
class ComparisonTemplate:
    source: str
    values: tuple[tuple[tuple | None, float], ...]
    limits: tuple[Tolerance, ...]

    def evaluate(self, results):
        statuses, checks = self.check(results)
        return statuses, _rows(results, self.source, checks)

    def check(self, results):
        return _compare(results, dict(self.values), self.limits)

    def snapshot(self, results):
        return self


def _compare(results, expected, limits, reference=None):
    statuses, groups = [], []
    for i, series in enumerate(results):
        if i == reference:
            statuses.append("reference")
            groups.append(())
            continue
        actual = _values(series)
        checks = set()
        group = []
        for limit in limits:
            a, b = expected.get(limit.key), actual.get(limit.key)
            diff = b - a if a is not None and b is not None else None
            if diff is None:
                status = "unavailable"
            elif abs(diff) <= limit.maximum or isclose(abs(diff), limit.maximum, rel_tol=1e-12):
                status = "within"
            else:
                status = "outside"
            checks.add(status)
            key = limit.key or ("series", "rwp", "", "", "pp")
            group.append(Check(*key, a, b, diff, limit.maximum, status))
        statuses.append(next((status for status in ("outside", "unavailable", "within") if status in checks),
                             "disabled"))
        groups.append(tuple(group))
    return tuple(statuses), tuple(groups)


def _rows(results, source, groups):
    return tuple(check.row(i, series.path, source)
                 for i, (series, group) in enumerate(zip(results, groups, strict=True), 1)
                 for check in group)


def describe_key(key):
    target, field, phase, element, unit = key or ("series", "Rwp", "", "", "п.п.")
    return tr({"series": "Вся серия", "substrate": "Подложка"}.get(target, target)), field, phase, element, tr(unit)


def _key(value):
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != 5:
        raise ValueError(_INVALID)
    target, *labels = value
    if not ((type(target) is int and target > 0) or target in ("series", "substrate")):
        raise ValueError(_INVALID)
    if not all(isinstance(s, str) for s in labels) or not labels[0] or not labels[-1]:
        raise ValueError(_INVALID)
    return tuple(value)


def _parse_template(doc):
    if (not isinstance(doc, dict) or doc.get("format") != _FORMAT or
            type(doc.get("version")) is not int or doc["version"] != 1):
        raise ValueError(_INVALID)
    source = doc.get("source")
    if not isinstance(source, str) or not source.strip():
        raise ValueError(_INVALID)

    def records(name):
        rows = doc.get(name)
        if not isinstance(rows, list):
            raise ValueError(_INVALID)
        parsed = {}
        for row in rows:
            if not isinstance(row, list) or len(row) != 2:
                raise ValueError(_INVALID)
            key, number = _key(row[0]), row[1]
            if key in parsed or type(number) not in (int, float) or not isfinite(number):
                raise ValueError(_INVALID)
            parsed[key] = float(number)
        return parsed

    values, limits = records("values"), records("limits")
    if None not in values or values[None] < 0 or not limits or not limits.keys() <= values.keys():
        raise ValueError(_INVALID)
    return ComparisonTemplate(source, tuple(values.items()), tuple(Tolerance(k, v) for k, v in limits.items()))


def template_document(template):
    return {"format": _FORMAT, "version": 1, "source": template.source,
            "values": [[list(k) if k is not None else None, v] for k, v in template.values],
            "limits": [[list(t.key) if t.key is not None else None, t.maximum] for t in template.limits]}


def save_comparison_template(path, template):
    doc = template_document(template)
    _parse_template(doc)
    encoded = json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False)
    if len(encoded.encode("utf-8")) + encoded.count("\n") > _MAX_BYTES:
        raise ValueError("Шаблон сравнения превышает 1 МиБ.")
    atomic_json(path, doc)


def load_comparison_template(path):
    with Path(path).open("rb") as stream:
        data = stream.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ValueError(_INVALID)
    try:
        return _parse_template(json.loads(data.decode("utf-8-sig")))
    except (UnicodeError, json.JSONDecodeError, RecursionError, OverflowError) as error:
        raise ValueError(_INVALID) from error


def _values(result):
    values = {None: result.rwp * 100} if result.rwp is not None else {}
    values.update((parameter_key(p), p.value) for p in result.parameters)
    return values
