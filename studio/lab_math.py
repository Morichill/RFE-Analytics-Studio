import ast
from dataclasses import asdict, dataclass
from functools import lru_cache
from math import isfinite
import operator
import re

import numpy as np


MAX_POINTS = 200_000
CHANNEL_INPUTS = tuple(f"ch{i}" for i in range(1, 7))
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}")
OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
             ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod}


def vectors(x, y, minimum=2):
    if x.ndim != 1 or x.shape != y.shape or len(x) < minimum or np.any(np.diff(x) <= 0):
        raise ValueError("Нужны два ряда одинаковой длины с возрастающей осью X")


def positive_integer(value, minimum, maximum):
    if value.ndim or not float(value).is_integer() or not minimum <= value <= maximum:
        raise ValueError(f"Допустимо целое число от {minimum} до {maximum}")
    return int(value)


def moving_mean(y, width):
    if y.ndim != 1:
        raise ValueError("Скользящее среднее требует числового ряда")
    width = positive_integer(width, 1, len(y))
    indices = np.arange(len(y))
    left = np.maximum(0, indices - width // 2)
    right = np.minimum(len(y), indices + (width + 1) // 2)
    accumulated = np.r_[0, np.cumsum(y)]
    return (accumulated[right] - accumulated[left]) / (right - left)


def derivative(x, y):
    vectors(x, y)
    return np.gradient(y, x)


def integral(x, y):
    vectors(x, y)
    return np.r_[0, np.cumsum(np.diff(x) * (y[1:] + y[:-1]) / 2)]


def detrend(x, y):
    vectors(x, y)
    center = x - np.mean(x)
    return y - np.mean(y) - center * np.dot(center, y - np.mean(y)) / np.dot(center, center)


def sampling(x, width):
    vectors(x, x, 8)
    dt = np.diff(x)
    step = float(np.mean(dt))
    if not np.allclose(dt, step, rtol=0.005, atol=0):
        raise ValueError("Спектральная плотность требует равномерной дискретизации в секундах")
    return step, positive_integer(width, 8, min(len(x), 8192))


def psd(x, y, width):
    vectors(x, y, 8)
    step, width = sampling(x, width)
    window = np.hanning(width)
    powers = np.zeros(width // 2 + 1)
    starts = range(0, len(y) - width + 1, width // 2)
    for start in starts:
        segment = y[start:start + width]
        powers += np.abs(np.fft.rfft((segment - np.mean(segment)) * window)) ** 2
    powers *= step / (np.dot(window, window) * len(starts))
    powers[1:-1 if width % 2 == 0 else None] *= 2
    return powers


def frequency_axis(x, width):
    step, width = sampling(x, width)
    return np.fft.rfftfreq(width, step)


def correlate(left, right):
    if left.ndim != 1 or right.ndim != 1 or left.shape != right.shape or len(left) < 2:
        raise ValueError("Корреляция требует двух рядов одинаковой длины")
    left, right = left - np.mean(left), right - np.mean(right)
    norm = np.linalg.norm(left) * np.linalg.norm(right)
    if norm == 0:
        raise ValueError("Корреляция постоянного ряда не определена")
    return np.dot(left, right) / norm


BUILTINS = {
    "mean": np.mean, "median": np.median, "std": np.std, "rms": lambda y: np.sqrt(np.mean(y**2)),
    "min": np.min, "max": np.max, "abs": np.abs, "sqrt": np.sqrt, "log": np.log, "log10": np.log10,
    "exp": np.exp, "sin": np.sin, "cos": np.cos, "movmean": moving_mean, "gradient": derivative,
    "cumtrapz": integral, "detrend": detrend, "welch": psd, "freqaxis": frequency_axis, "corr": correlate,
}
ARG_COUNTS = {"movmean": 2, "gradient": 2, "cumtrapz": 2, "detrend": 2, "corr": 2, "welch": 3, "freqaxis": 2}


@lru_cache(maxsize=256)
def compile_source(source):
    if not isinstance(source, str) or not source.strip() or len(source) > 4000:
        raise ValueError("Введите код анализа длиной до 4000 символов")
    try:
        tree = ast.parse(source.strip(), mode="exec")
    except SyntaxError as error:
        raise ValueError(f"Строка {error.lineno} · неверный синтаксис") from error
    allowed = (ast.Module, ast.Assign, ast.Name, ast.Store, ast.Load, ast.Constant, ast.BinOp, ast.UnaryOp,
               ast.UAdd, ast.USub, ast.Call, *OPERATORS)
    if len(tree.body) > 16 or sum(1 for _ in ast.walk(tree)) > 250:
        raise ValueError("В функции допустимо до 16 присваиваний и 250 элементов выражений")
    for node in ast.walk(tree):
        good = isinstance(node, allowed)
        if isinstance(node, ast.Assign):
            good = len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
        elif isinstance(node, ast.Name):
            good = bool(NAME.fullmatch(node.id))
        elif isinstance(node, ast.Call):
            good = isinstance(node.func, ast.Name) and not node.keywords and len(node.args) <= 6
        elif isinstance(node, ast.Constant):
            good = type(node.value) in (float, int)
        if not good:
            raise ValueError(f"Строка {getattr(node, 'lineno', '?')} · допустимы присваивания, числа, арифметика и вызовы функций")
    if any(not isinstance(node, ast.Assign) for node in tree.body) or not any(
        node.targets[0].id == "out" for node in tree.body
    ):
        raise ValueError("Сохраните итог в переменную out")
    return tuple(tree.body)


@dataclass(frozen=True)
class LabFunction:
    name: str
    arguments: tuple[str, ...]
    source: str

    def normalized(self):
        if not isinstance(self.name, str) or not NAME.fullmatch(self.name) or self.name in BUILTINS:
            raise ValueError("Укажите уникальное имя функции латиницей")
        if not isinstance(self.arguments, (tuple, list)):
            raise ValueError("Аргументы функции должны быть списком имён")
        arguments = tuple(self.arguments)
        if (not 1 <= len(arguments) <= 6 or any(not isinstance(arg, str) or not NAME.fullmatch(arg)
                or arg in BUILTINS or arg in {"out", "axis", "pi"} for arg in arguments)
                or len(set(arguments)) != len(arguments)):
            raise ValueError("Допустимо от одного до шести уникальных входных имён")
        compile_source(self.source)
        return LabFunction(self.name, arguments, self.source.strip())


def called_functions(function):
    return tuple(sorted({node.func.id for line in compile_source(function.source) for node in ast.walk(line)
                         if isinstance(node, ast.Call) and node.func.id not in BUILTINS}))


@dataclass(frozen=True)
class VersionedFunction:
    id: str
    function: LabFunction
    pins: dict[str, str]


@dataclass(frozen=True)
class FunctionSnapshot:
    entry: str
    pins: dict[str, str]
    versions: tuple[VersionedFunction, ...]

    def record(self):
        return asdict(self)

    @classmethod
    def from_record(cls, record, root):
        versions = tuple(VersionedFunction(row["id"], LabFunction(**row["function"]).normalized(), row["pins"])
                         for row in record["versions"])
        entry = record["entry"]
        pins = record["pins"]
        if not isinstance(entry, str) or (entry and not revision_id(entry)):
            raise ValueError("Некорректный идентификатор редакции функции")
        known = {version.id: version.function.name for version in versions}
        if len(known) != len(versions) or any(not revision_id(key) for key in known):
            raise ValueError("Дублируются или повреждены редакции функций")
        for version in versions:
            if version.id == entry and (version.function != root or version.pins != pins):
                raise ValueError("Снимок исходной редакции функции не совпадает с её определением")
        for function, bindings in ((root, pins), *((version.function, version.pins) for version in versions)):
            if (not isinstance(bindings, dict) or bindings.keys() - set(called_functions(function))
                    or any(not isinstance(key, str) or known.get(key) != name for name, key in bindings.items())):
                raise ValueError("Некорректные привязки редакций зависимостей")
        return cls(entry, pins, versions)


def revision_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


def input_bindings(text, count, channels=()):
    """Resolve the editor's positional argument sources."""
    if not text.strip():
        if count <= 2:
            return ("y",) if count == 1 else ("x", "y")
        raise ValueError("Укажите источник для каждого аргумента")
    sources = tuple(value.strip() for value in text.split(","))
    if len(sources) != count:
        raise ValueError("Число источников должно совпадать с числом аргументов")
    available = {"x", "y", *channels}
    values = []
    for source in sources:
        if source in available:
            values.append(source)
            continue
        if source in CHANNEL_INPUTS:
            raise ValueError(f"{source} · канал не выбран для анализа")
        try:
            value = float(source)
        except ValueError:
            message = "Источником может быть x, y, выбранный канал или конечное число" if channels else (
                "Источником может быть x, y или конечное число"
            )
            raise ValueError(message) from None
        if not isfinite(value):
            raise ValueError("Источником может быть x, y или конечное число")
        values.append(value)
    return tuple(values)


def numeric(value):
    array = np.asarray(value, dtype=float)
    if array.ndim > 1 or not 1 <= array.size <= MAX_POINTS or not np.all(np.isfinite(array)):
        raise ValueError("Результат должен быть конечным числом или одномерным рядом до 200 000 точек")
    return array


def compute(function, inputs, library=(), *, snapshot=None):
    function = function.normalized()
    functions = {item.name: item.normalized() for item in library} if snapshot is None else {}
    if snapshot is None:
        functions[function.name] = function
    versions = {item.id: item for item in snapshot.versions} if snapshot is not None else {}
    budget = 64

    def run(spec, provided, stack, pins, identity):
        nonlocal budget
        if identity in stack or len(stack) >= 8:
            raise ValueError("Обнаружена рекурсия или слишком глубокий вызов функции")
        if len(provided) != len(spec.arguments):
            raise ValueError(f"{spec.name} · ожидается аргументов: {len(spec.arguments)}")
        context = dict(zip(spec.arguments, provided, strict=True))
        context["pi"] = np.asarray(np.pi)

        def expression(node):
            nonlocal budget
            if isinstance(node, ast.Constant):
                return numeric(node.value)
            if isinstance(node, ast.Name):
                if node.id not in context:
                    raise ValueError(f"Неизвестная переменная {node.id}")
                return context[node.id]
            if isinstance(node, ast.UnaryOp):
                value = expression(node.operand)
                return -value if isinstance(node.op, ast.USub) else value
            if isinstance(node, ast.BinOp):
                return numeric(OPERATORS[type(node.op)](expression(node.left), expression(node.right)))
            budget -= 1
            if budget < 0:
                raise ValueError("Слишком много вызовов функций")
            name = node.func.id
            values = [expression(argument) for argument in node.args]
            if name in BUILTINS:
                if len(values) != ARG_COUNTS.get(name, 1):
                    raise ValueError(f"{name} · неверное число аргументов")
                return numeric(BUILTINS[name](*values))
            if pins is not None:
                version = versions.get(pins.get(name))
                if version is not None:
                    return run(version.function, values, (*stack, identity), version.pins, version.id)["out"]
            elif name in functions:
                return run(functions[name], values, (*stack, identity), None, name)["out"]
            raise ValueError(f"Неизвестная функция {name}")

        for line in compile_source(spec.source):
            target = line.targets[0].id
            try:
                if target in spec.arguments or target == "pi":
                    raise ValueError(f"Входная переменная {target} доступна для чтения")
                context[target] = numeric(expression(line.value))
            except (ArithmeticError, ValueError, TypeError) as error:
                raise ValueError(f"{spec.name} · строка {line.lineno} · {error}") from error
        return context

    with np.errstate(divide="raise", invalid="raise", over="raise", under="ignore"):
        result = run(function, [numeric(value) for value in inputs], (), snapshot.pins if snapshot is not None else None,
                     (snapshot.entry or function.name) if snapshot is not None else function.name)
    return (result["out"], result.get("axis"),
            {name.removeprefix("metric_"): float(value) for name, value in result.items()
             if name.startswith("metric_") and value.ndim == 0})


TEMPLATES = {
    "Скользящее среднее и СКЗ": "out = movmean(y, 15)\nmetric_rms = rms(out)",
    "Производная": "out = gradient(x, y)",
    "Интеграл": "out = cumtrapz(x, y)",
    "Убрать линейный тренд": "out = detrend(x, y)",
    "Спектральная плотность Уэлча": "axis = freqaxis(x, 256)\nout = welch(x, y, 256)",
}
