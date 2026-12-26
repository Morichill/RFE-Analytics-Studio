from dataclasses import replace
from math import isfinite, sqrt
from statistics import median
import re
from uuid import uuid4

from .experiment import Recipe, Step
from .model import ACTIONS
from .planning import Limit
from .run_repeat import start_record
from .variables import normalize_variables


METHODS = {"electro_optical": 2, "light_impedance": 2, "supply_transient": 2}
SERIES_PREFIX = "Серия образцов · "
INTENSITY = "Интенсивность"
DRIFT = "Дрейф пика, %"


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

    def add(device, action, settings, limit=None, phase=""):
        steps.append(Step(device, action, settings, limit=limit, target=data.get("targets", {}).get(device, ""),
                          origin=f"{kind}/v{METHODS[kind]}" + (f"/{phase}" if phase else ""), id=uuid4().hex))

    drift = data.get("drift_percent") if kind == "electro_optical" else None
    if drift is not None and (type(drift) not in (int, float) or not isfinite(drift) or not 0 < drift <= 100):
        raise ValueError("Допустимый дрейф должен быть больше 0 и не выше 100%")
    points = [*volts, volts[0]] if drift is not None else volts
    for index, point in enumerate(points):
        setpoint = ACTIONS["owon"]["set"].parse({"channel": channel, "volts": point, "amps": guard})
        add("owon", "set", setpoint)
        if kind == "supply_transient":
            scope = data["scope_channel"]
            slope = data.get("slope", "POS")
            if slope == "NEG":
                add("owon", "output_on", {"channel": channel})
                add("wait", "wait", {"seconds": stabilize})
            add("rigol", "trigger", {"channel": scope, "slope": slope,
                                     "trigger_level": data["trigger_v"], "trigger_mode": "NORM"})
            add("rigol", "single_ready", {"trigger_timeout": data.get("timeout_s", 3)})
            add("owon", "output_on" if slope == "POS" else "output_off", {"channel": channel})
            add("rigol", "trigger_capture", {"channel": scope, "supply_channel": channel,
                                             "trigger_timeout": data.get("timeout_s", 3)})
            if slope == "POS":
                add("owon", "output_off", {"channel": channel})
        else:
            add("owon", "output_on", {"channel": channel})
            add("wait", "wait", {"seconds": stabilize})
            margin = float(data.get("voltage_tolerance", 0.1))
            if not isfinite(margin) or margin <= 0:
                raise ValueError("Допуск напряжения должен быть положительным")
            volts_set = setpoint["volts"]
            add("owon", "measure", {"channel": channel}, Limit("U", volts_set - margin, volts_set + margin))
            optical = data.get("optical", {})
            intensity = data.get("intensity_min")
            if kind == "light_impedance" and intensity is None:
                raise ValueError("Для подтверждения освещения задайте минимум оптической интенсивности")
            if intensity is not None and (type(intensity) not in (int, float) or not isfinite(intensity) or intensity <= 0):
                raise ValueError("Минимум оптической интенсивности должен быть положительным")
            minimum = Limit(INTENSITY, intensity) if intensity is not None else None
            phase = ""
            if drift is not None:
                phase = "reference" if index == 0 else "drift" if index == len(points) - 1 else ""
            add("s100", "capture", optical, Limit(DRIFT, maximum=drift) if phase == "drift" else minimum, phase)
            if kind == "light_impedance":
                meter = data.get("meter", "e7")
                if meter == "gw":
                    add("gw", "sweep", {"settle": data.get("settle_s", 0.2), **data.get("frequency", {})})
                elif meter == "e7":
                    add("e7", "segments", {"segments": data["segments"], "settle": data.get("settle_s", 0.2)})
                else:
                    raise ValueError("Выберите LCR-метр: gw или e7")
                add("s100", "capture", optical, minimum, "final_light")
            add("owon", "output_off", {"channel": channel})
    return Recipe(title, 1, tuple(steps), metadata=current.metadata, sample=current.sample,
                  disk_reserve_mib=current.disk_reserve_mib, telemetry=current.telemetry, services=current.services,
                  sync=current.sync, storage_mode=current.storage_mode).normalized()


class MethodPoint:
    """Records the measured conditions for each generated method point."""

    def __init__(self):
        self.conditions = {}
        self.reference = None

    @staticmethod
    def origin(step):
        kind, _, version = step.origin.partition("/v")
        version, _, phase = version.partition("/")
        return (kind, phase) if kind in METHODS and version == "2" else (None, "")

    def record(self, method, phase, step, args, device, index, now, result):
        if step.kind == "owon" and step.action == "set":
            self.conditions = {"method": method, "version": 2, "source": device.identity,
                               "source_address": device.address, "channel": args["channel"],
                               "volts_set": args["volts"], "amps_limit": args["amps"], "set_step": index}
        elif step.kind == "owon" and step.action in {"output_on", "output_off"}:
            self.conditions.update(supply_command_completed_at=now, supply_action=step.action)
        elif step.kind == "owon" and step.action == "measure":
            if result.values.get("Выход") != "ВКЛ":
                raise ValueError("OWON · выход для связанного измерения выключен")
            self.conditions.update(volts_read=result.values["U"], voltage_read_at=now)
        elif step.kind == "rigol" and step.action == "trigger":
            self.conditions.update(scope_channel=args["channel"], slope=args["slope"], trigger_level_v=args["trigger_level"])
        elif step.action == "single_ready":
            self.conditions["armed_at"] = now
        elif step.kind == "s100" and step.action == "capture":
            if not result.x or not self.conditions.get("voltage_read_at"):
                raise ValueError("S-100 · отсутствует кадр или подтверждённая уставка OWON")
            intensity = result.values[INTENSITY]
            if phase == "reference":
                if intensity <= 0:
                    raise ValueError("S-100 · опорный пик для оценки дрейфа должен быть положительным")
                self.reference = (intensity, self.conditions["volts_set"])
            elif phase == "drift":
                if self.reference is None or self.conditions["volts_set"] != self.reference[1]:
                    raise ValueError("S-100 · для оценки дрейфа нужен опорный спектр при той же уставке")
                result.values[DRIFT] = abs(intensity - self.reference[0]) / self.reference[0] * 100
                result.units[DRIFT] = "%"
            if method == "light_impedance" and phase != "final_light":
                self.conditions.update(light_intensity=intensity, light_read_at=now, light_step=index)
        elif step.action == "trigger_capture":
            armed = self.conditions.get("armed_at")
            switched = self.conditions.get("supply_command_completed_at")
            if not result.x or not armed or not switched or switched <= armed:
                raise ValueError("Нет кадра, связанного с переключением питания")
            self.conditions.update(trigger_frame_read_at=now, trigger_time_s=0,
                                   trigger_time_source="scope_relative")
            result.values["Время триггера относительно кадра"] = 0
            result.units["Время триггера относительно кадра"] = "с"
        if step.kind in {"s100", "gw", "e7"} or step.action == "trigger_capture":
            result.values["Уставка связанного канала"] = self.conditions["volts_set"]
            result.units["Уставка связанного канала"] = "В"
            if "volts_read" in self.conditions:
                result.values["Измеренное напряжение связанного канала"] = self.conditions["volts_read"]
                result.units["Измеренное напряжение связанного канала"] = "В"
            if method == "light_impedance":
                result.values["Подтверждённая интенсивность источника"] = self.conditions["light_intensity"]
                result.units["Подтверждённая интенсивность источника"] = "отсч."
        return {**self.conditions, "phase": phase}


def method_limit_message(method, parameter):
    if method == "light_impedance" and parameter == INTENSITY:
        return "Световой канал не подтвердил уровень"
    if method == "electro_optical" and parameter in {DRIFT, INTENSITY}:
        return "Оптический сигнал вышел за пределы допуска"
    return f"«{parameter}» вне допуска"


def sample_series(recipe, samples, operator, *, parameters=None):
    if not samples or not operator.strip():
        raise ValueError("Укажите образцы и оператора серии")
    parameters = {} if parameters is None else parameters
    unknown = parameters.keys() - {variable.name for variable in recipe.variables}
    if unknown:
        raise ValueError(f"Неизвестный параметр серии · {', '.join(sorted(unknown))}")
    variables = normalize_variables(tuple(replace(variable, value=parameters.get(variable.name, variable.value))
                                          for variable in recipe.variables))
    series = uuid4().hex
    counts = {}
    plans = []
    for number, sample in enumerate(samples, 1):
        key = sample.code.casefold()
        counts[key] = counts.get(key, 0) + 1
        marker = f"{SERIES_PREFIX}{number} / {len(samples)} · {series} · {counts[key]}"
        plans.append(replace(recipe, name=f"{recipe.name} · {sample.code} · {number}", sample=sample, variables=variables,
                             revision="", metadata=replace(recipe.metadata, sample=sample.code, operator=operator,
                                                           notes=f"{marker}\n{recipe.metadata.notes}"[:2000])).normalized())
    return tuple(plans)


def sample_series_marker(notes):
    match = re.fullmatch(rf"{re.escape(SERIES_PREFIX)}(\d+) / (\d+) · ([0-9a-f]{{32}}) · (\d+)",
                         notes.partition("\n")[0])
    if match:
        order, total, series, repeat = match.groups()
        return int(order), int(total), series, int(repeat)
    return None


def sample_run_groups(runs):
    groups = {}
    for run in runs:
        match = sample_series_marker(run.notes)
        if match:
            order, total, series, repeat = match
            group = groups.setdefault(series, {"planned": int(total), "samples": {}})
            records = group["samples"].setdefault(run.sample, [])
            record = {"position": order, "repeat": repeat, "operator": run.operator,
                      "archive": run.directory.name, "status": run.status}
            try:
                start = start_record(run.directory)
            except (OSError, ValueError):
                start = {}
            if isinstance(start.get("sample"), dict) and start["sample"].get("lot"):
                record["lot"] = start["sample"]["lot"]
            if start.get("variables"):
                record["parameters"] = start["variables"]
            records.append(record)
    for group in groups.values():
        for records in group["samples"].values():
            records.sort(key=lambda row: row["position"])
    return groups


def compare_methods(first, second, relative_tolerance=1e-6, indicator="rmse"):
    if not 0 <= relative_tolerance <= 0.1:
        raise ValueError("Допуск сопоставления частоты должен быть от 0 до 10%")
    if indicator not in ("rmse", "median_delta", "max_absolute_delta"):
        raise ValueError("Неизвестный показатель сравнения")
    left = sorted(zip(first.x, first.y, strict=True), key=lambda point: point[0])
    right = sorted(zip(second.x, second.y, strict=True), key=lambda point: point[0])
    if any(x <= 0 or not isfinite(x) or not isfinite(y) for dataset in (left, right) for x, y in dataset):
        raise ValueError("Для сравнения нужны конечные отсчёты и положительные частоты")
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
    metrics = {"median_delta": median(row[-1] for row in delta),
               "rmse": sqrt(sum(row[-1] ** 2 for row in delta) / len(delta)),
               "max_absolute_delta": max(abs(row[-1]) for row in delta)}
    return {"schema": 1, "columns": ["x1", "x2", "y1", "y2", "delta"], "data": delta, "matched": len(delta),
            "unmatched_first": len(left) - len(delta), "unmatched_second": len(right) - len(delta),
            **metrics, "indicator": indicator, "value": metrics[indicator], "tolerance": relative_tolerance}
