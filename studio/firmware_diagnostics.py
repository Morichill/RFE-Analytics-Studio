from dataclasses import asdict, dataclass
import re

from .gw_lcr import GW_PROFILE, profile_for
from .model import NAMES
from .scope_tools import scope_model
from .scpi_profiles import scpi_profile
from .support import timestamp


REVISION = r"[A-Z]?\d+(?:\.\d+)+(?:\.[A-Z]+\d+)?"
MODELS = {"gw": GW_PROFILE, "rigol": "DS1202Z-E", "owon": "ODP3063", "e7": "Е7-28", "s100": "S-100"}
WARNINGS = {
    "revision_missing": "Прибор не сообщил версию прошивки.",
    "unverified": "Для этой версии прошивки нет подтверждённого профиля.",
    "unsupported_model": "Для этой модели нет профиля совместимости.",
    "virtual": "Виртуальный прибор. Аппаратная совместимость не проверялась.",
}
# These exact revisions have readback evidence in verification/compatibility-roadmap.json.
PROFILES = {
    ("LCR-76100", "E8.12"): ("gw-e812", (
        "Типизированные пары доступны до 100 кГц.",
        "LOAD в Studio требует физический эталон, OPEN и SHORT.",
    )),
    ("DS1202Z-E", "00.06.03.SP2"): ("rigol-z-e-sp2", (
        "Чтение RAW требует остановленного кадра.",
        "Доступная длина записи зависит от настройки осциллографа.",
    )),
    ("ODP3063", "V3.9.0"): ("owon-3063-v390", (
        "Уставки меняются в независимом режиме.",
        "Подтверждены идентификация и чтение показаний.",
    )),
}


@dataclass(frozen=True)
class FirmwareStatus:
    model: str
    revision: str
    status: str
    profile: str | None
    limits: tuple[str, ...] = ()
    warning: str = ""


def identify_revision(parts):
    for field in parts:
        explicit = re.fullmatch(rf"(?:REV\.?\s+|FV:\s*)({REVISION})", field, re.I)
        if explicit:
            return explicit[1]
    return parts[-1] if len(parts) >= 4 and re.fullmatch(REVISION, parts[-1], re.I) else ""


def identify_model(kind, identity, parts):
    if kind == "rigol":
        try:
            return scope_model(identity)
        except ValueError:
            return None
    if kind == "gw":
        return GW_PROFILE if GW_PROFILE in parts else None
    if kind == "owon":
        return MODELS[kind] if {"ODP3063", "OPD3063"}.intersection(parts) else None
    if kind not in MODELS:
        profile = scpi_profile(identity)
        return profile.model if profile and kind != "scpi" else None
    return MODELS.get(kind)


def firmware_status(device):
    if device.transport == "demo":
        return FirmwareStatus(MODELS.get(device.kind, "—"), "", "virtual", f"simulator-{device.kind}",
                              warning=WARNINGS["virtual"])
    parts = [part.strip().upper() for part in device.identity.split(",")]
    model = identify_model(device.kind, device.identity, parts)
    revision = identify_revision(parts)
    matched = PROFILES.get((model, revision))
    if matched and model == GW_PROFILE:
        try:
            profile_for(device.identity)
        except ValueError:
            matched = None
    if matched:
        profile, limits = matched
        return FirmwareStatus(model, revision, "confirmed", profile, limits)
    status = "unsupported_model" if model is None else "unverified" if revision else "revision_missing"
    return FirmwareStatus(model or NAMES.get(device.kind, "—"), revision, status, None, warning=WARNINGS[status])


def firmware_report(devices):
    return {"schema": 1, "time": timestamp(), "devices": [
        {"position": index, **asdict(firmware_status(device))}
        for index, device in enumerate(devices, 1)
    ]}
