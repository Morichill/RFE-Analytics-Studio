from collections import deque
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from .performance import Timings


DISPLAY_EVENTS = frozenset({"step", "step_done", "step_limit", "step_skipped", "step_interval",
                            "result", "branch", "loop", "monitor", "retry"})


@dataclass(frozen=True)
class TelemetrySettings:
    capacity: int = 256
    interval_ms: int = 80
    point_limit: int = 250_000
    profile_every: int = 8

    def normalized(self):
        if (type(self.capacity) is not int or not 16 <= self.capacity <= 4096
                or type(self.interval_ms) is not int or not 20 <= self.interval_ms <= 1000):
            raise ValueError("Для экрана укажите буфер 16–4096 событий и интервал 20–1000 мс")
        if type(self.point_limit) is not int or not 1_000 <= self.point_limit <= 1_000_000:
            raise ValueError("Для экрана укажите буфер от 1000 до 1 000 000 точек.")
        if type(self.profile_every) is not int or not 0 <= self.profile_every <= 1024:
            raise ValueError("Шаг профилирования должен быть от 0 до 1024.")
        return self


class Telemetry:
    def __init__(self, settings):
        self.settings = settings.normalized()
        self.queue = deque()
        self.lock = Lock()
        self.received = 0
        self.delivered = 0
        self.dropped = 0
        self.peak = 0
        self.latency = 0.0
        self.last_lag = 0.0
        self.samples = 0
        self.peak_samples = 0
        self.timings = Timings(sample_every=self.settings.profile_every)

    def put(self, event, data):
        if event == "result":
            result = data[3]
            samples = len(result.x) + len(result.y) + sum(len(row) for row in result.traces.values())
        else:
            samples = 0
        with self.lock:
            self.received += 1
            if samples > self.settings.point_limit:
                self.dropped += 1
                return
            while len(self.queue) >= self.settings.capacity or self.samples + samples > self.settings.point_limit:
                self.samples -= self.queue.popleft()[3]
                self.dropped += 1
            self.samples += samples
            self.peak_samples = max(self.peak_samples, self.samples)
            self.queue.append((monotonic(), event, data, samples))
            self.peak = max(len(self.queue), self.peak)

    def take(self, maximum=40):
        with self.lock:
            batch = tuple(self.queue.popleft() for _ in range(min(maximum, len(self.queue))))
            self.samples -= sum(item[3] for item in batch)
            self.delivered += len(batch)
            if batch:
                self.last_lag = monotonic() - batch[0][0]
                self.latency = max(self.latency, self.last_lag)
        return tuple((event, data) for _, event, data, _ in batch)

    def summary(self):
        with self.lock:
            lag = monotonic() - self.queue[0][0] if self.queue else self.last_lag
            status = "Экран отстаёт" if self.queue and lag > 3 * self.settings.interval_ms / 1000 else "Поток экрана"
            return (f"{status}\n"
                    f"В очереди {len(self.queue)} / {self.settings.capacity} · пик {self.peak}\n"
                    f"Получено {self.received} · показано {self.delivered} · пропущено на экране {self.dropped}\n"
                    f"Точек в буфере {self.samples} / {self.settings.point_limit} · пик {self.peak_samples}\n"
                    f"Задержка {lag * 1000:.0f} мс · пик {self.latency * 1000:.0f} мс")
