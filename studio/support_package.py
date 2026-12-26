from dataclasses import dataclass
import json
from pathlib import Path
import re
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile


SUPPORT_LIMIT = 8 * 1024 * 1024
SUPPORT_LOGS = {
    "environment": "Сведения о среде",
    "last-error": "Последняя ошибка",
    "exchange": "Текущий журнал обмена",
    "exchange.previous": "Предыдущий журнал обмена",
}
SAFE_TOKEN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+:-]{0,95}")
SAFE_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:[+-]\d\d:\d\d|Z)?")
PACKAGES = ("PySide6", "PySide6-Essentials", "numpy", "pyqtgraph", "pyserial", "PyVISA", "PyVISA-py",
            "openpyxl", "pyarrow", "duckdb")


@dataclass(frozen=True)
class SupportRequest:
    description: str
    logs: tuple[str, ...]

    def validate(self):
        if not self.description.strip() or len(self.description) > 4000:
            raise ValueError("Укажите краткое описание до 4000 символов.")
        if len(set(self.logs)) != len(self.logs) or any(key not in SUPPORT_LOGS for key in self.logs):
            raise ValueError("Выберите журналы из списка.")


@dataclass(frozen=True)
class SupportPackage:
    description: str
    files: tuple[tuple[str, bytes], ...]
    skipped: dict[str, str]

    def manifest(self):
        return {"schema": 2, "description": self.description,
                "files": [{"name": name, "bytes": len(data)} for name, data in self.files],
                "skipped": self.skipped}


def safe_text(value, pattern=SAFE_TOKEN):
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def sanitized(log, record):
    if not isinstance(record, dict):
        raise ValueError
    time = safe_text(record.get("time"), SAFE_TIME)
    if log == "environment":
        packages = record.get("packages", {})
        qt, sdk, visa = (record.get(key, {}) for key in ("qt", "sdk", "visa"))
        return {"time": time, "system": safe_text(record.get("system")),
                "architecture": safe_text(record.get("architecture")),
                "runtime_architecture": safe_text(record.get("runtime_architecture")),
                "python": safe_text(record.get("python")),
                "python_bits": record.get("python_bits") if record.get("python_bits") in (32, 64) else None,
                "packages": {key: safe_text(packages.get(key)) for key in PACKAGES},
                "qt": {key: safe_text(qt.get(key)) for key in ("version", "status")},
                "sdk": {key: safe_text(sdk.get(key)) for key in ("version", "status", "architecture")},
                "visa": {key: safe_text(visa.get(key)) for key in ("requested", "native_status", "python_backend")}}
    if log == "last-error":
        return {"time": time, "code": safe_text(record.get("code"))}
    from .protocol_trace import sanitize_trace
    return sanitize_trace(record)


def json_bytes(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def prepare_support(request, state, environment=None, max_bytes=SUPPORT_LIMIT):
    request.validate()
    state = Path(state)
    files = []
    skipped = {}
    remaining = max_bytes - len(json_bytes(request.description)) - 1024
    if remaining < 0:
        raise ValueError("Пакет превышает ограничение объёма")
    for log in request.logs:
        name = f"{log}.jsonl" if log.startswith("exchange") else f"{log}.json"
        try:
            if log == "environment":
                data = json_bytes(sanitized(log, environment()))
            else:
                path = state / ("last-error.json" if log == "last-error" else f"diagnostics/{name}")
                with path.open("rb") as stream:
                    raw = stream.read(remaining + 1)
                if len(raw) > remaining:
                    skipped[log] = "too_large"
                    continue
                text = raw.decode("utf-8-sig")
                if name.endswith(".jsonl"):
                    data = b"".join(json_bytes(sanitized(log, json.loads(line))) + b"\n"
                                    for line in text.splitlines() if line.strip())
                else:
                    data = json_bytes(sanitized(log, json.loads(text)))
        except FileNotFoundError:
            skipped[log] = "missing"
            continue
        except OSError:
            skipped[log] = "unreadable"
            continue
        except (ValueError, AttributeError, RecursionError):
            skipped[log] = "invalid"
            continue
        if not data:
            skipped[log] = "empty"
        elif len(data) > remaining:
            skipped[log] = "too_large"
        else:
            files.append((name, data))
            remaining -= len(data)
    return SupportPackage(request.description, tuple(files), skipped)


def write_support(output, package, max_bytes=SUPPORT_LIMIT):
    output = Path(output)
    temporary = output.with_name(f".{output.name}.{uuid4().hex}")
    try:
        with ZipFile(temporary, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("contents.json", json_bytes(package.manifest()))
            for name, data in package.files:
                archive.writestr(name, data)
        if temporary.stat().st_size > max_bytes:
            raise ValueError("Пакет превышает ограничение объёма")
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return output
