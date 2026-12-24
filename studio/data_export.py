import csv
from dataclasses import asdict, dataclass
import json
from math import isfinite
from pathlib import Path
import re
from uuid import uuid4

from .datasets import atomic_json, file_digest
from .experiment import CSV_HEADER
from .legacy_import import import_legacy as import_legacy
from .results import RECORD, CYCLE, STEP, VALUE, X, Y, describe_run, result_rows, row_series


EXCEL_ROWS = 1_048_576
EXPORT_SCHEMA = 2
EXPORT_FORMATS = ("xlsx", "parquet")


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


def export_parquet(directory, path, *, selection=ExportSelection()):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as error:
        raise RuntimeError("Для экспорта Parquet требуется дополнительный пакет pyarrow") from error
    run = describe_run(directory)
    metadata, initial = export_metadata(run, selection)
    names = ("time", "cycle", "step", "device", "address", "action", "record", "parameter",
             "value_text", "unit", "x", "y", "x_axis", "y_axis", "source")
    columns = [pa.int64() if index in (CYCLE, STEP, RECORD) else
               pa.float64() if index in (X, Y) else pa.string() for index in range(len(names))]
    schema = pa.schema([*zip(names, columns, strict=True), ("value_number", pa.float64()), ("row_index", pa.int64())],
                       metadata={"rfe_schema": str(EXPORT_SCHEMA), "source": metadata["source"],
                                 "rfe_metadata": json.dumps(metadata, ensure_ascii=False)})
    path = Path(path)
    temporary = path.with_suffix(f".{uuid4().hex}.parquet")
    count = 0
    try:
        with pq.ParquetWriter(temporary, schema) as writer:
            batch = []
            for source_row, extended in selected_rows(run.directory, selection):
                record = dict(zip(names, extended, strict=True))
                for index in (CYCLE, STEP, RECORD, X, Y):
                    value = typed_cell(index, extended[index])
                    record[names[index]] = value if type(value) in (float, int) else None
                numeric = typed_cell(VALUE, extended[VALUE])
                record["value_number"] = numeric if type(numeric) in (float, int) else None
                record["row_index"] = source_row
                batch.append(record)
                count += 1
                if len(batch) == 50_000:
                    writer.write_table(pa.Table.from_pylist(batch, schema=schema))
                    batch.clear()
            if batch:
                writer.write_table(pa.Table.from_pylist(batch, schema=schema))
        if not count and (selection.series is not None or selection.cycle is not None):
            raise ValueError("Выбранный ряд или цикл не содержит данных")
        verify_export_source(run.directory, initial)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return {"rows": count, "source_sha256": metadata["source_sha256"]}


def export_run(run, path, format_name, selection=ExportSelection()):
    exporters = {"xlsx": export_xlsx, "parquet": export_parquet}
    if format_name not in exporters or Path(path).suffix.casefold() != "." + format_name:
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
        path = root / f"{stem}{suffix}.{format_name}"
        try:
            with path.open("xb"):
                return path
        except FileExistsError:
            index += 1


def batch_export(runs, output, format_name, progress=lambda *_: None, *, naming="archive-title"):
    if format_name not in EXPORT_FORMATS or naming not in {"archive-title", "title"}:
        raise ValueError("Неизвестный формат экспорта или правило имён")
    root = Path(output)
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
