from dataclasses import dataclass
import json
from math import isfinite, sqrt
from pathlib import Path

from .datasets import file_digest
from .model import Result, pause


@dataclass(frozen=True)
class VirtualSample:
    name: str
    capacitance_f: float
    series_ohm: float
    load_ohm: float
    spectrum_scale: float
    signal_hz: float
    signal_peak_v: float


PROFILES = {
    item.name: item for item in (VirtualSample("RC 47 нФ", 47e-9, 180, 1000, 1, 1000, 1),
                                 VirtualSample("RC 100 нФ", 100e-9, 90, 2200, 0.6, 2500, 0.5),
                                 VirtualSample("RC 10 нФ", 10e-9, 330, 470, 1.3, 500, 1.5))
}
TUTORIAL = (
    ("Начало", "Откройте «Подключения» и проверьте список виртуальных приборов."),
    ("Измерение", "На панели Rigol откройте «Осциллограмма» и снимите кадр CH1."),
    ("Эксперимент", "На рабочем столе загрузите демо-сценарий, затем выполните его."),
    ("Результаты", "Откройте сохранённый прогон и сравните графики с исходными измерениями."),
)


@dataclass(frozen=True)
class Fault:
    kind: str
    after: int
    mode: str
    seconds: float = 0.0

    def normalized(self):
        if self.kind not in {"e7", "gw", "owon", "s100", "rigol"} or self.mode not in {
            "disconnect", "overload", "timeout"
        } or type(self.after) is not int or self.after < 1 or not 0 <= self.seconds <= 60:
            raise ValueError("Укажите прибор, порядковый номер операции и тип отказа")
        return self


class Replay:
    def __init__(self, path):
        source = Path(path)
        if source.stat().st_size > 64 * 1024 * 1024:
            raise ValueError("Запись обмена больше 64 МиБ")
        data = json.loads(source.read_text(encoding="utf-8-sig"))
        if data.get("schema") != 1 or not isinstance(data.get("frames"), list) or not data["frames"]:
            raise ValueError("Требуется запись обмена версии 1")
        self.frames = iter(data["frames"])
        self.index = 0
        self.source = file_digest(source)

    def execute(self, device, action, args, cancel):
        frame = next(self.frames, None)
        self.index += 1
        if frame is None or (frame.get("kind"), frame.get("action"), frame.get("args")) != (device.kind, action, args):
            raise ValueError(f"Запись {self.index} · операция {device.kind}/{action} отличается от сохранённой")
        delay = frame.get("seconds", 0)
        if type(delay) not in (int, float) or not 0 <= delay <= 60:
            raise ValueError(f"Запись {self.index} · некорректная задержка")
        pause(cancel, delay)
        result = Result(**frame["result"])
        result.values.update({"Источник симуляции": "Запись обмена", "Запись обмена SHA256": self.source,
                              "Номер кадра записи": self.index})
        yield result


def calibrate_reference(model, reference, source_hashes, expected_unit):
    pairs = sorted(set((float(x), float(y)) for x, y in zip(model.x, model.y, strict=True)))
    if len(pairs) < 2 or not model.axis_x or model.axis_x != reference.axis_x or not expected_unit:
        raise ValueError("Требуются общие единицы и два ряда с совместимой осью")
    from bisect import bisect_left
    xs = [x for x, _ in pairs]
    points = []
    outside = 0
    for x, actual in zip(reference.x, reference.y, strict=True):
        if not isfinite(x) or not isfinite(actual) or x < xs[0] or x > xs[-1]:
            outside += 1
            continue
        end = bisect_left(xs, x)
        if xs[end] == x:
            estimated = pairs[end][1]
        else:
            lo, a = pairs[end - 1]
            hi, b = pairs[end]
            estimated = a + (b - a) * (x - lo) / (hi - lo)
        points.append((estimated, actual))
    if len(points) < 3:
        raise ValueError("Нужно минимум три измеренных точки внутри общей области модели")
    xp = sum(x for x, _ in points) / len(points)
    yp = sum(y for _, y in points) / len(points)
    energy = sum((x - xp) ** 2 for x, _ in points)
    if energy == 0:
        raise ValueError("Постоянный эталонный сигнал не позволяет оценить коэффициент")
    gain = sum((x - xp) * (y - yp) for x, y in points) / energy
    offset = yp - gain * xp
    deviation = sqrt(sum((gain * x + offset - y) ** 2 for x, y in points) / len(points))
    return {"schema": 1, "model": "gain*x + offset", "gain": gain, "offset": offset, "unit": expected_unit,
            "rmse": deviation, "points": len(points), "outside": outside, "axis": model.axis_x,
            "valid_input_range": [xs[0], xs[-1]], "sources": source_hashes}
