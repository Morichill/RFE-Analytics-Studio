from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from difflib import unified_diff
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from .file_io import atomic_json
from .lab_math import CHANNEL_INPUTS, FunctionSnapshot, LabFunction, VersionedFunction, called_functions, input_bindings, revision_id
from .localization import tr


@dataclass(frozen=True)
class SavedFunction:
    function: LabFunction
    inputs: str = ""
    axis_label: str = ""
    result_label: str = ""
    snapshot: FunctionSnapshot | None = None

    @classmethod
    def from_record(cls, name, arguments, source, inputs="", axis_label="", result_label=""):
        function = LabFunction(name, arguments, source).normalized()
        if not all(isinstance(value, str) for value in (inputs, axis_label, result_label)):
            raise ValueError("Неверные настройки сохранённой функции")
        if inputs:
            input_bindings(inputs, len(function.arguments), CHANNEL_INPUTS)
        return cls(function, inputs, axis_label, result_label)

    def record(self):
        return {**asdict(self.function), "inputs": self.inputs,
                "axis_label": self.axis_label, "result_label": self.result_label}


@dataclass(frozen=True)
class FunctionRevision:
    id: str
    parent: str
    created: str
    preset: SavedFunction
    pins: dict[str, str]

    @property
    def name(self):
        return self.preset.function.name

    @property
    def caption(self):
        return f"{self.created[:19].replace('T', ' ') if self.created else tr('Исходная редакция')} · {self.id[:8]}"

    def record(self):
        return {"id": self.id, "parent": self.parent, "created": self.created,
                "preset": self.preset.record(), "pins": self.pins}


class FunctionLibrary:
    def __init__(self, path):
        self.path = Path(path)
        self.revisions = {}
        self.heads = {}

    @classmethod
    def read(cls, path):
        result = cls(path)
        if not result.path.is_file():
            return result
        data = json.loads(result.path.read_text(encoding="utf-8-sig"))
        try:
            schema, functions = data["schema"], data["functions"]
            if type(schema) is not int or schema not in (1, 2) or not isinstance(functions, list) or len(functions) > 64:
                raise ValueError("Неизвестный формат библиотеки функций")
            if schema == 1:
                presets = tuple(SavedFunction.from_record(**row) for row in functions)
                namespace = uuid5(NAMESPACE_URL, json.dumps([item.record() for item in presets], sort_keys=True))
                heads = {item.function.name: uuid5(namespace, item.function.name).hex for item in presets}
                if len(heads) != len(presets):
                    raise ValueError("Дублируется имя функции")
                for item in presets:
                    name = item.function.name
                    pins = {key: heads[key] for key in called_functions(item.function) if key in heads}
                    result.revisions[heads[name]] = FunctionRevision(heads[name], "", "", item, pins)
                result.heads = heads
                return result

            if not isinstance(data["revisions"], list):
                raise ValueError("Неизвестный формат библиотеки функций")
            for row in data["revisions"]:
                item = FunctionRevision(row["id"], row["parent"], row["created"],
                                        SavedFunction.from_record(**row["preset"]), row["pins"])
                if not revision_id(item.id) or item.id in result.revisions or not isinstance(item.pins, dict):
                    raise ValueError("Некорректная запись редакции функции")
                if item.parent and (not revision_id(item.parent) or item.parent not in result.revisions
                                    or result.revisions[item.parent].name != item.name):
                    raise ValueError("Исходная редакция функции недоступна")
                if not isinstance(item.created, str) or item.created and datetime.fromisoformat(item.created).tzinfo is None:
                    raise ValueError("Некорректная дата редакции функции")
                result.revisions[item.id] = item
            for item in result.revisions.values():
                if (item.pins.keys() - set(called_functions(item.preset.function))
                        or any(ref not in result.revisions or result.revisions[ref].name != name
                               for name, ref in item.pins.items())):
                    raise ValueError("Некорректные привязки редакций зависимостей")
            for identity in functions:
                item = result.revisions[identity]
                if item.name in result.heads:
                    raise ValueError("Дублируется имя функции")
                result.heads[item.name] = identity
        except (KeyError, TypeError) as error:
            raise ValueError("Некорректный файл библиотеки функций") from error
        return result

    def write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(self.path, {"schema": 2, "functions": list(self.heads.values()),
                                "revisions": [item.record() for item in self.revisions.values()]})

    def history(self, name):
        return tuple(item for item in reversed(self.revisions.values()) if item.name == name)

    def snapshot(self, pins, entry=""):
        pending = list(pins.values())
        found = {}
        while pending:
            identity = pending.pop()
            if identity not in found:
                item = self.revisions[identity]
                found[identity] = VersionedFunction(identity, item.preset.function, item.pins)
                pending.extend(item.pins.values())
        return FunctionSnapshot(entry, dict(pins), tuple(found[key] for key in sorted(found)))

    def active(self):
        return {name: self.activate(identity) for name, identity in self.heads.items()}

    def activate(self, identity):
        item = self.revisions[identity]
        return replace(item.preset, snapshot=self.snapshot(item.pins, identity))

    def plan(self, function, selected):
        pins = {}
        for name in called_functions(function):
            if name == function.name:
                raise ValueError(tr("Функция {0} вызывает саму себя").format(name))
            identity = selected.get(name) or self.heads.get(name)
            item = self.revisions.get(identity)
            if item is None or item.name != name:
                raise ValueError(tr("Выберите сохранённую редакцию зависимости {0}").format(name))
            pins[name] = identity
        return pins

    def add(self, preset, pins, parent):
        name = preset.function.name
        if name not in self.heads and len(self.heads) >= 64:
            raise ValueError("В проекте допустимо до 64 пользовательских функций")
        if parent and (parent not in self.revisions or self.revisions[parent].name != name):
            raise ValueError("Исходная редакция функции недоступна")
        item = FunctionRevision(uuid4().hex, parent, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                preset, pins)
        self.revisions[item.id] = item
        self.heads[name] = item.id
        return item


def read_library(path):
    return FunctionLibrary.read(path).active()


def compare_revisions(before, after):
    def lines(item):
        settings = item.preset.record()
        source = settings.pop("source")
        settings["pins"] = item.pins
        return [*json.dumps(settings, indent=2, ensure_ascii=False, sort_keys=True).splitlines(), "", *source.splitlines()]

    return "\n".join(unified_diff(lines(before), lines(after), before.caption, after.caption, lineterm=""))
