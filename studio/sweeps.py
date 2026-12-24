from dataclasses import dataclass, replace
from math import ceil, exp, floor, log, prod
from random import Random

from .model import ACTIONS
from .quantities import parse_setting


MAX_CYCLES = 10000
ROUNDING = {"nearest": round, "floor": floor, "ceil": ceil}


@dataclass(frozen=True)
class Axis:
    step_id: str
    parameter: str
    group: str = ""
    scale: str = "linear"
    first: float | str = 0
    last: float | str = 1
    count: int = 2
    rounding: str = "nearest"
    values: tuple = ()

    def compile(self, spec):
        if not isinstance(self.group, str) or len(self.group.strip()) > 60:
            raise ValueError("Имя группы должно содержать до 60 символов")
        if self.scale not in ("linear", "log", "list") or self.rounding not in ROUNDING:
            raise ValueError("Некорректный генератор или округление")
        if self.scale == "list":
            if not isinstance(self.values, (tuple, list)) or not 1 <= len(self.values) <= MAX_CYCLES:
                raise ValueError("Укажите от 1 до 10 000 значений")
            return replace(self, group=self.group.strip(), values=tuple(self.values)), tuple(
                spec.parse(value) for value in self.values
            )
        if type(self.count) is not int or not 2 <= self.count <= MAX_CYCLES:
            raise ValueError("Генератору нужны от 2 до 10 000 точек")
        if isinstance(self.first, bool) or isinstance(self.last, bool):
            raise ValueError("Границы должны быть числами")
        try:
            first = float(parse_setting(self.first, spec.unit))
            last = float(parse_setting(self.last, spec.unit))
        except (ValueError, TypeError, OverflowError) as error:
            raise ValueError("Не удалось прочитать границы оси") from error
        low, high = spec.limits
        if not low <= first < last <= high:
            raise ValueError(f"Границы должны возрастать и находиться в диапазоне {low:g}…{high:g}")
        if self.scale == "log" and first <= 0:
            raise ValueError("Логарифмической оси нужны положительные границы")
        if self.scale == "log":
            start_log, stop_log = log(first), log(last)
            samples = (exp(start_log + (stop_log - start_log) * i / (self.count - 1))
                       for i in range(1, self.count - 1))
        else:
            samples = (first + (last - first) * i / (self.count - 1) for i in range(1, self.count - 1))
        points = (first, *samples, last)
        integer = type(spec.default) is int
        if integer:
            points = tuple(ROUNDING[self.rounding](point) for point in points)
        values = tuple(spec.parse(point) for point in points)
        if len(set(values)) != len(values):
            raise ValueError("Генератор даёт совпадающие точки. Уменьшите число точек или расширьте диапазон")
        return replace(self, group=self.group.strip(), values=()), values


@dataclass(frozen=True)
class SweepPlan:
    axes: tuple[Axis, ...]
    return_pass: bool = False
    repeat_turn: bool = False
    seed: int | None = None
    shuffle: str = "all"

    @classmethod
    def from_data(cls, data):
        return cls(**{**data, "axes": tuple(Axis(**axis) for axis in data["axes"])})

    def compile(self, steps):
        if not 1 <= len(self.axes) <= 24:
            raise ValueError("Добавьте от 1 до 24 осей развёртки")
        if self.seed is not None and (type(self.seed) is not int or not -(2**63) <= self.seed < 2**63):
            raise ValueError("Seed должен быть знаковым 64-битным целым числом")
        if type(self.return_pass) is not bool or type(self.repeat_turn) is not bool or self.shuffle not in ("all", "inner"):
            raise ValueError("Некорректный режим прохода")
        available = {step.id: (number, step) for number, step in enumerate(steps, 1) if step.id and step.enabled}
        groups, axes, targets = {}, [], set()
        for axis in self.axes:
            if axis.step_id not in available:
                raise ValueError(f"Ось {axis.parameter} · ссылочный шаг отсутствует или выключен")
            row, step = available[axis.step_id]
            spec = next((p for p in ACTIONS[step.kind][step.action].parameters
                         if p.key == axis.parameter and p.limits is not None), None)
            if spec is None:
                raise ValueError(f"Шаг {row} · {axis.parameter} · требуется числовое поле")
            key = f"{row}.{axis.parameter}"
            if key in targets:
                raise ValueError(f"Уже задана ось для поля {key}")
            targets.add(key)
            try:
                axis, values = axis.compile(spec)
            except ValueError as error:
                raise ValueError(f"Ось {key} · {error}") from error
            groups.setdefault(axis.group or len(axes), []).append((key, values))
            axes.append(axis)
        for group, columns in groups.items():
            if len({len(values) for _, values in columns}) > 1:
                raise ValueError(f"Группа «{group}» · связанные оси должны содержать одинаковое число точек")
        columns = tuple(tuple(items) for items in groups.values())
        lengths = tuple(len(items[0][1]) for items in columns)
        size = prod(lengths)
        total = size * (2 if self.return_pass else 1) - (self.return_pass and not self.repeat_turn)
        if total > MAX_CYCLES:
            raise ValueError(f"План содержит {total:,} циклов, допустимо до {MAX_CYCLES:,}")
        normalized = replace(self, axes=tuple(axes))
        return CompiledSweep(normalized, columns, lengths, size, total)


@dataclass(frozen=True)
class CompiledSweep:
    plan: SweepPlan
    columns: tuple
    lengths: tuple[int, ...]
    size: int
    total: int

    def points(self):
        plan = self.plan
        if plan.seed is None:
            indices = range(self.size)
        else:
            random = Random(plan.seed)
            indices = list(range(self.size))
            width = self.lengths[-1] if plan.shuffle == "inner" else self.size
            for start in range(0, self.size, width):
                group = indices[start:start + width]
                random.shuffle(group)
                indices[start:start + width] = group
        for index in indices:
            yield self.point(index, "прямой")
        if plan.return_pass:
            stop_before = self.size if plan.repeat_turn else self.size - 1
            for index in reversed(indices[:stop_before]):
                yield self.point(index, "обратный")

    def point(self, index, direction):
        offset = index
        digits = []
        for size in reversed(self.lengths):
            offset, position = divmod(offset, size)
            digits.append(position)
        coordinates = tuple(position + 1 for position in reversed(digits))
        values = {key: column[position - 1] for group, position in zip(self.columns, coordinates, strict=True)
                  for key, column in group}
        return {"original_index": index + 1, "coordinates": coordinates, "direction": direction,
                "seed": self.plan.seed, "values": values}
