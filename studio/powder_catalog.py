"""Read the user's fixed-width PDF-2 catalog in place, without a vendor installation."""
from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass(frozen=True)
class Reflection:
    d: float
    intensity: float  # relative to the strongest line, 0..1
    hkl: str = ""


@dataclass(frozen=True)
class PowderCard:
    number: str
    name: str
    formula: str
    rir: float | None
    lines: tuple[Reflection, ...]


def catalog_file(location):
    path = Path(location)
    if path.is_file():
        return path
    for folder in (path, path / "PDF2", path / "Pcpdfwin" / "PDF2", path / "pdf2", path / "pcpdfwin" / "pdf2"):
        for name in ("PDF2.DAT", "pdf2.dat"):
            if (folder / name).is_file():
                return folder / name
    raise ValueError("В выбранной папке не найден PDF2.DAT.")


# Three fixed-width reflection slots per type I record. Last nine bytes identify every record.
_SLOT = np.dtype([("d", "S7"), ("height", "S3"), ("flag", "S1"), ("hkl", "S9"), ("extra", "S3")])
_ROW = np.dtype([("slots", _SLOT, 3), ("sequence", "S2"), ("state", "S1"),
                 ("number", "S6"), ("system", "S1"), ("kind", "S1")])


def _values(slots):
    d = slots["d"].astype(float)
    intensity = slots["height"].astype(float)
    intensity[slots["flag"] == b"L"] *= 0.5
    if np.any(~np.isfinite(d) | (d <= 0) | ~np.isfinite(intensity) | (intensity < 0)):
        raise ValueError("Некорректная строка рефлексов PDF‑2.")
    return d, intensity


def _text(raw):
    return raw.decode("latin1").strip()


def _indices(raw):
    return " ".join(_text(raw[i:i + 3]) for i in (0, 3, 6)).strip()


class PowderCatalog:
    def __init__(self, path):
        self.path = catalog_file(path)
        size = self.path.stat().st_size
        if not size or size % _ROW.itemsize:
            raise ValueError("Ожидается PDF2.DAT с записями по 80 байт.")
        rows = np.memmap(self.path, mode="r", dtype=_ROW)
        starts = np.flatnonzero(rows["kind"] == b"1")
        if (not len(starts) or starts[0] != 0 or rows[-1]["kind"] != b"K"
                or not np.all(np.isin(rows["state"], (b"P", b"D")))):
            raise ValueError("Неподдерживаемая структура PDF‑2.")
        active = rows["state"][starts] == b"P"
        self.starts = starts[active]
        self.ends = np.r_[starts[1:], len(rows)][active]
        if not len(self.starts) or np.any(rows["kind"][self.ends - 1] != b"K"):
            raise ValueError("Не найдены полные действующие карточки PDF‑2.")
        self.numbers = [_text(n) for n in rows["number"][self.starts]]
        self.names = [""] * len(self.starts)
        self.formulas = [""] * len(self.starts)
        text_rows = rows.view("S80")
        for kind, field in ((b"6", self.names), (b"7", self.formulas)):
            positions = np.flatnonzero((rows["kind"] == kind) & (rows["state"] == b"P"))
            owners = np.searchsorted(self.starts, positions, side="right") - 1
            for index, record in zip(owners, text_rows[positions]):
                value = _text(record[:68])
                if value:
                    field[index] += (" / " if field[index] else "") + value
        self.keys = [(code + " " + name.casefold() + " " + formula.casefold().replace(" ", ""))
                     for code, name, formula in zip(self.numbers, self.names, self.formulas)]
        self._index = None

    def find(self, query):
        key = query.casefold().strip()
        if not key:
            return []
        compact = key.replace(" ", "").replace("-", "")
        if not compact:
            return []
        results = []
        for i, words in enumerate(self.keys):
            if key in words or compact in words:
                exact = compact in (self.numbers[i], self.formulas[i].casefold().replace(" ", ""))
                results.append((not exact, i))
        return [i for _, i in sorted(results)]

    def card(self, index):
        start, end = int(self.starts[index]), int(self.ends[index])
        rows = np.fromfile(self.path, dtype=_ROW, offset=start * 80, count=end - start)
        if len(rows) != end - start or np.any(rows["number"] != self.numbers[index].encode()):
            raise ValueError("Карточка изменилась или повреждена. Откройте каталог заново.")
        header = rows[rows["kind"] == b"G"].view("S80")
        rir = None
        if len(header):
            value = header[0][3:10].strip()
            if value and value.replace(b".", b"", 1).isdigit() and float(value) > 0:
                rir = float(value)
        slots = rows["slots"][rows["kind"] == b"I"].reshape(-1)
        slots = slots[slots["d"] != b"       "]
        d, height = _values(slots)
        peak = height.max(initial=0)
        lines = tuple(Reflection(float(x), float(y / peak), _indices(hkl))
                      for x, y, hkl in zip(d, height, slots["hkl"]) if y > 0)
        code = self.numbers[index]
        return PowderCard(f"{code[:2]}-{code[2:]}", self.names[index], self.formulas[index], rir, lines)

    def reflection_index(self):
        """Compact arrays, grouped by card. Only build on the first pattern search."""
        if self._index is None:
            rows = np.memmap(self.path, mode="r", dtype=_ROW)
            blocks = []
            for start in range(0, len(rows), 150_000):
                block = rows[start:start + 150_000]
                positions = np.flatnonzero((block["state"] == b"P") & (block["kind"] == b"I"))
                slots = block["slots"][positions]
                line, column = np.nonzero(slots["d"] != b"       ")
                d, height = _values(slots[line, column])
                owner = np.searchsorted(self.starts, start + positions[line], side="right") - 1
                blocks.append((owner.astype(np.int32), d.astype(np.float32), height.astype(np.float32)))
            ids, d, height = (np.concatenate(parts) for parts in zip(*blocks))
            strongest = np.zeros(len(self.starts), dtype=np.float32)
            np.maximum.at(strongest, ids, height)
            height /= np.maximum(strongest[ids], 1)
            self._index = ids, d, height
        return self._index
