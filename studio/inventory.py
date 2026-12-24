from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from serial.tools import list_ports

from .experiment import timestamp
from .model import Device


ROOT = Path(__file__).resolve().parents[1]
USB_ID = re.compile(r"^USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})([^\\]*)\\([^\\]+)$", re.I)
RIGOL_MODEL = re.compile(r"\bDS1202(?:Z-E|CA)\b", re.I)

HINTS = {
    "owon": "Для USB Device установите совместимый USBTMC-драйвер и VISA. Подключение по LAN можно указать вручную.",
    "gw": "Для этого USB-интерфейса нужен драйвер виртуального COM-порта, соответствующий прибору. Если на приборе доступен RS‑232, можно использовать этот интерфейс.",
    "rigol": "На осциллографе выберите Utility → IO Setting → USB Device → Computer. Для USBTMC нужен совместимый драйвер и VISA.",
    "s100": "Проверьте драйвер Ormins/Cypress и ответ камеры через CCD SDK.",
    "e7": "Проверьте драйвер CP210x и появление виртуального COM-порта.",
}


@dataclass(frozen=True)
class UsbInstrument:
    kind: str
    expected_model: str
    observed_name: str
    evidence: str
    confidence: str
    instance_id: str
    vendor_id: str
    product_id: str
    serial: str
    container: str
    problem: int | None
    device_class: str
    service: str
    driver_inf: str
    location: tuple
    state: str
    hint: str
    endpoint: str = ""
    alias: str = ""
    operator_model: str = ""
    operator_basis: str = ""
    model_conflict: bool = False
    associated_com: str = ""

    @property
    def key(self):
        serial_or_port = self.serial or self.container or self.instance_id
        return f"usb:{self.kind}:{self.vendor_id}:{serial_or_port.casefold()}"

    @property
    def model(self):
        if self.confidence in {"model", "protocol"}:
            return self.expected_model
        return self.operator_model or self.observed_name

    @property
    def status(self):
        return {
            "ready": "Протокол подтверждён",
            "driver_missing": "Драйвер отсутствует · код 28",
            "windows_problem": f"Проблема Windows · код {self.problem}" if self.problem else "Проблема Windows",
            "mtp": "USB подключён в режиме MTP",
            "ccd_boot": "Загрузочный интерфейс Cypress · камера не готова к чтению",
            "visible": "USB виден · протокол не подтверждён",
        }[self.state]


@dataclass
class Inventory:
    captured_at: str
    usb: list[UsbInstrument]
    ready: list[Device]
    notes: list[str]

    def save(self, path):
        data = {"version": 1, **asdict(self)}
        Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def lines(self):
        devices = [
            f"{item.alias + ' · ' if item.alias else ''}{item.model} · {item.status}"
            + (f" · по списку: {item.expected_model}" if item.confidence == "family" and not item.operator_model else "")
            + (" · модель указана оператором" if item.confidence == "family" and item.operator_model else "")
            + (f" · № {item.serial}" if item.serial else "")
            for item in self.usb
        ]
        endpoints = [
            f"{device.label} · IDN {device.id_milliseconds:g} мс / {device.id_bytes} байт"
            if device.id_milliseconds is not None else device.label
            for device in self.ready
        ]
        return devices + endpoints + self.notes


def windows_rows():
    if os.name != "nt":
        return [], None
    shell = shutil.which("pwsh") or Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        command = [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(ROOT / "inventory_usb.ps1")]
        finished = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace",
                                  timeout=25, creationflags=subprocess.CREATE_NO_WINDOW)
        if finished.returncode:
            return [], f"Windows PnP · {finished.stderr.strip() or 'опрос не выполнен'}"
        rows = json.loads(finished.stdout.strip().lstrip("\ufeff"))
        if not isinstance(rows, list):
            raise ValueError("ожидался список USB-устройств")
        return rows, None
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return [], f"Windows PnP · {error}"


def classify(vendor, product, description):
    family = description.upper()
    if vendor == "5345" and re.search(r"\b(?:ODP|OPD)3063\b", family):
        return "owon", "OWON ODP3063", "USB-описание ODP3063", "model"
    if vendor == "2184" and (product == "005F" or "LCR" in family):
        exact = bool(re.search(r"LCR[- ]?76100\b", family))
        return "gw", "GW Instek LCR-76100", "USB-интерфейс GW Instek семейства LCR", "model" if exact else "family"
    if vendor == "1AB1" and (RIGOL_MODEL.search(description) or product in {"04CE", "8805"} or "DS1000Z" in family):
        exact = RIGOL_MODEL.search(description)
        model = f"Rigol {exact[0].upper()}" if exact else "Rigol DS1202Z-E"
        return "rigol", model, "USB-интерфейс осциллографа Rigol", "model" if exact else "family"
    if vendor in {"0547", "04B4"} and product in {"1002", "5192"}:
        return "s100", "S-100", "USB-интерфейс Ormins CCD из пакета S-100", "family"
    if (vendor, product) == ("0547", "2131") and "EEPROM MISSING" in family:
        return "s100", "Cypress EZ-USB", "Загрузочный интерфейс из списка драйверов CCD SDK", "family"
    if vendor == "10C4" and re.search(r"[EЕ]7[- ]?28\b", family):
        return "e7", "Е7-28", "Имя Е7-28 в описании USB-устройства", "model"
    return None


def parse_usb(row):
    instance = row.get("instance_id") or ""
    match = USB_ID.fullmatch(instance)
    if match is None:
        return None
    vendor, product, interface, instance_suffix = match.groups()
    vendor, product = vendor.upper(), product.upper()
    display = row.get("reported_name") or row.get("friendly_name") or f"USB {vendor}:{product}"
    classification = classify(vendor, product, display)
    if not classification:
        return None
    kind, model, evidence, confidence = classification
    if confidence == "family" and kind in {"gw", "rigol"}:
        display = f"{'GW Instek' if kind == 'gw' else 'Rigol'} · {display}"
    serial = instance_suffix if "&" not in instance_suffix and not interface else ""
    problem = row.get("problem")
    start_state = "visible"
    if problem == 28:
        start_state = "driver_missing"
    elif problem or row.get("os_status") == "Error":
        start_state = "windows_problem"
    elif kind == "rigol" and (row.get("device_class") == "WPD" or row.get("service", "") == "WUDFWpdMtp"):
        start_state = "mtp"
    elif kind == "s100" and (vendor, product) == ("0547", "2131"):
        start_state = "ccd_boot"
    location = row.get("location") or ()
    if isinstance(location, str):
        location = (location,)
    return UsbInstrument(kind, model, display, evidence, confidence, instance, vendor, product, serial,
                         row.get("container") or "", problem, row.get("device_class") or "",
                         row.get("service") or "", row.get("driver_inf") or "", tuple(location),
                         start_state, HINTS[kind], associated_com=row.get("associated_com") or "")


def group_usb(rows):
    groups = {}
    for row in rows:
        item = parse_usb(row)
        if item is None:
            continue
        key = item.kind, item.container or item.instance_id.casefold()
        groups.setdefault(key, []).append(item)
    result = []
    for interfaces in groups.values():
        best = max(interfaces, key=lambda item: (item.confidence == "model", bool(item.serial), item.state != "visible"))
        result.append(best)
    return sorted(result, key=lambda item: (item.kind, item.instance_id))


def correlate(usb, devices, ports):
    confirmed = []
    counts = Counter(item.key for item in usb)
    for item in usb:
        matches = []
        if item.serial and counts[item.key] == 1:
            folded = item.serial.casefold()
            for device in devices:
                if device.kind != item.kind:
                    continue
                port = ports.get(device.address.upper())
                port_match = (
                    bool(item.associated_com) and device.address.upper() == item.associated_com.upper()
                ) or (
                    port is not None and (port.serial_number or "").casefold() == folded
                    and port.vid == int(item.vendor_id, 16) and port.pid == int(item.product_id, 16)
                )
                if port is not None and port.vid is not None and port.pid is not None and not port_match:
                    continue
                identity_tokens = re.findall(r"[A-Za-z0-9_-]+", f"{device.address} {device.identity}")
                if port_match or folded in {token.casefold() for token in identity_tokens}:
                    matches.append(device)
        if len(matches) == 1 and item.state != "ccd_boot":
            device = matches[0]
            verified = device.identity.split(",")[1].strip() if "," in device.identity and item.kind in {"rigol", "owon"} else device.identity
            item = replace(item, state="ready", confidence="protocol", expected_model=verified,
                           endpoint=device.address, evidence=f"{item.evidence} + ответ прибора")
        confirmed.append(item)
    return confirmed


def scan_inventory(instruments, manual=()):
    with ThreadPoolExecutor(max_workers=1) as tasks:
        system = tasks.submit(windows_rows)
        devices, notes = instruments.discover(manual)
        raw, issue = system.result()
    ports = {port.device.upper(): port for port in list_ports.comports()}
    return Inventory(timestamp(), correlate(group_usb(raw), devices, ports), devices,
                     ([issue] if issue else []) + notes)


def targeted_scan(instruments, current, key):
    from .instruments import probe_serial, probe_visa

    raw, issue = windows_rows()
    if issue:
        return replace(current, notes=[issue, *current.notes])
    target = next(item for item in current.usb if item.key == key)
    remaining = [row for row in current.usb if row.key != key]
    ready = [device for device in current.ready if device.address != target.endpoint]
    matches = [item for item in group_usb(raw) if item.key == key]
    notes = []
    if len(matches) > 1:
        return replace(current, notes=["USB · обнаружены совпадающие экземпляры, сверка отменена", *current.notes])
    if matches:
        observed = matches[0]
        found = []
        ports = {port.device.upper(): port for port in list_ports.comports()}
        if observed.state == "visible" and observed.serial:
            for address, port in ports.items():
                if (address == observed.associated_com.upper() or
                        ((port.serial_number or "").casefold() == observed.serial.casefold()
                         and port.vid == int(observed.vendor_id, 16) and port.pid == int(observed.product_id, 16))):
                    profile = instruments.serial_profiles.get(address)
                    rates = (profile.baud,) if profile else (9600, 115200, 38400, 57600, 1200, 19200)
                    device, note = probe_serial(address, rates, profile)
                    if device:
                        found.append(device)
                    if note:
                        notes.append(note)
            if observed.kind == "s100":
                try:
                    found.extend(device for device in instruments.discover_spectrum()
                                 if device.address.partition("::")[2].casefold() == observed.serial.casefold())
                except (OSError, RuntimeError) as error:
                    notes.append(f"S-100 · {error}")
            elif observed.kind in {"rigol", "owon"}:
                try:
                    manager = instruments.manager()
                    for address in manager.list_resources():
                        fields = address.split("::")
                        if (fields[0].upper().startswith("USB") and len(fields) >= 5
                                and int(fields[1], 0) == int(observed.vendor_id, 16)
                                and fields[3].casefold() == observed.serial.casefold()):
                            device, note = probe_visa(manager, address)
                            if device:
                                found.append(device)
                            if note:
                                notes.append(note)
                except (OSError, ValueError) as error:
                    notes.append(f"VISA · {error}")
        reconciled = correlate([observed], found, ports)[0]
        remaining.append(reconciled)
        if reconciled.endpoint:
            ready.extend(device for device in found if device.address == reconciled.endpoint)
    else:
        notes.append(f"USB · {target.model} отключён")
    inherited = [note for note in current.notes if not note.startswith("Windows PnP ·")]
    return Inventory(timestamp(), sorted(remaining, key=lambda row: (row.kind, row.instance_id)), ready,
                     list(dict.fromkeys(notes + inherited)))
