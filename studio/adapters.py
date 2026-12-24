from dataclasses import asdict, dataclass
import json
from math import isfinite
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from .datasets import atomic_json, file_digest
from .resource_lock import resource_lease


API_VERSION = 1
OPERATIONS = ("identify", "acquire")


@dataclass(frozen=True)
class Adapter:
    id: str
    title: str
    entry: str
    permissions: str
    parameters: dict
    firmware_notes: str = ""
    api: int = API_VERSION
    digest: str = ""

    def validate(self):
        if self.api != API_VERSION:
            raise ValueError(f"{self.id} · API {self.api}, поддерживается API {API_VERSION}")
        if not isinstance(self.id, str) or not re.fullmatch(r"[a-z][a-z0-9._-]{1,63}", self.id):
            raise ValueError("ID адаптера должен начинаться с латинской буквы")
        if not all(isinstance(value, str) for value in (self.title, self.permissions, self.entry, self.firmware_notes)):
            raise ValueError("Некорректные метаданные адаптера")
        if not self.title.strip() or not self.permissions.strip() or Path(self.entry).suffix != ".py":
            raise ValueError("Укажите название, разрешения и файл Python")
        if not isinstance(self.parameters, dict) or len(self.parameters) > 40:
            raise ValueError("Ожидается до 40 параметров адаптера")
        for key, spec in self.parameters.items():
            if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", key) or not isinstance(spec, dict):
                raise ValueError(f"Некорректный параметр адаптера · {key}")
            if spec.get("hidden") is True:
                continue
            parse_parameter(spec, spec.get("default"))
        return self

    def arguments(self, provided):
        visible = {key: item for key, item in self.parameters.items() if not item.get("hidden")}
        if set(provided) - visible.keys():
            raise ValueError("Получен неизвестный или скрытый параметр адаптера")
        return {key: parse_parameter(spec, provided.get(key, spec.get("default"))) for key, spec in visible.items()}


def parse_parameter(spec, value):
    kind = spec.get("type")
    if kind == "text" and isinstance(value, str) and len(value) <= 500:
        converted = value
    elif kind == "number" and type(value) in (float, int, str):
        converted = float(value)
        if not isfinite(converted) or not spec.get("min", -float("inf")) <= converted <= spec.get("max", float("inf")):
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
        return {item["id"]: Adapter(**item).validate() for item in raw["items"]}

    def register(self, manifest):
        manifest = Path(manifest).resolve()
        raw = json.loads(manifest.read_text(encoding="utf-8-sig"))
        adapter = Adapter(**raw).validate()
        entry = (manifest.parent / adapter.entry).resolve()
        if not entry.is_relative_to(manifest.parent) or not entry.is_file():
            raise ValueError("Python-файл должен находиться рядом с манифестом адаптера")
        adapter = Adapter(**{**asdict(adapter), "entry": str(entry), "digest": file_digest(entry)})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with resource_lease(str(self.path.resolve()), "Регистрация адаптера"):
            loaded = self.load()
            if adapter.id in loaded:
                raise ValueError(f"Адаптер уже зарегистрирован · {adapter.id}")
            atomic_json(self.path, {"items": [asdict(item) for item in (*loaded.values(), adapter)]})
        return adapter


def operate(adapter, operation, provided, timeout=15):
    if operation not in OPERATIONS:
        raise ValueError("Команда адаптера не поддерживается")
    args = adapter.arguments(provided) if operation == "acquire" else {}
    if file_digest(Path(adapter.entry)) != adapter.digest:
        raise ValueError("Файл адаптера изменился после регистрации")
    with TemporaryDirectory(prefix="rfe-adapter-") as directory:
        folder = Path(directory)
        request, response = folder / "request.json", folder / "response.json"
        atomic_json(request, {"api": API_VERSION, "entry": adapter.entry, "operation": operation, "args": args})
        worker = Path(__file__).with_name("adapter_worker.py")
        try:
            finished = subprocess.run([sys.executable, "-I", str(worker), str(request), str(response)],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      timeout=timeout, check=False, cwd=folder,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as error:
            raise TimeoutError(f"{adapter.id} · адаптер завершён по тайм-ауту {timeout:g} с") from error
        if finished.returncode or not response.is_file() or response.stat().st_size > 8 * 1024 * 1024:
            raise RuntimeError(f"{adapter.id} · процесс адаптера завершился без корректного ответа ({finished.returncode})")
        reply = json.loads(response.read_text(encoding="utf-8"))
    if not reply["ok"]:
        raise RuntimeError(f"{adapter.id} · {reply['error']}")
    return reply["result"]
