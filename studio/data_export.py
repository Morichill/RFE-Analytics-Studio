import csv
from dataclasses import asdict, dataclass
import json
from math import isfinite
from pathlib import Path
import re
import shutil
import sysconfig
from tempfile import TemporaryDirectory
from uuid import uuid4

from .datasets import atomic_json, file_digest
from .experiment import CSV_HEADER
from .legacy_import import import_legacy as import_legacy
from .results import RECORD, CYCLE, STEP, VALUE, X, Y, describe_run, result_rows, row_series
from .resource_lock import resource_lease
from .run_provenance import capture_provenance, check_archive_state


EXCEL_ROWS = 1_048_576
EXPORT_SCHEMA = 2
EXPORT_FORMATS = ("xlsx", "csv", "parquet", "provenance")
MEASUREMENT_COLUMNS = (
    ("time", "string"), ("cycle", "int64"), ("step", "int64"), ("device", "string"),
    ("address", "string"), ("action", "string"), ("record", "int64"), ("parameter", "string"),
    ("value_text", "string"), ("unit", "string"), ("x", "float64"), ("y", "float64"),
    ("x_axis", "string"), ("y_axis", "string"), ("source", "string"),
    ("value_number", "float64"), ("row_index", "int64"),
)


@dataclass(frozen=True)
class ExportSelection:
    series: object = None
    cycle: int | None = None


def export_metadata(run, selection):
    from .releases import VERSION

    source = run.directory / "results.csv"
    initial = source.stat()
    metadata = {"schema": EXPORT_SCHEMA, "software_version": VERSION, "source": str(run.directory),
                "source_sha256": file_digest(source), "title": run.title, "sample": run.sample,
                "status": run.status, "operator": run.operator, "notes": run.notes, "demo": run.demo,
                "series": asdict(selection.series) if selection.series is not None else None, "cycle": selection.cycle}
    path = run.directory / "import.json"
    if path.is_file():
        metadata["legacy_import"] = json.loads(path.read_text(encoding="utf-8-sig"))
    elif (run.directory / "journal.jsonl").is_file():
        with (run.directory / "journal.jsonl").open(encoding="utf-8-sig") as file:
            header = file.readline()
        try:
            initial_event = json.loads(header)
        except ValueError:
            initial_event = None
        if isinstance(initial_event, dict) and isinstance(initial_event.get("import"), dict):
            metadata["legacy_import"] = initial_event["import"]
    return metadata, initial


def verify_export_source(directory, initial):
    final = (directory / "results.csv").stat()
    if (initial.st_size, initial.st_mtime_ns, initial.st_ino) != (final.st_size, final.st_mtime_ns, final.st_ino):
        raise ValueError("Исходный файл изменился во время экспорта")


def selected_rows(directory, selection):
    for index, row in enumerate(result_rows(directory, strict=True), 1):
        if selection.cycle is not None and row[CYCLE] != str(selection.cycle):
            continue
        if selection.series is not None and row_series(row) != selection.series:
            continue
        yield index, row + [""] * (len(CSV_HEADER) - len(row))


def typed_cell(index, text):
    if index in (CYCLE, STEP, RECORD):
        try:
            return int(text)
        except ValueError:
            return text or None
    if index in (VALUE, X, Y):
        try:
            number = float(text)
            return number if isfinite(number) else None
        except ValueError:
            return text or None
    return text or None


def export_xlsx(directory, path, limit=EXCEL_ROWS, *, selection=ExportSelection()):
    try:
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell
    except ImportError as error:
        raise RuntimeError("Для экспорта XLSX требуется пакет openpyxl") from error
    run = describe_run(directory)
    if type(limit) is not int or not 2 <= limit <= EXCEL_ROWS:
        raise ValueError("Укажите допустимое число строк листа Excel вместе с заголовком")
    metadata, initial = export_metadata(run, selection)
    workbook = Workbook(write_only=True)

    def add(sheet, cells):
        prepared = []
        for value in cells:
            if isinstance(value, str):
                cell = WriteOnlyCell(sheet, value=re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value))
                cell.data_type = "s"
                prepared.append(cell)
            else:
                prepared.append(value)
        sheet.append(prepared)

    notes = workbook.create_sheet("Метаданные")
    for key, value in metadata.items():
        add(notes, (key, json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else value))
    path = Path(path)
    temp = path.with_suffix(f".{uuid4().hex}.xlsx")
    count = 0
    sheets = 0
    try:
        try:
            for _, row in selected_rows(run.directory, selection):
                if count % (limit - 1) == 0:
                    sheets += 1
                    sheet = workbook.create_sheet(f"Данные {sheets}")
                    add(sheet, CSV_HEADER)
                add(sheet, [typed_cell(i, value) for i, value in enumerate(row)])
                count += 1
            if not count:
                if selection.series is not None or selection.cycle is not None:
                    raise ValueError("Выбранный ряд или цикл не содержит данных")
                sheets = 1
                add(workbook.create_sheet("Данные 1"), CSV_HEADER)
            add(notes, ("rows", count))
            add(notes, ("data_sheets", sheets))
            verify_export_source(run.directory, initial)
        finally:
            workbook.save(temp)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return {"rows": count, "sheets": sheets, "source_sha256": metadata["source_sha256"]}


def measurement_rows(directory, selection):
    for source_row, row in selected_rows(directory, selection):
        cells = list(row)
        for index in (CYCLE, STEP, RECORD):
            value = typed_cell(index, row[index])
            cells[index] = value if type(value) is int and -(2**63) <= value < 2**63 else None
        for index in (X, Y):
            value = typed_cell(index, row[index])
            cells[index] = value if type(value) is float else None
        numeric = typed_cell(VALUE, row[VALUE])
        yield (*cells, numeric if type(numeric) is float else None, source_row)


def write_measurement_csv(path, rows):
    count = 0
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow([name for name, _ in MEASUREMENT_COLUMNS])
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def write_arrow_parquet(path, rows, metadata):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as error:
        raise RuntimeError("Для экспорта Parquet требуется дополнительный пакет pyarrow") from error
    types = {"int64": pa.int64(), "float64": pa.float64(), "string": pa.string()}
    schema = pa.schema([(name, types[kind]) for name, kind in MEASUREMENT_COLUMNS], metadata=metadata)
    names = schema.names
    count, batch = 0, []
    with pq.ParquetWriter(path, schema) as writer:
        for row in rows:
            batch.append(dict(zip(names, row, strict=True)))
            count += 1
            if len(batch) == 50_000:
                writer.write_table(pa.Table.from_pylist(batch, schema=schema))
                batch.clear()
        if batch:
            writer.write_table(pa.Table.from_pylist(batch, schema=schema))
    return count


def write_duckdb_parquet(path, rows, metadata):
    try:
        import duckdb
    except ImportError as error:
        raise RuntimeError("Для экспорта Parquet на Windows ARM64 требуется пакет duckdb") from error
    types = {"int64": "BIGINT", "float64": "DOUBLE", "string": "VARCHAR"}
    csv_path = path.with_name("staging.csv")
    count = write_measurement_csv(csv_path, rows)
    try:
        with duckdb.connect() as db:
            relation = db.read_csv(str(csv_path), header=True, delimiter=";", quotechar='"', escapechar='"',
                                   columns={name: types[kind] for name, kind in MEASUREMENT_COLUMNS},
                                   force_not_null=[name for name, kind in MEASUREMENT_COLUMNS if kind == "string"],
                                   strict_mode=True, parallel=False)
            relation.create_view("measurements")
            db.execute("COPY measurements TO ? (FORMAT PARQUET, COMPRESSION SNAPPY, "
                       "KV_METADATA {rfe_schema: ?, source: ?, rfe_metadata: ?})",
                       [str(path), metadata["rfe_schema"], metadata["source"], metadata["rfe_metadata"]])
    except duckdb.Error as error:
        raise RuntimeError(f"Ошибка записи Parquet · {error}") from error
    return count


def inside_archive(path):
    return any((parent / "results.csv").is_file()
               and any((parent / marker).is_file() for marker in ("manifest.json", "journal.jsonl"))
               for parent in path.resolve().parents)


def check_destination(run, path):
    if path.resolve().is_relative_to(run.directory.resolve()) or inside_archive(path):
        raise ValueError("Выберите папку вне исходного прогона")


def publish_measurements(temporary, path, provenance, work):
    sidecar = path.with_name(path.name + ".provenance.json")
    pending = work / "provenance.json"
    backup = work / "previous-provenance.json"
    atomic_json(pending, provenance)
    with resource_lease(str(path.resolve()), "Экспорт набора"):
        if sidecar.exists():
            shutil.copyfile(sidecar, backup)
        pending.replace(sidecar)
        try:
            temporary.replace(path)
        except OSError:
            if backup.exists():
                backup.replace(sidecar)
            else:
                sidecar.unlink(missing_ok=True)
            raise
    return sidecar


def export_measurements(directory, path, format_name, selection):
    from .releases import VERSION

    run, path = describe_run(directory), Path(path)
    check_destination(run, path)
    check_destination(run, path.with_name(path.name + ".provenance.json"))
    provenance, captured = capture_provenance(run, selection)
    digest = provenance["assets"]["results.csv"]["sha256"]
    provenance["measurement_schema"] = {
        "version": 1, "columns": [{"name": name, "type": kind} for name, kind in MEASUREMENT_COLUMNS],
        "csv": {"delimiter": ";", "encoding": "utf-8-sig", "null_numeric": ""}, "row_index_base": 1,
    }
    metadata = {"schema": EXPORT_SCHEMA, "software_version": VERSION, "source": str(run.directory),
                "source_sha256": digest, "title": run.title, "sample": run.sample, "status": run.status,
                "operator": run.operator, "notes": run.notes, "demo": run.demo, **provenance["selection"],
                "provenance": provenance}
    if provenance["legacy_import"] is not None:
        metadata["legacy_import"] = provenance["legacy_import"]
    with TemporaryDirectory(prefix=".rfe-export-", dir=path.parent) as work:
        work = Path(work)
        temporary = work / f"payload.{format_name}"
        rows = measurement_rows(run.directory, selection)
        if format_name == "csv":
            count = write_measurement_csv(temporary, rows)
        else:
            save = write_duckdb_parquet if sysconfig.get_platform() == "win-arm64" else write_arrow_parquet
            count = save(temporary, rows, {"rfe_schema": str(EXPORT_SCHEMA), "source": metadata["source"],
                                          "rfe_metadata": json.dumps(metadata, ensure_ascii=False)})
        if not count and (selection.series is not None or selection.cycle is not None):
            raise ValueError("Выбранный ряд или цикл не содержит данных")
        provenance["export"] = {"file": path.name, "format": format_name, "rows": count,
                                "sha256": file_digest(temporary), "software_version": VERSION}
        check_archive_state(run.directory, captured)
        sidecar = publish_measurements(temporary, path, provenance, work)
    return {"rows": count, "source_sha256": digest, "provenance": sidecar.name}


def export_csv(directory, path, *, selection=ExportSelection()):
    return export_measurements(directory, path, "csv", selection)


def export_parquet(directory, path, *, selection=ExportSelection()):
    return export_measurements(directory, path, "parquet", selection)


def export_provenance(directory, path, *, selection=ExportSelection()):
    run, path = describe_run(directory), Path(path)
    check_destination(run, path)
    document, captured = capture_provenance(run, selection)
    check_archive_state(run.directory, captured)
    atomic_json(path, document)
    return {"source_sha256": document["assets"]["results.csv"]["sha256"], "provenance": path.name}


def export_run(run, path, format_name, selection=ExportSelection()):
    exporters = {"xlsx": export_xlsx, "csv": export_csv, "parquet": export_parquet, "provenance": export_provenance}
    suffix = ".json" if format_name == "provenance" else "." + format_name
    if format_name not in exporters or Path(path).suffix.casefold() != suffix:
        raise ValueError("Расширение файла должно соответствовать выбранному формату")
    return exporters[format_name](run.directory, path, selection=selection)


def reserve_output(root, run, format_name, naming):
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", run.title).strip(" .")[:80].rstrip(" .") or "run"
    prefix = run.directory.name + "-" if naming == "archive-title" else ""
    stem = prefix + safe
    if Path(stem).is_reserved():
        stem = "_" + stem
    index = 1
    while True:
        suffix = "" if index == 1 else f"-{index}"
        extension = "provenance.json" if format_name == "provenance" else format_name
        path = root / f"{stem}{suffix}.{extension}"
        if format_name in {"csv", "parquet"} and path.with_name(path.name + ".provenance.json").exists():
            index += 1
            continue
        try:
            with path.open("xb"):
                return path
        except FileExistsError:
            index += 1


def batch_export(runs, output, format_name, progress=lambda *_: None, *, naming="archive-title"):
    if format_name not in EXPORT_FORMATS or naming not in {"archive-title", "title"}:
        raise ValueError("Неизвестный формат экспорта или правило имён")
    root = Path(output)
    if inside_archive(root / "export.json"):
        raise ValueError("Выберите папку вне исходного прогона")
    root.mkdir(parents=True, exist_ok=True)
    entries = []
    for index, source in enumerate(runs, 1):
        path = None
        entry = {"source": str(getattr(source, "directory", source)), "output": None, "error": ""}
        try:
            run = source if hasattr(source, "directory") else describe_run(source)
            path = reserve_output(root, run, format_name, naming)
            entry.update(export_run(run, path, format_name), output=path.name)
        except (OSError, ValueError, RuntimeError) as error:
            entry["error"] = str(error)
        finally:
            if path is not None and entry["output"] is None:
                path.unlink(missing_ok=True)
        entries.append(entry)
        progress(index, len(runs))
    manifest = root / f"export-{uuid4().hex[:8]}.json"
    atomic_json(manifest, {"schema": EXPORT_SCHEMA, "format": format_name, "naming": naming, "entries": entries})
    return manifest
