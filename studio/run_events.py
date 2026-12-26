from contextlib import contextmanager
from datetime import datetime
import json
import logging
from math import isfinite
from pathlib import Path
from threading import Lock
from time import monotonic

from .model import pause


JOURNAL_SCHEMA = 1
STATUS_EVENTS = frozenset({
    "start", "cycle", "step", "step_interval", "skipped", "pause", "resume", "operator_wait",
    "operator_decision", "simulation_issue", "failure_details", "analysis_check", "finish",
})
OUTCOMES = frozenset({"completed", "failed", "cancelled", "out_of_limit"})


class RunEvents:
    """Deliver read-only journal records to fast callbacks on the producer thread."""

    def __init__(self):
        self.lock = Lock()
        self.subscribers = {}

    @contextmanager
    def subscribe(self, callback, *, status_only=False):
        token = object()
        with self.lock:
            self.subscribers[token] = callback, status_only
        try:
            yield
        finally:
            with self.lock:
                del self.subscribers[token]

    def publish(self, record):
        with self.lock:
            subscribers = tuple(self.subscribers.values())
        for callback, status_only in subscribers:
            if not status_only or record["event"] in STATUS_EVENTS:
                try:
                    callback(record)
                except Exception:
                    logging.getLogger(__name__).exception("Run event subscriber failed")


class RunJournal:
    def __init__(self, stream, run_id, subscribers=None):
        self.stream = stream
        self.run_id = run_id
        self.subscribers = subscribers
        self.seq = 0
        self.started = monotonic()

    def append(self, data):
        record = {**data, "schema": JOURNAL_SCHEMA, "run_id": self.run_id, "seq": self.seq + 1,
                  "offset_s": round(monotonic() - self.started, 6)}
        self.stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
        self.stream.flush()
        self.seq = record["seq"]
        if self.subscribers is not None:
            self.subscribers.publish(record)


def replay_journal(source, cancel, events, speed=0):
    """Publish recorded events in order. A journal without a finish remains interrupted."""
    if not isfinite(speed) or not 0 <= speed <= 10:
        raise ValueError("Скорость повтора должна быть от 0 до 10")
    path = Path(source)
    if path.is_dir():
        path /= "journal.jsonl"
    count, previous = 0, 0.0
    version = run_id = legacy_start = None
    outcome = "interrupted"
    with path.open("rb") as file:
        for row, line in enumerate(file, 1):
            pause(cancel)
            if not line.strip():
                continue
            try:
                try:
                    record = json.loads(line.decode("utf-8-sig" if row == 1 else "utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    if count and outcome == "interrupted" and not line.endswith(b"\n"):
                        break
                    raise
                event = record["event"]
                schema = record.get("schema", 0)
                if type(schema) is not int or schema not in (0, JOURNAL_SCHEMA):
                    raise ValueError("Неизвестная версия событий")
                if count == 0:
                    if event != "start":
                        raise ValueError("Отсутствует начало прогона")
                    version = schema
                    run_id = record["run_id"] if version else path.parent.name
                if (schema != version or not isinstance(event, str) or not event
                        or (event == "start" and count) or outcome != "interrupted"):
                    raise ValueError("Нарушена последовательность событий")
                if version:
                    offset = record["offset_s"]
                    if (not isinstance(run_id, str) or not run_id or record["run_id"] != run_id
                            or type(record["seq"]) is not int or record["seq"] != count + 1
                            or type(offset) not in (int, float) or not isfinite(offset) or offset < previous):
                        raise ValueError("Нарушена последовательность событий")
                else:
                    offset = previous
                    if stamp := record.get("time"):
                        try:
                            current = datetime.fromisoformat(stamp).timestamp()
                            if legacy_start is None:
                                legacy_start = current
                            offset = max(previous, current - legacy_start)
                        except (ValueError, TypeError, OSError, OverflowError):
                            pass
                    record.update(schema=JOURNAL_SCHEMA, run_id=run_id, seq=count + 1, offset_s=offset)
                if event == "finish":
                    outcome = record["status"]
                    if outcome not in OUTCOMES:
                        raise ValueError("Неизвестный итог прогона")
                json.dumps(record, allow_nan=False)
            except (TypeError, KeyError, ValueError, OverflowError) as error:
                raise ValueError(f"{path.name}:{row} · {error}") from error
            if speed and count:
                try:
                    pause(cancel, (offset - previous) / speed)
                except OverflowError as error:
                    raise ValueError(f"{path.name}:{row} · Интервал повтора слишком велик") from error
            events.publish(record)
            previous = offset
            count += 1
    if not count:
        raise ValueError("Журнал прогона пуст")
    return {"run_id": run_id, "run_status": outcome, "records": count, "source_schema": version,
            "journal": str(path.resolve())}
