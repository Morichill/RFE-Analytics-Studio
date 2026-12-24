from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
from threading import Lock
from time import perf_counter


@dataclass(frozen=True)
class SyncSettings:
    source: str = "host"
    offset_ms: float = 0
    uncertainty_ms: float = 0
    match: str = "event"
    window_ms: float = 100

    def normalized(self):
        bounds = ((self.offset_ms, -60000, 60000), (self.uncertainty_ms, 0, 60000), (self.window_ms, 0.001, 60000))
        if (self.source not in ("host", "calibrated_host") or self.match not in ("event", "time")
                or any(type(value) not in (int, float) or not isfinite(value) or not low <= value <= high
                       for value, low, high in bounds)):
            raise ValueError("Некорректные настройки источника времени или окна сопоставления")
        return self


class RunClock:
    def __init__(self, settings):
        self.settings = settings
        self.origin = perf_counter()
        self.wall = self.utc_now()
        self.drift = 0.0
        self.jumps = []
        self.lock = Lock()

    @staticmethod
    def utc_now():
        return datetime.now(timezone.utc)

    def mark(self):
        tick = perf_counter()
        anchor = self.wall + timedelta(seconds=tick - self.origin)
        actual = self.utc_now()
        drift = (actual - anchor).total_seconds()
        with self.lock:
            if abs(drift - self.drift) >= 0.25:
                self.jumps.append({"previous_ms": round(self.drift * 1000, 3), "current_ms": round(drift * 1000, 3),
                                   "wall_at": actual.isoformat(timespec="milliseconds")})
                self.drift = drift
        offset = self.settings.offset_ms if self.settings.source == "calibrated_host" else 0
        return tick, (anchor + timedelta(milliseconds=offset)).isoformat(timespec="microseconds")

    def drain(self):
        with self.lock:
            jumps, self.jumps = self.jumps, []
            return jumps


def associate(rows, timings, settings):
    remaining = {row: dict(enumerate(timings.get(row, ()), 1)) for row in rows}
    base = rows[0]
    matches = []
    for measurement, reference in remaining.pop(base).items():
        linked, missing = [{"step": base, "measurement": measurement, "offset_ms": 0.0}], []
        for row, candidates in remaining.items():
            if settings.match == "event":
                chosen = measurement if measurement in candidates else None
            else:
                chosen = min(candidates, key=lambda count: (abs(candidates[count] - reference), count), default=None)
                if chosen is not None and abs(candidates[chosen] - reference) * 1000 > settings.window_ms:
                    chosen = None
            if chosen is None:
                missing.append(row)
            else:
                offset = (candidates.pop(chosen) - reference) * 1000
                linked.append({"step": row, "measurement": chosen, "offset_ms": round(offset, 3)})
        matches.append({"readings": linked, "missing_steps": missing})
    unmatched = [{"step": row, "measurement": number} for row, candidates in remaining.items() for number in candidates]
    return matches, unmatched
