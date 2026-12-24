from collections import Counter
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import traceback
from uuid import uuid4

from .datasets import atomic_json
from .support import timestamp


HISTORY_LIMIT = 200
RECORD_LIMIT = 16 * 1024


@dataclass(frozen=True)
class Problem:
    version: str
    time: str
    exception: str
    last_step: int | None
    origin: tuple[str, ...]
    operation: str

    @classmethod
    def capture(cls, error, operation, last_step=None):
        from .releases import VERSION

        frames = traceback.extract_tb(error.__traceback__, limit=-8)
        origin = tuple(f"{Path(frame.filename).name}:{frame.name}:{frame.lineno}" for frame in frames)
        return cls(VERSION, timestamp(), type(error).__name__, last_step, origin, operation)


class ProblemHistory:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.handler_failures = 0

    def files(self):
        return sorted(self.directory.glob("crash-*.json"),
                      key=lambda path: path.stat().st_mtime_ns, reverse=True)

    def save(self, problem):
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            atomic_json(self.directory / f"crash-{uuid4().hex}.json", {"schema": 2, **asdict(problem)})
            for old in self.files()[HISTORY_LIMIT:]:
                old.unlink(missing_ok=True)
        except Exception:
            self.handler_failures += 1
            return False
        return True

    def capture(self, error, operation, last_step=None):
        try:
            problem = Problem.capture(error, operation, last_step)
        except Exception:
            self.handler_failures += 1
            return False
        return self.save(problem)

    def snapshot(self):
        groups = {}
        counts = Counter()
        unreadable = 0
        try:
            files = self.files()[:HISTORY_LIMIT]
        except OSError:
            return [], 1
        for path in files:
            try:
                with path.open("rb") as stream:
                    raw = stream.read(RECORD_LIMIT + 1)
                if len(raw) > RECORD_LIMIT:
                    raise ValueError
                data = json.loads(raw)
                exception, origin = data["exception"], data["origin"]
                if not isinstance(exception, str) or not isinstance(origin, list) or not all(
                        isinstance(frame, str) for frame in origin):
                    raise ValueError
                version = data.get("version") if data.get("schema") == 2 else None
                operation = data.get("operation")
                step = data.get("last_step")
                if data.get("schema") != 2 and type(step) is int:
                    step += 1
                key = (exception, tuple(origin), operation)
                counts[key] += 1
                groups.setdefault(key, {"version": version, "exception": exception, "origin": origin,
                                        "operation": operation, "last_step": step, "last_seen": data.get("time")})
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                unreadable += 1
        return [groups[key] | {"count": count} for key, count in counts.most_common()], unreadable
