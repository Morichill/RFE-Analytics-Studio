from contextlib import ExitStack, contextmanager
from datetime import datetime
import json
from pathlib import Path
from uuid import uuid4

from .archive_files import POINTER
from .file_io import atomic_json
from .resource_lock import ResourceBusy, resource_lease


HISTORY = ".rfe-recording-path-history.json"


def read_pointer(path):
    if (path.name != POINTER or not path.is_absolute() or path.is_symlink()
            or path.parent.is_symlink() or path.parent.is_junction()):
        raise ValueError(f"Недопустимый путь указателя · {path}")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("target"), str):
        raise ValueError(f"Некорректный указатель длительной записи · {path}")
    return data


def undo_row(entry):
    pointer = Path(entry["pointer"])
    row = {"pointer": str(pointer), "current_path": None, "restore_path": entry["before"]["target"]}
    try:
        current = read_pointer(pointer)
    except (OSError, ValueError) as error:
        return {**row, "conflict": str(error)}
    conflict = "" if current == entry["after"] else f"Указатель записи изменился после сохранения · {pointer}"
    return {**row, "current_path": current["target"], "conflict": conflict}


def undo_chain(operations, operation_id):
    """Build the chronological chain and its last known outcome for each recording."""
    roots = {}
    attempts = []
    for operation in reversed(operations):
        if operation["kind"] != "undo":
            continue
        key = operation["id"]
        roots[key] = roots.get(operation.get("retry_of"), key)
        attempts.append(operation)
    if operation_id not in roots:
        raise ValueError("Операция отмены не найдена в журнале.")
    root = roots[operation_id]
    chain = [attempt for attempt in attempts if roots[attempt["id"]] == root]
    outcomes = {row["pointer"]: row for attempt in chain for row in attempt["entries"]}
    batch = chain[0]["undo_of"]
    for attempt in attempts:
        if attempt["undo_of"] != batch:
            continue
        for row in attempt["entries"]:
            if row["pointer"] in outcomes and row["status"] == "saved":
                outcomes[row["pointer"]] = row
    return chain, list(outcomes.values())


class RecordingPathHistory:
    def __init__(self, path, operations):
        self.path = path
        self.operations = operations

    def persist(self):
        atomic_json(self.path, {"schema": 1, "operations": self.operations})

    def recover(self):
        from .lifecycle import locked

        for operation in self.operations:
            for entry in operation["entries"]:
                if entry["status"] != "pending":
                    continue
                pointer = Path(entry["pointer"])
                with locked(pointer.parent, "Восстановление журнала путей"):
                    try:
                        current = read_pointer(pointer)
                    except (FileNotFoundError, ValueError):
                        current = None
                    entry["status"] = ("saved" if current == entry["after"] else
                                       "not_applied" if current == entry["before"] else "conflict")
                    self.persist()

    def operation(self, kind, *, undo_of=None, retry_of=None):
        operation = {"id": uuid4().hex, "time": datetime.now().astimezone().isoformat(),
                     "kind": kind, "undo_of": undo_of, "entries": []}
        if retry_of is not None:
            operation["retry_of"] = retry_of

        def change(pointer, before, after, *, conflict=""):
            if not operation["entries"]:
                self.operations.append(operation)
            entry = {"pointer": str(pointer), "before": before, "after": after,
                     "status": "conflict" if conflict else "pending"}
            if conflict:
                entry["message"] = conflict
            operation["entries"].append(entry)
            self.persist()
            if conflict:
                return operation["id"]
            atomic_json(pointer, after)
            entry["status"] = "saved"
            self.persist()
            return operation["id"]

        return change

    def undoable_batch(self):
        batch = next((op for op in reversed(self.operations)
                      if op["kind"] == "batch" and any(row["status"] == "saved" for row in op["entries"])), None)
        if batch is None:
            return None, []
        undone = {row["pointer"] for op in self.operations if op["undo_of"] == batch["id"]
                  for row in op["entries"] if row["status"] == "saved"}
        return batch["id"], [row for row in batch["entries"]
                             if row["status"] == "saved" and row["pointer"] not in undone]

    def report(self):
        batch, remaining = self.undoable_batch()
        return {"undo_batch": batch if remaining else None, "undo_count": len(remaining),
                "operations": [{**op, "entries": [
                    {"pointer": row["pointer"], "old_path": row["before"]["target"],
                     "new_path": row["after"]["target"], "status": row["status"],
                     **({"message": row["message"]} if "message" in row else {})} for row in op["entries"]]}
                    for op in reversed(self.operations)]}

    def batch_entries(self, batch_id):
        current_batch, remaining = self.undoable_batch()
        if not remaining or current_batch != batch_id:
            raise ValueError("Пакет сохранения изменился. Откройте журнал заново.")
        return remaining

    def preview_undo(self, batch_id):
        return {"batch": batch_id, "rows": [undo_row(entry) for entry in self.batch_entries(batch_id)]}

    def retry_undo(self, operation_id):
        operation = next((row for row in self.operations
                          if row["id"] == operation_id and row["kind"] == "undo"), None)
        if operation is None:
            raise ValueError("Операция отмены не найдена в журнале.")
        batch_id = operation["undo_of"]
        remaining = {row["pointer"] for row in self.batch_entries(batch_id)}
        skipped = [row["pointer"] for row in operation["entries"]
                   if row["status"] == "conflict" and row["pointer"] in remaining]
        if not skipped:
            raise ValueError("В этой операции нет оставшихся пропущенных записей.")
        return self.undo(batch_id, skipped, retry_of=operation_id)

    def retry_undo_chain(self, operation_id, pointers=None):
        attempts, outcomes = undo_chain(list(reversed(self.operations)), operation_id)
        latest = attempts[-1]
        batch_id = latest["undo_of"]
        remaining = {row["pointer"] for row in self.batch_entries(batch_id)}
        conflicts = [row["pointer"] for row in outcomes
                     if row["status"] == "conflict" and row["pointer"] in remaining]
        if pointers is not None:
            selected = set(pointers)
            chain_pointers = {row["pointer"] for row in outcomes}
            if not selected or not selected.issubset(chain_pointers):
                raise ValueError("Выберите конфликтные записи этой цепочки.")
            conflicts = [pointer for pointer in conflicts if pointer in selected]
        if not conflicts:
            raise ValueError("В этой цепочке нет оставшихся конфликтов.")
        return self.undo(batch_id, conflicts, retry_of=latest["id"])

    def undo(self, batch_id, pointers, *, retry_of=None):
        from .lifecycle import locked

        remaining = self.batch_entries(batch_id)
        selected = set(pointers)
        if not selected or not selected.issubset({row["pointer"] for row in remaining}):
            raise ValueError("Выберите оставшиеся записи в предпросмотре отмены.")
        change = self.operation("undo", undo_of=batch_id, retry_of=retry_of)
        operation_id = None
        for row in remaining:
            if row["pointer"] not in selected:
                continue
            pointer = Path(row["pointer"])
            with ExitStack() as locks:
                try:
                    locks.enter_context(locked(pointer.parent, "Отмена пакетного сохранения путей"))
                except (OSError, ResourceBusy) as error:
                    conflict = str(error)
                else:
                    conflict = undo_row(row)["conflict"]
                operation_id = change(pointer, row["after"], row["before"], conflict=conflict)
        return operation_id


@contextmanager
def recording_path_history(archive):
    root = Path(archive).resolve()
    path = root / HISTORY
    with resource_lease(str(path), "Журнал путей внешних записей", root / ".rfe-locks"):
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("operations"), list):
                raise ValueError("Неизвестный формат журнала путей")
            operations = data["operations"]
        else:
            operations = []
        history = RecordingPathHistory(path, operations)
        history.recover()
        yield history
