from contextlib import closing
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import sqlite3
from threading import Event, Lock

from .experiment import Recipe, timestamp
from .model import pause
from .resource_lock import resource_lease
from .stands import Stand


@dataclass(frozen=True)
class Job:
    id: int
    title: str
    stand_id: str
    stand_name: str
    demo: bool
    output: str
    state: str
    reason: str
    result: str


@dataclass(frozen=True)
class SeriesJob:
    position: int
    title: str
    sample: str
    state: str
    reason: str
    result: str


class RunQueue:
    def __init__(self, path):
        self.path = Path(path)

    def execution_lease(self):
        return resource_lease(str(self.path.resolve()), "Выполнение очереди", self.path.parent / ".queue-locks")

    def recover(self):
        with self.execution_lease(), closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT id, result FROM jobs WHERE state='running'").fetchall()
            outcomes = []
            for identity, path in rows:
                state, reason = "interrupted", "Studio завершилась до записи результата задания"
                if path:
                    try:
                        manifest = json.loads((Path(path) / "manifest.json").read_text(encoding="utf-8-sig"))
                        archived = manifest.get("status")
                        if manifest.get("schema_version") == 1 and archived in {"completed", "failed", "cancelled", "out_of_limit"}:
                            state, reason = archived, str(manifest.get("detail") or "")
                    except (OSError, ValueError, TypeError, AttributeError):
                        pass
                db.execute("UPDATE jobs SET state=?, reason=? WHERE id=?", (state, reason, identity))
                outcomes.append((identity, state))
            return tuple(outcomes)

    def attach_archive(self, identity, directory):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE jobs SET result=? WHERE id=? AND state='running'", (str(directory), identity))

    def skip(self, identity, reason):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE jobs SET state='skipped', reason=? WHERE id=? AND state='queued'", (reason, identity))

    def requeue_skipped(self, identity):
        with closing(self.connect()) as db, db:
            db.execute("""
                UPDATE jobs SET state='queued', reason='', position=(SELECT COALESCE(MAX(position), 0) + 1 FROM jobs)
                WHERE id=? AND state='skipped'
            """, (identity,))

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=1.5)
        try:
            db.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY, position INTEGER NOT NULL, created TEXT NOT NULL,
                    title TEXT NOT NULL, stand_id TEXT NOT NULL, stand_name TEXT NOT NULL,
                    demo INTEGER NOT NULL, output TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
                    reason TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '',
                    recipe TEXT NOT NULL, stand TEXT NOT NULL
                )
            """)
        except Exception:
            db.close()
            raise
        return db

    def jobs(self):
        with closing(self.connect()) as db:
            return tuple(Job(*row) for row in db.execute("""
                SELECT id, title, stand_id, stand_name, demo, output, state, reason, result
                FROM jobs ORDER BY CASE WHEN state='running' THEN 0 WHEN state='queued' THEN 1 ELSE 2 END,
                CASE WHEN state='queued' THEN position ELSE -id END
            """))

    def add(self, recipe, stand, demo, output):
        return self.add_many((recipe,), stand, demo, output)[0]

    def add_many(self, recipes, stand, demo, output):
        recipes = tuple(recipe.normalized() for recipe in recipes)
        snapshot = json.dumps(asdict(stand.normalized()), ensure_ascii=False, allow_nan=False)
        identifiers = []
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for recipe in recipes:
                row = db.execute("""
                    INSERT INTO jobs (position, created, title, stand_id, stand_name, demo, output, recipe, stand)
                    VALUES ((SELECT COALESCE(MAX(position), 0) + 1 FROM jobs), ?, ?, ?, ?, ?, ?, ?, ?)
                """, (timestamp(), recipe.name, stand.id, stand.name, demo, str(output),
                      json.dumps({"version": 2, **asdict(recipe)}, ensure_ascii=False, allow_nan=False), snapshot))
                identifiers.append(row.lastrowid)
        return identifiers

    def load(self, job):
        with closing(self.connect()) as db:
            row = db.execute("SELECT recipe, stand FROM jobs WHERE id=?", (job.id,)).fetchone()
        if row is None:
            raise ValueError(f"Задание {job.id} удалено")
        return Recipe.from_data(json.loads(row[0])), Stand(**json.loads(row[1])).normalized()

    def finished_series(self):
        from .methods import SERIES_PREFIX, sample_series_marker

        groups = {}
        with closing(self.connect()) as db:
            for title, notes, sample, state, reason, result in db.execute("""
                SELECT title, json_extract(recipe, '$.metadata.notes'), json_extract(recipe, '$.metadata.sample'),
                       state, reason, result
                FROM jobs WHERE instr(json_extract(recipe, '$.metadata.notes'), ?) = 1 ORDER BY id
            """, (SERIES_PREFIX,)):
                marker = sample_series_marker(notes)
                if marker is not None:
                    position, planned, series, _ = marker
                    group = groups.setdefault(series, (planned, {}))[1]
                    group.setdefault(position, SeriesJob(position, title, sample, state, reason, result))
        return {key: tuple(sorted(jobs.values(), key=lambda job: job.position))
                for key, (planned, jobs) in groups.items()
                if len(jobs) == planned and all(job.state not in ("queued", "running") for job in jobs.values())}

    def move(self, identity, delta):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT id, position FROM jobs WHERE state='queued' ORDER BY position").fetchall()
            index = next((index for index, row in enumerate(rows) if row[0] == identity), -1)
            if index < 0 or not 0 <= index + delta < len(rows):
                return
            first, second = rows[index], rows[index + delta]
            db.executemany("UPDATE jobs SET position=? WHERE id=?", ((second[1], first[0]), (first[1], second[0])))

    def claim(self, identity):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM jobs WHERE state='running'").fetchone():
                return False
            head = db.execute("SELECT id FROM jobs WHERE state='queued' ORDER BY position LIMIT 1").fetchone()
            if head != (identity,):
                return False
            db.execute("UPDATE jobs SET state='running', reason='' WHERE id=?", (identity,))
            return True

    def finish(self, identity, state, reason="", result=""):
        if state not in ("completed", "failed", "cancelled", "out_of_limit"):
            raise ValueError("Некорректное состояние завершения")
        with closing(self.connect()) as db, db:
            db.execute("UPDATE jobs SET state=?, reason=?, result=? WHERE id=? AND state='running'",
                       (state, reason, str(result), identity))

    def cancel_pending(self, reason, identity=None):
        with closing(self.connect()) as db, db:
            row = db.execute("""
                UPDATE jobs SET state='cancelled', reason=?
                WHERE state='queued' AND (? IS NULL OR id=?)
            """, (reason, identity, identity))
            return row.rowcount


class RunControl:
    def __init__(self):
        self.paused = Event()
        self.cancel_reason = "Остановлено оператором"
        self.managed = set()
        self.lock = Lock()

    def own_output(self, key):
        with self.lock:
            self.managed.add(key)

    def release_output(self, key):
        with self.lock:
            self.managed.discard(key)

    def managed_outputs(self):
        with self.lock:
            return tuple(self.managed)

    def checkpoint(self, cancel, report, owned):
        pause(cancel)
        if not self.paused.is_set():
            return
        outputs = [{"address": device.address, "channel": channel}
                   for device, channel in sorted(owned, key=lambda pair: (pair[0].address, pair[1]))]
        report("pause", {"outputs_owned": outputs})
        while self.paused.is_set():
            pause(cancel, 0.1)
        report("resume", {"outputs_owned": outputs})
