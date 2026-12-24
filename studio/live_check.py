from dataclasses import asdict, dataclass
import json
from pathlib import Path
import platform
from threading import Event

from .experiment import timestamp
from .instruments import gw_action, owon_measurements, reading, rigol_action
from .model import ACTIONS, Cancelled, NAMES, pause
from .scpi_profiles import KINDS as SCPI_KINDS


TARGETS = {"owon": "OWON ODP3063", "gw": "GW Instek LCR", "rigol": "Rigol DS1202"}
LCR_UNITS = {"CS": "Ф", "CP": "Ф", "LS": "Гн", "LP": "Гн", "RS": "Ом", "RP": "Ом",
             "R": "Ом", "X": "Ом", "Z": "Ом", "DCR": "Ом", "THR": "рад", "THD": "°"}


@dataclass(frozen=True)
class Check:
    instrument: str
    address: str
    identity: str
    status: str
    readings: dict
    units: dict
    detail: str = ""
    scenario: str = "read"


def owon_readings(scpi):
    values, units = {}, {}
    for channel, (voltage, current, enabled) in enumerate(owon_measurements(scpi), 1):
        prefix = f"CH{channel}"
        values.update({f"{prefix} U": voltage, f"{prefix} I": current,
                       f"{prefix}": "ВКЛ" if enabled else "ВЫКЛ"})
        units.update({f"{prefix} U": "В", f"{prefix} I": "А"})
    return values, units


def gw_readings(scpi):
    mode = scpi.query("FUNC?").strip()
    frequency = reading(scpi.query("FREQ?"))
    result = gw_action(scpi, "measure", {}, None)
    values = {"Режим": mode, "Частота теста": frequency}
    units = {"Частота теста": "Гц"}
    for index, parameter in enumerate(mode.split("-")[:2], 1):
        key = f"Параметр {index}"
        if key in result.values:
            values[parameter] = result.values[key]
            if parameter.upper() in LCR_UNITS:
                units[parameter] = LCR_UNITS[parameter.upper()]
    values["Ответ"] = result.values["Ответ"]
    measured = any(type(value) in (float, int) for key, value in values.items() if key != "Частота теста")
    return values, units, measured


def verify_live(instruments, inventory, *, cancel=None, include_sensors=False):
    cancel = cancel if cancel is not None else Event()
    checks = []
    extended = ("e7", "s100", *SCPI_KINDS)
    targets = {**TARGETS, **{kind: NAMES[kind] for kind in extended}} if include_sensors else TARGETS
    for kind, name in targets.items():
        pause(cancel)
        devices = [item for item in inventory.ready if item.kind == kind and item.transport != "demo"]
        if not devices:
            found = [item for item in inventory.usb if item.kind == kind]
            detail = " · ".join(item.status for item in found) or "Рабочий интерфейс не обнаружен"
            checks.append(Check(name, "", "", "unavailable", {}, {}, detail))
        for device in devices:
            pause(cancel)
            try:
                if kind in extended:
                    action, options = {"s100": ("capture", {"x_axis": "канал"}), "e7": ("measure", {"frequency": 0}),
                                       "dmm": ("fetch", {}), "scpi": ("profile", {})}.get(kind, ("measure", {}))
                    args = ACTIONS[kind][action].parse(options)
                    results = instruments.execute(device, action, args, cancel)
                    try:
                        result = next(results)
                    finally:
                        results.close()
                    reading_key = {"e7": "|Z|", "dmm": "Отсчёт", "scope": "Vpp", "supply": "U", "generator": "f"}
                    sensor_ok = bool(result.x) if kind == "s100" else type(result.values.get(reading_key.get(kind))) in (
                        float, int
                    )
                    status = "identified" if kind == "scpi" else "read" if sensor_ok else "invalid_measurement"
                    checks.append(Check(name, device.address, device.identity,
                                        status, result.values, result.units,
                                        "Кадр или отсчёт отсутствует" if status == "invalid_measurement" else "",
                                        scenario="capture" if kind == "s100" else "read"))
                    continue
                with instruments.scpi(device) as scpi:
                    reply = scpi.query(device.id_query).strip()
                    if reply != device.identity:
                        raise RuntimeError(f"Идентификатор изменился · {reply}")
                    if kind == "owon":
                        values, units = owon_readings(scpi)
                        measured = True
                    elif kind == "gw":
                        values, units, measured = gw_readings(scpi)
                    else:
                        values, units = {}, {}
                        for channel in (1, 2):
                            result = rigol_action(scpi, device.identity, "measure", {"channel": channel})
                            values.update({f"CH{channel} {key}": value for key, value in result.values.items()})
                            units.update({f"CH{channel} {key}": value for key, value in result.units.items()})
                        measured = any(type(value) in (int, float) for value in values.values())
                status = "read" if measured else "invalid_measurement"
                detail = "" if measured else "Прибор ответил без действительного показания"
                if measured and kind == "gw":
                    flags = [field.strip() for field in values["Ответ"].split(",")[2:]]
                    rejected = [item for item in flags if item.upper() in {"OUT", "NG", "OVER", "FAIL"}]
                    if rejected:
                        detail = "Получен числовой ответ с флагами прибора · " + ", ".join(rejected)
                checks.append(Check(name, device.address, device.identity, status, values, units, detail))
            except Cancelled:
                raise
            except Exception as error:
                checks.append(Check(name, device.address, device.identity, "error", {}, {}, str(error)))
    return checks


def save_checks(path, inventory, checks):
    data = qualification_evidence(inventory, checks)
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def qualification_evidence(inventory, checks):
    from .releases import VERSION

    return {"captured_at": timestamp(), "operating_system": platform.platform(), "architecture": platform.machine(),
            "studio_version": VERSION, "inventory": asdict(inventory), "checks": [asdict(check) for check in checks]}
