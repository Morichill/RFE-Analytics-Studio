"""Single 2θ powder scans. Never run vendor software or extract archive members."""
from dataclasses import dataclass
from pathlib import Path
import re
import struct
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

import numpy as np


MAX_BYTES = 64 * 1024**2
SINGLE = "Выберите один скан 2θ. Для нескольких диапазонов экспортируйте нужный скан в XY."


@dataclass(frozen=True)
class Doublet:
    alpha1: float
    alpha2: float
    ratio: float  # integrated source intensity I2/I1

    def __post_init__(self):
        if not (0 < self.alpha1 < self.alpha2 <= 10 and 0 < self.ratio <= 1):
            raise ValueError("Для дублета нужны 0 < λ1 < λ2 ≤ 10 Å и 0 < I2/I1 ≤ 1.")


CU_KA = Doublet(1.5406, 1.5444, 0.5)


def _doublet(first, second, ratio):
    # Optional tube metadata can also be present after Kα2 stripping.
    # Offer it as a preset, never silently change the radiation model.
    try:
        return Doublet(float(first), float(second), float(ratio))
    except (ValueError, TypeError):
        return None


@dataclass(frozen=True)
class Scan:
    angle: np.ndarray
    intensity: np.ndarray
    wavelength: float | None = None
    doublet: Doublet | None = None
    incidence_deg: float | None = None

    def __post_init__(self):
        if (self.angle.ndim != 1 or self.angle.shape != self.intensity.shape or len(self.angle) < 3
                or not np.isfinite(self.intensity).all() or not np.isfinite(self.angle).all()
                or self.angle[0] < 0 or self.angle[-1] > 180 or np.any(np.diff(self.angle) <= 0)):
            raise ValueError("Нужны возрастающие углы 2θ от 0 до 180° и конечные интенсивности.")
        if self.wavelength is not None and not 0 < self.wavelength <= 10:
            raise ValueError("Проверьте длину волны в ангстремах.")
        if self.incidence_deg is not None and not 0 < self.incidence_deg < 90:
            raise ValueError("Проверьте угол падения в градусах.")


def _fixed_angle(value):
    try:
        angle = float(value)
    except (ValueError, TypeError):
        return None
    return angle if 0 < angle < 90 else None


def _series(start, step, y, wavelength, doublet=None, incidence=None):
    return Scan(start + step * np.arange(len(y)), np.asarray(y, dtype=float), wavelength, doublet, incidence)


def _raw(data):
    # Independent reading of the little-endian range layouts documented in xylib.
    doublet = None
    incidence = None
    if data.startswith(b"RAW1.01"):
        if struct.unpack_from("<I", data, 12)[0] != 1:
            raise ValueError(SINGLE)
        header, count, _, start = struct.unpack_from("<IIdd", data, 712)
        if header != 304:
            raise ValueError("Неизвестный заголовок диапазона RAW.")
        step = struct.unpack_from("<d", data, 712 + 176)[0]
        wave = struct.unpack_from("<d", data, 712 + 240)[0] or struct.unpack_from("<d", data, 624)[0]
        doublet = _doublet(*struct.unpack_from("<dd8xd", data, 624))
        offset = 712 + header + struct.unpack_from("<I", data, 712 + 256)[0]
    elif data.startswith(b"RAW4.00"):
        pos = 61
        while True:
            kind, length = struct.unpack_from("<II", data, pos)
            if kind in (0, 160):
                break
            if length < 8:
                raise ValueError("Повреждён сегмент RAW.")
            if kind == 30 and length >= 120:
                doublet = _doublet(*struct.unpack_from("<dd8xd", data, pos + 80))
            pos += length
        mode = data[pos + 32:pos + 56].split(b"\0")[0].strip()
        start, step, count = struct.unpack_from("<ddI", data, pos + 72)
        wave = struct.unpack_from("<d", data, pos + 112)[0]
        width, extra = struct.unpack_from("<II", data, pos + 136)
        detector = mode in (b"Detector Scan", b"Detector", b"2Theta")
        if width != 4 or not (detector or mode in (b"Locked Coupled", b"Unlocked Coupled")):
            raise ValueError(SINGLE)
        offset = pos + 160 + extra
        if detector:
            pos += 160
            while pos < offset:
                kind, length = struct.unpack_from("<II", data, pos)
                if length < 8 or pos + length > offset:
                    raise ValueError("Повреждён сегмент RAW.")
                if kind == 50 and length >= 64:
                    drive = data[pos + 12:pos + 36].split(b"\0")[0].strip()
                    if drive in (b"Theta", b"Omega"):
                        incidence = _fixed_angle(struct.unpack_from("<d", data, pos + 56)[0])
                pos += length
    else:
        raise ValueError("Поддерживаются Bruker RAW1.01 и RAW4.00. Экспортируйте другой формат в XY.")
    if offset + 4 * count != len(data):
        raise ValueError(SINGLE)
    return _series(start, step, np.frombuffer(data, dtype="<f4", count=count, offset=offset),
                   wave or None, doublet, incidence)


def _xml(data):
    if b"<!DOCTYPE" in data.replace(b"\0", b"").upper():
        raise ValueError("DTD не поддерживается.")
    root = ET.fromstring(data)
    for node in root.iter():
        node.tag = node.tag.split("}")[-1]
    if root.tag == "RawData":
        routes = [r for r in root.iter("DataRoute") if r.find("Datum") is not None]
        if len(routes) != 1:
            raise ValueError(SINGLE)
        rows = [(d.text or "").split(",") for d in routes[0].findall("Datum")]
        if any(len(row) != 5 for row in rows):
            raise ValueError("Ожидается BRML с пятью полями Datum для скана 2θ.")
        wave = root.find(".//WaveLengthAlpha1")
        value = wave.get("Value") if wave is not None else None
        return Scan(np.array([float(r[2]) for r in rows]), np.array([float(r[4]) for r in rows]),
                    float(value) if value else None)
    scans = root.findall(".//dataPoints")
    if len(scans) != 1:
        raise ValueError(SINGLE)
    points = scans[0]
    axis = points.find("positions[@axis='2Theta']")
    if axis is None or axis.get("unit", "deg") != "deg":
        raise ValueError("В XRDML отсутствует ось 2θ в градусах.")
    counts = points.findtext("intensities") or points.findtext("counts") or ""
    y = np.array(counts.split(), dtype=float)
    values = axis.findtext("listPositions")
    if values:
        x = np.array(values.split(), dtype=float)
    else:
        x = np.linspace(float(axis.findtext("startPosition", "")), float(axis.findtext("endPosition", "")), len(y))
    source = {child.tag.lower(): child.text for child in root.findall(".//usedWavelength/*")}
    wave = source.get("kalpha1")
    doublet = _doublet(wave, source.get("kalpha2"), source.get("ratiokalpha2kalpha1"))
    omega = points.find("positions[@axis='Omega']")
    incidence = (_fixed_angle(omega.findtext("commonPosition"))
                 if omega is not None and omega.get("unit", "deg") == "deg" else None)
    return Scan(x, y, float(wave) if wave else None, doublet, incidence)


def _text(data, uxd, *, xrr=False):
    text = data.decode("utf-8-sig", errors="replace")
    if "\0" in text:
        raise ValueError("Ожидается текстовый экспорт 2θ и интенсивности.")
    fields, rows, counts = {}, [], []
    mode = None
    for line_no, source in enumerate(text.splitlines(), 1):
        line = source.strip()
        if not line or line.startswith((";", "#", "!", "//")):
            continue
        if line.startswith("_"):
            key, _, value = line.upper().partition("=")
            key = key.strip()
            fields[key] = value.strip(" '\"")
            if key in ("_COUNTS", "_CPS", "_2THETACOUNTS", "_2THETACPS"):
                if mode:
                    raise ValueError(SINGLE)
                mode = "counts" if key in ("_COUNTS", "_CPS") else "xy"
            continue
        if uxd and not mode:
            continue
        if not rows and not counts and (not re.match(r"[+\-.\d]", line)
                                        or re.match(r"2\s*(?:th|θ)", line, re.I)):
            continue
        if ";" in line or "\t" in line:
            line = line.replace(",", ".").replace(";", " ")
        elif "," in line and len(line.split()) >= 2 and not re.search(r",\s", line):
            line = line.replace(",", ".")
        else:
            line = line.replace(",", " ")
        try:
            values = [float(item) for item in line.split()]
            if mode == "counts":
                counts.extend(values)
            elif len(values) in (2, 3):
                rows.append(values if xrr else values[:2])
            else:
                raise ValueError
        except ValueError:
            raise ValueError(f"Проверьте столбцы данных в строке {line_no}.") from None
    wave = fields.get("_RANGE_WL") or fields.get("_WL1")
    wave = float(wave) if wave else None
    doublet = _doublet(fields.get("_WL1"), fields.get("_WL2"), fields.get("_WLRATIO"))
    incidence = _fixed_angle(fields.get("_THETA")) if fields.get("_DRIVE") in ("2THETA", "DETECTOR") else None
    if mode == "counts" and "_START" in fields and "_STEPSIZE" in fields:
        scan = _series(float(fields["_START"]), float(fields["_STEPSIZE"]), counts, wave, doublet, incidence)
        return (scan, None) if xrr else scan
    if not rows:
        raise ValueError("Не найдены пары 2θ и интенсивности.")
    if xrr and any(len(row) != len(rows[0]) for row in rows):
        raise ValueError("Для XRR используйте одинаковое число столбцов во всех строках.")
    x, y, *extra = np.asarray(rows).T
    scan = Scan(x, y, wave, doublet, incidence)
    return (scan, extra[0] if extra else None) if xrr else scan


def load_scan(path):
    path = Path(path)
    ext = path.suffix.lower()
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("Скан превышает 64 МиБ.")
    try:
        if ext == ".brml":
            with ZipFile(path) as archive:
                files = [f for f in archive.infolist() if re.search(r"(^|/)RawData\d+\.xml$", f.filename, re.I)]
                if len(files) != 1 or files[0].file_size > MAX_BYTES:
                    raise ValueError(SINGLE)
                return _xml(archive.read(files[0]))
        data = path.read_bytes()
        if ext == ".raw":
            return _raw(data)
        if ext in (".xml", ".xrdml"):
            return _xml(data)
        return _text(data, ext == ".uxd")
    except (ET.ParseError, BadZipFile, struct.error, RuntimeError, OverflowError) as error:
        raise ValueError("Не удалось прочитать файл дифракции.") from error


def load_image(path):
    from PySide6.QtGui import QImage, QImageReader

    reader = QImageReader(str(path))
    size = reader.size()
    if not size.isValid() or size.width() * size.height() > 64_000_000:
        raise ValueError("Нужно растровое изображение до 64 Мп.")
    image = reader.read()
    if image.isNull():
        raise ValueError(reader.errorString())
    gray = image.convertToFormat(QImage.Format.Format_Grayscale16)
    if gray.isNull():
        raise ValueError("Не удалось прочитать яркость изображения.")
    data = np.frombuffer(gray.constBits(), dtype=np.uint16)
    return data.reshape(gray.height(), gray.bytesPerLine() // 2)[:, :gray.width()].copy()
