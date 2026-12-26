from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
import json
from math import exp, log
import os
from pathlib import Path
from time import perf_counter as monotonic
from uuid import uuid4

from .formulas import calculate_columns, compile_formula, evaluate, ordered_calculations
from .datasets import RECORD_MODES, RunDataset
from .error_details import describe_error
from .file_io import atomic_json
from .flow import FlowBlock, Monitor, READ_ONLY, Retry, compile_flow, walk_flow
from .model import ACTIONS, NAMES, Cancelled, Device, pause
from .metrology import Calibration, Uncertainty
from .parallel import ParallelGroup, compile_groups
from .planning import MAX_RECIPE_STEPS, Limit, RunMetadata, parse_column
from .power import POWER_CHANGES, channel_rule, channel_timer, check_setpoint, confirm_channel, enforce_limits, power_limits
from .performance import Timings
from .quantities import Quantity, has_unit
from .reading_sources import ReadingSource
from .run_events import RunJournal
from .recovery import Checkpoint, DiskGuard, device_snapshot, resume_position, verify_checkpoint
from .samples import Sample
from .services import ServiceMonitor, ServiceSettings
from .sweeps import SweepPlan
from .synchronization import RunClock, SyncSettings, associate
from .telemetry import TelemetrySettings
from .variables import Variable, normalize_variables, valid_name


class DeviceBindingError(ValueError):
    def __init__(self, code, message, kind, target, step=None):
        super().__init__(f"Шаг {step} · {message}" if step is not None else message)
        self.code, self.kind, self.target, self.step = code, kind, target, step


@dataclass(frozen=True)
class Step:
    kind: str
    action: str
    args: dict
    target: str = ""
    enabled: bool = True
    limit: Limit | None = None
    origin: str = ""
    id: str = ""
    bindings: dict[str, str] = field(default_factory=dict)
    sources: dict[str, ReadingSource] = field(default_factory=dict)
    formulas: dict[str, str] = field(default_factory=dict)
    unit_inputs: dict[str, str] = field(default_factory=dict)
    calculations: tuple = ()
    monitor: Monitor | None = None
    retry: Retry | None = None

    def copied(self):
        return replace(self, id=uuid4().hex)

    @staticmethod
    def copy_steps(steps):
        steps = tuple(steps)
        clones = tuple(step.copied() for step in steps)
        identities = {step.id: clone.id for step, clone in zip(steps, clones, strict=True) if step.id}
        return tuple(replace(clone, sources={
            key: replace(source, step_id=identities.get(source.step_id, source.step_id))
            for key, source in clone.sources.items()
        }) for clone in clones)

    def normalized(self):
        if self.kind not in ACTIONS or self.action not in ACTIONS[self.kind]:
            raise ValueError(f"Неизвестный шаг {self.kind}/{self.action}")
        if not isinstance(self.target, str):
            raise ValueError("Адрес прибора должен быть строкой")
        if type(self.enabled) is not bool:
            raise ValueError("Состояние шага должно быть логическим")
        if not isinstance(self.origin, str) or len(self.origin) > 160:
            raise ValueError("Недопустимый источник шага")
        if not isinstance(self.id, str) or (self.id and (len(self.id) != 32
                                                                       or self.id.strip("0123456789abcdef"))):
            raise ValueError("Недопустимый идентификатор шага")
        action = ACTIONS[self.kind][self.action]
        args = action.parse(self.args)
        if self.action == "operator" and (not args["message"].strip() or len(args["message"]) > 500):
            raise ValueError("Введите подсказку оператору длиной до 500 символов")
        try:
            monitor = Monitor.from_data(self.monitor) if isinstance(self.monitor, dict) else self.monitor
            retry = Retry(**self.retry) if isinstance(self.retry, dict) else self.retry
            if monitor is not None or retry is not None:
                if (self.kind, self.action) not in READ_ONLY:
                    raise ValueError("Ожидание и автоматический повтор доступны для операций чтения")
                monitor = monitor.normalized() if monitor is not None else None
                retry = retry.normalized() if retry is not None else None
        except (KeyError, TypeError, AttributeError) as error:
            raise ValueError("Некорректная политика повторения шага") from error
        keys = {parameter.key for parameter in action.parameters}
        if (not isinstance(self.bindings, dict) or self.bindings.keys() - keys
                or not all(valid_name(name) for name in self.bindings.values())):
            raise ValueError("Некорректные ссылки на переменные шага")
        numeric = {parameter.key for parameter in action.parameters if parameter.limits is not None}
        if (not isinstance(self.formulas, dict) or self.formulas.keys() - numeric
                or self.formulas.keys() & self.bindings.keys()):
            raise ValueError("Формула применима к числовому полю без прямой привязки к переменной")
        formulas = {}
        for key, expression in self.formulas.items():
            if not isinstance(expression, str):
                raise ValueError("Формула должна быть строкой")
            compile_formula(expression)
            formulas[key] = expression.strip()
        if not isinstance(self.unit_inputs, dict) or self.unit_inputs.keys() - numeric:
            raise ValueError("Некорректные исходные единицы")
        unit_inputs = {}
        for parameter in action.parameters:
            key = parameter.key
            if key not in numeric:
                continue
            raw = self.unit_inputs.get(key, self.args.get(key))
            if has_unit(raw) and parameter.parse(raw) == args[key]:
                unit_inputs[key] = raw.strip()
        if not isinstance(self.calculations, (list, tuple)) or len(self.calculations) > 40:
            raise ValueError("Допустимо до 40 вычисляемых значений на шаг")
        if self.calculations and self.kind == "wait":
            raise ValueError("Вычисляемые столбцы применимы к результату приборного шага")
        try:
            calculations = ordered_calculations(self.calculations)
        except (TypeError, AttributeError) as error:
            raise ValueError("Некорректная структура вычисляемого значения") from error
        if (not isinstance(self.sources, dict) or self.sources.keys() - numeric
                or self.sources.keys() & self.bindings.keys()):
            raise ValueError("Показание можно связать с числовым полем с одним источником значения")
        sources = {}
        for key, source in self.sources.items():
            try:
                sources[key] = (ReadingSource(**source) if isinstance(source, dict) else source).normalized()
            except (TypeError, AttributeError) as error:
                raise ValueError("Некорректная ссылка на показание") from error
        if self.kind == "e7" and 0 < args.get("frequency", 0) < 25:
            raise ValueError("Частота Е7-28 должна быть не менее 25 Гц")
        limit = self.limit
        if isinstance(limit, dict):
            try:
                limit = Limit(**limit)
            except TypeError as error:
                raise ValueError("Некорректная структура допуска") from error
        if limit is not None:
            if not isinstance(limit, Limit) or self.kind == "wait":
                raise ValueError("Допуск применим к результату приборного шага")
            limit = limit.normalized()
        return replace(self, args=args, limit=limit, bindings=dict(self.bindings), sources=sources,
                       formulas=formulas, unit_inputs=unit_inputs, calculations=calculations,
                       monitor=monitor, retry=retry)

    def resolve(self, variables):
        if not self.bindings:
            return self
        values = {variable.name: variable.value for variable in variables}
        missing = set(self.bindings.values()) - values.keys()
        if missing:
            raise ValueError(f"Переменная проекта отсутствует · {', '.join(sorted(missing))}")
        overrides = {parameter: values[name] for parameter, name in self.bindings.items()}
        return replace(self, args={**self.args, **overrides}, bindings={},
                       unit_inputs={key: text for key, text in self.unit_inputs.items() if key not in overrides}).normalized()

    def formula_inputs(self, key, variables, reading=None):
        names = compile_formula(self.formulas[key])[1]
        inputs = {variable.name: Quantity(float(variable.value)) for variable in variables
                  if variable.name in names and type(variable.value) in (float, int)}
        if reading is not None and key in self.sources:
            inputs["reading"] = reading
        return inputs

    def formula_value(self, key, variables, reading=None):
        parameter = next(parameter for parameter in ACTIONS[self.kind][self.action].parameters if parameter.key == key)
        result = evaluate(self.formulas[key], self.formula_inputs(key, variables, reading))
        value = result.to_unit(parameter.unit)
        if isinstance(parameter.default, int) and abs(value - round(value)) <= 1e-10:
            value = round(value)
        return parameter.parse(value)

    @property
    def label(self):
        return ACTIONS[self.kind][self.action].label

    def bind(self, devices, role_bindings=None):
        if not self.enabled or self.kind == "wait":
            return None
        if self.target.startswith("role:"):
            device, error = (role_bindings or {}).get(self.target, (None, "роль отсутствует на активном стенде"))
            if device is None or device.kind != self.kind:
                code = "missing_device" if device is None and self.target in (role_bindings or {}) else "invalid_binding"
                raise DeviceBindingError(code, f"{self.target[5:]} · {error or 'назначен прибор другого типа'}",
                                         self.kind, self.target)
            return device
        matching = [device for device in devices if device.kind == self.kind
                    and (not self.target or self.target in (device.address, device.stable_id))]
        if len(matching) != 1:
            detail = "укажите один адрес" if matching else "нет подключения"
            code = "ambiguous_device" if matching else "missing_device"
            raise DeviceBindingError(code, f"{NAMES[self.kind]} · {self.target or 'автовыбор'} · {detail}",
                                     self.kind, self.target)
        return matching[0]


@dataclass(frozen=True)
class Recipe:
    name: str
    repeats: int
    steps: tuple
    e7_sweep: tuple | None = None
    metadata: RunMetadata = RunMetadata()
    cycle_table: tuple = ()
    sample: Sample | None = None
    revision: str = ""
    variables: tuple[Variable, ...] = ()
    sweep_plan: SweepPlan | None = None
    flow: tuple[FlowBlock, ...] = ()
    disk_reserve_mib: int = 64
    telemetry: TelemetrySettings = TelemetrySettings()
    services: ServiceSettings = ServiceSettings()
    parallel: tuple[ParallelGroup, ...] = ()
    sync: SyncSettings = SyncSettings()
    calibrations: tuple[Calibration, ...] = ()
    uncertainty: Uncertainty | None = None
    storage_mode: str = "both"
    repeat_of: str = ""
    analysis_template: str = ""

    def normalized(self):
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Введите название эксперимента")
        if type(self.repeats) is not int or not 1 <= self.repeats <= 10000:
            raise ValueError("Число циклов должно быть от 1 до 10 000")
        if type(self.disk_reserve_mib) is not int or not 0 <= self.disk_reserve_mib <= 1_000_000:
            raise ValueError("Для резерва диска укажите от 0 до 1 000 000 МиБ")
        if not isinstance(self.telemetry, TelemetrySettings):
            raise ValueError("Некорректные настройки потока данных")
        telemetry = self.telemetry.normalized()
        if not isinstance(self.services, ServiceSettings):
            raise ValueError("Некорректные тайм-ауты служб")
        services = self.services.normalized()
        if not isinstance(self.sync, SyncSettings):
            raise ValueError("Некорректные настройки синхронизации")
        sync = self.sync.normalized()
        if self.storage_mode not in RECORD_MODES:
            raise ValueError("Неизвестный режим записи данных")
        if not isinstance(self.repeat_of, str) or len(self.repeat_of) > 1024:
            raise ValueError("Некорректная ссылка на исходный прогон")
        if not isinstance(self.analysis_template, str) or "\x00" in self.analysis_template:
            raise ValueError("Некорректный путь к шаблону анализа")
        if not isinstance(self.calibrations, (list, tuple)) or len(self.calibrations) > 40:
            raise ValueError("Допустимо до 40 паспортов калибровки")
        calibrations = tuple(item.normalized() for item in self.calibrations)
        if len({(item.device, item.parameter) for item in calibrations}) != len(calibrations):
            raise ValueError("Для экземпляра и параметра допустим только один паспорт калибровки")
        if self.uncertainty is not None:
            self.uncertainty.calculate()
        if not 1 <= len(self.steps) <= MAX_RECIPE_STEPS:
            raise ValueError("Добавьте от 1 до 20 000 шагов")
        variables = normalize_variables(self.variables)
        normalized = []
        resolved = []
        for index, step in enumerate(self.steps, 1):
            try:
                step = step.normalized()
                normalized.append(step)
                configured = step.resolve(variables) if step.enabled else step
                static = {}
                if step.enabled:
                    for key, expression in step.formulas.items():
                        if key in step.sources:
                            names = compile_formula(expression)[1] - {"reading"}
                            missing = names - step.formula_inputs(key, variables).keys()
                            if missing:
                                raise ValueError(f"{key} · нет числовых переменных: {', '.join(sorted(missing))}")
                        else:
                            static[key] = step.formula_value(key, variables)
                if static:
                    configured = replace(configured, args={**configured.args, **static}, unit_inputs={}).normalized()
                resolved.append(configured)
            except ValueError as error:
                raise ValueError(f"Шаг {index} · {error}") from error
        identifiers = [step.id for step in normalized if step.id]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("Сценарий содержит одинаковые идентификаторы шагов")
        check_step_sources(normalized)
        sweep = self.e7_sweep
        if sweep is not None:
            if not isinstance(sweep, (tuple, list)) or len(sweep) != 3:
                raise ValueError("Некорректная развёртка по циклам")
            start, stop, scale = sweep
            if (type(start) is not int or type(stop) is not int
                    or not 25 <= start < stop <= 10_000_000 or scale not in ("log", "linear")):
                raise ValueError("Укажите возрастающий диапазон Е7-28 от 25 Гц до 10 МГц")
            if self.repeats < 2 or not any(step.enabled and step.kind == "e7" and step.action == "measure" for step in normalized):
                raise ValueError("Развёртка по циклам требует двух циклов и шага «Е7-28 / Измерить»")
            sweep = (start, stop, scale)
        if not any(step.enabled for step in normalized):
            raise ValueError("Включите хотя бы один шаг")
        if not isinstance(self.metadata, RunMetadata):
            raise ValueError("Некорректные сведения об образце")
        if not isinstance(self.revision, str) or (self.revision and
                                                 (len(self.revision) != 32 or self.revision.strip("0123456789abcdef"))):
            raise ValueError("Некорректная версия сценария")
        table = self.normalized_cycles(resolved)
        if sweep and table:
            raise ValueError("Выберите развёртку Е7-28 или таблицу циклов")
        generated = self.sweep_plan
        repeats = self.repeats
        if generated is not None:
            if not isinstance(generated, SweepPlan) or sweep or table:
                raise ValueError("План развёртки, таблица циклов и развёртка Е7-28 задаются отдельно")
            compiled = generated.compile(normalized)
            for cycle, point in enumerate(compiled.points(), 1):
                self.checked_cycle_row(resolved, point["values"], cycle)
            generated, repeats = compiled.plan, compiled.total
        sample = self.sample.normalized() if self.sample else None
        flow, _, _ = compile_flow(self.flow, normalized, repeats)
        parallel, _ = compile_groups(self.parallel, normalized, flow)
        metadata = self.metadata.normalized()
        if sample is not None and metadata.sample != sample.code:
            metadata = RunMetadata(sample.code, metadata.operator, metadata.notes)
        return Recipe(self.name.strip(), repeats, tuple(normalized), sweep, metadata, table, sample,
                      self.revision, variables, generated, flow, self.disk_reserve_mib, telemetry, services, parallel, sync,
                      calibrations, self.uncertainty, self.storage_mode, self.repeat_of, self.analysis_template)

    def normalized_cycles(self, steps):
        if not isinstance(self.cycle_table, (tuple, list)):
            raise ValueError("Таблица циклов должна содержать строки")
        if not self.cycle_table:
            return ()
        if len(self.cycle_table) != self.repeats:
            raise ValueError("Количество строк таблицы должно совпадать с числом циклов")
        return tuple(self.checked_cycle_row(steps, row, cycle) for cycle, row in enumerate(self.cycle_table, 1))

    @staticmethod
    def checked_cycle_row(steps, row, cycle):
        if not isinstance(row, dict):
            raise ValueError(f"Цикл {cycle}: нужна таблица значений")
        updated = {}
        for column, value in row.items():
            try:
                index, key = parse_column(column)
                step = steps[index - 1]
            except (IndexError, ValueError) as error:
                raise ValueError(f"Цикл {cycle} · неверная ссылка на шаг «{column}»") from error
            parameter = next((p for p in ACTIONS[step.kind][step.action].parameters if p.key == key), None)
            if parameter is None or parameter.limits is None or not step.enabled:
                raise ValueError(f"Цикл {cycle} · «{column}» должен указывать на числовой параметр активного шага")
            updated.setdefault(index, {})[key] = value
        parsed = {}
        for index, values in updated.items():
            step = steps[index - 1]
            try:
                configured = Step(step.kind, step.action, {**step.args, **values}, step.target).normalized()
            except ValueError as error:
                raise ValueError(f"Цикл {cycle}, шаг {index} · {error}") from error
            parsed.update({f"{index}.{key}": configured.args[key] for key in values})
        return parsed

    def save(self, path, project_root=None):
        data = {"version": 2, **asdict(self.normalized())}
        if project_root is not None:
            from .projects import map_plan_paths, portable_reference
            map_plan_paths(data, lambda value: portable_reference(project_root, value))
        path = Path(path)
        temporary = path.with_suffix(path.suffix + f".{uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False),
                                 encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    @classmethod
    def load(cls, path):
        from .archive_links import resolve_archive_link
        from .projects import map_plan_paths, project_root_for, resolve_reference
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            root = project_root_for(path)
            map_plan_paths(data, lambda value: resolve_reference(root, value))
            for key in ("repeat_of", "analysis_template"):
                if isinstance(data.get(key), str) and data[key]:
                    data[key] = resolve_archive_link(path.parent, data[key])
            if isinstance(data.get("analysis_template"), str) and data["analysis_template"]:
                data["analysis_template"] = str((path.parent / data["analysis_template"]).resolve())
        return cls.from_data(data)

    @classmethod
    def from_data(cls, data):
        try:
            if data["version"] not in (1, 2):
                raise ValueError("Эта версия файла эксперимента не поддерживается")
            sample = Sample(**data["sample"]) if data.get("sample") is not None else None
            return cls(data["name"], data["repeats"], tuple(Step(**step) for step in data["steps"]),
                       data.get("e7_sweep"), RunMetadata(**data.get("metadata", {})),
                       data.get("cycle_table", ()), sample, data.get("revision", ""),
                       tuple(Variable(**row) for row in data.get("variables", ())),
                       SweepPlan.from_data(data["sweep_plan"]) if data.get("sweep_plan") is not None else None,
                       tuple(FlowBlock.from_data(block) for block in data.get("flow", ())),
                       data.get("disk_reserve_mib", 64),
                       TelemetrySettings(**data.get("telemetry", {})),
                       ServiceSettings(**data.get("services", {})),
                       tuple(ParallelGroup(**entry) for entry in data.get("parallel", ())),
                       SyncSettings(**data.get("sync", {})),
                       tuple(Calibration.from_data(item) for item in data.get("calibrations", ())),
                       Uncertainty(**data["uncertainty"]) if data.get("uncertainty") else None,
                       data.get("storage_mode", "both"), data.get("repeat_of", ""),
                       data.get("analysis_template", "")).normalized()
        except (KeyError, TypeError, AttributeError) as error:
            raise ValueError("Некорректная структура файла эксперимента") from error


def timestamp():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def json_line(stream, data):
    stream.write(json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n")
    stream.flush()


LEGACY_CSV_HEADER = ("Время", "Цикл", "Шаг", "Прибор", "Адрес", "Действие", "Измерение",
                     "Параметр", "Значение", "Ед.", "X", "Y", "Ось X", "Ось Y")
CSV_HEADER = (*LEGACY_CSV_HEADER, "Источник значения")


def csv_result(writer, context, result, calculated=()):
    for key, value in result.values.items():
        writer.writerow((*context, key, value, result.units.get(key, ""), "", "", "", "",
                         "Вычислено" if key in calculated else ""))
    for x, y in zip(result.x, result.y, strict=True):
        writer.writerow((*context, "", "", "", x, y, result.x_label, result.y_label, ""))
    for label, values in result.traces.items():
        for x, y in zip(result.x, values, strict=True):
            writer.writerow((*context, "", "", "", x, y, result.x_label, label, ""))


def export_results(path, records):
    with open(path, "w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(CSV_HEADER)
        for context, result in records:
            csv_result(writer, context, result)


def check_step_sources(steps):
    positions = {step.id: row for row, step in enumerate(steps, 1) if step.id}
    for row, step in enumerate(steps, 1):
        if not step.enabled:
            continue
        for source in step.sources.values():
            position = positions.get(source.step_id)
            if position is None:
                raise ValueError(f"Шаг {row} · источник показания отсутствует")
            if position >= row or steps[position - 1].kind == "wait":
                raise ValueError(f"Шаг {row} · выберите предыдущий приборный шаг как источник показаний")


def bind_recipe(recipe, devices, stand=None):
    selected = []
    role_bindings = stand.bindings(devices) if stand else {}
    if stand:
        route_errors = list(stand.route_issues(role_bindings))
        if route_errors:
            raise ValueError("\n".join(route_errors))
    for index, step in enumerate(recipe.steps, 1):
        try:
            selected.append(step.bind(devices, role_bindings))
        except DeviceBindingError as error:
            raise DeviceBindingError(error.code, str(error), error.kind, error.target, index) from error
        if selected[-1] and step.kind == "owon" and step.action in POWER_CHANGES:
            channel = step.resolve(recipe.variables).args["channel"]
            channel_rule(stand, selected[-1], channel, step.action, devices)
    limits = power_limits(recipe, stand)
    compile_groups(recipe.parallel, recipe.steps, recipe.flow, selected)
    for calibration in recipe.calibrations:
        calibration.check_date()
        if not any(device and calibration.applies(device) for device in selected):
            raise ValueError(f"{calibration.device} · паспорт относится к экземпляру, которого нет в сценарии")
    if recipe.repeat_of:
        from .run_repeat import check_repeat
        check_repeat(recipe, selected, stand)
    planned = [(index, step) for index, step in enumerate(recipe.steps, 1)
               if step.enabled and step.kind == "owon" and step.action == "set"]
    if limits.configured and planned:
        if recipe.sweep_plan:
            rows = (point["values"] for point in recipe.sweep_plan.compile(recipe.steps).points())
        else:
            rows = recipe.cycle_table or ({},)
        for cycle, row in enumerate(rows, 1):
            for index, step in planned:
                prefix = f"{index}."
                overrides = {column.removeprefix(prefix): value for column, value in row.items()
                             if column.startswith(prefix)}
                if step.sources.keys() - overrides.keys():
                    continue
                args = {**step.resolve(recipe.variables).args, **overrides}
                for key in step.formulas.keys() - overrides.keys():
                    args[key] = step.formula_value(key, recipe.variables)
                try:
                    check_setpoint(limits, args)
                except ValueError as error:
                    raise ValueError(f"Цикл {cycle}, шаг {index} · {error}") from error
    return selected


def cycle_args(recipe, step, cycle, index=1, overrides=None):
    step = step.resolve(recipe.variables)
    if overrides is not None:
        return {**step.args, **overrides}
    if recipe.cycle_table:
        prefix = f"{index}."
        return {**step.args, **{key.removeprefix(prefix): value for key, value in recipe.cycle_table[cycle - 1].items()
                               if key.startswith(prefix)}}
    if not recipe.e7_sweep or step.kind != "e7" or step.action != "measure":
        return step.args
    start, stop, scale = recipe.e7_sweep
    fraction = (cycle - 1) / (recipe.repeats - 1)
    frequency = start + (stop - start) * fraction if scale == "linear" else start * exp(log(stop / start) * fraction)
    return {**step.args, "frequency": round(frequency)}


def run_recipe(recipe, devices, instruments, directory, cancel, events, stand=None, ask_operator=None, control=None,
               resume=None, service_monitor=None, *, invocation=None, run_events=None):
    from .methods import MethodPoint, method_limit_message

    recipe = recipe.normalized()
    template = None
    if recipe.analysis_template:
        from .lab_run import (
            ANALYSIS_CHECK_FILE, ANALYSIS_LIMIT_MESSAGE, ANALYSIS_TEMPLATE_FILE, analysis_report, check_run_analysis,
            load_run_template,
        )

        template, template_snapshot = load_run_template(recipe)
    if recipe.parallel and getattr(instruments, "replay", None) is not None:
        raise ValueError("Для повтора записи отключите параллельные группы в сценарии")
    bound = bind_recipe(recipe, devices, stand)
    simulation_context = getattr(instruments, "repeat_context", None)
    simulation = simulation_context() if simulation_context else None
    if recipe.repeat_of:
        from .run_repeat import check_simulation_repeat
        check_simulation_repeat(recipe, simulation)
    service_monitor = service_monitor or ServiceMonitor(recipe.services)
    limits = power_limits(recipe, stand)
    start_cycle, start_step = 1, 1
    if resume:
        checkpoint, previous_directory = resume
        verify_checkpoint(previous_directory, checkpoint)
        start_cycle, start_step = resume_position(recipe, checkpoint, bound, stand)
        if any(device and device.transport != "demo" for device in bound):
            with service_monitor.activated():
                for device in dict.fromkeys(bound):
                    if device is not None:
                        pause(cancel)
                        with instruments.scpi(device) as connection:
                            if connection.query(device.id_query).strip() != device.identity:
                                raise ValueError(f"{device.address} · идентификатор прибора отличается от точки восстановления")
    base = Path(directory).resolve()
    disk = DiskGuard(base, recipe.disk_reserve_mib)
    disk.check(base)
    directory = base / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8])
    directory.mkdir(parents=True)
    archived_recipe = recipe
    if template is not None:
        (directory / ANALYSIS_TEMPLATE_FILE).write_bytes(template_snapshot)
        archived_recipe = replace(recipe, analysis_template=ANALYSIS_TEMPLATE_FILE)
    archived_recipe.save(directory / "recipe.json")
    events("directory", str(directory))
    owned = set()
    clock = RunClock(recipe.sync)
    started = clock.origin
    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="RFE-read") as pool, enforce_limits(limits), (
        service_monitor.activated()
    ), RunDataset(directory, recipe.name, recipe.storage_mode) as dataset, (
        directory / "journal.jsonl"
    ).open("w", encoding="utf-8") as journal, (
        directory / "results.csv"
    ).open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(CSV_HEADER)
        used_devices = tuple(dict.fromkeys(device for device in bound if device is not None))
        device_indices = {device: index for index, device in enumerate(used_devices)}
        journal_events = RunJournal(journal, directory.name, run_events)
        journal_events.append({
            "event": "start", "time": timestamp(), "recipe": recipe.name,
            "revision": recipe.revision,
            "variables": {variable.name: {"type": variable.type, "value": variable.value}
                          for variable in recipe.variables},
            "metadata": asdict(recipe.metadata),
            "sample": recipe.sample.snapshot() if recipe.sample else None,
            "stand": asdict(stand) if stand else None,
            "clock": asdict(recipe.sync),
            "storage_mode": recipe.storage_mode,
            "repeat_of": recipe.repeat_of or None,
            "calibrations": [asdict(item) for item in recipe.calibrations],
            "uncertainty": recipe.uncertainty.calculate() if recipe.uncertainty else None,
            "power_limits": asdict(limits),
            "devices": [asdict(device) for device in used_devices],
            "bindings": [device_indices.get(device) for device in bound],
            "simulation": simulation,
            "resumed_from": {"directory": str(resume[1]), "cycle": start_cycle, "step": start_step} if resume else None,
            **({"invocation": invocation} if invocation is not None else {}),
        })
        state = "completed"
        measurements_finished = False
        detail = ""
        tolerance_failures = 0
        interval = None
        cycle = index = 0
        failure_index = 0
        failure = None
        snapshot = device_snapshot(bound)
        timers = {}
        drift = {}
        timings = Timings(sample_every=recipe.telemetry.profile_every)
        for item in recipe.calibrations:
            if item.drift_limit is not None:
                drift[item] = []
        calibration_maps = {device: [(item, item.coefficients()) for item in recipe.calibrations
                                    if item.applies(device) and item.parameter]
                            for device in dict.fromkeys(bound) if device is not None}

        def service_diagnostics():
            for entry in service_monitor.drain():
                journal_events.append({"event": "service", "time": timestamp(), "cycle": cycle, "step": index, **entry})
                events("service", entry)
            for entry in clock.drain():
                journal_events.append({"event": "clock_jump", "time": timestamp(), "cycle": cycle, "step": index, **entry})
                events("clock_jump", entry)

        def save_checkpoint(arguments, path):
            disk.check(directory, 4096)
            stream.flush()
            journal.flush()
            os.fsync(stream.fileno())
            os.fsync(journal.fileno())
            state = tuple({"address": device.address, "channel": channel}
                          for device, channel in sorted(owned, key=lambda pair: (pair[0].address, pair[1])))
            Checkpoint(cycle, index, recipe.revision, arguments, snapshot, stand.id if stand else "",
                       state, path, timestamp()).save(directory)

        def finish_interval(outcome):
            nonlocal interval
            if interval is not None:
                data = {"event": "step_interval", **interval, "finish": interval.get("actual_finish", timestamp()),
                        "end_s": interval.get("actual_end_s", round(monotonic() - started, 6)), "status": outcome}
                journal_events.append(data)
                events("step_interval", data)
                interval = None

        try:
            supplies = dict.fromkeys(device for step, device in zip(recipe.steps, bound, strict=True)
                                     if device and step.kind == "owon" and
                                     (step.action in POWER_CHANGES or stand and stand.power_start == "off"))
            for device in supplies:
                pause(cancel)
                try:
                    states = instruments.power_snapshot(device)
                    if len(states) != 3 or any(type(value) is not bool for value in states):
                        raise ValueError("ожидались три состояния каналов")
                except Exception as error:
                    journal_events.append({"event": "power_start_error", "time": timestamp(), "address": device.address,
                                        "error": str(error)})
                    raise ValueError(f"{device.address} · исходное питание не подтверждено · {error}") from error
                journal_events.append({"event": "power_start", "time": timestamp(), "address": device.address,
                                    "identity": device.identity, "channels": states,
                                    "expected": stand.power_start if stand else "any"})
                if stand and stand.power_start == "off" and any(states):
                    active = ", ".join(f"CH{index}" for index, state in enumerate(states, 1) if state)
                    raise ValueError(f"Условия старта стенда · включены {active}")
            _, flow, _ = compile_flow(recipe.flow, recipe.steps, recipe.repeats)
            _, parallel = compile_groups(recipe.parallel, recipe.steps, recipe.flow, bound)
            source_ids = {source.step_id for step in recipe.steps if step.enabled for source in step.sources.values()}
            source_ids.update(block.source for block in recipe.flow if block.source)
            source_rows = {step.id: row for row, step in enumerate(recipe.steps, 1) if step.id in source_ids}
            points = recipe.sweep_plan.compile(recipe.steps).points() if recipe.sweep_plan else (None for _ in range(recipe.repeats))
            for cycle, point in enumerate(points, 1):
                if cycle < start_cycle:
                    continue
                pause(cancel)
                events("cycle", cycle)
                dataset.summary["cycles"] += 1
                last_reading = {}
                method_point = MethodPoint()
                prefetched = {}
                event_ids = {}
                index = 0
                overrides = {}
                journal_events.append({"event": "cycle", "time": timestamp(), "cycle": cycle, **(point or {})})
                if point is not None:
                    for column, value in point["values"].items():
                        row, key = parse_column(column)
                        overrides.setdefault(row, {})[key] = value
                def flow_event(event, context):
                    journal_events.append({"event": event, "time": timestamp(), "cycle": cycle, **context})
                    events(event, (cycle, context))

                def read_member(row, arguments):
                    member, target = recipe.steps[row - 1], bound[row - 1]
                    with service_monitor.activated():
                        begin, begin_wall = clock.mark()
                        readings = []
                        try:
                            for result in instruments.execute(target, member.action, arguments, cancel):
                                received, wall = clock.mark()
                                readings.append((result, received, wall))
                            error = None
                        except Exception as failure:
                            readings, error = [], failure
                        finish, finish_wall = clock.mark()
                        return row, readings, error, begin, finish, begin_wall, finish_wall

                def prepare_member(row):
                    target = bound[row - 1]
                    with service_monitor.activated():
                        begin = monotonic()
                        try:
                            pause(cancel)
                            if not instruments.ready_for_read(target):
                                raise ValueError("прибор не подтвердил идентификатор")
                            error = None
                        except Exception as failure:
                            error = failure
                        return row, begin, monotonic(), error

                for index, path in walk_flow(1, len(recipe.steps), flow, recipe.steps, last_reading, flow_event):
                    failure_index = index
                    if cycle == start_cycle and index < start_step:
                        continue
                    step, device = recipe.steps[index - 1], bound[index - 1]
                    service_diagnostics()
                    if control:
                        control.checkpoint(cancel, flow_event, owned)
                    else:
                        pause(cancel)
                    if not step.enabled:
                        journal_events.append({"event": "skipped", "time": timestamp(), "cycle": cycle, "step": index})
                        events("step_skipped", (cycle, index))
                        continue
                    disk.check(directory, 4096)
                    dataset.summary["steps"] += 1
                    if index in parallel:
                        group, members = parallel[index]
                        event_id = f"{cycle}:{index}"
                        event_ids.update((row, event_id) for row in members)
                        if group.staged:
                            prepared = [pool.submit(prepare_member, row) for row in members]
                            failures = []
                            for future in prepared:
                                row, began, finished, error = future.result()
                                flow_event("phase", {"phase": "arm", "step": row, "start_s": began - started,
                                                     "end_s": finished - started, "status": str(error) if error else "ready"})
                                if error:
                                    failures.append((row, error))
                            pause(cancel)
                            if failures:
                                row, error = failures[0]
                                failure_index = row
                                raise ValueError(f"Шаг {row} · прибор не готов · {error}") from error
                            flow_event("phase", {"phase": "trigger", "steps": members, "start_s": monotonic() - started,
                                                 "source": "software"})
                        reads = {
                            row: pool.submit(read_member, row,
                                             cycle_args(recipe, recipe.steps[row - 1], cycle, row, overrides.get(row)))
                            for row in members
                        }
                        prefetched.update((row, future.result()) for row, future in reads.items())
                        order = sorted(members, key=lambda row: prefetched[row][3])
                        flow_event("parallel_group", {"id": event_id, "steps": members, "start_order": order})
                        if group.staged:
                            for row in order:
                                _, _, error, begin, finish, _, _ = prefetched[row]
                                flow_event("phase", {"phase": "fetch", "step": row, "start_s": begin - started,
                                                     "end_s": finish - started, "status": str(error) if error else "read"})
                        received_times = {row: [reading[1] for reading in prefetched[row][1]] for row in members}
                        matches, unmatched = associate(members, received_times, recipe.sync)
                        flow_event("association", {"id": event_id, "method": recipe.sync.match,
                                                   "matches": matches, "unmatched": unmatched})
                    args = dict(cycle_args(recipe, step, cycle, index, overrides.get(index)))
                    provenance = {}
                    formula_log = {}
                    for parameter in dict.fromkeys((*step.sources, *step.formulas)):
                        if (parameter in overrides.get(index, {})
                                or recipe.cycle_table and f"{index}.{parameter}" in recipe.cycle_table[cycle - 1]
                                or recipe.e7_sweep and step.kind == "e7" and parameter == "frequency"):
                            continue
                        source = step.sources.get(parameter)
                        quantity = None
                        if source:
                            row = source_rows[source.step_id]
                            value, measurement = source.value_from(last_reading.get(source.step_id), row)
                            provenance[parameter] = {**asdict(source), "step": row, "measurement": measurement}
                            quantity = Quantity.from_unit(value, source.unit)
                        spec = next(item for item in ACTIONS[step.kind][step.action].parameters if item.key == parameter)
                        try:
                            if parameter in step.formulas:
                                args[parameter] = step.formula_value(parameter, recipe.variables, quantity)
                                formula_log[parameter] = {"expression": step.formulas[parameter], "value": args[parameter],
                                                          "unit": spec.unit}
                            elif quantity is not None:
                                args[parameter] = quantity.to_unit(spec.unit)
                        except ValueError as error:
                            raise ValueError(f"{spec.label} · {error}") from error
                    if provenance or formula_log:
                        args = replace(step, args=args, unit_inputs={}).normalized().args
                    method, phase = method_point.origin(step)
                    if method and not (step.kind == "owon" and step.action == "set"):
                        if method_point.conditions.get("method") != method:
                            raise ValueError("Перед связанным измерением задайте исходную уставку")
                        if method == "light_impedance" and step.kind in {"gw", "e7"} and (
                            "light_read_at" not in method_point.conditions
                        ):
                            raise ValueError("Световой канал не подтвердил уровень")
                    if step.kind == "owon" and step.action == "set":
                        if method and instruments.power_snapshot(device)[args["channel"] - 1] is not False:
                            raise ValueError("Перед началом связанного измерения выключите выход OWON")
                        check_setpoint(limits, args)
                    if device is not None and device.transport != "demo" and step.kind == "gw" and step.action == "correction":
                        correction = args["correction"].upper()
                        message = ("GW Instek · подтвердите установку пассивного эталона LOAD на оснастке "
                                   "и экран измерения R-X." if correction == "LOAD" else
                                   f"GW Instek · {correction}. Подтвердите установку эталона и страницу компенсации.")
                        approved = bool(ask_operator and ask_operator(message, cancel))
                        flow_event("correction_approval", {"step": index, "stand": stand.id if stand else "",
                                                          "correction": correction, "approved": approved})
                        if not approved:
                            raise Cancelled("Оператор не подтвердил эталон компенсации")
                    rule = None
                    if device is not None and step.kind == "owon" and step.action in POWER_CHANGES:
                        rule = channel_rule(stand, device, args["channel"], step.action, devices)
                        was_on = confirm_channel(instruments, device, rule, step.action, cancel, ask_operator,
                                                 lambda data: flow_event("power_approval", data))
                        if rule and rule.max_on_seconds and step.action == "output_on" and was_on and (
                            device, args["channel"]
                        ) not in owned:
                            raise ValueError(f"CH{rule.channel} · время включения уже активного выхода неизвестно")
                    context = (cycle, index, NAMES[step.kind], device.address if device else "", step.label)
                    interval = {"cycle": cycle, "step": index, "action": step.label, "path": path,
                                "start": timestamp(), "start_s": round(monotonic() - started, 6),
                                "lane": device.address if device else "Сценарий"}
                    parallel_read = prefetched.pop(index, None)
                    if parallel_read:
                        interval.update(start_s=round(parallel_read[3] - started, 6), start=parallel_read[5],
                                        actual_end_s=round(parallel_read[4] - started, 6), actual_finish=parallel_read[6])
                    events("step", (cycle, index, step.label))
                    journal_events.append({"event": "step", "time": timestamp(), "cycle": cycle,
                                        "step": index, "step_id": step.id, "action": step.action, "path": path,
                                        "group_event": event_ids.get(index),
                                        "args": args, "origin": step.origin, "bindings": step.bindings,
                                        "reading_sources": provenance, "formulas": formula_log,
                                        "unit_inputs": step.unit_inputs})
                    if device is None:
                        if step.action == "operator":
                            flow_event("operator_wait", {"step": index, "message": args["message"]})
                            try:
                                decision = ask_operator(args["message"], cancel) if ask_operator else False
                            except Cancelled:
                                flow_event("operator_decision", {"step": index, "decision": "cancelled"})
                                raise
                            flow_event("operator_decision", {"step": index, "decision": "accepted" if decision else "refused"})
                            if not decision:
                                raise Cancelled("Оператор отказался продолжать эксперимент")
                        else:
                            pause(cancel, args["seconds"])
                        finish_interval("completed")
                        save_checkpoint(args, path)
                        events("step_done", (cycle, index))
                        continue
                    step_failed = False

                    def acquire_output(channel):
                        key = device, channel
                        owned.add(key)
                        if control:
                            control.own_output(key)
                        timer = channel_timer(rule, cancel, control)
                        if timer:
                            timers[key] = timer

                    def acquire_exchange():
                        if parallel_read:
                            if parallel_read[2] is not None:
                                raise parallel_read[2]
                            timings.add("exchange_parallel", parallel_read[4] - parallel_read[3])
                            yield from (reading[0] for reading in parallel_read[1])
                            return
                        reader = iter(instruments.execute(device, step.action, args, cancel, acquire_output))
                        while True:
                            began = timings.begin("exchange")
                            try:
                                acquired = next(reader)
                            except StopIteration:
                                return
                            except Exception:
                                timings.end("exchange", began)
                                raise
                            timings.end("exchange", began)
                            yield acquired

                    def acquire():
                        try:
                            yield from acquire_exchange()
                        except Exception as error:
                            if issue := getattr(error, "simulation_event", None):
                                flow_event("simulation_issue", {"step": index, **issue})
                            if method == "supply_transient" and step.action == "trigger_capture" and isinstance(error, TimeoutError):
                                raise TimeoutError(f"Триггер пропущен · {error}") from error
                            raise

                    for measurement, result in enumerate(step_results(step, acquire, cancel, flow_event, index), 1):
                        _, now = (parallel_read[1][measurement - 1][1:] if parallel_read else clock.mark())
                        method_context = method_point.record(method, phase, step, args, device, index, now, result) if method else None
                        calculated = {}
                        calculation_error = None
                        if step.calculations:
                            try:
                                values, units = calculate_columns(step.calculations, result.values, result.units)
                                calculated = {item.name: asdict(item) for item in step.calculations}
                                result = replace(result, values=values, units=units)
                            except ValueError as error:
                                calculation_error = str(error)
                        for item, (gain, offset) in calibration_maps[device]:
                            original = result.values.get(item.parameter)
                            if type(original) not in (int, float):
                                continue
                            try:
                                measured = Quantity.from_unit(original, result.units.get(item.parameter, "")).to_unit(item.unit)
                                corrected = measured * gain + offset
                                if item.points:
                                    key = f"{item.parameter} · поправка"
                                    result.values[key] = corrected
                                    result.units[key] = item.unit
                                    calculated[key] = {"reference": item.reference, "gain": gain, "offset": offset}
                                if item in drift:
                                    endpoints = drift[item]
                                    observation = {"value": corrected, "cycle": cycle, "step": index, "time": now}
                                    if len(endpoints) < 2:
                                        endpoints.append(observation)
                                    else:
                                        endpoints[-1] = observation
                            except ValueError as error:
                                calculation_error = f"{item.reference} · {error}"
                        if step.id in source_ids:
                            last_reading[step.id] = (dict(result.values), dict(result.units), measurement)
                        disk.check(directory, (len(result.x) * (1 + len(result.traces)) + len(result.values) + 2) * 1024)
                        writing = timings.begin("archive")
                        stored = dataset.stored_result(cycle, index, measurement, result, calculated)
                        csv_result(writer, (now, *context, measurement), stored, calculated)
                        stream.flush()
                        journal_events.append({
                            "event": "result", "time": now, "cycle": cycle, "step": index,
                            "measurement": measurement, "values": stored.values, "units": stored.units,
                            "samples": len(stored.x), "calculated": calculated if recipe.storage_mode != "raw" else {},
                            "path": path,
                            "group_event": event_ids.get(index), "captured_at": None, "read_at": now,
                            "time_source": recipe.sync.source, "uncertainty_ms": recipe.sync.uncertainty_ms or None,
                            **({"method": method_context} if method_context else {}),
                        })
                        timings.end("archive", writing)
                        events("result", (device.kind, step.action, measurement, result, device.address, now))
                        if calculation_error is not None:
                            raise ValueError(f"Вычисляемое значение · {calculation_error}")
                        if step.kind == "gw" and step.action == "correction" and result.values.get("Итог") == "FAIL":
                            raise ValueError("GW Instek отклонил компенсацию · проверьте эталон и контакт")
                        if step.limit:
                            value, passed = step.limit.evaluate(result.values)
                            journal_events.append({
                                "event": "limit", "time": now, "cycle": cycle, "step": index,
                                "measurement": measurement, "parameter": step.limit.parameter, "value": value,
                                "min": step.limit.minimum, "max": step.limit.maximum, "pass": passed,
                            })
                            if not passed:
                                tolerance_failures += 1
                                step_failed = True
                                if step.limit.stop_on_fail:
                                    break
                    if step.kind == "owon" and step.action == "output_off":
                        key = device, args["channel"]
                        owned.discard(key)
                        timer = timers.pop(key, None)
                        if timer:
                            timer.cancel()
                        if control:
                            control.release_output(key)
                    finish_interval("out_of_limit" if step_failed else "completed")
                    if not step_failed:
                        save_checkpoint(args, path)
                    events("step_limit" if step_failed else "step_done", (cycle, index))
                    if step_failed and step.limit.stop_on_fail:
                        raise LimitReached(f"Цикл {cycle}, шаг {index} · {method_limit_message(method, step.limit.parameter)}")
            pause(cancel)
            measurements_finished = True
        except Cancelled as error:
            state, detail = "cancelled", control.cancel_reason if control and cancel.is_set() else str(error)
        except LimitReached as error:
            state, detail = "out_of_limit", str(error)
        except Exception as error:
            location = f"Цикл {cycle}, шаг {failure_index}" if failure_index else f"Цикл {cycle}"
            state, detail = "failed", f"{location} · {error}"
            target = bound[failure_index - 1] if failure_index else None
            operation = recipe.steps[failure_index - 1].label if failure_index else "Эксперимент"
            events("problem", (error, "experiment", failure_index or None))
            failure = describe_error(error, operation, target.address if target else "", detail)
            journal_events.append({"event": "failure_details", "time": timestamp(), **asdict(failure)})
        finally:
            finish_interval(state)
            for timer in timers.values():
                timer.cancel()
            if state == "completed" and tolerance_failures:
                state, detail = "out_of_limit", f"Выходов за допуск: {tolerance_failures}"
            for device, channel in sorted(owned, key=lambda item: (item[0].address, item[1])):
                try:
                    instruments.disable_output(device, channel)
                    if control:
                        control.release_output((device, channel))
                    journal_events.append({"event": "output_off", "time": timestamp(),
                                        "address": device.address, "channel": channel})
                except Exception as error:
                    cleanup = f"{device.address} · не подтверждено выключение CH{channel} · {error}"
                    state = "failed"
                    detail = "\n".join(filter(None, (detail, cleanup)))
                    events("problem", (error, "output_cleanup", None))
                    cleanup_failure = describe_error(error, "Остановить управляемые выходы", device.address, cleanup)
                    journal_events.append({"event": "failure_details", "time": timestamp(), **asdict(cleanup_failure)})
                    if failure is None:
                        failure = cleanup_failure
            service_diagnostics()
            for item, endpoints in drift.items():
                difference = endpoints[-1]["value"] - endpoints[0]["value"] if len(endpoints) == 2 else None
                status = ("incomplete" if difference is None or state in ("cancelled", "failed") else
                          "out_of_limit" if abs(difference) > item.drift_limit else "accepted")
                journal_events.append({"event": "calibration_drift", "time": timestamp(), "reference": item.reference,
                                    "parameter": item.parameter, "unit": item.unit, "limit": item.drift_limit,
                                    "endpoints": endpoints, "difference": difference, "status": status})
                if state == "completed" and status in ("out_of_limit", "incomplete"):
                    state, detail = "out_of_limit", f"Контроль дрейфа · {item.reference} · {status}"
            if template is not None:
                report = analysis_report(template, template_snapshot)
                if measurements_finished and state in ("completed", "out_of_limit"):
                    stream.flush()
                    try:
                        report.update(check_run_analysis(template, directory, lambda: pause(cancel)))
                    except Cancelled as error:
                        state, detail = "cancelled", control.cancel_reason if control else str(error)
                        report.update(status="skipped", detail=detail)
                    except (OSError, ValueError, TypeError) as error:
                        report.update(status="unavailable", detail=str(error))
                else:
                    report.update(status="skipped", detail=detail or state)
                try:
                    atomic_json(directory / ANALYSIS_CHECK_FILE, report)
                except OSError as error:
                    report.update(status="unavailable", detail=str(error))
                if report["status"] in ("out_of_tolerance", "unavailable"):
                    analysis_status = (ANALYSIS_LIMIT_MESSAGE if report["status"] == "out_of_tolerance"
                                       else f"Не удалось проверить допуски по шаблону · {report['detail']}")
                    detail = "\n".join(filter(None, (detail, analysis_status)))
                    if state == "completed":
                        state = "out_of_limit" if report["status"] == "out_of_tolerance" else "failed"
                journal_events.append({"event": "analysis_check", "time": timestamp(), **report})
                events("analysis_check", report)
            replay = getattr(instruments, "replay", None)
            journal_events.append({"event": "finish", "time": timestamp(), "status": state,
                                "detail": detail, "limit_failures": tolerance_failures,
                                **({"replay": replay.context()} if replay is not None else {}),
                                "elapsed_s": round(monotonic() - started, 3)})
            stream.flush()
            dataset.manifest(state, detail, monotonic() - started)
            try:
                atomic_json(directory / "performance.json", timings.report())
            except OSError as error:
                events("profile_warning", str(error))
            if failure is not None:
                events("failure_details", asdict(replace(failure, detail=detail)))
    return state, detail, directory


class LimitReached(Exception):
    pass


def step_results(step, acquire, cancel, report, index):
    from collections import deque

    if step.monitor is None and step.retry is None:
        yield from acquire()
        return
    monitor, retry = step.monitor, step.retry
    started = monotonic()
    deadline = started + monitor.timeout if monitor else float("inf")
    confirmed = 0
    stable = deque(maxlen=monitor.confirmations) if monitor and monitor.mode == "stable" else None
    while monotonic() < deadline:
        for attempt in range(1, (retry.attempts if retry else 1) + 1):
            pause(cancel)
            try:
                result, = tuple(acquire())
            except Exception as error:
                if retry is None or not retry.accepts(error):
                    raise
                report("retry", {"step": index, "attempt": attempt, "error": str(error)})
                if attempt >= retry.attempts or monotonic() + retry.delay >= deadline:
                    raise
                pause(cancel, retry.delay)
            else:
                if attempt > 1:
                    report("retry", {"step": index, "attempt": attempt, "status": "ok"})
                break
        if monitor is None:
            yield result
            return
        extra = {}
        if stable is not None:
            value = monitor.condition.reading(result.values, result.units)
            stable.append(value)
            spread = max(stable) - min(stable)
            while spread > monitor.condition.value:
                stable.popleft()
                spread = max(stable) - min(stable)
            confirmed = len(stable)
            extra = {"mode": "stable", "spread": spread, "tolerance": monitor.condition.value}
        else:
            matched, value = monitor.condition.matches(result.values, result.units)
            confirmed = confirmed + 1 if matched else 0
        elapsed = monotonic() - started
        report("monitor", {"step": index, "value": value, "elapsed_s": round(elapsed, 3), "matched": confirmed, **extra})
        if confirmed >= monitor.confirmations and monotonic() <= deadline:
            yield result
            return
        pause(cancel, min(monitor.interval, max(0, deadline - monotonic())))
    if monitor.mode == "stable":
        raise TimeoutError(f"Показание «{monitor.condition.parameter}» не стабилизировалось за {monitor.timeout:g} с")
    raise TimeoutError(f"Условие «{monitor.condition.parameter}» не выполнено за {monitor.timeout:g} с")
