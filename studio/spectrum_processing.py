from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from re import sub
from uuid import uuid4


def serial_key(value):
    return sub(r"[^A-Z0-9]", "", value.upper())


def wavelength_profile(path, serial, load_table):
    path = Path(path)
    if path.suffix.casefold() == ".json":
        entry = json.loads(path.read_text(encoding="utf-8-sig"))
        try:
            if entry["version"] != 1 or serial_key(entry["serial"]) != serial_key(serial):
                raise ValueError(f"{path.name} · калибровка предназначена для другого экземпляра")
            table = (path.parent / entry["table"]).resolve()
            points = load_table(table)
            lower, upper = entry["range_nm"]
            if entry["pixels"] != len(points) or not points[0] <= lower < upper <= points[-1]:
                raise ValueError(f"{path.name} · число пикселей или диапазон не совпадают с таблицей")
        except (KeyError, TypeError) as error:
            raise ValueError(f"{path.name} · некорректный паспорт калибровки") from error
    else:
        table, points = path, load_table(path)
        lower, upper = points[0], points[-1]
    if len(points) < 2 or any(first >= second for first, second in zip(points, points[1:])):
        raise ValueError("Шкала спектрометра должна строго возрастать")
    signature = sha256(table.read_bytes()).hexdigest()
    return points, {"Калибровка": str(path), "Версия таблицы SHA-256": signature,
                    "Диапазон калибровки": f"{lower:g}…{upper:g} нм"}, (lower, upper)


def roi_ranges(text):
    intervals = []
    for row in text.split(";"):
        low, high = map(float, row.split())
        if not isfinite(low) or not isfinite(high) or low >= high:
            raise ValueError("Для области спектра укажите две возрастающие границы")
        intervals.append((low, high))
    intervals.sort()
    if any(first[1] > second[0] for first, second in zip(intervals, intervals[1:])):
        raise ValueError("Окна спектра пересекаются")
    return intervals


def spectrum_roi(x, y, text, valid=None):
    axis_min, axis_max = valid or (x[0], x[-1])
    area = 0.0
    candidates = []
    for low, high in roi_ranges(text):
        if not axis_min <= low < high <= axis_max:
            raise ValueError(f"Окно {low:g}…{high:g} выходит за границы спектра")
        for index, (first, last) in enumerate(zip(x, x[1:])):
            a, b = max(first, low), min(last, high)
            if a >= b:
                continue
            start, finish = y[index], y[index + 1]
            va = start + (finish - start) * (a - first) / (last - first)
            vb = start + (finish - start) * (b - first) / (last - first)
            area += (va + vb) * (b - a) / 2
            candidates.extend(((a, va), (b, vb)))
    peak_x, peak_y = max(candidates, key=lambda point: point[1])
    return {"Окна спектра": text, "Пик в окне": peak_x, "Высота пика": peak_y,
            "Интеграл в окне": area, "Метод интегрирования": "Трапеции с интерполяцией границ"}


@dataclass(frozen=True)
class DarkFrame:
    serial: str
    exposure_ms: float
    temperature: float | None
    time: str
    values: tuple

    @classmethod
    def create(cls, serial, exposure, temperature, data):
        return cls(serial, exposure, temperature, datetime.now(timezone.utc).isoformat(), tuple(data))

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        try:
            frame = cls(**data)
            if (not isinstance(frame.values, (list, tuple)) or not frame.values
                    or any(type(value) not in (int, float) or not isfinite(value) for value in frame.values)
                    or not isfinite(frame.exposure_ms) or frame.exposure_ms <= 0):
                raise ValueError
            observed = datetime.fromisoformat(frame.time)
            if observed.tzinfo is None or not serial_key(frame.serial):
                raise ValueError
            if frame.temperature is not None and not isfinite(frame.temperature):
                raise ValueError
        except (TypeError, ValueError, AttributeError) as error:
            raise ValueError("Файл эталонного фона повреждён") from error
        return frame

    def save(self, path):
        path = Path(path)
        temporary = path.with_suffix(f".{uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(asdict(self), ensure_ascii=False, allow_nan=False), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def subtract(self, serial, exposure, temperature, tolerance, signal):
        if (serial_key(serial) != serial_key(self.serial) or abs(exposure - self.exposure_ms) > 1e-8
                or len(signal) != len(self.values)):
            raise ValueError("Эталонный фон снят с другим экземпляром, экспозицией или размером кадра")
        if self.temperature is not None and (temperature is None or abs(temperature - self.temperature) > tolerance):
            raise ValueError("Температура вышла за окно эталонного фона")
        return [light - dark for light, dark in zip(signal, self.values, strict=True)]


def pick_exposure(acquire, minimum, maximum, peak_target, noise):
    if not minimum < maximum or not 0 <= noise < peak_target:
        raise ValueError("Проверьте диапазон экспозиций и пороги сигнала")
    history = []
    low, high = minimum, maximum
    best = None
    for index in range(12):
        exposure = low if index == 0 else high if index == 1 else (low + high) / 2
        result = acquire(exposure)
        peak = max(result.y)
        history.append((exposure, peak))
        if noise <= peak <= peak_target and (best is None or peak > best[0]):
            best = peak, exposure, result
        if peak <= peak_target:
            low = exposure
        else:
            high = exposure
        if index >= 1 and high - low <= max(low * 0.02, 0.001):
            break
    if best is None:
        raise ValueError(f"Экспозиция не найдена · пробы выдержки и пиков: {history}")
    _, exposure, result = best
    result.values.update({"Рекомендуемая экспозиция": exposure,
                          "Пробы мс/отсч.": " · ".join(f"{time:g}/{peak:g}" for time, peak in history)})
    result.units["Рекомендуемая экспозиция"] = "мс"
    return result
