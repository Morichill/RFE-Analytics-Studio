from dataclasses import replace
from math import isfinite, sqrt
from statistics import median
from uuid import uuid4

from .experiment import Recipe, Step
from .planning import Limit


METHODS = {"electro_optical": 1, "light_impedance": 1, "supply_transient": 1, "samples": 1}
SERIES_PREFIX = "Серия образцов · "


def build_method(kind, current, data):
    if kind not in METHODS:
        raise ValueError("Неизвестная методика")
    title = {"electro_optical": "Оптический отклик под напряжением", "light_impedance": "Импеданс при освещении",
             "supply_transient": "Переходный процесс питания"}[kind]
    guard = data["current"]
    channel = data["channel"]
    volts = data["volts"]
    if not isinstance(volts, list) or not 1 <= len(volts) <= 80:
        raise ValueError("Укажите от 1 до 80 напряжений")
    stabilize = data.get("hold_s", 0.3)
    if kind == "supply_transient" and len(volts) != 1:
        raise ValueError("Для переходного процесса задайте одну уставку")
    steps = []

    def add(device, action, settings, limit=None):
        steps.append(Step(device, action, settings, limit=limit, target=data.get("targets", {}).get(device, ""),
                          origin=f"{kind}/v{METHODS[kind]}", id=uuid4().hex))

    for point in volts:
        add("owon", "set", {"channel": channel, "volts": point, "amps": guard})
        if kind == "supply_transient":
            scope = data["scope_channel"]
            add("rigol", "trigger", {"channel": scope, "slope": data.get("slope", "POS"),
                                     "trigger_level": data["trigger_v"], "trigger_mode": "NORM"})
            add("rigol", "single_ready", {"trigger_timeout": data.get("timeout_s", 3)})
        add("owon", "output_on", {"channel": channel})
        if kind == "supply_transient":
            add("rigol", "trigger_capture", {"channel": scope, "trigger_timeout": data.get("timeout_s", 3)})
        else:
            add("wait", "wait", {"seconds": stabilize})
            margin = float(data.get("voltage_tolerance", 0.1))
            if not isfinite(margin) or margin <= 0:
                raise ValueError("Допуск напряжения должен быть положительным")
            add("owon", "measure", {"channel": channel}, Limit("U", float(point) - margin, float(point) + margin))
            optical = data.get("optical", {})
            intensity = data.get("intensity_min")
            if kind == "light_impedance" and intensity is None:
                raise ValueError("Для подтверждения освещения задайте минимум оптической интенсивности")
            add("s100", "capture", optical, Limit("Интенсивность", float(intensity)) if intensity is not None else None)
            if kind == "light_impedance":
                add("e7", "segments", {"segments": data["segments"], "settle": data.get("settle_s", 0.2)})
        add("owon", "output_off", {"channel": channel})
    return Recipe(title, 1, tuple(steps), metadata=current.metadata, sample=current.sample,
                  disk_reserve_mib=current.disk_reserve_mib, telemetry=current.telemetry, services=current.services,
                  sync=current.sync, storage_mode=current.storage_mode).normalized()


def sample_series(recipe, samples, operator):
    if not samples or not operator.strip():
        raise ValueError("Укажите образцы и оператора серии")
    return tuple(replace(recipe, name=f"{recipe.name} · {sample.code} · {number}", sample=sample,
                         revision="", metadata=replace(recipe.metadata, sample=sample.code,
                                                        operator=operator,
                                                        notes=f"{SERIES_PREFIX}{number}\n{recipe.metadata.notes}"[:2000])).normalized()
                 for number, sample in enumerate(samples, 1))


def compare_methods(first, second, relative_tolerance=1e-6):
    if not 0 <= relative_tolerance <= 0.1:
        raise ValueError("Допуск сопоставления частоты должен быть от 0 до 10%")
    left = sorted(zip(first.x, first.y, strict=True))
    right = sorted(zip(second.x, second.y, strict=True))
    delta = []
    i = j = 0
    while i < len(left) and j < len(right):
        x1, y1 = left[i]
        x2, y2 = right[j]
        if abs(x1 - x2) <= relative_tolerance * max(abs(x1), abs(x2), 1e-12):
            delta.append([x1, x2, y1, y2, y2 - y1])
            i += 1
            j += 1
        elif x1 < x2:
            i += 1
        else:
            j += 1
    if not delta:
        raise ValueError("В выбранных рядах нет сопоставимых частот")
    return {"columns": ["x1", "x2", "y1", "y2", "delta"], "data": delta, "matched": len(delta),
            "unmatched_first": len(left) - len(delta), "unmatched_second": len(right) - len(delta),
            "median_delta": median(row[-1] for row in delta),
            "rmse": sqrt(sum(row[-1] ** 2 for row in delta) / len(delta)), "tolerance": relative_tolerance}
