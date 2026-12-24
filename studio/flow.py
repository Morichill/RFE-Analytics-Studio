from dataclasses import dataclass, replace
from math import isfinite
import operator

from .reading_sources import ReadingSource


COMPARISONS = {"<": operator.lt, "<=": operator.le, "==": operator.eq, "!=": operator.ne,
               ">=": operator.ge, ">": operator.gt}
READ_ONLY = {("owon", "measure"), ("gw", "measure"), ("rigol", "measure"),
             ("dmm", "fetch"), ("scope", "measure"), ("supply", "measure"), ("generator", "measure")}


@dataclass(frozen=True)
class Threshold:
    parameter: str
    comparison: str
    value: float
    unit: str = ""

    def normalized(self):
        source = ReadingSource("0" * 32, self.parameter, self.unit).normalized()
        if self.comparison not in COMPARISONS or type(self.value) not in (int, float) or not isfinite(self.value):
            raise ValueError("Укажите оператор и конечное числовое значение порога")
        return replace(self, parameter=source.parameter, unit=source.unit)

    def reading(self, values, units):
        value = values.get(self.parameter)
        if type(value) not in (int, float) or not isfinite(value):
            raise ValueError(f"«{self.parameter}» не содержит числового значения")
        if units.get(self.parameter, "") != self.unit:
            raise ValueError(f"«{self.parameter}» · требуется единица «{self.unit or 'без единицы'}»")
        return value

    def matches(self, values, units):
        value = self.reading(values, units)
        return COMPARISONS[self.comparison](value, self.value), value


@dataclass(frozen=True)
class FlowBlock:
    first: str
    last: str
    count: int = 1
    source: str = ""
    condition: Threshold | None = None
    otherwise: str = ""

    @classmethod
    def from_data(cls, data):
        return cls(**{**data, "condition": Threshold(**data["condition"]) if data.get("condition") else None})


@dataclass(frozen=True)
class Monitor:
    condition: Threshold
    interval: float = 0.3
    timeout: float = 15
    confirmations: int = 1
    mode: str = "threshold"

    @classmethod
    def from_data(cls, data):
        return cls(**{**data, "condition": Threshold(**data["condition"])})

    def normalized(self):
        if (type(self.interval) not in (int, float) or type(self.timeout) not in (int, float)
                or not 0.05 <= self.interval <= self.timeout <= 3600
                or type(self.confirmations) is not int or not 1 <= self.confirmations <= 100):
            raise ValueError("Укажите интервал от 0,05 с, тайм-аут до 3600 с и от 1 до 100 совпадений")
        condition = self.condition.normalized()
        if self.mode not in {"threshold", "stable"}:
            raise ValueError("Неизвестный ждущий режим")
        if self.mode == "stable" and (condition.value < 0 or self.confirmations < 2):
            raise ValueError("Для стабилизации задайте неотрицательный разброс и минимум два отсчёта")
        return replace(self, condition=condition)


@dataclass(frozen=True)
class Retry:
    attempts: int = 1
    delay: float = 0.2
    error: str = "timeout"

    def normalized(self):
        if (type(self.attempts) is not int or not 1 <= self.attempts <= 10
                or type(self.delay) not in (int, float) or not 0 <= self.delay <= 60
                or self.error not in ("timeout", "io")):
            raise ValueError("Укажите до 10 попыток, паузу до 60 с и класс ошибки")
        return self

    def accepts(self, error):
        code = getattr(error, "error_code", None)
        timeout = isinstance(error, TimeoutError) or code == -1073807339
        return timeout or (self.error == "io" and isinstance(error, OSError))


@dataclass(frozen=True)
class Span:
    first: int
    last: int
    spec: FlowBlock
    alternative: int = 0
    children: tuple = ()

    def budget(self):
        raw = self.last - self.first + 1
        for child in self.children:
            raw += child.budget() - (child.last - child.first + 1)
        return raw * self.spec.count


def compile_flow(entries, steps, cycles):
    if not isinstance(entries, (tuple, list)) or len(entries) > 100:
        raise ValueError("Допустимо до 100 блоков управления")
    positions = {step.id: row for row, step in enumerate(steps, 1) if step.id}
    spans = []
    for spec in entries:
        if not isinstance(spec, FlowBlock):
            raise ValueError("Некорректный блок управления")
        first, last = positions.get(spec.first), positions.get(spec.last)
        if first is None or last is None or first > last:
            raise ValueError("Границы блока должны указывать на существующие шаги по порядку")
        if type(spec.count) is not int or not 1 <= spec.count <= 1000:
            raise ValueError("Допустимо от 1 до 1000 повторений блока")
        alternative = positions.get(spec.otherwise) if spec.otherwise else last + 1
        if spec.condition:
            source = positions.get(spec.source)
            if source is None or source >= first or steps[source - 1].kind in ("wait", "operator"):
                raise ValueError(f"Строка {first} · источник условия должен предшествовать блоку")
            if spec.count != 1 or alternative is None or not first < alternative <= last + 1:
                raise ValueError(f"Строка {first} · проверьте границы ветвей условия")
            spec = replace(spec, condition=spec.condition.normalized())
        elif spec.source or spec.otherwise:
            raise ValueError("Повторение блока не использует ветви условия")
        spans.append(Span(first, last, spec, alternative))
    spans.sort(key=lambda span: (span.first, -span.last))

    def nested(index, parent=None, depth=1):
        children = []
        while index < len(spans):
            child = spans[index]
            if parent and child.first > parent.last:
                break
            if parent and (child.last > parent.last or (child.first, child.last) == (parent.first, parent.last)
                           or parent.spec.condition and child.first < parent.alternative <= child.last):
                raise ValueError(f"Строка {child.first} · блоки пересекаются или совпадают")
            if depth > 4:
                raise ValueError("Глубина вложенности блоков ограничена четырьмя уровнями")
            sub, index = nested(index + 1, child, depth + 1)
            children.append(replace(child, children=sub))
        return tuple(children), index

    roots, _ = nested(0)
    budget = len(steps) + sum(root.budget() - (root.last - root.first + 1) for root in roots)
    if roots and budget * cycles > 1_000_000:
        raise ValueError("Вложенный план превышает 1 000 000 действий")
    return tuple(span.spec for span in spans), roots, budget


def walk_flow(first, last, spans, steps, readings, emit, path=()):
    indexes = range(first, last + 1)
    if not spans:
        yield from ((index, path) for index in indexes)
        return
    children = {span.first: span for span in spans}
    index = first
    while index <= last:
        span = children.get(index)
        if span is None:
            yield index, path
            index += 1
            continue
        for ordinal in range(1, span.spec.count + 1):
            for step in steps[span.first - 1:span.last]:
                readings.pop(step.id, None)
            start, end = span.first, span.last
            part = {"block": start, "iteration": ordinal}
            if span.spec.condition:
                observed = readings.get(span.spec.source)
                if observed is None:
                    raise ValueError(f"Строка {start} · источник условия не дал результата")
                matched, value = span.spec.condition.matches(*observed[:2])
                if matched:
                    end = span.alternative - 1
                else:
                    start = span.alternative
                branch = "истина" if matched else "ложь"
                part = {**part, "branch": branch}
                emit("branch", {**part, "value": value, "range": (start, end)})
            else:
                emit("loop", part)
            subtree = tuple(child for child in span.children if start <= child.first <= child.last <= end)
            yield from walk_flow(start, end, subtree, steps, readings, emit, (*path, part))
        index = span.last + 1
