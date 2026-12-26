from dataclasses import replace
import json
from pathlib import Path

from .model import Device
from .stands import Stand


def start_record(directory):
    with (Path(directory) / "journal.jsonl").open(encoding="utf-8-sig") as file:
        record = json.loads(file.readline())
    if not isinstance(record, dict) or record.get("event") != "start":
        raise ValueError("В архиве отсутствует снимок начала прогона")
    return record


def archived_bindings(directory, record):
    devices = tuple(Device(**row) for row in record["devices"])
    if "bindings" in record:
        mapping = record["bindings"]
        if not isinstance(mapping, list) or not all(
                item is None or type(item) is int and 0 <= item < len(devices) for item in mapping):
            raise ValueError("Некорректный снимок привязок прогона")
        return tuple(devices[item] if item is not None else None for item in mapping)
    from .experiment import Recipe

    original = Recipe.load(Path(directory) / "recipe.json")
    stand = Stand(**record["stand"]).normalized() if record.get("stand") else None
    roles = stand.bindings(devices) if stand else {}
    return tuple(step.bind(devices, roles) for step in original.steps)


def check_repeat(recipe, bound, stand):
    if not recipe.repeat_of:
        return
    source = Path(recipe.repeat_of)
    try:
        record = start_record(source)
        expected = archived_bindings(source, record)
        former_stand = Stand(**record["stand"]).normalized() if record.get("stand") else None
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f"Исходный прогон недоступен или повреждён · {error}") from error
    if former_stand is not None and (stand is None or replace(former_stand, name=stand.name) != stand.normalized()):
        raise ValueError("Настройки исходного стенда изменились")
    if len(expected) != len(bound):
        raise ValueError("Число шагов отличается от исходного прогона")
    for step, (old, new) in enumerate(zip(expected, bound, strict=True), 1):
        if old is None and new is None:
            continue
        if old is None or new is None or old.transport != new.transport or old.kind != new.kind or (
                (old.stable_id or old.address) != (new.stable_id or new.address)):
            raise ValueError(f"Шаг {step} · изменился экземпляр прибора")
        if old.identity != new.identity:
            raise ValueError(f"Шаг {step} · изменились идентификатор или прошивка · {old.identity} → {new.identity}")
    for step in recipe.steps:
        if not step.enabled:
            continue
        args = step.resolve(recipe.variables).args
        validation = ("calibration",) if step.kind == "s100" else ()
        if step.kind == "s100" and step.action != "background" and args.get("subtract") == "Вкл":
            validation += ("dark_file",)
        if step.kind == "gw" and step.action == "load_measure":
            validation = ("load_file",)
        for key in validation:
            if args.get(key) and not Path(args[key]).is_file():
                raise ValueError(f"Файл настройки исходного прогона недоступен · {args[key]}")


def linked_run(directory):
    from .archive_links import resolve_archive_link

    value = start_record(directory).get("repeat_of")
    if not value:
        return None
    if isinstance(value, str):
        value = resolve_archive_link(directory, value)
    if not isinstance(value, str) or not (Path(value) / "results.csv").is_file():
        raise ValueError("Папка исходного прогона недоступна")
    return Path(value)


def check_simulation_repeat(recipe, current):
    if not recipe.repeat_of:
        return
    expected = start_record(recipe.repeat_of).get("simulation")
    if expected is not None and not isinstance(expected, dict):
        raise ValueError("Некорректный снимок симулятора в исходном прогоне")
    if expected is not None and current is not None and expected.get("model") != current.get("model"):
        raise ValueError("Исходный прогон создан другой версией симулятора. Для нового прогона отвяжите сценарий от архива")
    if expected is not None and current is not None:
        old_replay, replay = expected.get("replay"), current.get("replay")
        if (isinstance(old_replay, dict) and old_replay.keys() == {"source", "index"}
                and replay and replay["schema"] == 1 and replay["speed"] == 1):
            expected = {**expected, "replay": {**replay, **old_replay}}
        old_fault = expected.get("fault")
        if (isinstance(old_fault, dict) and "action" not in old_fault and "times" not in old_fault
                and old_fault.get("kind") != "s100" and old_fault.get("mode") in {"timeout", "disconnect"}):
            expected = {**expected, "fault": {**old_fault, "action": "", "times": 1}}
    if expected is not None and expected != current:
        raise ValueError("Профиль симуляции, искусственный отказ или позиция записи отличаются от исходного прогона")
