from dataclasses import dataclass
from math import cos, exp, isfinite, log, sin
import struct


RANGES = ("1 МОм", "100 кОм", "10 кОм", "1 кОм", "100 Ом", "10 Ом", "1 Ом")
SPEEDS = ("Быстро", "Норма", "Усреднение ×10")


@dataclass(frozen=True)
class E7Frame:
    frequency: int
    magnitude: float | None
    phase: float | None
    bias: float
    flags: int
    mode: int
    speed: int
    range_code: int

    @property
    def overload(self):
        return bool(self.flags & 4)

    def values(self):
        z = self.complex_value()
        return {"f": self.frequency, "Смещение": self.bias,
                "Схема прибора": "P" if self.flags & 16 else "S",
                "Перегрузка": "Да" if self.overload else "Нет", "Флаги": self.flags,
                "Диапазон": RANGES[self.range_code] if self.range_code < len(RANGES) else f"Код {self.range_code}",
                "Автодиапазон": "Да" if self.flags & 1 else "Нет",
                "Скорость": SPEEDS[self.speed] if self.speed < len(SPEEDS) else f"Код {self.speed}",
                "Режим": f"F{self.mode + 1}" if self.mode < 4 else f"Код {self.mode}",
                "Исходный Re(Z)": z.real if z is not None else None,
                "Исходный Im(Z)": z.imag if z is not None else None}

    def complex_value(self):
        if self.overload or self.magnitude is None or self.phase is None:
            return None
        return complex(self.magnitude * cos(self.phase), self.magnitude * sin(self.phase))


E7_STATUS_UNITS = {"f": "Гц", "Смещение": "В", "Исходный Re(Z)": "Ом", "Исходный Im(Z)": "Ом"}
E728_BIAS_MAX = 40


def bias_code(volts):
    code = round(volts * 10)
    if not 0 <= code <= E728_BIAS_MAX * 10 or abs(code / 10 - volts) > 1e-8:
        raise ValueError("Для формата Е7-28 задайте 0–40 В с шагом 0,1 В")
    return code


def segment_frequencies(spec):
    result = []
    previous_end = 0
    for row in spec.split(";"):
        fields = row.split()
        try:
            low, high, count = map(int, fields[:3])
        except ValueError as error:
            raise ValueError("Введите начало, конец и число точек каждого сегмента") from error
        scale = fields[3] if len(fields) == 4 else "linear"
        if len(fields) not in (3, 4) or scale not in ("linear", "log"):
            raise ValueError("Формат сегмента: начало конец точки linear|log")
        if not 25 <= low < high <= 10_000_000 or low < previous_end or not 2 <= count <= 2001:
            raise ValueError("Сегменты должны идти по возрастанию в диапазоне 25 Гц–10 МГц, по 2–2001 точке")
        previous_end = high
        for index in range(count):
            ratio = index / (count - 1)
            point = round(exp(log(low) + ratio * log(high / low))) if scale == "log" else round(low + ratio * (high - low))
            if not result or point != result[-1]:
                result.append(point)
                if len(result) > 10_000:
                    raise ValueError("Допустимо до 10 000 частот")
    return result


def decode_frame(payload):
    if len(payload) != 20:
        raise ValueError(f"Обрезанный кадр Е7-28 · получено {len(payload)} из 20 байт")
    if payload[:2] != b"\xAA\x48" or not payload[2] & 0x80:
        raise ValueError("Кадр Е7-28 не подтверждает завершение измерения")
    flags, mode, speed, range_code = payload[2:6]
    bias_deci, frequency, magnitude, phase = struct.unpack(">hIff", payload[6:])
    if flags & 4:
        magnitude, phase = None, None
    elif not frequency or magnitude < 0 or not all(isfinite(value) for value in (magnitude, phase)):
        raise ValueError("Недопустимые показания Е7-28")
    return E7Frame(frequency, magnitude, phase, bias_deci / 10, flags, mode, speed, range_code)
