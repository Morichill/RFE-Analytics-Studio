import csv
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from math import cos, degrees, isfinite, sin
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from .datasets import RunDataset, atomic_json
from .experiment import CSV_HEADER, csv_result, json_line, timestamp
from .model import Result


SOURCE_COPY = "legacy-source.txt"
IMPORT_METADATA = "import.json"
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}\b")
NUMBER_START = re.compile(r"^[+-]?(?:\d|[.,]\d)")
CCD_COLUMNS = ("channel", "wavelength(nm)", "current", "background")


@dataclass(frozen=True)
class LegacyOptions:
    format: str = "auto"
    encoding: str = "auto"
    delimiter: str = "auto"

    def validate(self):
        if self.format not in {"auto", "e7", "ccd_nm", "ccd_pixel"}:
            raise ValueError("Неизвестный формат старого файла")
        if self.encoding not in {"auto", "utf-8", "cp1251", "utf-16"}:
            raise ValueError("Неизвестная кодировка старого файла")
        if self.delimiter not in {"auto", "comma"}:
            raise ValueError("Неизвестный разделитель старого файла")
        return self


def decode_legacy(raw, encoding):
    if encoding != "auto" or raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        selected = encoding if encoding != "auto" else "utf-16"
        return raw.decode("utf-8-sig" if selected == "utf-8" else selected), selected
    decoded = raw.decode("utf-8-sig", errors="surrogateescape")
    invalid = re.compile(r"[\udc80-\udcff]+")
    if not invalid.search(decoded):
        return decoded, "utf-8"
    mixed = any(ord(char) > 127 for char in invalid.sub("", decoded))
    decoded = invalid.sub(lambda match: match[0].encode("ascii", "surrogateescape").decode("cp1251"), decoded)
    return decoded, "utf-8/cp1251" if mixed else "cp1251"


def legacy_number(text):
    value = float(text.replace(",", "."))
    if not isfinite(value):
        raise ValueError("Измерение должно быть конечным числом")
    return value


def e7_rows(lines):
    records, formats = [], set()
    declared = None
    for number, line in enumerate(lines, 1):
        expected = re.fullmatch(r"Всего измерений:\s*(\d+)", line)
        if expected:
            declared = int(expected[1])
        if not DATE.match(line):
            continue
        parts = line.split()
        try:
            if len(parts) not in (7, 10):
                raise ValueError("Ожидалось 7 или 10 полей Е7-28")
            day, clock, frequency, parameter, value, unit, circuit, *raw = parts
            stamp = f"{day}T{clock}"
            datetime.fromisoformat(stamp)
            frequency, value = legacy_number(frequency), legacy_number(value)
            if frequency <= 0:
                raise ValueError("Частота должна быть положительной")
            values = {"f": frequency, parameter: value, "Схема прибора": circuit}
            units = {"f": "Гц", parameter: unit}
            if raw:
                size, angle, bias = map(legacy_number, raw)
                values.update({"|Z|": size, "θ": degrees(angle), "Фаза исходная": angle,
                               "Исходный Re(Z)": size * cos(angle), "Исходный Im(Z)": size * sin(angle),
                               "Смещение": bias})
                units.update({"|Z|": "Ом", "θ": "°", "Фаза исходная": "рад", "Исходный Re(Z)": "Ом",
                              "Исходный Im(Z)": "Ом", "Смещение": "В"})
            records.append((stamp, Result(values, units, [frequency], [value],
                                          "Частота, Гц", f"{parameter}, {unit}")))
            formats.add(f"e7-{len(parts)}")
        except ValueError as error:
            raise ValueError(f"Строка {number} · {error}") from error
    if not records:
        raise ValueError("В старом файле нет измерений Е7-28")
    if declared is not None and declared != len(records):
        raise ValueError(f"Статистика Е7-28 указывает {declared} измерений, прочитано {len(records)}")
    return records, sorted(formats)


def fields(line, comma):
    if comma or ";" in line:
        return [value.strip() for value in next(csv.reader([line], delimiter="," if comma else ";", strict=True))]
    return line.split()


def ccd_header(line):
    tokens = tuple(token.casefold() for token in re.split(r"[\t\s;,]+", line))
    return tokens == CCD_COLUMNS or (len(tokens) == 2 and
           tokens[0] in {"channel", "pixel", "wavelength(nm)", "wavelength", "канал", "пиксель", "длина_волны"})


def ccd_rows(lines, options):
    header = next((line for line in lines if ccd_header(line)), "")
    comma = options.delimiter == "comma" or "," in header
    tokens = tuple(token.casefold() for token in fields(header, comma)) if header else ()
    four = tokens == CCD_COLUMNS
    inferred = "ccd_nm" if tokens and (four or tokens[0] in {"wavelength", "wavelength(nm)", "длина_волны"}) else "ccd_pixel"
    if options.format == "auto" and not tokens:
        raise ValueError("Для таблицы CCD Tool без заголовка выберите ось X вручную")
    axis_format = inferred if options.format == "auto" else options.format
    if tokens and not four and axis_format != inferred:
        raise ValueError("Выбранная ось X не совпадает с заголовком CCD Tool")
    x, signal, background = [], [], []
    previous_channel = None
    for number, line in enumerate(lines, 1):
        if not NUMBER_START.match(line):
            continue
        try:
            items = fields(line, comma)
            if len(items) != (4 if four else 2):
                raise ValueError("Неверное число столбцов CCD Tool")
            raw = tuple(map(legacy_number, items))
            channel = raw[0] if four or axis_format == "ccd_pixel" else None
            if channel is not None and (channel < 0 or not channel.is_integer() or
                                        previous_channel is not None and channel <= previous_channel):
                raise ValueError("Номера каналов должны быть целыми и строго возрастать")
            previous_channel = channel
            value = raw[1] if four and axis_format == "ccd_nm" else raw[0]
            if x and value <= x[-1]:
                raise ValueError("Координаты X должны строго возрастать")
            x.append(value)
            signal.append(raw[2] if four else raw[1])
            if four:
                background.append(raw[3])
        except (ValueError, csv.Error) as error:
            raise ValueError(f"Строка {number} · {error}") from error
    if len(x) < 2:
        raise ValueError("Для CCD Tool нужны хотя бы две точки")
    axis = "λ, нм" if axis_format == "ccd_nm" else "Канал"
    traces = {"Фон, отсч.": background} if four else {}
    result = Result({"Точек": len(x)}, {}, x, signal, axis, "Интенсивность, отсч.", traces=traces)
    return [(timestamp(), result)], ["ccd-table" if four else "ccd-two-columns"], axis_format


@dataclass
class LegacyData:
    source: Path
    raw: bytes
    kind: str
    rows: list
    metadata: dict


def read_legacy(source, options=LegacyOptions()):
    options = (LegacyOptions(format=options) if isinstance(options, str) else options).validate()
    source = Path(source)
    with source.open("rb") as stream:
        raw = stream.read(64 * 1024 * 1024 + 1)
    if len(raw) > 64 * 1024 * 1024:
        raise ValueError("Предел размера старого файла — 64 МиБ")
    try:
        text, encoding = decode_legacy(raw, options.encoding)
    except UnicodeError as error:
        raise ValueError("Выбранная кодировка не подходит исходному файлу") from error
    if "\x00" in text:
        raise ValueError("Исходный файл содержит двоичные данные или требует явного выбора кодировки")
    lines = [line.strip() for line in text.splitlines()]
    format_name = options.format
    if format_name == "e7" or (format_name == "auto" and
                              any(DATE.match(line) or "Анализатор иммитанса Е7-28" in line for line in lines)):
        rows, variants = e7_rows(lines)
        kind, format_name = "Е7-28", "e7"
    else:
        rows, variants, format_name = ccd_rows(lines, options)
        kind = "S-100"
    metadata = {"schema": 1, "source_file": source.name, "source_format": format_name, "layouts": variants,
                "encoding": encoding, "source_size": len(raw), "source_sha256": sha256(raw).hexdigest(),
                "source_copy": SOURCE_COPY, "records": len(rows), "points": sum(len(row.x) for _, row in rows),
                "x_axis": rows[0][1].x_label, "time_origin": "source" if format_name == "e7" else "import"}
    return LegacyData(source, raw, kind, rows, metadata)


def save_legacy(data, output, check_cancel=lambda: None):
    root = Path(output).resolve()
    root.mkdir(exist_ok=True, parents=True)
    final = root / ("import-" + uuid4().hex)
    title = data.source.stem
    with TemporaryDirectory(prefix=".rfe-import-", dir=root) as work:
        stage = Path(work) / "dataset"
        stage.mkdir()
        (stage / SOURCE_COPY).write_bytes(data.raw)
        atomic_json(stage / IMPORT_METADATA, data.metadata)
        with RunDataset(stage, title, "both", batched=True) as dataset, (
            stage / "journal.jsonl").open("w", encoding="utf-8") as journal, (
            stage / "results.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            json_line(journal, {"event": "start", "time": timestamp(), "recipe": title,
                                "import": data.metadata, "devices": []})
            writer = csv.writer(stream, delimiter=";")
            writer.writerow(CSV_HEADER)
            dataset.summary.update(cycles=1, steps=1)
            for index, (stamp, result) in enumerate(data.rows, 1):
                if index % 256 == 1:
                    check_cancel()
                dataset.stored_result(1, 1, index, result, {})
                csv_result(writer, (stamp, 1, 1, data.kind, data.source.name, "Импорт", index), result)
                json_line(journal, {"event": "result", "time": stamp, "cycle": 1, "step": 1,
                                    "measurement": index, "values": result.values, "units": result.units,
                                    "samples": len(result.x)})
            json_line(journal, {"event": "finish", "time": timestamp(), "status": "completed", "detail": ""})
            stream.flush()
            dataset.manifest("completed", "", 0)
        check_cancel()
        stage.rename(final)
    return final


def import_legacy(source, output, format_name):
    return save_legacy(read_legacy(source, format_name), output)
