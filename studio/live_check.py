from dataclasses import asdict, dataclass
import json
from pathlib import Path

from .experiment import timestamp
from .instruments import gw_action, owon_measurements, reading, rigol_action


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


def verify_live(instruments, inventory):
    checks = []
    for kind, name in TARGETS.items():
        devices = [item for item in inventory.ready if item.kind == kind and item.transport != "demo"]
        if not devices:
            found = [item for item in inventory.usb if item.kind == kind]
            detail = " · ".join(item.status for item in found) or "Рабочий интерфейс не обнаружен"
            checks.append(Check(name, "", "", "unavailable", {}, {}, detail))
        for device in devices:
            try:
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
            except Exception as error:
                checks.append(Check(name, device.address, device.identity, "error", {}, {}, str(error)))
    return checks


def save_checks(path, inventory, checks):
    data = {"captured_at": timestamp(), "inventory": asdict(inventory), "checks": [asdict(check) for check in checks]}
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
