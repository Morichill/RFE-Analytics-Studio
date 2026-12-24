from collections import Counter
from contextlib import contextmanager, closing
import csv
from dataclasses import replace
from pathlib import Path
import re
import sqlite3

from .experiment import timestamp


SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    id TEXT PRIMARY KEY, alias TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
    basis TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS unique_alias ON profiles(alias COLLATE NOCASE) WHERE alias <> '';
CREATE TABLE IF NOT EXISTS connections (
    id TEXT PRIMARY KEY, state TEXT NOT NULL, endpoint TEXT NOT NULL, model TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
    sequence INTEGER PRIMARY KEY, id TEXT NOT NULL, time TEXT NOT NULL,
    action TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_by_profile ON history(id, sequence);
"""


def canonical(name):
    return re.sub(r"[^a-z0-9]", "", name.casefold())


class DeviceProfiles:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def database(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=3)) as connection, connection:
            connection.executescript(SCHEMA)
            yield connection

    @staticmethod
    def event(connection, key, time, action, detail):
        connection.execute("INSERT INTO history (id,time,action,detail) VALUES (?,?,?,?)", (key, time, action, detail))

    def change(self, key, *, alias=None, model=None, basis=None):
        with self.database() as connection:
            connection.execute("BEGIN IMMEDIATE")
            before = connection.execute("SELECT alias,model,basis FROM profiles WHERE id=?", (key,)).fetchone()
            old_alias, old_model, old_basis = before or ("", "", "")
            new_alias = old_alias if alias is None else alias.strip()
            new_model = old_model if model is None else model.strip()
            new_basis = old_basis if basis is None else basis.strip()
            if len(new_alias) > 60 or len(new_model) > 100 or len(new_basis) > 240:
                raise ValueError("Имя до 60 символов, модель до 100, основание до 240")
            if new_model and not new_basis:
                raise ValueError("Укажите основание подтверждения модели")
            aliases = connection.execute("SELECT alias FROM profiles WHERE id<>? AND alias<>''", (key,))
            if new_alias and any(existing.casefold() == new_alias.casefold() for (existing,) in aliases):
                raise ValueError("Это имя уже занято другим прибором")
            try:
                connection.execute(
                    "INSERT INTO profiles VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                    "alias=excluded.alias,model=excluded.model,basis=excluded.basis",
                    (key, new_alias, new_model, new_basis),
                )
            except sqlite3.IntegrityError as error:
                raise ValueError("Это имя уже занято другим прибором") from error
            time = timestamp()
            if new_alias != old_alias:
                self.event(connection, key, time, "Имя стенда", f"{old_alias or '—'} → {new_alias or '—'}")
            if (new_model, new_basis) != (old_model, old_basis):
                self.event(connection, key, time, "Подтверждение модели", f"{new_model or 'Снято'} · {new_basis}")

    def decorate(self, report, *, record=False):
        counts = Counter(item.key for item in report.usb)
        with self.database() as connection:
            profiles = dict((key, (alias, model, basis)) for key, alias, model, basis
                            in connection.execute("SELECT id,alias,model,basis FROM profiles"))
            if record and not any(note.startswith("Windows PnP ·") for note in report.notes):
                existing = {key: (state, endpoint, model) for key, state, endpoint, model
                            in connection.execute("SELECT id,state,endpoint,model FROM connections")}
                for item in report.usb:
                    if counts[item.key] != 1:
                        continue
                    current = item.state, item.endpoint, item.model
                    if existing.pop(item.key, None) != current:
                        detail = " · ".join(filter(None, (item.model, item.status, item.endpoint, item.evidence)))
                        self.event(connection, item.key, report.captured_at, "Состояние", detail)
                        connection.execute("INSERT OR REPLACE INTO connections VALUES (?,?,?,?)", (item.key, *current))
                for key, (state, endpoint, model) in existing.items():
                    if state != "disconnected" and key not in counts:
                        self.event(connection, key, report.captured_at, "Отключение", model)
                        connection.execute("UPDATE connections SET state='disconnected',endpoint='' WHERE id=?", (key,))
        usb = []
        ready_map = {}
        notes = list(report.notes)
        for item in report.usb:
            if counts[item.key] != 1:
                message = f"USB · {item.observed_name} · совпадают идентификаторы экземпляров"
                if message not in notes:
                    notes.append(message)
                usb.append(item)
                continue
            alias, model, basis = profiles.get(item.key, ("", "", ""))
            observed = canonical(item.expected_model)
            proposed = canonical(model)
            conflict = bool(model and item.confidence in {"model", "protocol"}
                            and observed not in proposed and proposed not in observed)
            item = replace(item, alias=alias, operator_model=model, operator_basis=basis, model_conflict=conflict)
            usb.append(item)
            if item.endpoint:
                ready_map[(item.kind, item.endpoint)] = item
        ready = []
        for device in report.ready:
            profile = ready_map.get((device.kind, device.address))
            if profile:
                device = replace(device, stable_id=profile.key, alias=profile.alias)
            elif device.stable_id.startswith("usb:"):
                device = replace(device, stable_id="", alias="")
            ready.append(device)
        return replace(report, usb=usb, ready=ready, notes=notes)

    def history(self, key=None, date_from="", date_to=""):
        filters = [("id = ?", key), ("substr(time,1,10) >= ?", date_from), ("substr(time,1,10) <= ?", date_to)]
        active = [(clause, value) for clause, value in filters if value]
        where = " WHERE " + " AND ".join(clause for clause, value in active) if active else ""
        query = "SELECT time,id,action,detail FROM history" + where + " ORDER BY sequence DESC"
        with self.database() as connection:
            return connection.execute(query, tuple(value for clause, value in active)).fetchall()

    def export_history(self, path, key=None, date_from="", date_to=""):
        with open(path, "w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, delimiter=";")
            writer.writerow(("Время", "ID экземпляра", "Событие", "Подробности"))
            writer.writerows(self.history(key, date_from, date_to))
