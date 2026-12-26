from dataclasses import asdict, dataclass, replace
import json
from math import isfinite
from pathlib import Path

from .file_io import atomic_json
from .power import PowerLimits
from .resource_lock import resource_lease


@dataclass(frozen=True)
class Lot:
    code: str
    name: str = ""
    supplier: str = ""
    notes: str = ""

    def normalized(self):
        fields = ((self.code, 120), (self.name, 160), (self.supplier, 160), (self.notes, 2000))
        if any(not isinstance(value, str) or len(value.strip()) > limit for value, limit in fields):
            raise ValueError("Некорректные поля карточки партии")
        if not self.code.strip() or len(self.code.strip().splitlines()) != 1:
            raise ValueError("Укажите код партии в одну строку")
        return Lot(*(value.strip() for value, _ in fields))


@dataclass(frozen=True)
class Sample:
    code: str
    material: str = ""
    geometry: str = ""
    area_mm2: float | None = None
    thickness_mm: float | None = None
    power_limits: PowerLimits = PowerLimits()
    lot: Lot | None = None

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
        try:
            lot = Lot(**self.lot) if isinstance(self.lot, dict) else self.lot
        except TypeError as error:
            raise ValueError("Некорректная карточка партии образца") from error
        if lot is not None and not isinstance(lot, Lot):
            raise ValueError("Некорректная карточка партии образца")
        return Sample(self.code.strip(), self.material.strip(), self.geometry.strip(), self.area_mm2, self.thickness_mm,
                      limits.normalized(), lot.normalized() if lot is not None else None)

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

    def read(self):
        if not self.path.is_file():
            return (), ()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if data["version"] != 1:
                raise ValueError("Неизвестный формат библиотеки образцов")
            samples = self.validated(Sample(**row) for row in data["samples"])
            lots = tuple(Lot(**row).normalized() for row in data.get("lots", ()))
            if len({lot.code.casefold() for lot in lots}) != len(lots):
                raise ValueError("Коды партий должны быть уникальными")
            return samples, lots
        except (KeyError, TypeError) as error:
            raise ValueError("Некорректный файл библиотеки образцов") from error

    def load(self):
        samples, lots = self.read()
        catalog = {lot.code.casefold(): lot for lot in lots}
        return tuple(replace(sample, lot=catalog.get(sample.lot.code.casefold(), sample.lot))
                     if sample.lot is not None else sample for sample in samples)

    def load_lots(self):
        return self.read()[1]

    @staticmethod
    def validated(samples):
        result = tuple(sample.normalized() for sample in samples)
        if len({sample.code.casefold() for sample in result}) != len(result):
            raise ValueError("Коды образцов должны быть уникальными")
        return result

    def save(self, samples):
        samples = self.validated(samples)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with resource_lease(str(self.path.resolve()), "Библиотека образцов", self.path.parent / ".locks"):
            _, lots = self.read()
            self.write(samples, lots)

    def save_lot(self, lot, original=None):
        lot = lot.normalized()
        key = lot.code.casefold()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with resource_lease(str(self.path.resolve()), "Библиотека образцов", self.path.parent / ".locks"):
            samples, lots = self.read()
            catalog = {item.code.casefold(): item for item in lots}
            if original is not None and (original.code.casefold() != key or catalog.get(key) != original):
                raise ValueError("Карточка партии изменилась. Откройте её заново.")
            if original is None and key in catalog:
                raise ValueError("Партия с таким кодом уже существует")
            catalog[key] = lot
            self.write(samples, catalog.values())

    def write(self, samples, lots):
        atomic_json(self.path, {"version": 1, "samples": [asdict(sample) for sample in samples],
                                "lots": [asdict(lot) for lot in lots]})
