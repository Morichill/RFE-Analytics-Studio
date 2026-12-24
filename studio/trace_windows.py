import csv
from dataclasses import dataclass
from itertools import islice


CHUNK_ROWS = 4096
MAX_CHUNKS = 16384


@dataclass(frozen=True)
class TraceWindow:
    offset: int
    count: int
    lowest: float
    highest: float


class WindowBuilder:
    def __init__(self):
        self.windows = []
        self.offset = 0
        self.count = 0
        self.lowest = self.highest = None
        self.full = False

    def begin(self, offset, check):
        if self.count:
            self.finish()
        self.offset = offset()
        check()

    def add(self, x, matches):
        self.count += 1
        if matches and x is not None:
            self.lowest = x if self.lowest is None else min(self.lowest, x)
            self.highest = x if self.highest is None else max(self.highest, x)

    def finish(self):
        if self.lowest is not None and not self.full:
            if len(self.windows) >= MAX_CHUNKS:
                self.windows.clear()
                self.full = True
            else:
                self.windows.append(TraceWindow(self.offset, self.count, self.lowest, self.highest))
        self.lowest = self.highest = None
        self.count = 0

    def result(self):
        self.finish()
        return None if self.full else tuple(self.windows)


def csv_reader(stream):
    # A readline iterator keeps tell() usable with Python's text decoder and multiline CSV.
    return csv.reader(iter(stream.readline, ""), delimiter=";")


def chunked_rows(stream, reader, columns, builder, check_cancel):
    while True:
        builder.begin(stream.tell, check_cancel)
        for row in islice(reader, CHUNK_ROWS):
            yield row, len(row) == len(columns)
        if builder.count < CHUNK_ROWS:
            return


def window_rows(stream, columns, windows, region, check_cancel):
    lo, hi = region
    for window in windows:
        if window.highest < lo or window.lowest > hi:
            continue
        check_cancel()
        stream.seek(window.offset)
        for row in islice(csv_reader(stream), window.count):
            if len(row) == len(columns):
                yield row
