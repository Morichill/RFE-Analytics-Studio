from dataclasses import dataclass
import json
from pathlib import Path
from time import perf_counter

from .datasets import atomic_json
from .formulas import compile_formula, evaluate
from .quantities import Quantity
from .scpi_profiles import KINDS


ORIGINAL_CARDS = ("s100", "rigol", "e7", "gw", "owon")
CARDS = ORIGINAL_CARDS + KINDS


@dataclass(frozen=True)
class ViewSettings:
    order: tuple = CARDS
    columns: int = 2
    metrics: dict | None = None

    def normalized(self):
        order = tuple(self.order)
        if not order or len(order) != len(set(order)) or set(order) - set(CARDS) or self.columns not in (1, 2, 3):
            raise ValueError("Укажите уникальные карточки и число колонок 1–3")
        for kind, item in (self.metrics or {}).items():
            if kind not in CARDS or not isinstance(item, dict):
                raise ValueError("Некорректная закреплённая метрика")
            _, names = compile_formula(item["formula"])
            if names - {"value"} or not item["parameter"].strip():
                raise ValueError("Формула карточки использует переменную value")
        return ViewSettings(order, self.columns, self.metrics or {})

    @classmethod
    def load(cls, path):
        if not Path(path).exists():
            return cls().normalized()
        return cls(**json.loads(Path(path).read_text(encoding="utf-8"))).normalized()

    def save(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(path, {"order": self.order, "columns": self.columns, "metrics": self.metrics})


class PinnedMetric:
    def __init__(self):
        self.value = None
        self.last = None

    def update(self, result, config):
        if not config:
            return ""
        key = config["parameter"]
        value = result.values.get(key)
        if type(value) not in (int, float):
            return self.label()
        unit = config.get("unit", result.units.get(key, ""))
        try:
            computed = evaluate(config["formula"], {"value": Quantity.from_unit(value, result.units.get(key, ""))})
            converted = computed.to_unit(unit)
            digits = max(1, min(12, int(config.get("digits", 6))))
            self.value = f"{key} · {converted:.{digits}g} {unit}".strip()
            self.last = perf_counter()
        except (ValueError, TypeError) as error:
            self.value = str(error)
            self.last = perf_counter()
        return self.label()

    def label(self):
        if self.value is None:
            return "Ожидает данных"
        return self.value + (" · данные устарели" if perf_counter() - self.last > 30 else "")
