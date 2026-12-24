from concurrent.futures import ThreadPoolExecutor
import csv
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
from statistics import median
from threading import Lock
from uuid import uuid4


class Timings:
    def __init__(self, cap=4096):
        self.limit = cap
        self.data = {}
        self.counts = {}
        self.lock = Lock()

    def add(self, name, seconds):
        with self.lock:
            window = self.data.setdefault(name, [])
            index = self.counts.get(name, 0)
            self.counts[name] = index + 1
            if len(window) < self.limit:
                window.append(seconds)
            else:
                window[index % self.limit] = seconds

    def summary(self):
        with self.lock:
            return {key: {"total": self.counts[key], "window": len(samples),
                          "median_ms": 1000 * median(samples),
                          "p95_ms": 1000 * sorted(samples)[ceil(len(samples) * 0.95) - 1],
                          "max_ms": 1000 * max(samples)} for key, samples in self.data.items()}


def recording_window(directory, start, stop):
    root = Path(directory).resolve()
    if start < 1 or stop < start:
        raise ValueError("Укажите возрастающий диапазон записей")
    manifest_path = root / "recording.json"
    original = manifest_path.read_bytes()
    document = json.loads(original)
    if document.get("version") != 1:
        raise ValueError("Неизвестный формат записи")
    selected = [part for part in document["parts"] if part["last"] >= start and part["first"] <= stop]
    return manifest_path, original, selected


def verified_rows(root, part, check_cancel=lambda: None):
    name = Path(part["file"]).name
    path = root / name
    before = path.stat()
    if path.is_symlink() or before.st_size != part["size"]:
        raise ValueError(f"{name} · содержимое изменилось")
    digest = sha256()
    count = 0
    previous = part["first"] - 1
    with path.open("rb") as file:
        for line in file:
            if count % 256 == 0:
                check_cancel()
            digest.update(line)
            row = json.loads(line)
            index = row["index"]
            if type(index) is not int or index <= previous or index > part["last"] or (
                    not count and index != part["first"]):
                raise ValueError(f"{name} · нарушен порядок отсчётов")
            previous = index
            count += 1
            yield row
    after = path.stat()
    if (before.st_mtime_ns, before.st_size, before.st_ino) != (after.st_mtime_ns, after.st_size, after.st_ino):
        raise ValueError(f"{name} · файл изменился во время чтения")
    if digest.hexdigest() != part["sha256"] or count != part["count"] or previous != part["last"]:
        raise ValueError(f"{name} · содержимое изменилось")


def confirm_recording_manifest(path, original):
    if original != path.read_bytes():
        raise ValueError("Состав записи изменился во время чтения. Повторите после ротации части.")


def read_recording_parts(directory, start=1, stop=1_000_000, update=lambda *_: None):
    manifest_path, original, selected = recording_window(directory, start, stop)

    def read(part):
        count = misses = 0
        for row in verified_rows(manifest_path.parent, part):
            if start <= row["index"] <= stop:
                count += 1
                misses += row.get("missed_ticks", 0)
        return {"part": part["file"], "records": count, "missed_ticks": misses}

    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="RFE-archive") as worker:
        rows = []
        for index in range(0, len(selected), 8):
            for row in worker.map(read, selected[index:index + 8]):
                rows.append(row)
                update(len(rows), len(selected))
    confirm_recording_manifest(manifest_path, original)
    return {"start": start, "stop": stop, "parts": rows, "records": sum(row["records"] for row in rows),
            "missed_ticks": sum(row["missed_ticks"] for row in rows)}


def export_recording(directory, path, start=1, stop=1_000_000, update=lambda *_: None, check_cancel=lambda: None):
    manifest_path, original, selected = recording_window(directory, start, stop)
    if not selected:
        raise ValueError("В выбранном диапазоне нет завершённых частей записи")
    path = Path(path).resolve()
    if path.suffix.casefold() != ".csv" or path.is_relative_to(manifest_path.parent):
        raise ValueError("Сохраните CSV за пределами папки исходной записи")
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    count = 0
    try:
        with temporary.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, delimiter=";")
            writer.writerow(("index", "time", "elapsed_s", "planned_s", "interval_actual_s", "missed_ticks",
                             "trigger", "step", "device", "parameter", "unit", "value"))
            for position, part in enumerate(selected, 1):
                for row in verified_rows(manifest_path.parent, part, check_cancel):
                    if not start <= row["index"] <= stop:
                        continue
                    for sample in row["samples"]:
                        for key, value in sample["values"].items():
                            writer.writerow((row["index"], sample.get("time") or row["time"], row["elapsed_s"],
                                             row.get("planned_s"), row.get("interval_actual_s"), row.get("missed_ticks", 0),
                                             row.get("trigger"), sample["step"], sample["device"], key,
                                             sample["units"].get(key, ""), value))
                            count += 1
                update(position, len(selected))
        if not count:
            raise ValueError("В выбранном диапазоне нет скалярных показаний")
        confirm_recording_manifest(manifest_path, original)
        check_cancel()
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path, count
