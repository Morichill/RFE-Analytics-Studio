import ast
from dataclasses import dataclass, field
from functools import lru_cache
import math
import operator

from .quantities import Quantity, SCALAR, parse_unit
from .variables import valid_name


OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
             ast.Div: operator.truediv, ast.Pow: operator.pow}
FUNCTIONS = {"abs": 1, "sqrt": 1, "min": 2, "max": 2, "q": 2}


@lru_cache(maxsize=256)
def compile_formula(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 400:
        raise ValueError("Введите формулу длиной до 400 символов")
    try:
        tree = ast.parse(text.strip(), mode="eval").body
    except (SyntaxError, ValueError, RecursionError) as error:
        raise ValueError("Неверная запись формулы") from error
    names = set()

    def inspect(node, depth=0):
        if depth > 30:
            raise ValueError("Формула слишком вложена")
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            Quantity(float(node.value))
            return
        if isinstance(node, ast.Name) and valid_name(node.id):
            names.add(node.id)
            return
        if isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
            children = (node.left, node.right)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            children = (node.operand,)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and len(node.args) == FUNCTIONS.get(node.func.id) and not node.keywords):
            if node.func.id == "q":
                unit = node.args[1]
                if not isinstance(unit, ast.Constant) or not isinstance(unit.value, str):
                    raise ValueError('Укажите единицу строкой, например q(500, "мВ")')
                parse_unit(unit.value)
                inspect(node.args[0], depth + 1)
                return
            children = node.args
        else:
            raise ValueError("Допустимы числа, имена, арифметика и функции abs, sqrt, min, max и q")
        for child in children:
            inspect(child, depth + 1)

    try:
        inspect(tree)
    except OverflowError as error:
        raise ValueError("Число в формуле вышло за допустимый диапазон") from error
    return tree, frozenset(names)


def evaluate(text, inputs):
    tree, names = compile_formula(text)
    missing = names - inputs.keys()
    if missing:
        raise ValueError(f"Нет входных значений: {', '.join(sorted(missing))}")

    def same_dimension(left, right):
        if left.dimension != right.dimension:
            raise ValueError("Операнды должны иметь одинаковую размерность")

    def calculate(node):
        if isinstance(node, ast.Constant):
            return Quantity(float(node.value))
        if isinstance(node, ast.Name):
            return inputs[node.id]
        if isinstance(node, ast.UnaryOp):
            operand = calculate(node.operand)
            return Quantity(-operand.value if isinstance(node.op, ast.USub) else operand.value, operand.dimension)
        if isinstance(node, ast.Call):
            first = calculate(node.args[0])
            function = node.func.id
            if function == "q":
                return Quantity.from_unit(first.to_unit(""), node.args[1].value)
            if function == "abs":
                return Quantity(abs(first.value), first.dimension)
            if function == "sqrt":
                if first.value < 0 or any(power % 2 for power in first.dimension):
                    raise ValueError("Квадратный корень требует неотрицательного числа и чётных степеней размерности")
                return Quantity(math.sqrt(first.value), tuple(power // 2 for power in first.dimension))
            second = calculate(node.args[1])
            same_dimension(first, second)
            return (min if function == "min" else max)(first, second, key=lambda quantity: quantity.value)
        left, right = calculate(node.left), calculate(node.right)
        operation = type(node.op)
        if operation in (ast.Add, ast.Sub):
            same_dimension(left, right)
            dimension = left.dimension
        elif operation == ast.Pow:
            if right.dimension != SCALAR or not float(right.value).is_integer() or abs(right.value) > 12:
                raise ValueError("Степень должна быть целым числом от −12 до 12 без единицы")
            dimension = tuple(power * int(right.value) for power in left.dimension)
        else:
            sign = 1 if operation == ast.Mult else -1
            dimension = tuple(a + sign * b for a, b in zip(left.dimension, right.dimension, strict=True))
        return Quantity(OPERATORS[operation](left.value, right.value), dimension)

    try:
        return calculate(tree)
    except ZeroDivisionError as error:
        raise ValueError("Деление на ноль в формуле") from error
    except OverflowError as error:
        raise ValueError("Результат формулы вышел за числовой диапазон") from error


@dataclass(frozen=True)
class Calculation:
    name: str
    expression: str
    unit: str = ""
    columns: dict[str, str] = field(default_factory=dict)

    def normalized(self):
        if not valid_name(self.name) or not isinstance(self.columns, dict):
            raise ValueError("Укажите имя вычисляемого значения латиницей")
        _, names = compile_formula(self.expression)
        if (names != self.columns.keys()
                or any(not isinstance(key, str) or not key.strip() for key in self.columns.values())):
            raise ValueError(f"{self.name} · сопоставьте все имена формулы с входными столбцами")
        if not isinstance(self.unit, str):
            raise ValueError("Единица формулы должна быть строкой")
        parse_unit(self.unit)
        return Calculation(self.name, self.expression.strip(), self.unit.strip(),
                           {alias: key.strip() for alias, key in self.columns.items()})


def ordered_calculations(entries):
    pending = {}
    for entry in entries:
        item = (Calculation(**entry) if isinstance(entry, dict) else entry).normalized()
        if item.name in pending:
            raise ValueError(f"Дублируется вычисляемое значение {item.name}")
        pending[item.name] = item
    ordered = []
    while pending:
        ready = [name for name, item in pending.items() if not (set(item.columns.values()) & pending.keys())]
        if not ready:
            raise ValueError(f"Циклическая зависимость: {', '.join(pending)}")
        ordered.extend(pending.pop(name) for name in ready)
    return tuple(ordered)


def calculate_columns(entries, values, units):
    values, units = dict(values), dict(units)
    for item in entries:
        try:
            if item.name in values:
                raise ValueError("имя совпало с существующим параметром")
            inputs = {}
            for alias, column in item.columns.items():
                value = values.get(column)
                if type(value) not in (int, float):
                    raise ValueError(f"столбец «{column}» не содержит числа")
                inputs[alias] = Quantity.from_unit(value, units.get(column, ""))
            values[item.name] = evaluate(item.expression, inputs).to_unit(item.unit)
            units[item.name] = item.unit
        except ValueError as error:
            raise ValueError(f"{item.name} · {error}") from error
    return values, units
