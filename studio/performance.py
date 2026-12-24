from bisect import bisect_left, bisect_right
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import csv
from dataclasses import dataclass
from hashlib import sha256
from itertools import islice
import json
from math import ceil
from os import fstat
from pathlib import Path
from statistics import median
from threading import Event
from time import perf_counter
from uuid import uuid4


class Timings:
    def __init__(self, cap=4096, sample_every=1):
        self.limit = cap
        self.sample_every = sample_every
        self.data = {}
        self.counts = {}
        self.measured = {}

    def begin(self, name):
        if self.sample_every and self.counts.get(name, 0) % self.sample_every == 0:
            return perf_counter()
        return None

    def end(self, name, started):
        self.add(name, perf_counter() - started if started is not None else None)

    def add(self, name, seconds):
        if not self.sample_every:
            return
        index = self.counts.get(name, 0)
        self.counts[name] = index + 1
        if seconds is None or index % self.sample_every:
            return
        samples = self.data.setdefault(name, [])
        measured = self.measured.get(name, 0)
        self.measured[name] = measured + 1
        if len(samples) < self.limit:
            samples.append(seconds)
        else:
            samples[measured % self.limit] = seconds

    def summary(self):
        components = {}
        for key, samples in self.data.items():
            ordered = sorted(samples)
            size = len(ordered)
            components[key] = {"total": self.counts[key], "measured": self.measured[key], "window": size,
                               "median_ms": 1000 * median(ordered),
                               "p95_ms": 1000 * ordered[ceil(size * 0.95) - 1],
                               "p99_ms": 1000 * ordered[ceil(size * 0.99) - 1],
                               "max_ms": 1000 * ordered[-1]}
        return components

    def report(self):
        return {"schema": 2, "sample_every": self.sample_every, "sample_window": self.limit,
                "components": self.summary()}


@dataclass(frozen=True)
class RecordingRead:
    workers: int = 4
    prefetch: int = 8

    def validate(self):
        if (type(self.workers) is not int or type(self.prefetch) is not int
                or not 1 <= self.workers <= 8 or not self.workers <= self.prefetch <= 16):
            raise ValueError("Укажите 1–8 обработчиков и размер очереди до 16 частей.")


def recording_window(directory, start, stop, check_cancel=lambda: None):
    root = Path(directory).resolve()
    if start < 1 or stop < start:
        raise ValueError("Укажите возрастающий диапазон записей")
    manifest_path = root / "recording.json"
    original = manifest_path.read_bytes()
    document = json.loads(original)
    if document.get("version") != 1:
        raise ValueError("Неизвестный формат записи")
    parts = document["parts"]
    starts, ends, seen = [], [], set()
    for i, part in enumerate(parts):
        if i % 256 == 0:
            check_cancel()
        first, last, name = part["first"], part["last"], part["file"]
        if (type(first) is not int or type(last) is not int or first < 1 or last < first
                or (ends and first <= ends[-1]) or not isinstance(name, str) or Path(name).name != name
                or "/" in name or "\\" in name or not name.endswith(".jsonl") or name.casefold() in seen):
            raise ValueError("Нарушен порядок частей записи или повторяется имя файла")
        starts.append(first)
        ends.append(last)
        seen.add(name.casefold())
    return manifest_path, original, parts[bisect_left(ends, start):bisect_right(starts, stop)]


def file_stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def verified_rows(root, part, check_cancel=lambda: None, verified=lambda *_: None):
    name = part["file"]
    path = root / name
    before = path.stat()
    if path.is_symlink() or before.st_size != part["size"]:
        raise ValueError(f"{name} · содержимое изменилось")
    stamp = file_stamp(before)
    digest = sha256()
    count = 0
    previous = part["first"] - 1
    with path.open("rb") as file:
        if stamp[:3] != file_stamp(fstat(file.fileno()))[:3]:
            raise ValueError(f"{name} · файл изменился во время чтения")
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
    if stamp != file_stamp(path.stat()) or path.is_symlink():
        raise ValueError(f"{name} · файл изменился во время чтения")
    if digest.hexdigest() != part["sha256"] or count != part["count"] or previous != part["last"]:
        raise ValueError(f"{name} · содержимое изменилось")
    verified(path, stamp)


def confirm_recording_manifest(path, original, verified, check_cancel):
    for index, (source, stamp) in enumerate(verified.items()):
        if index % 256 == 0:
            check_cancel()
        if source.is_symlink() or not source.is_file() or file_stamp(source.stat()) != stamp:
            raise ValueError(f"{source.name} · файл изменился во время чтения")
    if original != path.read_bytes():
        raise ValueError("Состав записи изменился во время чтения. Повторите после ротации части.")
    check_cancel()


def read_recording_parts(directory, start=1, stop=1_000_000, update=lambda *_: None, *,
                         options=RecordingRead(), check_cancel=lambda: None, partial=lambda *_: None):
    options.validate()
    manifest_path, original, selected = recording_window(directory, start, stop, check_cancel)
    interrupted = Event()
    verified = {}

    def read(part):
        def check():
            if interrupted.is_set():
                raise RuntimeError("Чтение частей остановлено")
            check_cancel()

        count = misses = 0
        stamp = {}
        for row in verified_rows(manifest_path.parent, part, check, stamp.__setitem__):
            if start <= row["index"] <= stop:
                count += 1
                misses += row.get("missed_ticks", 0)
        return {"part": part["file"], "records": count, "missed_ticks": misses}, stamp

    rows = [None] * len(selected)
    done_count = records = missed = 0
    with ThreadPoolExecutor(max_workers=options.workers, thread_name_prefix="RFE-archive") as worker:
        source = iter(enumerate(selected))
        pending = {worker.submit(read, part): index for index, part in islice(source, options.prefetch)}
        try:
            while pending:
                check_cancel()
                done, _ = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                for task in done:
                    index = pending.pop(task)
                    row, stamp = task.result()
                    rows[index] = row
                    verified.update(stamp)
                    done_count += 1
                    records += row["records"]
                    missed += row["missed_ticks"]
                    update(done_count, len(selected))
                    partial(done_count, len(selected), records, missed)
                    following = next(source, None)
                    if following is not None:
                        index, part = following
                        pending[worker.submit(read, part)] = index
        finally:
            interrupted.set()
            for task in pending:
                task.cancel()
    confirm_recording_manifest(manifest_path, original, verified, check_cancel)
    return {"start": start, "stop": stop, "parts": rows, "records": records, "missed_ticks": missed}


def export_recording(directory, path, start=1, stop=1_000_000, update=lambda *_: None, check_cancel=lambda: None):
    manifest_path, original, selected = recording_window(directory, start, stop, check_cancel)
    if not selected:
        raise ValueError("В выбранном диапазоне нет завершённых частей записи")
    path = Path(path).resolve()
    if path.suffix.casefold() != ".csv" or path.is_relative_to(manifest_path.parent):
        raise ValueError("Сохраните CSV за пределами папки исходной записи")
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    count = 0
    verified = {}
    try:
        with temporary.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, delimiter=";")
            writer.writerow(("index", "time", "elapsed_s", "planned_s", "interval_actual_s", "missed_ticks",
                             "trigger", "step", "device", "parameter", "unit", "value"))
            for position, part in enumerate(selected, 1):
                for row in verified_rows(manifest_path.parent, part, check_cancel, verified.__setitem__):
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
        confirm_recording_manifest(manifest_path, original, verified, check_cancel)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path, count
