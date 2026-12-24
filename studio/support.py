from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import platform
import re
import sys
from threading import Lock
import traceback
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from .datasets import atomic_json


ROOT = Path(__file__).resolve().parents[1]
SOCIAL_FIELDS = {"operator", "author", "notes", "manual_notes", "sample", "alias", "material",
                 "serial", "serial_number", "identity", "address", "stack", "label", "detail", "args",
                 "target", "variables", "query", "value", "values", "recipe", "path", "directory",
                 "stable_id", "device", "instance_id", "container", "endpoint", "location", "associated_com",
                 "serial_profile", "source", "message", "observed_name", "operator_basis"}


def anonymize(value, omitted=SOCIAL_FIELDS):
    if isinstance(value, dict):
        return {key: ("[скрыто]" if key.casefold() in omitted else anonymize(item, omitted))
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [anonymize(row, omitted) for row in value]
    return value


def timestamp():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class FirmwareStatus:
    model: str
    revision: str
    status: str
    profile: str


def firmware_status(device):
    text = device.identity
    fields = [part.strip() for part in text.split(",")]
    kinds = {"gw": ("LCR-76100", "E8.12", "Типизированные пары, встроенная OPEN/SHORT, программная LOAD по эталону"),
             "rigol": ("DS1202Z-E", "", "DS1000Z-E. Проверяйте доступность RAW и длину записи"),
             "owon": ("ODP3063", "", "Трёхканальный профиль. Уставки меняются в независимом режиме"),
             "e7": ("E728", "", "Проверка имени и чтение двоичного кадра"),
             "s100": ("S-100", "", "CCD SDK и локальная калибровка")}
    model, checked, profile = kinds.get(device.kind, (device.kind, "", "Профиль отсутствует"))
    explicit = re.search(r"\b(?:REV\.?\s*|FV:\s*)([\w.]+)", text, re.I)
    revision = explicit[1] if explicit else fields[-1] if len(fields) >= 4 and re.fullmatch(
        r"[Vv]?\d+(?:\.\d+)+(?:\.[A-Za-z]+\d+)?", fields[-1]) else ""
    state = ("confirmed" if checked and checked.casefold() == revision.casefold()
             else "unverified" if revision else "revision_missing")
    return FirmwareStatus(model, revision, state, profile)


def environment(visa_backend="auto"):
    import struct
    from pyvisa.ctwrapper.highlevel import IVIVisaLibrary

    packages = {}
    for package in ("PySide6", "numpy", "pyqtgraph", "pyserial", "PyVISA", "PyVISA-py", "openpyxl", "pyarrow"):
        try:
            packages[package] = version(package)
        except PackageNotFoundError:
            packages[package] = None
    try:
        visa = [str(path) for path in IVIVisaLibrary.get_library_paths()]
    except Exception as error:
        visa = f"{type(error).__name__} · {error}"
    sdk = ROOT / "OLD"
    return {"schema": 1, "time": timestamp(), "os": platform.platform(), "python": platform.python_version(),
            "python_bits": struct.calcsize("P") * 8, "packages": packages, "visa": visa, "visa_requested": visa_backend,
            "sdk_dll": [path.name for path in sdk.rglob("*.dll") if "ccd" in path.name.casefold()]}


class ExchangeTrace:
    def __init__(self, path, limit=2 * 1024 * 1024):
        self.path = Path(path)
        self.limit = limit
        self.lock = Lock()

    def write(self, entry):
        data = (json.dumps({"time": timestamp(), **entry}, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            with self.lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                if self.path.is_file() and self.path.stat().st_size + len(data) > self.limit:
                    saved = self.path.with_suffix(".previous.jsonl")
                    self.path.replace(saved)
                with self.path.open("ab") as stream:
                    stream.write(data)
        except OSError:
            return


def trace_frame(action, args, reply, status):
    request = args[0] if args else None
    if isinstance(request, str):
        match = re.match(r"[A-Za-z:*]+[A-Za-z0-9_:*?]*", request)
        command = match[0] if match else "[скрыто]"
    elif isinstance(request, (bytes, bytearray)):
        command = f"двоичный запрос, {len(request)} байт"
    else:
        command = action
    length = len(reply) if isinstance(reply, (str, bytes, bytearray)) else None
    return {"operation": action, "direction": "tx+rx" if action == "query" else
            "tx" if action == "write" else "rx", "command": command, "response_size": length, "status": status}


def save_crash(directory, error, last_step=None):
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    frames = traceback.extract_tb(error.__traceback__)
    origin = [f"{Path(item.filename).name}:{item.name}:{item.lineno}" for item in frames[-8:]]
    document = {"version": sys.version.split()[0], "time": timestamp(), "exception": type(error).__name__,
                "detail": str(error), "last_step": last_step, "origin": origin}
    path = target / f"crash-{uuid4().hex}.json"
    atomic_json(path, document)


def crash_groups(directory):
    counts = Counter()
    for path in Path(directory).glob("crash-*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            counts[(data["exception"], tuple(data["origin"]))] += 1
        except (ValueError, KeyError, OSError):
            continue
    return [{"exception": key[0], "origin": key[1], "count": count} for key, count in counts.most_common()]


def support_bundle(output, note, sources, max_bytes=8 * 1024 * 1024):
    if max_bytes <= 0 or len(note) > 4000:
        raise ValueError("Укажите краткое описание до 4000 символов и размер больше нуля")
    files = []
    skipped = []
    used = 0
    for index, source in enumerate(map(Path, sources), 1):
        if source.suffix not in {".json", ".jsonl"} or source.stat().st_size > max_bytes - used:
            skipped.append(source.name)
            continue
        try:
            with source.open(encoding="utf-8-sig") as file:
                records = (anonymize(json.loads(line)) for line in file) if source.suffix == ".jsonl" else (
                    anonymize(json.load(file)),)
                data = "\n".join(json.dumps(item, ensure_ascii=False) for item in records).encode("utf-8")
        except (ValueError, UnicodeError):
            skipped.append(source.name)
            continue
        if len(data) > max_bytes - used:
            skipped.append(source.name)
            continue
        name = f"diagnostic-{index}{source.suffix}"
        files.append((name, data))
        used += len(data)
    output = Path(output)
    temporary = output.with_name(f".{output.name}.{uuid4().hex}")
    try:
        with ZipFile(temporary, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("contents.json", json.dumps({"schema": 1, "description": note,
                             "files": [name for name, _ in files], "skipped": skipped}, ensure_ascii=False))
            for name, data in files:
                archive.writestr(name, data)
        if temporary.stat().st_size > max_bytes:
            raise ValueError("Пакет превышает ограничение объёма")
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return output, [name for name, _ in files], skipped
