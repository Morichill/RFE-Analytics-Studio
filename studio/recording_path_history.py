from contextlib import ExitStack, contextmanager
from datetime import datetime
import json
from pathlib import Path
from uuid import uuid4

from .archive_files import POINTER
from .file_io import atomic_json
from .resource_lock import resource_lease


HISTORY = ".rfe-recording-path-history.json"


def read_pointer(path):
    if (path.name != POINTER or not path.is_absolute() or path.is_symlink()
            or path.parent.is_symlink() or path.parent.is_junction()):
        raise ValueError(f"Недопустимый путь указателя · {path}")
    return json.loads(path.read_text(encoding="utf-8-sig"))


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

    def operation(self, kind, *, undo_of=None):
        operation = {"id": uuid4().hex, "time": datetime.now().astimezone().isoformat(),
                     "kind": kind, "undo_of": undo_of, "entries": []}

        def change(pointer, before, after):
            if not operation["entries"]:
                self.operations.append(operation)
            entry = {"pointer": str(pointer), "before": before, "after": after, "status": "pending"}
            operation["entries"].append(entry)
            self.persist()
            atomic_json(pointer, after)
            entry["status"] = "saved"
            self.persist()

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
                     "new_path": row["after"]["target"], "status": row["status"]} for row in op["entries"]]}
                    for op in reversed(self.operations)]}

    def undo(self, batch_id):
        from .lifecycle import locked

        current_batch, remaining = self.undoable_batch()
        if not remaining or current_batch != batch_id:
            raise ValueError("Пакет сохранения изменился. Откройте журнал заново.")
        with ExitStack() as locks:
            for row in sorted(remaining, key=lambda row: row["pointer"]):
                pointer = Path(row["pointer"])
                locks.enter_context(locked(pointer.parent, "Отмена пакетного сохранения путей"))
                if read_pointer(pointer) != row["after"]:
                    raise ValueError(f"Указатель записи изменился после сохранения · {pointer}")
            change = self.operation("undo", undo_of=batch_id)
            for row in remaining:
                change(Path(row["pointer"]), row["after"], row["before"])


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
