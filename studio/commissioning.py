from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import platform
import re

from .datasets import FILES, atomic_json, file_digest
from .experiment import Recipe
from .model import Device, NAMES
from .projects import migration
from .project_format import MANIFEST, SCHEMA
from .results import describe_run, result_rows, row_series
from .firmware_diagnostics import firmware_status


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
    model: str = ""
    address: str = ""
    basis: str = ""
    current: bool | None = None


def build_registry(evidence, devices=None, operating_system=None):
    if isinstance(evidence, dict):
        data, name = evidence, "live"
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")
    else:
        evidence = Path(evidence)
        raw, name = evidence.read_bytes(), evidence.name
        data = json.loads(raw.decode("utf-8-sig"))
    inventory = data["inventory"]
    checks = data["checks"]
    system = operating_system or data.get("operating_system") or ""
    physical = [row for row in inventory["usb"] if row.get("kind") in DEVICE_KINDS]
    recent = {(device.kind, device.identity, device.address) for device in devices or () if device.transport != "demo"}
    rows = []
    for kind in DEVICE_KINDS:
        devices_found = [row for row in inventory["ready"] if row["kind"] == kind and row["transport"] != "demo"]
        usb = [row for row in physical if row["kind"] == kind]
        if not devices_found:
            candidates = usb or [{}]
            for row in candidates:
                rows.append(Qualification(kind, "", "", system, row.get("driver_inf", ""), (),
                                          "detected" if row else "unavailable", name if row else "",
                                          NAMES[kind], row.get("endpoint", ""), row.get("hint") or row.get("state", ""),
                                          False if devices is not None else None))
        for item in devices_found:
            identity, address = item["identity"], item["address"]
            status = firmware_status(Device(kind, address, identity, item["transport"]))
            check = next((row for row in checks if row["identity"] == identity and row["address"] == address), {})
            qualified = check.get("status") == "read" and any(
                type(value) in (float, int) for value in check.get("readings", {}).values()
            )
            # Treat a flagged numerical response as incomplete qualification.
            if qualified and check.get("detail"):
                qualified = False
            tests = ("identify", check.get("scenario", "read")) if qualified else ("identify",)
            driver = next((row.get("driver_inf") for row in usb
                           if address in {row.get("endpoint"), row.get("associated_com")} and row.get("driver_inf")), "")
            rows.append(Qualification(kind, identity, status.revision, system, driver, tests,
                                      "read" if qualified else "identified", name, status.model or NAMES[kind],
                                      address, check.get("detail") or check.get("status") or "identify",
                                      (kind, identity, address) in recent if devices is not None else None))
    confirmed = {item.kind for item in rows if item.status == "read"}
    measurable = [kind for kind in DEVICE_KINDS if kind != "scpi"]
    return {"schema": 2, "captured_at": data.get("captured_at"), "studio_version": data.get("studio_version"),
            "operating_system": system, "architecture": data.get("architecture", ""),
            "evidence_sha256": sha256(raw).hexdigest(),
            "coverage": "complete" if set(measurable) <= confirmed else "partial" if confirmed else "unqualified",
            "unqualified_models": [NAMES[kind] for kind in measurable if kind not in confirmed],
            "devices": [asdict(item) for item in rows]}


def migration_trial(project=None, plans=(), archives=(), *, check_cancel=lambda: None):
    from .cli import validate_resources
    from .legacy_import import read_legacy
    from .releases import VERSION

    findings = []
    if project:
        check_cancel()
        try:
            manifest = Path(project) / MANIFEST
            source_version = json.loads(manifest.read_text(encoding="utf-8-sig"))["version"]
            _, changes = migration(project)
            findings.append({"kind": "project", "path": str(project), "status": "migration" if changes else "compatible",
                             "digest": file_digest(manifest), "from_schema": source_version, "to_schema": SCHEMA,
                             "changes": changes})
        except (OSError, ValueError, TypeError, KeyError) as error:
            findings.append({"kind": "project", "path": str(project), "status": "blocked", "message": str(error)})
    for file in map(Path, plans):
        check_cancel()
        try:
            raw = json.loads(file.read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict):
                raise ValueError("Сценарий должен содержать объект JSON")
            missing = sorted({item["kind"] for item in raw.get("steps", ())
                              if isinstance(item, dict) and isinstance(item.get("kind"), str) and item["kind"] not in NAMES})
            if missing:
                findings.append({"kind": "plan", "path": str(file), "status": "blocked", "code": "adapter_unavailable",
                                 "message": f"Нет поддерживаемого адаптера · {', '.join(missing)}", "adapters": missing})
                continue
            recipe = Recipe.load(file)
            validate_resources(recipe)
            findings.append({"kind": "plan", "path": str(file), "status": "compatible", "name": recipe.name,
                             "digest": file_digest(file), "format": raw.get("version"), "steps": len(recipe.steps)})
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            findings.append({"kind": "plan", "path": str(file), "status": "blocked", "message": str(error)})
    for folder in map(Path, archives):
        check_cancel()
        try:
            if folder.is_file():
                legacy = read_legacy(folder).metadata
                findings.append({"kind": "legacy", "path": str(folder), "status": "migration",
                                 "digest": legacy["source_sha256"], "format": legacy["source_format"],
                                 "encoding": legacy["encoding"], "points": legacy["points"]})
                continue
            run = describe_run(folder)
            series = set()
            for number, row in enumerate(result_rows(run.directory, strict=True)):
                if number % 4096 == 0:
                    check_cancel()
                if key := row_series(row):
                    series.add(key)
            manifest = folder / "manifest.json"
            assets = {}
            if manifest.is_file():
                document = json.loads(manifest.read_text(encoding="utf-8-sig"))
                assets = document["assets"]
                if document["schema_version"] != 1 or "results.csv" not in assets:
                    raise ValueError("Нет завершённого манифеста поддерживаемой версии")
                for name, metadata in assets.items():
                    check_cancel()
                    candidate = folder / name
                    if (name not in FILES or not candidate.is_file() or candidate.stat().st_size != metadata["size"]
                            or file_digest(candidate) != metadata["sha256"]):
                        raise ValueError(f"Файл архива отсутствует или изменён · {name}")
            findings.append({"kind": "run", "path": str(folder), "status": "compatible", "series": len(series),
                             "verified_assets": len(assets), "archive_status": run.status,
                             "digest": assets["results.csv"]["sha256"] if assets else file_digest(folder / "results.csv")})
        except (OSError, ValueError, TypeError, KeyError) as error:
            findings.append({"kind": "run", "path": str(folder), "status": "blocked", "message": str(error)})
    return {"schema": 2, "created": datetime.now(timezone.utc).isoformat(), "target_version": VERSION,
            "target_project_schema": SCHEMA, "findings": findings,
            "blocked": sum(item["status"] == "blocked" for item in findings)}


def roadmap_status(path):
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        match = re.match(r"\| (\d{4})(?:–(\d{4}))? \| ([^|]+) \| ([^|]+) \|", line)
        if match:
            start, end, status, note = match.groups()
            rows.append({"first": int(start), "last": int(end or start), "status": status.strip(), "note": note.strip()})
    return rows


def readiness(roadmap, registry, devices, required=CRITICAL):
    from .releases import VERSION

    required = tuple(dict.fromkeys(required))
    if not required or set(required) - set(DEVICE_KINDS):
        raise ValueError("Задайте поддерживаемые критичные приборы")
    rows = roadmap_status(roadmap)
    covered = {step for row in rows for step in range(row["first"], row["last"] + 1)}
    if covered != set(range(1, 1001)) or sum(row["last"] - row["first"] + 1 for row in rows) != 1000:
        raise ValueError("Проверьте покрытие шагов 1–1000 в таблице дорожной карты")
    current_system = platform.platform()
    current_evidence = (registry.get("studio_version") == VERSION and registry.get("operating_system") == current_system
                        and registry.get("architecture") == platform.machine())
    qualified = {(row["kind"], row["identity"], row.get("address")) for row in registry.get("devices", [])
                 if current_evidence and row["status"] == "read"}
    connected = {(device.kind, device.identity, device.address) for device in devices if device.transport != "demo"}
    tests = []
    for kind in required:
        available = {item for item in connected if item[0] == kind}
        status = "read" if available & qualified else "unqualified" if available else "unavailable"
        tests.append({"kind": kind, "model": NAMES[kind], "status": status})
    failed = [test["model"] for test in tests if test["status"] != "read"]
    open_items = [row for row in rows if row["status"] != "Реализованы"]
    state = "critical_unavailable" if failed else "pilot" if open_items else "ready"
    changes = [row for row in rows if row["first"] >= 951 and row["status"].startswith("Реализован")]
    return {"schema": 2, "created": datetime.now(timezone.utc).isoformat(), "version": VERSION, "status": state,
            "operating_system": current_system, "unavailable": failed, "criteria": tests, "roadmap": rows,
            "changes": changes, "limitations": open_items, "qualification": registry.get("captured_at"),
            "evidence_matches_build": bool(current_evidence), "evidence_sha256": registry.get("evidence_sha256")}


def save_readiness(path, data):
    atomic_json(Path(path), data)
