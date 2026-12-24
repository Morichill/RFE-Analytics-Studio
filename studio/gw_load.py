from dataclasses import asdict, dataclass
from datetime import datetime
import json
from math import atan2, degrees, isclose, isfinite
from pathlib import Path

from .datasets import atomic_json
from .resource_lock import resource_lease


REJECTED_FLAGS = {"OUT", "NG", "OVER", "OVERLOAD", "FAIL", "UND", "UNDR", "INVALID"}
UNITS = {key: "Ом" for key in ("R", "X", "R исходное", "X исходное", "R эталона", "X эталона",
                              "Ошибка эталона")}
UNITS.update({"Частота теста": "Гц", "Уровень теста": "В", "Фаза поправки": "°"})


def parse_pair(text):
    fields = text.split()
    if len(fields) != 2:
        raise ValueError("Введите два значения R и X в омах через пробел")
    try:
        values = tuple(float(field.replace(",", ".")) for field in fields)
    except ValueError as error:
        raise ValueError("R и X эталона должны быть числами") from error
    pair = complex(*values)
    if (not all(isfinite(value) for value in values) or not 1e-8 <= abs(pair) <= 1e9 or pair.real < 0):
        raise ValueError("Укажите ненулевой пассивный эталон R+jX в омах")
    return pair


def file_path(name):
    if not name.strip() or Path(name).suffix.lower() != ".json":
        raise ValueError("Выберите файл поправки LOAD с расширением JSON")
    return Path(name).resolve()


@dataclass(frozen=True)
class LoadConditions:
    identity: str
    frequency: float
    level: float
    fixture: str
    source: str
    simulation: bool = False


@dataclass(frozen=True)
class LoadReference:
    conditions: LoadConditions
    reference_id: str
    nominal: tuple
    observed: tuple
    repeats: int
    spread: float
    saved_at: str

    @property
    def gain(self):
        observed = complex(*self.observed)
        ratio = complex(*self.nominal) / observed
        if not 0.5 <= abs(ratio) <= 2 or ratio.real <= 0 or not isfinite(ratio.imag):
            raise ValueError("Поправка LOAD слишком велика · проверьте номинал и подключение эталона")
        return ratio

    def validate(self, current):
        saved = self.conditions
        if (saved.identity != current.identity or saved.fixture != current.fixture
                or saved.simulation != current.simulation or saved.source != current.source):
            raise ValueError("Поправка LOAD относится к другому прибору, оснастке или режиму")
        if not isclose(saved.frequency, current.frequency, rel_tol=1e-9, abs_tol=1e-9):
            raise ValueError("Частота LOAD отличается от сохранённой · снимите поправку на этой частоте")
        if not isclose(saved.level, current.level, rel_tol=1e-9, abs_tol=1e-9):
            raise ValueError("Уровень тест-сигнала LOAD отличается от сохранённого")

    @classmethod
    def read(cls, path):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if data.pop("schema") != 1:
                raise ValueError("Версия файла поправки LOAD не поддерживается")
            ref = cls(**{**data, "conditions": LoadConditions(**data["conditions"])})
            nominal, observed = complex(*ref.nominal), complex(*ref.observed)
            numbers = (nominal.real, nominal.imag, observed.real, observed.imag, ref.spread,
                       ref.conditions.frequency, ref.conditions.level)
            if not all(isfinite(value) for value in numbers) or min(abs(nominal), abs(observed)) < 1e-8:
                raise ValueError("Файл LOAD содержит недопустимые значения")
            ref.gain
            return ref
        except (KeyError, TypeError, AttributeError) as error:
            raise ValueError("Некорректная структура файла LOAD") from error


def load_reading(values, purpose="LOAD"):
    flags = {str(value).upper().strip() for key, value in values.items() if key.startswith("Код результата ")}
    rejected = sorted(flags & REJECTED_FLAGS)
    if rejected:
        raise ValueError(f"GW Instek отклонил отсчёт {purpose} · {', '.join(rejected)}")
    real, imag = values.get("R"), values.get("X")
    if not all(type(value) in (float, int) and isfinite(value) for value in (real, imag)):
        raise ValueError(f"GW Instek не вернул действительное значение R–X для {purpose}")
    return complex(real, imag)


def process_load(action, args, current, readings):
    path = file_path(args["load_file"])
    if not current.fixture or len(current.fixture) > 120:
        raise ValueError("Укажите идентификатор измерительной оснастки для LOAD")
    if action == "load_measure":
        reference = LoadReference.read(path)
        reference.validate(current)
        observed = readings(1)[0]
        corrected = observed * reference.gain
        return {"R": corrected.real, "X": corrected.imag, "R исходное": observed.real,
                "X исходное": observed.imag, "Компенсация": "LOAD · Studio", "Эталон LOAD": reference.reference_id,
                "Оснастка LOAD": current.fixture, "Частота теста": current.frequency, "Уровень теста": current.level,
                "Запись LOAD": reference.saved_at, "Метод LOAD": "one-point-complex-ratio"}
    nominal = parse_pair(args["load_nominal"])
    name = args["load_reference"].strip()
    if not name or len(name) > 120:
        raise ValueError("Укажите идентификатор или номер сертификата эталона LOAD")
    if not path.parent.is_dir():
        raise ValueError("Папка для файла поправки LOAD не существует")
    with resource_lease(str(path), "GW Instek LOAD"):
        if path.exists():
            raise ValueError("Файл поправки LOAD уже существует · выберите новое имя")
        samples = readings(args["load_repeats"])
        observed = sum(samples) / len(samples)
        if abs(observed) < 1e-8:
            raise ValueError("Средний отсчёт LOAD слишком близок к нулю")
        spread = max(abs(sample - observed) for sample in samples) / abs(observed)
        if spread > args["load_spread"] / 100:
            raise ValueError(f"Эталон LOAD нестабилен · разброс {spread:.3%}")
        stamp = datetime.now().astimezone().isoformat()
        reference = LoadReference(current, name, (nominal.real, nominal.imag), (observed.real, observed.imag),
                                  len(samples), spread, stamp)
        gain = reference.gain
        atomic_json(path, {"schema": 1, **asdict(reference)})
    return {"Компенсация": "LOAD · Studio", "Итог": "PASS", "Эталон LOAD": name, "Оснастка LOAD": current.fixture,
            "Частота теста": current.frequency, "Уровень теста": current.level, "R эталона": nominal.real,
            "X эталона": nominal.imag, "R исходное": observed.real, "X исходное": observed.imag,
            "Коэффициент LOAD": abs(gain), "Фаза поправки": degrees(atan2(gain.imag, gain.real)),
            "Отсчётов LOAD": len(samples), "Запись LOAD": stamp, "Метод LOAD": "one-point-complex-ratio"}
