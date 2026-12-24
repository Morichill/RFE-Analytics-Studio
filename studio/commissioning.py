from dataclasses import asdict, dataclass
from datetime import datetime
import json
from pathlib import Path
import platform
import re

from .datasets import atomic_json, file_digest
from .experiment import Recipe
from .model import Device, NAMES
from .projects import migration
from .results import describe_run, index_run
from .firmware_diagnostics import firmware_status


ROOT = Path(__file__).resolve().parents[1]
CRITICAL = ("owon", "gw", "rigol")
DEVICE_KINDS = tuple(key for key in NAMES if key != "wait")


@dataclass(frozen=True)
class Qualification:
    kind: str
    identity: str
    firmware: str
    operating_system: str
    driver: str
    scenarios: tuple
    status: str
    evidence: str = ""


def build_registry(evidence, devices=(), operating_system=None):
    evidence = Path(evidence)
    data = json.loads(evidence.read_text(encoding="utf-8-sig"))
    inventory = data["inventory"]
    checks = data["checks"]
    system = operating_system or platform.platform()
    physical = {row["kind"]: row for row in inventory["usb"] if row["state"] == "ready"}
    recent = set() if not devices else {device.identity for device in devices if device.transport != "demo"}
    rows = []
    for kind in DEVICE_KINDS:
        devices_found = [row for row in inventory["ready"] if row["kind"] == kind]
        if not devices_found:
            rows.append(Qualification(kind, NAMES[kind], "", system, "", (), "unavailable"))
        for item in devices_found:
            identity = item["identity"]
            status = firmware_status(Device(kind, item["address"], identity, item["transport"]))
            check = next((row for row in checks if row["identity"] == identity), {})
            tests = ("идентификация", "ответ на измерительный запрос") if check.get("status") == "read" else (
                "идентификация",)
            rows.append(Qualification(kind, identity, status.revision, system, physical.get(kind, {}).get("driver_inf", ""),
                        tests, "history" if recent and identity not in recent else check.get("status", "identified"),
                        evidence.name))
    return {"schema": 1, "captured_at": data.get("captured_at"), "evidence_sha256": file_digest(evidence),
            "devices": [asdict(item) for item in rows]}


def migration_trial(project=None, plans=(), archives=()):
    findings = []
    if project:
        try:
            _, changes = migration(project)
            findings.extend({"kind": "project", "path": str(project), "status": "migration", "message": item}
                            for item in changes)
        except (OSError, ValueError) as error:
            findings.append({"kind": "project", "path": str(project), "status": "blocked", "message": str(error)})
    for file in map(Path, plans):
        try:
            raw = json.loads(file.read_text(encoding="utf-8-sig"))
            missing = sorted({item["kind"] for item in raw.get("steps", ()) if item["kind"] not in NAMES})
            if missing:
                raise ValueError(f"Нет поддерживаемого адаптера · {', '.join(missing)}")
            recipe = Recipe.load(file)
            findings.append({"kind": "plan", "path": str(file), "status": "compatible", "name": recipe.name,
                             "digest": file_digest(file), "steps": len(recipe.steps)})
        except (OSError, ValueError, TypeError, KeyError) as error:
            findings.append({"kind": "plan", "path": str(file), "status": "blocked", "message": str(error)})
    for folder in map(Path, archives):
        try:
            run = describe_run(folder)
            series = index_run(run.directory)
            findings.append({"kind": "run", "path": str(folder), "status": "compatible", "series": len(series),
                             "digest": file_digest(folder / "results.csv")})
        except (OSError, ValueError, TypeError, KeyError) as error:
            findings.append({"kind": "run", "path": str(folder), "status": "blocked", "message": str(error)})
    return {"schema": 1, "created": datetime.now().isoformat(), "findings": findings,
            "blocked": sum(item["status"] == "blocked" for item in findings)}


def roadmap_status(path):
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        match = re.match(r"\| (\d{4})–(\d{4}) \| ([^|]+) \| ([^|]+) \|", line)
        if match:
            start, end, status, note = match.groups()
            rows.append({"first": int(start), "last": int(end), "status": status.strip(), "note": note.strip()})
    return rows


def readiness(roadmap, registry, devices, required=CRITICAL):
    rows = roadmap_status(roadmap)
    qualified = {(row["kind"], row["identity"]) for row in registry.get("devices", []) if row["status"] == "read"}
    connected = {(device.kind, device.identity) for device in devices if device.transport != "demo"}
    failed = sorted(kind for kind in required if not any(item[0] == kind for item in qualified & connected))
    open_items = [row for row in rows if row["status"] != "Реализованы"]
    state = "critical_unavailable" if failed else "pilot" if open_items else "ready"
    return {"schema": 1, "created": datetime.now().isoformat(), "status": state,
            "unavailable": [NAMES[kind] for kind in failed], "roadmap": rows,
            "limitations": open_items, "qualification": registry.get("captured_at")}


def save_readiness(path, data):
    atomic_json(Path(path), data)
