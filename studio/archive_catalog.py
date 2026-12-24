from contextlib import closing
import csv
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
import unicodedata
from uuid import uuid4

from .datasets import atomic_json
from .experiment import CSV_HEADER, LEGACY_CSV_HEADER
from .results import describe_run, result_rows, row_series


def searchable(value):
    return unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")


@dataclass(frozen=True)
class CatalogRow:
    path: str
    title: str
    sample: str
    status: str
    instruments: str
    tags: str
    favorite: bool
    missing: bool
    error: str


class ArchiveCatalog:
    def __init__(self, directory):
        self.root = Path(directory).resolve()
        self.path = self.root / ".rfe-archive.sqlite3"

    def connect(self):
        self.root.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=2)
        db.execute("""CREATE TABLE IF NOT EXISTS runs (
            path TEXT PRIMARY KEY, title TEXT NOT NULL, sample TEXT NOT NULL, status TEXT NOT NULL,
            instruments TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '', favorite INTEGER NOT NULL DEFAULT 0,
            missing INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '', stamp TEXT NOT NULL, search TEXT NOT NULL
        )""")
        db.create_function("fold", 1, searchable)
        return db

    def update(self, progress=lambda *_: None, rebuild=False):
        paths = sorted(path for parent in (self.root, self.root / "demo") if parent.is_dir()
                       for path in parent.iterdir() if (path / "results.csv").is_file())
        with closing(self.connect()) as db, db:
            old = dict(db.execute("SELECT path, stamp FROM runs"))
            active = set()
            for index, path in enumerate(paths, 1):
                key = path.relative_to(self.root).as_posix()
                active.add(key)
                files = [path / name for name in ("results.csv", "journal.jsonl", "manifest.json")]
                stamp = "|".join(f"{info.st_size}:{info.st_mtime_ns}" for info in (file.stat() for file in files if file.exists()))
                progress(index, len(paths))
                if not rebuild and stamp == old.get(key):
                    db.execute("UPDATE runs SET missing=0 WHERE path=?", (key,))
                    continue
                title, sample, status, notes, instruments, error = path.name, "", "Неизвестен", "", "", ""
                try:
                    info = describe_run(path)
                    title, sample, status, notes = info.title, info.sample, info.status, info.notes
                    journal = path / "journal.jsonl"
                    if journal.is_file():
                        with journal.open(encoding="utf-8") as stream:
                            start = json.loads(stream.readline())
                        instruments = ", ".join(item.get("identity", "") for item in start.get("devices", ()))
                    with (path / "results.csv").open(encoding="utf-8-sig", newline="") as stream:
                        if tuple(next(csv.reader(stream, delimiter=";"), ())) not in (CSV_HEADER, LEGACY_CSV_HEADER):
                            raise ValueError("Нераспознанный заголовок CSV")
                except (OSError, ValueError, UnicodeError, AttributeError) as failure:
                    error = str(failure)
                search = searchable(" ".join((key, title, sample, notes, instruments, status)))
                db.execute("""
                    INSERT INTO runs(path,title,sample,status,instruments,missing,error,stamp,search)
                    VALUES (?,?,?,?,?,0,?,?,?)
                    ON CONFLICT(path) DO UPDATE SET title=excluded.title,sample=excluded.sample,status=excluded.status,
                    instruments=excluded.instruments,missing=0,error=excluded.error,stamp=excluded.stamp,search=excluded.search
                """, (key, title, sample, status, instruments, error, stamp, search))
            db.executemany("UPDATE runs SET missing=1 WHERE path=?", ((key,) for key in old.keys() - active))

    def query(self, text="", tag="", favorites=False):
        tokens = searchable(text).split()
        conditions = ["instr(search || ' ' || fold(tags), ?) > 0" for _ in tokens]
        if tag.strip():
            conditions.append("instr(',' || replace(fold(tags), ', ', ',') || ',', ?) > 0")
            tokens.append("," + searchable(tag.strip()) + ",")
        if favorites:
            conditions.append("favorite=1")
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        with closing(self.connect()) as db:
            return tuple(CatalogRow(*row) for row in db.execute(
                "SELECT path,title,sample,status,instruments,tags,favorite,missing,error FROM runs"
                + where + " ORDER BY missing,favorite DESC,path DESC", tokens))

    def tag(self, path, tags, favorite):
        unique = ", ".join(dict.fromkeys(tag.strip() for tag in tags.split(",") if tag.strip()))
        with closing(self.connect()) as db, db:
            db.execute("UPDATE runs SET tags=?, favorite=? WHERE path=?", (unique, int(favorite), path))

    def export(self, destination, rows):
        atomic_json(destination, {"version": 1, "paths": [{"path": row.path, "tags": row.tags,
                    "favorite": bool(row.favorite), "missing": bool(row.missing)} for row in rows]})


class TraceTable:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / ".rfe-table.sqlite3"

    def prepare(self, progress=lambda *_: None, check=lambda: None):
        source = self.directory / "results.csv"
        info = source.stat()
        identity = f"{info.st_mtime_ns}:{info.st_size}"
        if self.path.is_file():
            try:
                with closing(sqlite3.connect(self.path)) as db:
                    if db.execute("SELECT stamp FROM metadata").fetchone() == (identity,):
                        return
            except sqlite3.Error:
                pass
        temporary = self.path.with_suffix(f".{uuid4().hex}.tmp")
        try:
            with closing(sqlite3.connect(temporary)) as db, db:
                db.executescript("""CREATE TABLE metadata (stamp TEXT);
                    CREATE TABLE rows (id INTEGER PRIMARY KEY, series TEXT NOT NULL, cycle INTEGER NOT NULL,
                    time TEXT, record TEXT, x TEXT, y TEXT, numeric REAL);""")
                batch = []
                for number, row in enumerate(result_rows(self.directory), 1):
                    series = row_series(row)
                    if series is None:
                        continue
                    from .results import TIME, CYCLE, RECORD, X, Y, VALUE
                    x = row[X] if series.trace else str(number)
                    y = row[Y] if series.trace else row[VALUE]
                    try:
                        numeric = float(y)
                    except ValueError:
                        numeric = None
                    batch.append((self.key(series), int(row[CYCLE]), row[TIME], row[RECORD], x, y, numeric))
                    if len(batch) >= 2000:
                        check()
                        self.insert(db, batch)
                        batch.clear()
                        progress(number)
                self.insert(db, batch)
                info = source.stat()
                if identity != f"{info.st_mtime_ns}:{info.st_size}":
                    raise ValueError("CSV изменился во время индексации. Повторите чтение завершённого прогона")
                db.execute("CREATE INDEX row_lookup ON rows(series, cycle, id)")
                db.execute("CREATE INDEX row_sort ON rows(series, numeric, id)")
                db.execute("INSERT INTO metadata VALUES (?)", (identity,))
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def insert(db, rows):
        db.executemany("INSERT INTO rows VALUES (NULL,?,?,?,?,?,?,?)", rows)

    @staticmethod
    def key(series):
        return repr(series)

    def criteria(self, series, cycle):
        return ("series=? AND cycle=?", (self.key(series), cycle)) if series.trace else ("series=?", (self.key(series),))

    def page(self, series, cycle, offset, limit, order):
        where, values = self.criteria(series, cycle)
        sort = ("id", "numeric IS NULL, numeric, id", "numeric IS NULL, numeric DESC, id")[order]
        with closing(sqlite3.connect(self.path)) as db:
            count, = db.execute(f"SELECT COUNT(*) FROM rows WHERE {where}", values).fetchone()
            rows = db.execute(f"SELECT time,cycle,record,x,y FROM rows WHERE {where} ORDER BY {sort} LIMIT ? OFFSET ?",
                              (*values, limit, offset)).fetchall()
        return count, rows

    def export(self, path, series, cycle, order):
        where, values = self.criteria(series, cycle)
        sort = ("id", "numeric IS NULL, numeric, id", "numeric IS NULL, numeric DESC, id")[order]
        with closing(sqlite3.connect(self.path)) as db, Path(path).open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, delimiter=";")
            writer.writerow(("Время", "Цикл", "Измерение", series.axis_x, series.axis_y))
            writer.writerows(db.execute(f"SELECT time,cycle,record,x,y FROM rows WHERE {where} ORDER BY {sort}", values))
