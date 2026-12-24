from contextlib import ExitStack, closing, nullcontext
from dataclasses import dataclass, field, replace
import gzip
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import sqlite3
from uuid import uuid4

import numpy as np


FILES = ("recipe.json", "results.csv", "journal.jsonl", "dataset.sqlite3", "traces.bin",
         "import.json", "legacy-source.txt")
RECORD_MODES = {"raw": "Исходное", "metrics": "Метрики без трасс", "both": "Исходное и метрики"}


def atomic_json(path, data):
    path = Path(path)
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def file_digest(path):
    digest = sha256()
    with Path(path).open("rb") as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(data)
    return digest.hexdigest()


@dataclass
class RunDataset:
    directory: Path
    title: str
    mode: str
    summary: dict = field(default_factory=lambda: {"cycles": 0, "steps": 0, "results": 0, "points": 0})
    batched: bool = False

    def __enter__(self):
        self.stack = ExitStack()
        try:
            self.db = self.stack.enter_context(closing(sqlite3.connect(self.directory / "dataset.sqlite3")))
            self.blocks = self.stack.enter_context((self.directory / "traces.bin").open("wb"))
            self.db.executescript("""
                CREATE TABLE columns (step INTEGER, name TEXT, unit TEXT, kind TEXT,
                    PRIMARY KEY (step, name, unit));
                CREATE TABLE readings (cycle INTEGER, step INTEGER, measurement INTEGER,
                    name TEXT, unit TEXT, kind TEXT, value TEXT, quality TEXT);
                CREATE TABLE blocks (id INTEGER PRIMARY KEY, cycle INTEGER, step INTEGER,
                    measurement INTEGER, x_axis TEXT, y_axis TEXT, samples INTEGER, offset INTEGER,
                    compressed INTEGER, digest TEXT);
            """)
            self.columns = {}
            self.manifest("running", "", 0)
        except Exception:
            self.stack.close()
            raise
        return self

    def __exit__(self, *error):
        self.stack.close()

    def stored_result(self, cycle, step, measurement, result, calculated):
        values, units = {}, {}
        self.summary["results"] += 1
        with (nullcontext() if self.batched else self.db):
            for name, value in result.values.items():
                if self.mode == "raw" and name in calculated:
                    continue
                unit = result.units.get(name, "")
                quality = "ok"
                if value is None:
                    kind, quality = "missing", "missing"
                elif type(value) is bool:
                    kind = "bool"
                elif type(value) in (float, int):
                    kind = "number"
                    if not isfinite(value):
                        value, quality = None, "invalid"
                elif isinstance(value, str):
                    kind = "text"
                else:
                    value, kind, quality = str(value), "text", "invalid"
                key = step, name, unit
                known = self.columns.get(key)
                if known is None or known == "missing" and kind != "missing":
                    self.db.execute("INSERT OR REPLACE INTO columns VALUES (?, ?, ?, ?)", (*key, kind))
                    self.columns[key] = kind
                elif kind != "missing" and known != kind:
                    quality = "mixed"
                self.db.execute("INSERT INTO readings VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                (cycle, step, measurement, name, unit, kind,
                                 json.dumps(value, ensure_ascii=False, allow_nan=False), quality))
                values[name] = value
                if unit:
                    units[name] = unit
            if self.mode != "metrics" and result.x:
                traces = [(result.y_label, result.y), *result.traces.items()]
                for axis, data in traces:
                    if len(result.x) != len(data):
                        raise ValueError(f"{axis} · длины осей трассы различаются")
                    matrix = np.asarray([result.x, data], dtype="<f8")
                    payload = gzip.compress(matrix.tobytes(), compresslevel=3, mtime=0)
                    offset = self.blocks.tell()
                    self.blocks.write(payload)
                    self.blocks.flush()
                    self.db.execute("INSERT INTO blocks VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                    (cycle, step, measurement, result.x_label, axis, len(data),
                                     offset, len(payload), sha256(payload).hexdigest()))
                    self.summary["points"] += len(data)
        return replace(result, values=values, units=units) if self.mode != "metrics" else replace(
            result, values=values, units=units, x=[], y=[], traces={})

    def manifest(self, status, detail, elapsed):
        assets = {}
        if status != "running":
            self.db.commit()
            self.blocks.flush()
            for name in FILES:
                path = self.directory / name
                if path.is_file():
                    assets[name] = {"size": path.stat().st_size, "sha256": file_digest(path)}
        atomic_json(self.directory / "manifest.json", {"schema_version": 1, "title": self.title,
                    "status": status, "detail": detail, "elapsed_s": round(elapsed, 3), "mode": self.mode,
                    "counts": self.summary, "assets": assets})


def inspect_dataset(directory, verify=False):
    root = Path(directory)
    path = root / "manifest.json"
    if not path.is_file():
        return "Архив с CSV и журналом", "Для этого прогона нет отдельного манифеста."
    manifest = json.loads(path.read_text(encoding="utf-8"))
    lines = [f"Схема {manifest['schema_version']} · режим {RECORD_MODES[manifest['mode']]}",
             f"Итог: {manifest['status']} · {manifest['elapsed_s']:g} с",
             f"Причина: {manifest['detail'] or '—'}"]
    imported = root / "import.json"
    if imported.is_file():
        meta = json.loads(imported.read_text(encoding="utf-8-sig"))
        lines.append(f"Импорт · {meta['source_file']} · {meta['source_format']} · {meta['encoding']}")
    if verify:
        for name, meta in manifest["assets"].items():
            if name not in FILES:
                lines.append(f"{name} · неизвестная запись манифеста")
                continue
            asset = root / name
            correct = asset.is_file() and asset.stat().st_size == meta["size"] and file_digest(asset) == meta["sha256"]
            lines.append(f"{name} · {'целостность подтверждена' if correct else 'файл изменён или отсутствует'}")
    database = root / "dataset.sqlite3"
    if not database.is_file():
        return manifest["title"], "\n".join((*lines, "Индекс набора отсутствует"))
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        columns = db.execute("SELECT step, name, unit, kind FROM columns ORDER BY step, name").fetchall()
        blocks = db.execute("SELECT samples, offset, compressed, digest FROM blocks ORDER BY offset").fetchall()
        quality = dict(db.execute("SELECT quality, COUNT(*) FROM readings GROUP BY quality"))
    lines.extend((f"Качество строк: {quality}", f"Блоков трасс: {len(blocks)} · точек: {sum(item[0] for item in blocks)}"))
    binary = root / "traces.bin"
    if verify and blocks:
        available = 0
        if binary.is_file():
            with binary.open("rb") as stream:
                for samples, offset, length, digest in blocks:
                    stream.seek(offset)
                    payload = stream.read(length)
                    if len(payload) == length and sha256(payload).hexdigest() == digest:
                        available += samples
        lines.append(f"Считываемых точек в блоках: {available}")
    lines.extend(f"Шаг {step} · {name} · {unit or '—'} · {kind}" for step, name, unit, kind in columns)
    return manifest["title"], "\n".join(lines)
