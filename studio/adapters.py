from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
import json
from math import isfinite
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic

from .datasets import atomic_json, file_digest
from .resource_lock import resource_lease


API_VERSION = 2
SUPPORTED_APIS = (1, 2)
OPERATIONS = ("identify", "configure", "acquire", "close")
LEGACY_OPERATIONS = ("identify", "acquire")
MAX_REPLY = 8 * 1024 * 1024


class AdapterFailure(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Adapter:
    id: str
    title: str
    entry: str
    permissions: str
    parameters: dict
    firmware_notes: str = ""
    api: int = 1
    digest: str = ""
    operations: tuple = ()
    modes: dict = field(default_factory=dict)
    firmware: tuple = ()
    manifest: str = ""

    @property
    def commands(self):
        return tuple(self.operations or (LEGACY_OPERATIONS if self.api == 1 else OPERATIONS))

    def visible_parameters(self, firmware=""):
        if firmware and firmware not in self.firmware:
            raise ValueError(f"Неизвестный профиль прошивки · {firmware}")
        return {key: spec for key, spec in self.parameters.items()
                if not spec.get("hidden") and firmware not in spec.get("hidden_in", ())}

    def capabilities(self, firmware=""):
        visible = self.visible_parameters(firmware)
        return {"id": self.id, "title": self.title, "api": self.api, "operations": self.commands,
                "permissions": self.permissions, "firmware": self.firmware, "firmware_notes": self.firmware_notes,
                "parameters": visible, "hidden_parameters": sorted(self.parameters.keys() - visible.keys()),
                "modes": self.modes, "manifest": self.manifest}

    def validate(self):
        if type(self.api) is not int or self.api not in SUPPORTED_APIS:
            raise ValueError(f"{self.id} · API {self.api}, поддерживаются API 1 и 2")
        if not isinstance(self.id, str) or not re.fullmatch(r"[a-z][a-z0-9._-]{1,63}", self.id):
            raise ValueError("ID адаптера должен начинаться с латинской буквы")
        if not all(isinstance(value, str) for value in
                   (self.title, self.permissions, self.entry, self.firmware_notes, self.manifest, self.digest)):
            raise ValueError("Некорректные метаданные адаптера")
        if not self.title.strip() or not self.permissions.strip() or Path(self.entry).suffix != ".py":
            raise ValueError("Укажите название, разрешения и файл Python")
        if not isinstance(self.parameters, dict) or len(self.parameters) > 40:
            raise ValueError("Ожидается до 40 параметров адаптера")
        allowed = LEGACY_OPERATIONS if self.api == 1 else OPERATIONS
        if (not isinstance(self.operations, (tuple, list)) or not all(cmd in allowed for cmd in self.operations)
                or len(set(self.operations)) != len(self.operations)):
            raise ValueError("Некорректный список операций адаптера")
        if (not isinstance(self.firmware, (tuple, list))
                or not all(isinstance(item, str) and item.strip() for item in self.firmware)
                or len(set(self.firmware)) != len(self.firmware)):
            raise ValueError("Некорректные профили прошивки")
        if not isinstance(self.modes, dict) or not all(
                isinstance(key, str) and key and isinstance(value, str) for key, value in self.modes.items()):
            raise ValueError("Режимы адаптера должны иметь идентификаторы и текстовые описания")
        for key, spec in self.parameters.items():
            if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", key) or not isinstance(spec, dict):
                raise ValueError(f"Некорректный параметр адаптера · {key}")
            profiles = spec.get("hidden_in", ())
            if (not isinstance(profiles, (tuple, list)) or not all(item in self.firmware for item in profiles)
                    or type(spec.get("hidden", False)) is not bool):
                raise ValueError(f"Некорректная видимость параметра · {key}")
            if spec.get("hidden") is True:
                continue
            parse_parameter(spec, spec.get("default"))
        return replace(self, operations=tuple(self.operations), firmware=tuple(self.firmware))

    def arguments(self, provided, firmware=""):
        visible = self.visible_parameters(firmware)
        if set(provided) - visible.keys():
            raise ValueError("Получен неизвестный или скрытый параметр адаптера")
        return {key: parse_parameter(spec, provided.get(key, spec.get("default"))) for key, spec in visible.items()}


def parse_parameter(spec, value):
    kind = spec.get("type")
    if kind == "text" and isinstance(value, str) and len(value) <= 500:
        converted = value
    elif kind == "number" and type(value) in (float, int, str):
        converted = float(value)
        lower, upper = spec.get("min", -float("inf")), spec.get("max", float("inf"))
        if (type(lower) not in (int, float) or type(upper) not in (int, float) or not isfinite(converted)
                or not lower <= converted <= upper):
            raise ValueError("Число выходит за границы параметра адаптера")
    elif kind == "choice" and isinstance(spec.get("choices"), list) and value in spec["choices"]:
        converted = value
    else:
        raise ValueError("Тип или значение параметра адаптера не поддерживается")
    return converted


class AdapterRegistry:
    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        if not self.path.exists():
            return {}
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        result = {}
        for item in raw["items"]:
            adapter = Adapter(**item).validate()
            if adapter.id in result:
                raise ValueError(f"Повторяющийся ID в реестре · {adapter.id}")
            result[adapter.id] = adapter
        return result

    def register(self, manifest):
        manifest = Path(manifest).resolve()
        raw = json.loads(manifest.read_text(encoding="utf-8-sig"))
        adapter = Adapter(**raw).validate()
        entry = (manifest.parent / adapter.entry).resolve()
        if not entry.is_relative_to(manifest.parent) or not entry.is_file():
            raise ValueError("Python-файл должен находиться рядом с манифестом адаптера")
        adapter = replace(adapter, entry=str(entry), digest=file_digest(entry), manifest=str(manifest))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with resource_lease(str(self.path.resolve()), "Регистрация адаптера"):
            loaded = self.load()
            if adapter.id in loaded:
                raise ValueError(f"Адаптер уже зарегистрирован · {adapter.id}")
            atomic_json(self.path, {"items": [asdict(item) for item in (*loaded.values(), adapter)]})
        return adapter


def save_failure(directory, adapter, operation, error):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().isoformat()
    atomic_json(directory / f"{adapter.id}.json", {"time": stamp, "adapter": adapter.id, "api": adapter.api,
                                                   "operation": operation, "code": error.code, "detail": str(error)})


def operate(adapter, operation, provided, timeout=15, *, firmware="", cancel=None, diagnostics=None):
    if operation not in adapter.commands:
        raise ValueError("Команда адаптера не поддерживается")
    if type(timeout) not in (int, float) or not isfinite(timeout) or timeout <= 0:
        raise ValueError("Тайм-аут адаптера должен быть положительным")
    args = adapter.arguments(provided, firmware) if operation in {"acquire", "configure"} else {}
    if file_digest(Path(adapter.entry)) != adapter.digest:
        raise ValueError("Файл адаптера изменился после регистрации")
    cancel = cancel if cancel is not None else Event()
    try:
        return run_worker(adapter, operation, args, firmware, timeout, cancel)
    except AdapterFailure as error:
        if diagnostics is not None and error.code != "cancelled":
            try:
                save_failure(diagnostics, adapter, operation, error)
            except OSError as report_error:
                raise AdapterFailure(error.code, f"{error}\nОшибка записи отчёта · {report_error}") from error
        raise


def run_worker(adapter, operation, args, firmware, timeout, cancel):
    with TemporaryDirectory(prefix="rfe-adapter-") as directory:
        folder = Path(directory)
        request, response = folder / "request.json", folder / "response.json"
        atomic_json(request, {"api": adapter.api, "entry": adapter.entry, "operation": operation, "args": args,
                              "firmware": firmware})
        worker = Path(__file__).with_name("adapter_worker.py")
        if cancel.is_set():
            raise AdapterFailure("cancelled", "Операция адаптера отменена")
        with subprocess.Popen([sys.executable, "-I", "-B", str(worker), str(request), str(response)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              cwd=folder, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            deadline = monotonic() + timeout
            while process.poll() is None:
                remaining = deadline - monotonic()
                if cancel.wait(max(0, min(remaining, 0.05))):
                    process.kill()
                    raise AdapterFailure("cancelled", "Операция адаптера отменена")
                if remaining <= 0:
                    process.kill()
                    raise AdapterFailure("timeout", f"{adapter.id} · адаптер завершён по тайм-ауту {timeout:g} с")
        if process.returncode or not response.is_file() or response.stat().st_size > MAX_REPLY:
            raise AdapterFailure("worker_exit", f"{adapter.id} · отсутствует корректный ответ ({process.returncode})")
        try:
            reply = json.loads(response.read_text(encoding="utf-8"))
            if isinstance(reply, dict) and reply.get("ok") is False and isinstance(reply.get("error"), str):
                raise AdapterFailure("adapter_error", f"{adapter.id} · {reply['error']}")
            if isinstance(reply, dict) and reply.get("ok") is True and isinstance(reply.get("result"), dict):
                return reply["result"]
        except (ValueError, UnicodeError) as error:
            raise AdapterFailure("invalid_reply", f"{adapter.id} · повреждённый ответ") from error
        raise AdapterFailure("invalid_reply", f"{adapter.id} · неизвестная структура ответа")
