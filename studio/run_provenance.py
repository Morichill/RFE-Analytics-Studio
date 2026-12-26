from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

from .file_io import atomic_json, file_digest
from .resource_lock import resource_lease


EXTERNAL_METADATA = "external-metadata.json"
METADATA_LIMIT = 256 * 1024
ATTACHMENT_LIMIT = 4 * 1024 * 1024
SOURCE_FILES = ("results.csv", "journal.jsonl", "recipe.json", "manifest.json", "import.json", "legacy-source.txt",
                "invocation.json", "analysis-template.json", "analysis-check.json", EXTERNAL_METADATA)
ORIGIN_FIELDS = ("time", "run_id", "recipe", "revision", "repeat_of", "resumed_from", "metadata", "sample",
                 "variables", "stand", "clock", "devices", "bindings", "simulation", "invocation", "storage_mode")


def json_bytes(raw):
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Дублируется поле метаданных · {key}")
            result[key] = value
        return result

    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=object_pairs)
        json.dumps(data, allow_nan=False)
        return data
    except (UnicodeError, RecursionError, OverflowError) as error:
        raise ValueError("Некорректный JSON метаданных") from error


def external_records(path):
    if not path.is_file():
        return []
    with path.open("rb") as stream:
        raw = stream.read(ATTACHMENT_LIMIT + 1)
    if len(raw) > ATTACHMENT_LIMIT:
        raise ValueError("Внешние метаданные прогона превышают допустимый размер")
    data = json_bytes(raw)
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("records"), list):
        raise ValueError("Неверный формат внешних метаданных прогона")
    try:
        for row in data["records"]:
            if (not isinstance(row["fields"], dict) or not all(isinstance(row[key], str)
                    for key in ("source_file", "source_sha256", "results_sha256", "imported_at"))):
                raise ValueError("Некорректная запись внешних метаданных")
    except (TypeError, KeyError) as error:
        raise ValueError("Некорректная запись внешних метаданных") from error
    return data["records"]


def import_external_metadata(directory, source):
    root = Path(directory).resolve()
    results = root / "results.csv"
    if not results.is_file():
        raise ValueError("Выберите архивный прогон с results.csv")
    source = Path(source)
    with source.open("rb") as stream:
        raw = stream.read(METADATA_LIMIT + 1)
    if len(raw) > METADATA_LIMIT:
        raise ValueError("Файл внешних метаданных превышает 256 КиБ")
    fields = json_bytes(raw)
    if not isinstance(fields, dict) or not fields:
        raise ValueError("Внешние метаданные должны быть непустым объектом JSON")
    target = root / EXTERNAL_METADATA
    with resource_lease(str(target), "Импорт внешних метаданных"):
        before = file_state(results)
        digest = file_digest(results)
        record = {"source_file": source.name, "source_sha256": sha256(raw).hexdigest(),
                  "results_sha256": digest, "imported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "fields": fields}
        records = external_records(target)
        if file_state(results) != before:
            raise ValueError("Исходный файл изменился во время импорта метаданных")
        for former in records:
            if (former["source_sha256"], former["results_sha256"]) == (record["source_sha256"], digest):
                return target, former, False
        data = {"schema": 1, "records": [*records, record]}
        if len(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")) > ATTACHMENT_LIMIT:
            raise ValueError("Внешние метаданные прогона превышают допустимый размер")
        atomic_json(target, data)
        return target, record, True


def file_state(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_size, stat.st_mtime_ns, stat.st_ino


def archive_state(root):
    return {name: file_state(root / name) for name in SOURCE_FILES}


def check_archive_state(root, captured):
    if archive_state(root) != captured:
        raise ValueError("Исходный файл изменился во время экспорта")


def capture_provenance(run, selection=None):
    from .releases import VERSION

    root = run.directory
    captured = archive_state(root)
    if captured["results.csv"] is None:
        raise ValueError("Исходный файл results.csv недоступен")
    manifest = {}
    if captured["manifest.json"] is not None:
        try:
            data = json.loads((root / "manifest.json").read_text(encoding="utf-8-sig"))
            if isinstance(data, dict) and isinstance(data.get("assets"), dict):
                manifest = data["assets"]
        except ValueError:
            pass
    assets = {}
    for name, state in captured.items():
        expected = manifest.get(name, {})
        expected_hash = expected.get("sha256") if isinstance(expected, dict) else None
        if state is not None:
            digest = file_digest(root / name)
            status = "unrecorded" if expected_hash is None else "verified" if digest == expected_hash else "changed"
            assets[name] = {"size": state[0], "sha256": digest, "declared_sha256": expected_hash, "status": status}
        elif expected_hash is not None:
            assets[name] = {"size": None, "sha256": None, "declared_sha256": expected_hash, "status": "missing"}
    header = {}
    if captured["journal.jsonl"] is not None:
        try:
            with (root / "journal.jsonl").open(encoding="utf-8-sig") as file:
                data = json.loads(file.readline(2 * 1024 * 1024))
            if isinstance(data, dict):
                header = data
        except ValueError:
            pass
    imported = None
    if captured["import.json"] is not None:
        imported = json.loads((root / "import.json").read_text(encoding="utf-8-sig"))
    elif isinstance(header.get("import"), dict):
        imported = header["import"]
    external = external_records(root / EXTERNAL_METADATA)
    digest = assets["results.csv"]["sha256"]
    data = {"schema": 1, "kind": "rfe_provenance", "software_version": VERSION,
            "run": root.name, "title": run.title, "sample": run.sample,
            "operator": run.operator, "notes": run.notes, "status": run.status, "mode": "demo" if run.demo else "live",
            "assets": assets, "origin": {key: header[key] for key in ORIGIN_FIELDS if key in header},
            "legacy_import": imported,
            "external_metadata": [{**item, "matches_results": item["results_sha256"] == digest} for item in external],
            "selection": {"series": asdict(selection.series) if selection and selection.series else None,
                          "cycle": selection.cycle if selection else None}}
    return data, captured
