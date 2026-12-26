from dataclasses import dataclass, replace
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
    minimum: int | float | None = None
    maximum: int | float | None = None

    def parse(self, value):
        try:
            if self.type == "integer":
                object_value = value if type(value) is int else int(str(value))
                if abs(object_value) > 10**18:
                    raise ValueError
            elif self.type == "number":
                object_value = float(str(value).replace(",", "."))
                if not isfinite(object_value):
                    raise ValueError
            else:
                if not isinstance(value, str) or len(value) > 500:
                    raise ValueError
                object_value = value
        except (ValueError, OverflowError) as error:
            raise ValueError(f"{self.name} · значение должно соответствовать типу «{TYPES[self.type]}»") from error
        return object_value

    def normalized(self):
        if not valid_name(self.name):
            raise ValueError(f"{self.name} · используйте латинские буквы, цифры и подчёркивания")
        if self.type not in TYPES:
            raise ValueError(f"{self.name} · неизвестный тип переменной")
        if self.type == "text" and (self.minimum is not None or self.maximum is not None):
            raise ValueError(f"{self.name} · диапазон допустим только для числового параметра")
        value = self.parse(self.value)
        minimum = self.parse(self.minimum) if self.minimum is not None else None
        maximum = self.parse(self.maximum) if self.maximum is not None else None
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ValueError(f"{self.name} · минимум превышает максимум")
        if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
            raise ValueError(f"{self.name} · {value} · допустимый диапазон {self.format_range(minimum, maximum)}")
        return replace(self, value=value, minimum=minimum, maximum=maximum)

    @staticmethod
    def format_range(minimum, maximum):
        return f"[{minimum if minimum is not None else '−∞'}, {maximum if maximum is not None else '+∞'}]"

    def snapshot(self):
        result = {"type": self.type, "value": self.value}
        if self.minimum is not None:
            result["minimum"] = self.minimum
        if self.maximum is not None:
            result["maximum"] = self.maximum
        return result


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
