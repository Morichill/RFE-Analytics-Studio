from dataclasses import asdict, dataclass
import json
from math import isfinite, sqrt, tau
from pathlib import Path

from .datasets import atomic_json, file_digest
from .model import ACTIONS, Result, pause
from .quantities import parse_setting


MODEL_ID = "series-rc-optical-v2"
PROFILE_FIELDS = {
    "capacitance_f": ("Ёмкость", "Ф", 1e-15, 1),
    "series_ohm": ("Последовательное сопротивление", "Ом", 1e-3, 1e9),
    "load_ohm": ("Сопротивление нагрузки", "Ом", 1e-3, 1e9),
    "spectrum_scale": ("Множитель спектра", "", 0, 100),
    "signal_hz": ("Частота сигнала", "Гц", 1, 1e6),
    "signal_peak_v": ("Пиковое напряжение", "В", 0, 1000),
}
DEFAULT_PEAKS = ((441.8, 6.84, 4200), (537.2, 12.6, 6800), (652.4, 9.54, 2500), (801.8, 21.24, 3700))


@dataclass(frozen=True)
class VirtualSample:
    name: str
    capacitance_f: float
    series_ohm: float
    load_ohm: float
    spectrum_scale: float
    signal_hz: float
    signal_peak_v: float
    spectrum_peaks: tuple = DEFAULT_PEAKS

    @classmethod
    def from_values(cls, values):
        if not isinstance(values, dict) or set(values) - (PROFILE_FIELDS.keys() | {"name", "spectrum_peaks"}):
            raise ValueError("Неизвестные поля виртуального образца")
        name = values.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise ValueError("Укажите название образца длиной до 80 символов")
        normalized = {}
        for key, (title, unit, low, high) in PROFILE_FIELDS.items():
            try:
                value = parse_setting(values[key], unit)
                if type(value) not in (int, float) or not low <= value <= high:
                    raise ValueError(f"{low:g}…{high:g} {unit}".rstrip())
            except (KeyError, ValueError, TypeError) as error:
                raise ValueError(f"{title} · {error}") from error
            normalized[key] = value
        peaks = values.get("spectrum_peaks", DEFAULT_PEAKS)
        if not isinstance(peaks, (tuple, list)) or not 1 <= len(peaks) <= 24:
            raise ValueError("Требуется от 1 до 24 пиков спектра")
        result = []
        for peak in peaks:
            if not isinstance(peak, (tuple, list)) or len(peak) != 3:
                raise ValueError("Пик спектра задаётся центром, шириной и высотой")
            try:
                center, width, height = (parse_setting(value, unit)
                                         for value, unit in zip(peak, ("нм", "нм", ""), strict=True))
            except (TypeError, ValueError) as error:
                raise ValueError(f"Пик спектра · {error}") from error
            if (not all(type(value) in (int, float) for value in (center, width, height))
                    or not 100 <= center <= 2500 or not 0.1 <= width <= 500 or not 0 <= height <= 1e6):
                raise ValueError("Пик спектра допускает центр 100–2500 нм, ширину 0,1–500 нм и высоту до 10⁶")
            result.append((center, width, height))
        return cls(name.strip(), **normalized, spectrum_peaks=tuple(result))

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1:
            raise ValueError("Требуется профиль виртуального образца версии 1")
        return cls.from_values({key: value for key, value in data.items() if key != "schema"})

    def save(self, path):
        atomic_json(path, {"schema": 1, **asdict(self)})

    def impedance(self, frequency):
        return complex(self.series_ohm, -1 / (tau * frequency * self.capacitance_f))

    def scope_transfer(self, channel):
        return 1 if channel == 1 else 1 / (1 + 1j * tau * self.signal_hz * self.time_constant)

    @property
    def time_constant(self):
        return self.series_ohm * self.capacitance_f

    def dc_reading(self, volts, amps, output):
        voltage = min(volts, amps * self.load_ohm) if output else 0
        return voltage, voltage / self.load_ohm, output


PROFILES = {
    item.name: item for item in (VirtualSample("RC 47 нФ", 47e-9, 180, 1000, 1, 1000, 1),
                                 VirtualSample("RC 100 нФ", 100e-9, 90, 2200, 0.6, 2500, 0.5,
                                               ((450, 8, 2600), (560, 22, 7000), (720, 19, 3000))),
                                 VirtualSample("RC 10 нФ", 10e-9, 330, 470, 1.3, 500, 1.5,
                                               ((412, 7, 6800), (506, 13, 4200), (668, 16, 5800))))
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
    action: str = ""
    times: int = 1

    def normalized(self):
        if self.kind not in {"e7", "gw", "owon", "s100", "rigol"} or self.mode not in {
            "disconnect", "overload", "timeout"
        } or (type(self.after) is not int or not 1 <= self.after <= 20_000
              or type(self.seconds) not in (int, float) or not 0 <= self.seconds <= 60
              or type(self.times) is not int or not 1 <= self.times <= 100
              or not isinstance(self.action, str) or self.action and self.action not in ACTIONS[self.kind]):
            raise ValueError("Укажите существующую операцию, номер до 20 000, до 100 повторов и задержку до 60 с")
        return self

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1:
            raise ValueError("Требуется описание отказа версии 1")
        try:
            return cls(**{key: value for key, value in data.items() if key != "schema"}).normalized()
        except TypeError as error:
            raise ValueError("Неизвестные или отсутствующие поля отказа") from error

    def fail(self, device, action, occurrence, cancel):
        pause(cancel, self.seconds)
        error = fault_error(self.mode)
        error.simulation_event = {"source": "fault", "mode": self.mode, "kind": device.kind,
                                  "address": device.address, "action": action, "occurrence": occurrence,
                                  "seconds": self.seconds}
        raise error


FAULT_ERRORS = {
    "disconnect": (ConnectionError, "соединение разорвано"),
    "overload": (RuntimeError, "перегрузка виртуального входа"),
    "timeout": (TimeoutError, "время ожидания истекло"),
}


def fault_error(mode, detail=None):
    kind, message = FAULT_ERRORS.get(mode, (RuntimeError, "операция завершилась ошибкой"))
    return kind(detail if detail is not None else f"Искусственный отказ · {message}")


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
