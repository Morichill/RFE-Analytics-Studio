from dataclasses import dataclass
from math import isfinite
import re


TYPES = {"integer": "Целое", "number": "Число", "text": "Текст"}


def valid_name(name):
    return isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,47}", name) is not None


@dataclass(frozen=True)
class Variable:
    name: str
    type: str
    value: int | float | str

    def normalized(self):
        if not valid_name(self.name):
            raise ValueError(f"{self.name} · используйте латинские буквы, цифры и подчёркивания")
        if self.type not in TYPES:
            raise ValueError(f"{self.name} · неизвестный тип переменной")
        try:
            if self.type == "integer":
                if type(self.value) is not int:
                    object_value = int(str(self.value))
                else:
                    object_value = self.value
                if abs(object_value) > 10**18:
                    raise ValueError
            elif self.type == "number":
                object_value = float(str(self.value).replace(",", "."))
                if not isfinite(object_value):
                    raise ValueError
            else:
                if not isinstance(self.value, str) or len(self.value) > 500:
                    raise ValueError
                object_value = self.value
        except (ValueError, OverflowError) as error:
            raise ValueError(f"{self.name} · значение должно соответствовать типу «{TYPES[self.type]}»") from error
        return Variable(self.name, self.type, object_value)


def normalize_variables(entries):
    if not isinstance(entries, (tuple, list)) or len(entries) > 256:
        raise ValueError("Допустимо до 256 переменных проекта")
    values = {}
    for entry in entries:
        if not isinstance(entry, Variable):
            raise ValueError("Некорректная запись переменной")
        variable = entry.normalized()
        if variable.name in values:
            raise ValueError(f"Дублируется переменная {variable.name}")
        values[variable.name] = variable
    return tuple(values.values())
