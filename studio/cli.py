import argparse
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
from tempfile import TemporaryFile
from threading import Event
from time import monotonic
from types import SimpleNamespace

from pyvisa.errors import VisaIOError

from .cli_output import CLI_COMMANDS, EventOutput
from .data_export import EXPORT_FORMATS, batch_export
from .datasets import atomic_json
from .error_details import describe_error
from .exchange_replay import ExchangeRecorder, Replay
from .experiment import DeviceBindingError, Recipe, bind_recipe, run_recipe
from .gw_load import file_path as load_file_path
from .instruments import Instruments
from .inventory import scan_inventory
from .legacy_import import LegacyOptions, read_legacy, save_legacy
from .model import Cancelled, pause
from .projects import MANIFEST, load_project, project_root_for
from .recovery import DiskGuard
from .run_events import RunEvents
from .run_provenance import import_external_metadata
from .simulator import Simulator
from .simulation_tools import Fault, VirtualSample
from .stands import Stand, StandStore


ROOT = Path(__file__).resolve().parents[1]
EXIT = {"completed": 0, "failed": 1, "invalid": 2, "out_of_limit": 3, "cancelled": 130}
OUTCOME_CODES = {"completed": "ok", "failed": "execution_failed", "invalid": "invalid_request",
                 "out_of_limit": "tolerance_exceeded", "cancelled": "cancelled"}
OPERATION_ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error, VisaIOError)
FORMATS = ("json", "events", "text")
READ_OPERATIONS = {
    "e7": {"status"},
    "owon": {"measure", "channels", "power", "modes"},
    "gw": {"measure", "profile", "typed", "load_measure"},
    "rigol": {"measure", "profile"},
    "dmm": {"fetch", "profile"},
    "scope": {"measure", "profile"},
    "supply": {"measure", "profile"},
    "generator": {"measure", "profile"},
    "scpi": {"profile"},
    "wait": {"wait", "operator"},
}


class CliError(ValueError):
    def __init__(self, code, message, **context):
        super().__init__(message)
        self.code, self.context = code, context


class SignalEvent(Event):
    def wait(self, timeout=None):
        # On Windows a long native wait delays delivery of Python's signal handler.
        deadline = monotonic() + timeout if timeout is not None else None
        while not self.is_set():
            remaining = deadline - monotonic() if deadline is not None else 0.1
            if remaining <= 0:
                break
            super().wait(min(remaining, 0.1))
        return self.is_set()


def diagnostic(code, message, **context):
    return {"level": "error", "code": code, "message": message, **context}


def finish(emit, event, status, *, code=None, diagnostics=(), **data):
    exit_code = EXIT[status]
    emit.finish(event, status=status, exit_code=exit_code, code=code or OUTCOME_CODES[status],
                diagnostics=list(diagnostics), **data)
    return exit_code


def unique_object(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise CliError("duplicate_parameter", f"Параметр задан дважды · {key}", parameter=key)
        values[key] = value
    return values


def parse_assignments(recipe, assignments, parameter_file=None):
    variables = {variable.name: variable for variable in recipe.variables}
    external = {}
    if parameter_file:
        try:
            external = json.loads(parameter_file.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
        except CliError:
            raise
        except (OSError, ValueError) as error:
            raise CliError("parameters_file_invalid", str(error), path=str(parameter_file)) from error
        if not isinstance(external, dict):
            raise CliError("parameters_file_invalid", "Файл параметров должен содержать объект JSON",
                           path=str(parameter_file))
    command_line = {}
    for item in assignments:
        name, sep, value = item.partition("=")
        if not sep or not name:
            raise CliError("invalid_parameter", f"Ожидается NAME=VALUE · {item}")
        if name in command_line:
            raise CliError("duplicate_parameter", f"Параметр запуска задан дважды · {name}", parameter=name)
        command_line[name] = value
    overrides, origins = {}, {}
    for name, value in (external | command_line).items():
        source = "command_line" if name in command_line else "file"
        if name not in variables:
            raise CliError("unknown_parameter", f"Неизвестный параметр запуска · {name}", parameter=name, source=source)
        try:
            overrides[name] = replace(variables[name], value=value).normalized()
        except ValueError as error:
            raise CliError("invalid_parameter", str(error), parameter=name, source=source) from error
        origins[name] = source
    result = replace(recipe, variables=tuple(overrides.get(key, variable) for key, variable in variables.items()))
    return result.normalized(), {key: {"name": key, **value.snapshot()} for key, value in overrides.items()}, origins


def load_stand(project, name):
    store = StandStore((project.state if project else ROOT / ".studio-state") / "stands.json")
    try:
        stands, active = store.load(Stand("default", "Основной стенд"))
    except (OSError, ValueError) as error:
        raise CliError("stand_invalid", str(error), stand=name) from error
    matches = [stand for stand in stands if (name or active) in (stand.id, stand.name)]
    if len(matches) != 1:
        raise CliError("stand_not_found", f"Стенд не найден или неоднозначен · {name}", stand=name)
    return matches[0]


def changing_steps(recipe):
    return [{"step": index, "kind": step.kind, "action": step.action}
            for index, step in enumerate(recipe.steps, 1)
            if step.enabled and step.action not in READ_OPERATIONS.get(step.kind, ())]


class CommandParser(argparse.ArgumentParser):
    def error(self, message):
        raise CliError("usage_error", message)


def stand_name(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("Укажите имя или ID стенда")
    return value


def parser():
    root = CommandParser(prog="python -m studio", description="Проверка, запуск и экспорт измерений")
    commands = root.add_subparsers(dest="command", required=True)
    for command in ("validate", "run"):
        sub = commands.add_parser(command)
        sub.add_argument("recipe", type=Path)
        sub.add_argument("--project", type=Path)
        mode = sub.add_mutually_exclusive_group(required=command == "run")
        mode.add_argument("--stand", type=stand_name, help="Явно выбранный стенд для реального опроса")
        mode.add_argument("--demo", action="store_true", help="Использовать виртуальные приборы")
        sub.add_argument("--params", type=Path, help="Файл JSON с параметрами запуска")
        sub.add_argument("--sample-profile", type=Path, help="JSON виртуального образца для режима --demo")
        simulation = sub.add_mutually_exclusive_group()
        simulation.add_argument("--fault", type=Path, help="JSON искусственного отказа для режима --demo")
        simulation.add_argument("--replay", type=Path, help="Повтор записи обмена для режима --demo")
        sub.add_argument("--replay-speed", type=float, default=None, help="Скорость повтора от 0 до 10, ноль без задержек")
        sub.add_argument("--set", dest="assignments", metavar="NAME=VALUE", action="append", default=[],
                         help="Переопределить значение из плана или файла --params")
        sub.add_argument("--format", choices=FORMATS, default="json")
        if command == "run":
            sub.add_argument("--output", type=Path)
            sub.add_argument("--subscribe", choices=("status", "all"),
                             help="Добавить записи журнала в поток --format events")
            sub.add_argument("--record-exchange", type=Path, help="Сохранить последовательный обмен в новый JSON")
            sub.add_argument("--allow-changes", action="store_true",
                             help="Разрешить действия, которые могут менять состояние приборов")
    export = commands.add_parser("export")
    export.add_argument("runs", type=Path, nargs="+")
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("--kind", choices=EXPORT_FORMATS, action="append", required=True)
    export.add_argument("--naming", choices=("archive-title", "title"), default="archive-title")
    export.add_argument("--format", choices=FORMATS, default="json")
    legacy = commands.add_parser("import-legacy")
    legacy.add_argument("sources", type=Path, nargs="+")
    legacy.add_argument("--output", type=Path, required=True)
    legacy.add_argument("--kind", choices=("auto", "e7", "ccd_nm", "ccd_pixel"), default="auto")
    legacy.add_argument("--encoding", choices=("auto", "utf-8", "cp1251", "utf-16"), default="auto")
    legacy.add_argument("--delimiter", choices=("auto", "comma"), default="auto")
    legacy.add_argument("--format", choices=FORMATS, default="json")
    attachment = commands.add_parser("import-metadata", help="Привязать внешний JSON к архивному прогону")
    attachment.add_argument("run", type=Path)
    attachment.add_argument("metadata", type=Path)
    attachment.add_argument("--format", choices=FORMATS, default="json")
    playback = commands.add_parser("replay-journal", help="Повторить журнал прогона на симуляторе")
    playback.add_argument("journal", type=Path)
    playback.add_argument("--speed", type=float, default=0, help="Скорость от 0 до 10, ноль без задержек")
    playback.add_argument("--subscribe", choices=("status", "all"), default="all")
    playback.add_argument("--format", choices=FORMATS, default="events")
    series = commands.add_parser("fit-series", help="Проверить или уточнить сохранённую серию GIXRD и XRR")
    series.add_argument("series", type=Path)
    start = series.add_mutually_exclusive_group()
    start.add_argument("--check-only", action="store_true", help="Проверить файл без уточнения")
    start.add_argument("--from-saved", action="store_true", help="Использовать сохранённый результат как старт")
    series.add_argument("--csv", type=Path, help="Сохранить параметры и кривые расчёта")
    series.add_argument("--format", choices=FORMATS, default="json")
    batch = commands.add_parser("fit-series-batch", help="Пересчитать несколько .rfefit и собрать сводку")
    batch.add_argument("series", type=Path, nargs="+")
    batch.add_argument("--from-saved", action="store_true", help="Начать с сохранённых оценок, если они есть")
    batch.add_argument("--xlsx", type=Path, help="Сохранить сводку в Excel")
    batch.add_argument("--template", type=Path, help="Проверить допуски по шаблону .rfecompare")
    batch.add_argument("--project", type=Path, help="Записать проверку по шаблону в архив проекта")
    batch.add_argument("--format", choices=FORMATS, default="json")
    return root


def requested_format(argv):
    choice = "events" if argv and argv[0] == "replay-journal" else "json"
    for index, argument in enumerate(argv):
        if argument == "--":
            break
        if argument.startswith("--format="):
            value = argument.partition("=")[2]
        elif argument == "--format" and index + 1 < len(argv):
            value = argv[index + 1]
        else:
            continue
        if value in FORMATS:
            choice = value
    return choice


@contextmanager
def cancellation_signal(session):
    def cancel(signum, _):
        session.interruption = signal.Signals(signum).name
        session.cancel.set()

    with ExitStack() as restore:
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            if (signum := getattr(signal, name, None)) is not None:
                previous = signal.signal(signum, cancel)
                restore.callback(signal.signal, signum, previous)
        yield


def confirm(message, cancel):
    pause(cancel)
    print(message, file=sys.stderr, flush=True)
    if not sys.stdin.isatty():
        return False
    print("Подтвердите словом yes: ", end="", file=sys.stderr, flush=True)
    if os.name == "nt":
        from msvcrt import getwch, kbhit
        chars = []
        while True:
            pause(cancel, 0.05)
            if not kbhit():
                continue
            char = getwch()
            if char in "\r\n":
                print(file=sys.stderr, flush=True)
                return "".join(chars).strip().lower() == "yes"
            if char in ("\x00", "\xe0"):
                getwch()
            elif char == "\b" and chars:
                chars.pop()
                print("\b \b", end="", file=sys.stderr, flush=True)
            elif char.isprintable() and len(chars) < 80:
                chars.append(char)
                print(char, end="", file=sys.stderr, flush=True)
    else:
        from select import select
        while not select([sys.stdin], [], [], 0.1)[0]:
            pause(cancel)
        pause(cancel)
        return sys.stdin.readline().strip().lower() == "yes"


def device_info(device):
    return {"kind": device.kind, "address": device.address, "identity": device.identity,
            "transport": device.transport, "stable_id": device.stable_id}


def validate_resources(recipe, *, reserved_load_outputs=None):
    planned_outputs = set()
    for index, step in enumerate(recipe.steps, 1):
        if not step.enabled:
            continue
        options = step.resolve(recipe.variables).args
        paths = []
        if step.kind == "s100":
            if options.get("x_axis") == "нм":
                paths.append(("calibration", False))
            if step.action == "background" or options.get("subtract") == "Вкл":
                paths.append(("dark_file", step.action == "background"))
        elif step.kind == "gw":
            if step.action == "load_measure":
                paths.append(("load_file", False))
            elif step.action == "correction" and options.get("correction") == "load":
                paths.append(("load_file", True))
        for key, output in paths:
            if not (value := options.get(key)):
                if key == "load_file":
                    raise CliError("resource_missing", f"Шаг {index} · укажите файл поправки LOAD",
                                   step=index, parameter=key)
                continue
            try:
                path = load_file_path(value) if key == "load_file" else Path(value).resolve()
            except (OSError, ValueError) as error:
                raise CliError("resource_invalid", f"Шаг {index} · {error}",
                               step=index, parameter=key, path=value) from error
            if not output and not path.is_file() and path not in planned_outputs:
                raise CliError("resource_missing", f"Шаг {index} · файл недоступен · {value}",
                               step=index, parameter=key, path=str(path))
            if output:
                if not path.parent.is_dir() or path.is_dir() or (key == "load_file" and path.exists()):
                    raise CliError("resource_output_unavailable", f"Шаг {index} · проверьте путь вывода · {value}",
                                   step=index, parameter=key, path=str(path))
                planned_outputs.add(path)
                if key == "load_file" and reserved_load_outputs is not None:
                    if path in reserved_load_outputs:
                        raise CliError("resource_output_unavailable", f"Шаг {index} · файл LOAD уже запланирован · {value}",
                                       step=index, parameter=key, path=str(path))
                    reserved_load_outputs.add(path)


def check_output(directory, recipe):
    try:
        directory.mkdir(parents=True, exist_ok=True)
        DiskGuard(directory, recipe.disk_reserve_mib).check(directory)
        with TemporaryFile(dir=directory):
            pass
    except OSError as error:
        raise CliError("output_unavailable", f"Каталог результатов · {error}", path=str(directory)) from error


class Scenario:
    def __init__(self, args, emit):
        self.args, self.emit = args, emit
        self.cancel = SignalEvent()
        self.interruption = None
        self.archive = None
        self.executing = False
        self.devices = None
        self.inventory_notes = []
        self.unavailable_devices = []
        self.failure = None
        self.analysis_status = None
        self.mode = "demo" if args.demo else "stand" if args.stand else "offline"

    def prepare(self, stack):
        args = self.args
        managed_data = os.environ.get("STUDIO_DATA")
        managed_project = Path(managed_data) if managed_data and (Path(managed_data) / MANIFEST).is_file() else None
        project_root = args.project or project_root_for(args.recipe) or managed_project
        try:
            project = load_project(project_root) if project_root else None
        except (OSError, ValueError) as error:
            raise CliError("project_invalid", str(error), path=str(project_root)) from error
        try:
            original = Recipe.load(args.recipe)
        except (OSError, ValueError) as error:
            raise CliError("recipe_invalid", str(error), path=str(args.recipe)) from error
        try:
            recipe, overrides, origins = parse_assignments(original, args.assignments, args.params)
        except CliError:
            raise
        except ValueError as error:
            raise CliError("override_conflict", str(error)) from error
        if args.fault and not args.demo:
            raise CliError("fault_requires_demo", "Искусственный отказ доступен только с --demo")
        if args.sample_profile and not args.demo:
            raise CliError("sample_requires_demo", "Виртуальный образец применяется только с --demo")
        if args.replay and not args.demo:
            raise CliError("replay_requires_demo", "Повтор записи доступен только с --demo")
        if args.replay_speed is not None and not args.replay:
            raise CliError("replay_speed_requires_file", "Скорость повтора применяется только с --replay")
        record_path = getattr(args, "record_exchange", None)
        if record_path and args.replay:
            raise CliError("record_replay_conflict", "Выберите либо запись, либо повтор готовой записи")
        if (args.replay or record_path) and recipe.parallel:
            raise CliError("exchange_parallel_unsupported", "Для записи или повтора отключите параллельные группы")
        if record_path and (record_path.exists() or record_path.is_symlink() or not record_path.parent.is_dir()):
            raise CliError("record_path_invalid", "Для записи обмена укажите новый файл в существующей папке",
                           path=str(record_path))
        if not args.replay:
            validate_resources(recipe)
        if recipe.analysis_template:
            from .lab_run import load_run_template

            try:
                load_run_template(recipe)
            except (OSError, ValueError) as error:
                raise CliError("analysis_template_invalid", str(error), path=recipe.analysis_template) from error
        changes = changing_steps(recipe)
        is_run = args.command == "run"
        allowed = getattr(args, "allow_changes", False)
        if is_run and args.stand:
            if changes and not allowed:
                raise CliError("changes_not_allowed", "Для этих действий требуется --allow-changes",
                               operations=changes)
            if any(step.enabled and step.action == "operator" for step in recipe.steps) and not sys.stdin.isatty():
                raise CliError("operator_input_required", "Для подтверждения шага нужен интерактивный терминал")
        stand = load_stand(project, args.stand) if args.stand or (args.demo and project) else None
        default_output = Path(managed_data).resolve() / "runs" if managed_data else ROOT / "runs"
        directory = None
        if is_run:
            directory = (args.output or (project.archive if project else default_output)).resolve()
            if args.demo:
                directory /= "demo"
        pause(self.cancel)
        backend, bound = None, None
        if args.demo:
            path = args.sample_profile or (project.state / "virtual-sample.json" if project else None)
            try:
                profile = VirtualSample.load(path) if path and (args.sample_profile or path.is_file()) else None
            except (OSError, ValueError) as error:
                raise CliError("sample_invalid", str(error), path=str(path)) from error
            try:
                fault = Fault.load(args.fault) if args.fault else None
            except (OSError, ValueError) as error:
                raise CliError("fault_invalid", str(error), path=str(args.fault)) from error
            try:
                replay = Replay(args.replay, speed=1 if args.replay_speed is None else args.replay_speed) if args.replay else None
            except (OSError, ValueError) as error:
                raise CliError("replay_invalid", str(error), path=str(args.replay)) from error
            backend = Simulator(delay_scale=0, profile=profile, fault=fault, replay=replay)
            self.devices, _ = backend.discover(())
        elif args.stand:
            try:
                backend = Instruments(stand.visa_backend)
                stack.callback(backend.close)
                inventory = scan_inventory(backend, stand.addresses)
                self.devices, self.inventory_notes = inventory.ready, list(inventory.notes)
                self.unavailable_devices = [
                    {"kind": item.kind, "model": item.model, "state": item.state,
                     "endpoint": item.endpoint, "hint": item.hint}
                    for item in inventory.usb if item.state != "ready"
                ]
            except OPERATION_ERRORS as error:
                raise CliError("inventory_failed", str(error), stand=stand.id) from error
        pause(self.cancel)
        if self.devices is not None:
            try:
                bound = bind_recipe(recipe, self.devices, stand)
            except DeviceBindingError as error:
                raise CliError(error.code, str(error), step=error.step, kind=error.kind, target=error.target) from error
            except (OSError, ValueError) as error:
                raise CliError("binding_invalid", str(error)) from error
        if directory is not None:
            check_output(directory, recipe)
        if record_path:
            backend = ExchangeRecorder(backend, record_path)
        pause(self.cancel)
        self.invocation = {
            "schema": 1, "source": str(args.recipe.resolve()), "mode": self.mode,
            "project": str(project.root) if project else None, "stand": args.stand,
            "stand_id": stand.id if stand else None, "allow_changes": allowed,
            "overrides": overrides, "override_sources": origins,
            "record_exchange": str(record_path.absolute()) if record_path else None,
        }
        summary = {
            "recipe": recipe.name, "repeats": recipe.repeats, "steps": len(recipe.steps), "mode": self.mode,
            "devices_checked": bound is not None, "overrides": overrides, "override_sources": origins,
            "requires_allow_changes": bool(changes), "changing_steps": changes,
            "stand_id": stand.id if stand else None,
            "simulation": backend.repeat_context() if args.demo else None,
            "bindings": [{"step": index, **device_info(device)} for index, device in enumerate(bound or (), 1) if device],
        }
        return recipe, backend, directory, stand, summary

    def progress(self, event, data):
        if event == "directory":
            self.archive = Path(data)
            atomic_json(self.archive / "invocation.json", self.invocation)
            self.emit.progress(event, data=data, archive=data)
        elif event == "cycle":
            self.emit.progress(event, data=data, cycle=data)
        elif event in {"step", "step_done", "step_limit", "step_skipped"}:
            cycle, step = data[:2]
            self.emit.progress(event, data=data, cycle=cycle, step=step)
        elif event == "failure_details":
            self.failure = data
        elif event == "analysis_check":
            self.analysis_status = data["status"]
            self.emit.progress(event, **data)
        elif event == "simulation_issue":
            cycle, detail = data
            self.emit.progress(event, cycle=cycle, **detail)

    def result(self, stack):
        subscription = getattr(self.args, "subscribe", None)
        if subscription and self.emit.mode != "events":
            raise CliError("subscription_requires_events", "Подписка требует --format events")
        recipe, backend, directory, stand, summary = self.prepare(stack)
        if self.args.command == "validate":
            return "validate", "completed", summary
        self.emit.progress("preflight", status="completed", **summary)
        self.executing = True
        run_events = RunEvents()
        if subscription:
            stack.enter_context(run_events.subscribe(
                lambda record: self.emit.progress("run_event", record=record), status_only=subscription == "status"
            ))
        state, detail, location = run_recipe(recipe, self.devices, backend, directory, self.cancel, self.progress,
                                             stand, (lambda *_: True) if self.args.demo else confirm,
                                             invocation=self.invocation, run_events=run_events if subscription else None)
        outcome = {"detail": detail, "archive": str(location), "mode": self.mode,
                   "journal": str(location / "journal.jsonl"), "invocation": str(location / "invocation.json"),
                   "signal": self.interruption}
        if self.failure:
            outcome["technical"] = self.failure
        if self.analysis_status is not None:
            from .lab_run import ANALYSIS_CHECK_FILE

            outcome["analysis_status"] = self.analysis_status
            report = location / ANALYSIS_CHECK_FILE
            if report.is_file():
                outcome["analysis_check"] = str(report)
        if replay := getattr(backend, "replay", None):
            outcome["replay"] = replay.context()
        if isinstance(backend, ExchangeRecorder):
            try:
                saved = backend.save()
                outcome["exchange_recording"] = str(saved.absolute()) if saved else None
                if backend.problem:
                    outcome["exchange_recording_error"] = backend.problem
            except OSError as error:
                outcome["exchange_recording_error"] = str(error)
            if "exchange_recording_error" in outcome and state == "completed":
                state = "failed"
                outcome["code"] = "exchange_recording_failed"
                outcome["detail"] = outcome["exchange_recording_error"]
        return "finish", state, outcome


def scenario_command(args, emit):
    session = Scenario(args, emit)
    try:
        with cancellation_signal(session), ExitStack() as stack:
            event, status, result = session.result(stack)
    except (Cancelled, KeyboardInterrupt) as error:
        event, status = "finish", "cancelled"
        result = {"detail": str(error) or "Остановлено оператором", "signal": session.interruption,
                  "mode": session.mode, "archive": str(session.archive) if session.archive else None}
    except OPERATION_ERRORS as error:
        status = "failed" if session.executing else "invalid"
        event = "finish" if session.executing else args.command
        details = describe_error(error, args.command)
        code = error.code if isinstance(error, CliError) else OUTCOME_CODES[status]
        context = error.context if isinstance(error, CliError) else {}
        result = {"code": code, "error": str(error), "detail": str(error), "mode": session.mode,
                  "diagnostics": [diagnostic(code, str(error), **context)],
                  "technical_code": details.code, "archive": str(session.archive) if session.archive else None}
    if "diagnostics" not in result and status in {"failed", "out_of_limit", "cancelled"}:
        result["diagnostics"] = [diagnostic(result.get("code", OUTCOME_CODES[status]), result["detail"])]
    result["inventory"] = [device_info(device) for device in session.devices or ()]
    result["inventory_notes"] = session.inventory_notes
    result["unavailable_devices"] = session.unavailable_devices
    return finish(emit, event, status, **result)


def export_command(args, emit):
    entries, manifests, diagnostics = [], [], []
    root = args.output.resolve()
    for kind in dict.fromkeys(args.kind):
        def progress(index, total):
            emit.progress("export_progress", kind=kind, current=index, total=total)

        try:
            manifest = batch_export(args.runs, root, kind, progress, naming=args.naming)
            manifests.append(str(manifest))
            rows = json.loads(manifest.read_text(encoding="utf-8"))["entries"]
            entries.extend({"kind": kind, **row} for row in rows)
            diagnostics.extend(diagnostic("export_item_failed", row["error"], kind=kind, source=row["source"])
                               for row in rows if row["error"])
        except OPERATION_ERRORS as error:
            diagnostics.append(diagnostic("export_format_failed", str(error), kind=kind))
    status = "failed" if diagnostics else "completed"
    files = [str(root / row["output"]) for row in entries if row["output"]]
    provenance_files = [str(root / row["provenance"]) for row in entries if row.get("provenance")]
    return finish(emit, "export", status, code="export_failed" if diagnostics else None, diagnostics=diagnostics,
                  manifest=manifests[0] if manifests else None, manifests=manifests, files=files, entries=entries,
                  provenance_files=provenance_files)


def import_command(args, emit):
    entries = []
    options = LegacyOptions(args.kind, args.encoding, args.delimiter)
    for source in args.sources:
        try:
            data = read_legacy(source, options)
            output = save_legacy(data, args.output)
            entries.append({"source": str(source), "archive": str(output), "error": "", **data.metadata})
        except (OSError, ValueError) as error:
            entries.append({"source": str(source), "archive": None, "error": str(error)})
    diagnostics = [diagnostic("import_failed", item["error"], source=item["source"]) for item in entries if item["error"]]
    status = "failed" if diagnostics else "completed"
    return finish(emit, "import-legacy", status, diagnostics=diagnostics, entries=entries)


def replay_journal_command(args, emit):
    session = SimpleNamespace(cancel=SignalEvent(), interruption=None)
    run_events = RunEvents()

    def relay(record):
        emit.write(emit.record("run_event", {"record": record}))
        if emit.closed:
            session.cancel.set()

    try:
        with cancellation_signal(session), ExitStack() as stack:
            if emit.mode in {"events", "text"}:
                stack.enter_context(run_events.subscribe(relay, status_only=args.subscribe == "status"))
            summary = Simulator.replay_journal(args.journal, session.cancel, run_events, args.speed)
    except (Cancelled, KeyboardInterrupt):
        return finish(emit, "replay-journal", "cancelled", signal=session.interruption)
    except (OSError, ValueError) as error:
        return finish(emit, "replay-journal", "invalid", code="journal_invalid",
                      diagnostics=[diagnostic("journal_invalid", str(error))])
    return finish(emit, "replay-journal", "completed", **summary)


def import_metadata_command(args, emit):
    try:
        path, record, added = import_external_metadata(args.run, args.metadata)
    except (OSError, ValueError, RuntimeError) as error:
        code = "metadata_import_failed"
        return finish(emit, args.command, "invalid", code=code, diagnostics=[diagnostic(code, str(error))])
    return finish(emit, args.command, "completed", archive=str(args.run.resolve()), metadata=str(path),
                  added=added, source_sha256=record["source_sha256"], results_sha256=record["results_sha256"])


def fit_series_command(args, emit):
    from .epitaxy import epitaxy_rows
    from .file_io import atomic_csv
    from .structure_series import load_series

    source = str(args.series)
    try:
        if args.csv and (args.check_only or args.csv.suffix.lower() != ".csv"
                         or args.csv.resolve() == args.series.resolve()):
            raise ValueError("Для экспорта задайте отдельный путь .csv и запустите уточнение без --check-only.")
        series = load_series(args.series)
        details = dict(source=source, gixrd_count=len(series.scans), xrr_count=len(series.xrr),
                       phase_count=len(series.phases), saved_rwp=series.rwp,
                       has_saved_fit=bool(series.solution))
        if args.from_saved:
            series = series.from_solution()
    except (OSError, ValueError) as error:
        code = "invalid_series"
        return finish(emit, args.command, "invalid", code=code, source=source,
                      diagnostics=[diagnostic(code, str(error))])
    if args.check_only:
        return finish(emit, args.command, "completed", **details)

    session = SimpleNamespace(cancel=SignalEvent(), interruption=None)

    def progress(evaluations, rwp):
        if emit.closed:
            session.cancel.set()
        if evaluations == 1 or evaluations % 10 == 0:
            emit.progress("fit_series_progress", evaluations=evaluations, best_rwp=rwp)

    try:
        with cancellation_signal(session):
            fit = series.refine(cancel=session.cancel, progress=progress)
            if not session.cancel.is_set() and args.csv:
                atomic_csv(args.csv, epitaxy_rows(fit, series.phases, series.poisson))
    except (OSError, ValueError, ArithmeticError) as error:
        if not session.cancel.is_set():
            code = "series_fit_failed"
            return finish(emit, args.command, "failed", code=code, **details,
                          diagnostics=[diagnostic(code, str(error))])
    if session.cancel.is_set():
        return finish(emit, args.command, "cancelled", interruption=session.interruption, **details)
    report = fit.refinement
    estimates = [] if report is None else [
        dict(target=e.variable.target, parameter=e.variable.field, value=e.value, sigma=e.stderr, status=e.status)
        for e in report.estimates]
    return finish(emit, args.command, "completed", **details, from_saved=args.from_saved,
                  rwp=report.final_rwp if report else None, primary_rwp=fit.rwp,
                  evaluations=report.evaluations if report else None, estimates=estimates,
                  csv=str(args.csv.resolve()) if args.csv else None)


def fit_series_batch_command(args, emit):
    from .structure_batch import export_batch_xlsx, run_batch
    from .structure_compare import load_comparison_template
    from .structure_check_history import record_batch_checks

    inputs = [*args.series, *([args.template] if args.template else [])]
    if args.xlsx and (args.xlsx.suffix.lower() != ".xlsx" or
                      any(args.xlsx.resolve() == source.resolve() for source in inputs)):
        code = "invalid_batch_output"
        return finish(emit, args.command, "invalid", code=code, diagnostics=[
            diagnostic(code, "Для отчёта выберите отдельный файл с расширением .xlsx.")])
    try:
        template = load_comparison_template(args.template) if args.template else None
    except (OSError, ValueError) as error:
        code = "invalid_comparison_template"
        return finish(emit, args.command, "invalid", code=code, diagnostics=[
            diagnostic(code, str(error), source=str(args.template))])
    project = None
    if args.project:
        try:
            if not template:
                raise ValueError("Для записи в проект укажите --template.")
            project = load_project(args.project)
        except (OSError, ValueError) as error:
            code = "invalid_batch_project"
            return finish(emit, args.command, "invalid", code=code, diagnostics=[
                diagnostic(code, str(error), source=str(args.project))])
    session = SimpleNamespace(cancel=SignalEvent(), interruption=None)

    def progress(index, total, path, calls, rwp):
        if emit.closed:
            session.cancel.set()
        if calls <= 1 or calls % 10 == 0:
            emit.progress("fit_series_batch_progress", index=index, total=total, source=path,
                          evaluations=calls, best_rwp=rwp)

    with cancellation_signal(session):
        results = run_batch(args.series, use_saved=args.from_saved, cancel=session.cancel, progress=progress)
        problems = [diagnostic("series_" + item.status, item.error, source=item.path)
                    for item in results if item.status in {"invalid", "failed"}]
        workbook = None
        history = {}
        if project and any(item.status != "not_run" for item in results):
            try:
                record = record_batch_checks(project.archive, template, args.template.name, results)
                history["history_record"] = str(record.resolve())
            except (OSError, ValueError) as error:
                problems.append(diagnostic("batch_history_failed", str(error)))
        if args.xlsx:
            try:
                export_batch_xlsx(args.xlsx, results, template)
                workbook = str(args.xlsx.resolve())
            except (OSError, ValueError, ImportError) as error:
                problems.append(diagnostic("batch_excel_failed", str(error)))
    status = "cancelled" if session.cancel.is_set() else "failed" if problems else "completed"
    entries = [asdict(item) for item in results]
    comparison = {}
    if template:
        statuses, groups = template.check(results)
        for entry, result, checks in zip(entries, statuses, groups, strict=True):
            entry["tolerance_status"] = result
            entry["tolerance_checks"] = [asdict(check) for check in checks]
            if result == "unavailable" and entry["status"] in {"completed", "fixed"}:
                problems.append(diagnostic("tolerance_unavailable", "Нет оценки для сравнения",
                                           source=entry["path"]))
        if status == "completed":
            if "outside" in statuses:
                status = "out_of_limit"
            elif "unavailable" in statuses:
                status = "failed"
        comparison["comparison"] = {"template": str(args.template), "reference_source": template.source}
    return finish(emit, args.command, status, diagnostics=problems, xlsx=workbook,
                  interruption=session.interruption, entries=entries, **comparison, **history)


def main(argv):
    try:
        args = parser().parse_args(argv)
    except CliError as error:
        command = argv[0] if argv and argv[0] in CLI_COMMANDS else "cli"
        return finish(EventOutput(requested_format(argv)), command, "invalid", code=error.code,
                      diagnostics=[diagnostic(error.code, str(error))], error=str(error))
    emit = EventOutput(args.format)
    if args.command == "export":
        return export_command(args, emit)
    if args.command == "import-legacy":
        return import_command(args, emit)
    if args.command == "import-metadata":
        return import_metadata_command(args, emit)
    if args.command == "replay-journal":
        return replay_journal_command(args, emit)
    if args.command == "fit-series":
        return fit_series_command(args, emit)
    if args.command == "fit-series-batch":
        return fit_series_batch_command(args, emit)
    return scenario_command(args, emit)
