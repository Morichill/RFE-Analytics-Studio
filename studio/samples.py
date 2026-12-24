from dataclasses import asdict, dataclass
import json
from math import isfinite
from pathlib import Path
from uuid import uuid4

from .power import PowerLimits


@dataclass(frozen=True)
class Sample:
    code: str
    material: str = ""
    geometry: str = ""
    area_mm2: float | None = None
    thickness_mm: float | None = None
    power_limits: PowerLimits = PowerLimits()

    def normalized(self):
        if not isinstance(self.code, str) or not 1 <= len(self.code.strip()) <= 120:
            raise ValueError("Укажите код образца до 120 символов")
        if not isinstance(self.material, str) or not isinstance(self.geometry, str):
            raise ValueError("Материал и геометрия должны быть текстом")
        if len(self.material) > 160 or len(self.geometry) > 240:
            raise ValueError("Описание материала или геометрии слишком длинное")
        for value in (self.area_mm2, self.thickness_mm):
            if value is not None and (type(value) not in (int, float) or not isfinite(value) or value <= 0):
                raise ValueError("Размеры образца должны быть положительными числами")
        limits = PowerLimits(**self.power_limits) if isinstance(self.power_limits, dict) else self.power_limits
        if not isinstance(limits, PowerLimits):
            raise ValueError("Некорректные ограничения образца")
        return Sample(self.code.strip(), self.material.strip(), self.geometry.strip(), self.area_mm2, self.thickness_mm,
                      limits.normalized())

    @property
    def area_m2(self):
        return self.area_mm2 * 1e-6 if self.area_mm2 is not None else None

    @property
    def thickness_m(self):
        return self.thickness_mm * 1e-3 if self.thickness_mm is not None else None

    def snapshot(self):
        area, thickness = self.area_m2, self.thickness_m
        return {**asdict(self), "area_m2": area, "thickness_m": thickness,
                "thickness_over_area_m_inv": thickness / area if area and thickness else None}


class SampleLibrary:
    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        if not self.path.is_file():
            return ()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if data["version"] != 1:
                raise ValueError("Неизвестный формат библиотеки образцов")
            return self.validated(Sample(**row) for row in data["samples"])
        except (KeyError, TypeError) as error:
            raise ValueError("Некорректный файл библиотеки образцов") from error

    @staticmethod
    def validated(samples):
        result = tuple(sample.normalized() for sample in samples)
        if len({sample.code.casefold() for sample in result}) != len(result):
            raise ValueError("Коды образцов должны быть уникальными")
        return result

    def save(self, samples):
        samples = self.validated(samples)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{uuid4().hex}")
        try:
            data = {"version": 1, "samples": [asdict(sample) for sample in samples]}
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)
