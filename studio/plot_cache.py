from collections import OrderedDict
from sys import getsizeof
from threading import Lock


class PlotCache:
    def __init__(self, budget=32 * 1024 * 1024):
        if budget < 1:
            raise ValueError("Cache budget must be positive")
        self.budget = budget
        self.entries = OrderedDict()
        self.lock = Lock()
        self.used = self.peak = 0
        self.hits = self.misses = self.evicted = self.oversize = 0

    def get(self, key):
        with self.lock:
            if key not in self.entries:
                self.misses += 1
                return None
            self.hits += 1
            self.entries.move_to_end(key)
            return self.entries[key][0]

    def put(self, key, value, weight):
        with self.lock:
            if weight > self.budget:
                self.oversize += 1
                return
            old = self.entries.pop(key, None)
            if old:
                self.used -= old[1]
            while self.used + weight > self.budget:
                _, (_, cost) = self.entries.popitem(last=False)
                self.used -= cost
                self.evicted += 1
            self.entries[key] = value, weight
            self.used += weight
            self.peak = max(self.peak, self.used)

    def report(self):
        with self.lock:
            return {"limit_bytes": self.budget, "used_bytes": self.used, "peak_bytes": self.peak,
                    "entries": len(self.entries), "hits": self.hits, "misses": self.misses,
                    "evicted": self.evicted, "oversize": self.oversize}


def weight_series(data):
    return (1024 + sum(getsizeof(axis) + len(axis) * getsizeof(0.0) for axis in (data.x, data.y))
            + getsizeof(data.rows) + sum(getsizeof(row) + sum(map(getsizeof, row)) for row in data.rows))


def weight_index(index):
    return getsizeof(index) + sum(
        512 + sum(map(getsizeof, (series.instrument, series.step, series.address, series.action,
                                  series.parameter, series.axis_x, series.axis_y)))
        + getsizeof(cycles) + len(cycles) * getsizeof(0) for series, cycles in index.items())
