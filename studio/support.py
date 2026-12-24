from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import platform
import re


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
