from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
from shutil import disk_usage
from uuid import uuid4

from .flow import READ_ONLY


@dataclass(frozen=True)
class Checkpoint:
    cycle: int
    step: int
    revision: str
    args: dict
    devices: tuple
    stand: str
    owned: tuple = ()
    path: tuple = ()
    time: str = ""

    def save(self, directory):
        destination = Path(directory) / "checkpoint.json"
        temporary = destination.with_suffix(f".{uuid4().hex}.tmp")
        try:
            with temporary.open("w", encoding="utf-8") as stream:
                json.dump({"version": 1, **asdict(self)}, stream, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)

    @classmethod
    def load(cls, directory):
        try:
            data = json.loads((Path(directory) / "checkpoint.json").read_text(encoding="utf-8"))
            if data.pop("version") != 1:
                raise ValueError("Неизвестный формат")
            item = cls(**data)
            if (type(item.cycle) is not int or item.cycle < 1 or type(item.step) is not int or item.step < 1
                    or not isinstance(item.args, dict) or not isinstance(item.devices, list)
                    or not isinstance(item.owned, list) or not isinstance(item.path, list)
                    or not all(isinstance(value, str) for value in (item.revision, item.stand, item.time))):
                raise ValueError("Некорректные поля точки")
            return cls(item.cycle, item.step, item.revision, item.args, tuple(item.devices), item.stand,
                       tuple(item.owned), tuple(item.path), item.time)
        except FileNotFoundError as error:
            raise ValueError("В прогоне нет сохранённой точки восстановления") from error
        except (ValueError, KeyError, TypeError, UnicodeError) as error:
            raise ValueError(f"Точка восстановления повреждена · {error}") from error


def device_snapshot(bound):
    return tuple({"address": device.address, "stable_id": device.stable_id, "identity": device.identity,
                  "transport": device.transport} for device in dict.fromkeys(bound) if device is not None)


def resume_position(recipe, checkpoint, bound, stand):
    if checkpoint.owned:
        raise ValueError("В точке восстановления есть включённые прогоном выходы. Проверьте состояние источника")
    if checkpoint.path or recipe.flow or recipe.parallel or any(step.enabled and step.sources for step in recipe.steps):
        raise ValueError("Для продолжения нужен линейный сценарий без зависимостей от прошлых измерений")
    if any(item.drift_limit is not None for item in recipe.calibrations):
        raise ValueError("Для контроля дрейфа требуется непрерывная серия измерений")
    if recipe.analysis_template:
        raise ValueError("Для проверки по шаблону нужно выполнить сценарий целиком")
    if any(step.enabled and (step.kind, step.action) not in READ_ONLY and (step.kind, step.action) != ("wait", "wait")
           for step in recipe.steps):
        raise ValueError("Продолжение доступно для сценариев чтения без изменения уставок")
    if checkpoint.stand != (stand.id if stand else "") or checkpoint.revision != recipe.revision:
        raise ValueError("Стенд или ревизия сценария расходятся с точкой восстановления")
    expected = device_snapshot(bound)
    if expected != checkpoint.devices:
        raise ValueError("Состав или адреса приборов отличаются от сохранённой точки")
    if not (1 <= checkpoint.cycle <= recipe.repeats and 1 <= checkpoint.step <= len(recipe.steps)):
        raise ValueError("Точка восстановления находится вне сценария")
    cycle, step = checkpoint.cycle, checkpoint.step + 1
    if step > len(recipe.steps):
        cycle, step = cycle + 1, 1
    if cycle > recipe.repeats:
        raise ValueError("Все шаги сценария уже выполнены")
    return cycle, step


def verify_checkpoint(directory, checkpoint):
    seen_start = confirmed = False
    status = ""
    with (Path(directory) / "journal.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("event") == "step":
                seen_start = ((entry.get("cycle"), entry.get("step"), entry.get("args"))
                              == (checkpoint.cycle, checkpoint.step, checkpoint.args))
            elif (entry.get("event") == "step_interval" and seen_start and entry.get("status") == "completed"
                  and (entry.get("cycle"), entry.get("step")) == (checkpoint.cycle, checkpoint.step)):
                confirmed = True
            elif entry.get("event") == "finish":
                status = entry.get("status", "")
    if status == "completed":
        raise ValueError("Прогон уже завершён")
    if not confirmed:
        raise ValueError("Журнал не подтверждает сохранённую точку восстановления")


class DiskGuard:
    def __init__(self, path, reserve_mib):
        path = Path(path).resolve()
        self.path = next(item for item in (path, *path.parents) if item.exists())
        self.device = self.path.stat().st_dev
        self.reserve = reserve_mib * 1024 * 1024

    def check(self, path, projected=0):
        free = self.free_bytes(path)
        if free < self.reserve + projected:
            raise OSError(f"Недостаточно места · свободно {free // (1024*1024)} МиБ, резерв {self.reserve // (1024*1024)} МиБ")
        return free

    def free_bytes(self, path):
        path = Path(path)
        target = next(item for item in (path, *path.parents) if item.exists())
        if target.stat().st_dev != self.device:
            raise OSError("Раздел для записи результатов изменился")
        return disk_usage(target).free
