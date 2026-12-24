from dataclasses import dataclass
from datetime import datetime
import re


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
