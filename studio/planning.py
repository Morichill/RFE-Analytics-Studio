import csv
from dataclasses import dataclass
from math import isfinite
import re


MAX_RECIPE_STEPS = 20_000


@dataclass(frozen=True)
class Limit:
    parameter: str
    minimum: float | None = None
    maximum: float | None = None
    stop_on_fail: bool = True

    def normalized(self):
        if not isinstance(self.parameter, str) or not self.parameter.strip():
            raise ValueError("Укажите имя параметра для проверки допуска")
        if self.minimum is None and self.maximum is None:
            raise ValueError("Укажите хотя бы одну границу допуска")
        for value in (self.minimum, self.maximum):
            if value is not None and (type(value) not in (int, float) or not isfinite(value)):
                raise ValueError("Границы допуска должны быть конечными числами")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("Минимум допуска превышает максимум")
        if type(self.stop_on_fail) is not bool:
            raise ValueError("Некорректное действие при выходе за допуск")
        return Limit(self.parameter.strip(), self.minimum, self.maximum, self.stop_on_fail)

    def evaluate(self, values):
        value = values.get(self.parameter)
        if type(value) not in (int, float) or not isfinite(value):
            raise ValueError(f"Допуск · «{self.parameter}» отсутствует или не является числом")
        passed = ((self.minimum is None or value >= self.minimum)
                  and (self.maximum is None or value <= self.maximum))
        return value, passed


@dataclass(frozen=True)
class RunMetadata:
    sample: str = ""
    operator: str = ""
    notes: str = ""

    def normalized(self):
        if any(not isinstance(value, str) or len(value) > size
               for value, size in ((self.sample, 120), (self.operator, 120), (self.notes, 2000))):
            raise ValueError("Длина полей: образец и оператор до 120 символов, заметки до 2000")
        return RunMetadata(self.sample.strip(), self.operator.strip(), self.notes.strip())


def parse_column(column):
    match = re.fullmatch(r"([1-9]\d{0,4})\.([a-z][a-z0-9_]*)", column)
    if not match or int(match[1]) > MAX_RECIPE_STEPS:
        raise ValueError(f"Столбец «{column}» должен иметь вид 1.frequency")
    return int(match[1]), match[2]


def load_cycle_table(path):
    with open(path, newline="", encoding="utf-8-sig") as stream:
        header_line = stream.readline()
        stream.seek(0)
        delimiter = ";" if ";" in header_line else ","
        reader = csv.reader(stream, delimiter=delimiter, strict=True)
        columns = [cell.strip() for cell in next(reader, [])]
        if not columns or len(set(columns)) != len(columns):
            raise ValueError("Укажите уникальные столбцы таблицы циклов")
        for column in columns:
            parse_column(column)
        records = []
        for row in reader:
            if not row or not any(cell.strip() for cell in row):
                continue
            if len(row) != len(columns):
                raise ValueError(f"Строка {reader.line_num}: число значений не совпадает с заголовком")
            values = {column: cell.strip().replace(",", ".") for column, cell in zip(columns, row, strict=True)}
            if not any(values.values()):
                continue
            records.append({column: value for column, value in values.items() if value})
            if len(records) > 10000:
                raise ValueError("Допустимо не более 10 000 строк циклов")
        if not records:
            raise ValueError("В таблице циклов нет значений")
        return tuple(records)
