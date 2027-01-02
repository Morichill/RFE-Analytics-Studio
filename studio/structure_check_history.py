"""Persist independent batch checks alongside a project's run archive."""
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from uuid import uuid4

from .file_io import atomic_json
from .structure_compare import Check, template_document


HISTORY_FOLDER = ".rfefit-check-history"
_MAX_BYTES = 32 * 1024 * 1024
_STATUSES = {"within", "outside", "unavailable"}
_FIT_STATUSES = {"completed", "fixed", "invalid", "failed", "cancelled", "not_run"}
_FORMAT = "rfe.structure-check-history"


@dataclass(frozen=True)
class CheckedSeries:
    path: str
    fit_status: str
    status: str
    checks: tuple[Check, ...]


@dataclass(frozen=True)
class CheckedBatch:
    id: str
    recorded: datetime
    template_id: str
    template_name: str
    reference_source: str
    series: tuple[CheckedSeries, ...]


def record_batch_checks(archive, template, template_name, results):
    """Write one immutable record per operation. The original source paths are metadata."""
    if not results or not template.limits or all(r.status == "not_run" for r in results):
        raise ValueError("Для истории нужна выполненная пакетная проверка.")
    statuses, groups = template.check(results)
    snapshot = template_document(template)
    # Rule order has no effect, but another reference value or limit starts a separate history.
    canonical = {**snapshot}
    for key in ("values", "limits"):
        canonical[key] = sorted(canonical[key], key=lambda row: json.dumps(row[0], ensure_ascii=False))
    identity = sha256(json.dumps(canonical, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    uid = uuid4().hex
    payload = {"format": _FORMAT, "version": 1, "id": uid, "recorded": datetime.now(timezone.utc).isoformat(),
               "template_id": identity, "template_name": template_name, "template": snapshot,
               "series": [asdict(CheckedSeries(r.path, r.status, status, checks))
                          for r, status, checks in zip(results, statuses, groups, strict=True)]}
    encoded = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    if len(encoded.encode("utf-8")) + encoded.count("\n") > _MAX_BYTES:
        raise ValueError("Запись истории проверок превышает 32 МиБ.")
    path = Path(archive) / HISTORY_FOLDER / f"{uid}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, payload)
    return path


def _check(raw):
    check = Check(**raw)
    if not (type(check.target) is int or check.target in ("series", "substrate")):
        raise ValueError
    if not all(isinstance(s, str) for s in (check.parameter, check.phase, check.element, check.unit)):
        raise ValueError
    if check.status not in _STATUSES or type(check.maximum) not in (int, float) or check.maximum < 0:
        raise ValueError
    for value in (check.reference, check.value, check.deviation, check.maximum):
        if value is not None and (type(value) not in (int, float) or not isfinite(value)):
            raise ValueError
    return check


def _load(path):
    with path.open("rb") as stream:
        raw = stream.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise ValueError
    doc = json.loads(raw)
    if doc["format"] != _FORMAT or type(doc["version"]) is not int or doc["version"] != 1 or doc["id"] != path.stem:
        raise ValueError
    recorded = datetime.fromisoformat(doc["recorded"])
    if recorded.utcoffset() is None:
        raise ValueError
    identity, name, source = doc["template_id"], doc["template_name"], doc["template"]["source"]
    if not all(isinstance(s, str) for s in (identity, name, source)) or len(identity) != 64:
        raise ValueError
    entries = []
    for row in doc["series"]:
        if not isinstance(row["path"], str) or row["status"] not in _STATUSES or row["fit_status"] not in _FIT_STATUSES:
            raise ValueError
        entries.append(CheckedSeries(row["path"], row["fit_status"], row["status"],
                                     tuple(_check(c) for c in row["checks"])))
    return CheckedBatch(path.stem, recorded, identity, name, source, tuple(entries))


def load_check_history(archive):
    """Return chronological records and a count of unreadable entries."""
    records, unreadable = [], 0
    for path in (Path(archive) / HISTORY_FOLDER).glob("*.json"):
        try:
            records.append(_load(path))
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
            unreadable += 1
    return tuple(sorted(records, key=lambda r: (r.recorded, r.id))), unreadable
