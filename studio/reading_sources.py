from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class ReadingSource:
    step_id: str
    parameter: str
    unit: str = ""

    def normalized(self):
        if (not isinstance(self.step_id, str) or len(self.step_id) != 32
                or self.step_id.strip("0123456789abcdef")):
            raise ValueError("Укажите источник показания")
        if not isinstance(self.parameter, str) or not 1 <= len(self.parameter.strip()) <= 80:
            raise ValueError("Укажите имя параметра результата")
        if not isinstance(self.unit, str) or len(self.unit.strip()) > 25:
            raise ValueError("Недопустимая единица показания")
        return ReadingSource(self.step_id, self.parameter.strip(), self.unit.strip())

    def value_from(self, result, row):
        if result is None:
            raise ValueError(f"Шаг {row} не дал результата в этом цикле")
        values, units, measurement = result
        value = values.get(self.parameter)
        if type(value) not in (int, float) or not isfinite(value):
            raise ValueError(f"Шаг {row} · «{self.parameter}» не содержит числового показания")
        unit = units.get(self.parameter, "")
        if unit != self.unit:
            raise ValueError(f"Шаг {row} · «{self.parameter}» · единица «{unit or 'без единицы'}», "
                             f"ожидалась «{self.unit or 'без единицы'}»")
        return value, measurement
