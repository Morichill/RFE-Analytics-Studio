from copy import deepcopy
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic

from .model import ACTIONS, Cancelled, Result, pause


MAX_RECORDING_BYTES = 64 * 1024 * 1024
RECORDED_ERRORS = {"disconnect": ConnectionError, "timeout": TimeoutError,
                   "overload": RuntimeError, "error": RuntimeError}


def seconds(value, limit=3600):
    if type(value) not in (int, float) or not 0 <= value <= limit:
        raise ValueError(f"Требуется задержка от 0 до {limit} секунд")
    return value


def numeric(value):
    return type(value) is int or (type(value) is float and isfinite(value))


def normalized_result(data):
    if not isinstance(data, dict):
        raise ValueError("Показание должно быть объектом JSON")
    try:
        result = Result(**data)
    except TypeError as error:
        raise ValueError("Неизвестные поля показания") from error
    if not (isinstance(result.values, dict)
            and all(value is None or isinstance(value, (str, bool)) or numeric(value)
                    for value in result.values.values())
            and isinstance(result.units, dict) and all(isinstance(unit, str) for unit in result.units.values())
            and isinstance(result.x, list) and all(numeric(value) for value in result.x)
            and isinstance(result.traces, dict)
            and all(isinstance(label, str) for label in (result.x_label, result.y_label))
            and type(result.x_log) is bool):
        raise ValueError("Некорректные значения, единицы или координаты показания")
    for array in (result.y, *result.traces.values()):
        if (not isinstance(array, list) or len(array) != len(result.x)
                or not all(value is None or numeric(value) for value in array)):
            raise ValueError("Длина канала должна совпадать с осью X")
    return result


@dataclass(frozen=True)
class Frame:
    kind: str
    action: str
    args: dict
    responses: tuple
    tail: float
    error: dict | None

    @classmethod
    def from_data(cls, data, schema):
        if not isinstance(data, dict):
            raise ValueError("Кадр должен быть объектом JSON")
        kind, action, args = data.get("kind"), data.get("action"), data.get("args")
        if (not isinstance(kind, str) or not isinstance(action, str)
                or kind in {"wait"} or action not in ACTIONS.get(kind, {}) or not isinstance(args, dict)):
            raise ValueError("Неизвестный прибор, операция или параметры")
        args = ACTIONS[kind][action].parse(args)
        if schema == 1:
            responses = ({"seconds": data.get("seconds", 0), "result": data.get("result")},)
            tail, error = 0, None
        else:
            responses = data.get("responses")
            tail, error = seconds(data.get("tail_seconds", 0)), data.get("error")
            if not isinstance(responses, list):
                raise ValueError("Ответы должны быть списком")
            if error is not None and (not isinstance(error, dict) or not isinstance(error.get("mode"), str)
                                      or error["mode"] not in RECORDED_ERRORS
                                      or not isinstance(error.get("message"), str)):
                raise ValueError("Некорректное описание записанной ошибки")
        parsed = []
        for response in responses:
            if not isinstance(response, dict):
                raise ValueError("Ответ должен быть объектом JSON")
            parsed.append((seconds(response.get("seconds", 0), 60 if schema == 1 else 3600),
                           normalized_result(response.get("result"))))
        return cls(kind, action, args, tuple(parsed), tail, error)

    def request(self):
        return {"kind": self.kind, "action": self.action, "args": deepcopy(self.args)}


class Replay:
    def __init__(self, path, *, speed=1):
        if type(speed) not in (int, float) or not 0 <= speed <= 10:
            raise ValueError("Скорость повтора от 0 до 10, ноль означает повтор без ожидания")
        self.path = Path(path)
        with self.path.open("rb") as file:
            raw = file.read(MAX_RECORDING_BYTES + 1)
        if len(raw) > MAX_RECORDING_BYTES:
            raise ValueError("Запись обмена больше 64 МиБ")
        data = json.loads(raw.decode("utf-8-sig"))
        schema = data.get("schema") if isinstance(data, dict) else None
        if type(schema) is not int or schema not in (1, 2) or not isinstance(data.get("frames"), list) or not data["frames"]:
            raise ValueError("Требуется непустая запись обмена версии 1 или 2")
        self.schema = schema
        parsed = []
        for index, frame in enumerate(data["frames"], 1):
            try:
                parsed.append(Frame.from_data(frame, schema))
            except (TypeError, ValueError, OverflowError) as error:
                raise ValueError(f"Кадр {index} · {error}") from error
        self.frames = tuple(parsed)
        self.speed = speed
        self.index = 0
        self.source = sha256(raw).hexdigest()
        self.lock = Lock()
        self.active = False

    def context(self):
        with self.lock:
            return {"source": self.source, "index": self.index, "frames": len(self.frames),
                    "schema": self.schema, "speed": self.speed}

    def rewind(self):
        with self.lock:
            if self.active:
                raise ValueError("Дождитесь окончания воспроизведения текущего кадра")
            self.index = 0

    def replay_error(self, code, message, device, action, **data):
        error = RECORDED_ERRORS[data["mode"]](message) if code == "recorded_error" else ValueError(message)
        error.simulation_event = {"source": "replay", "code": code, "frame": self.index + 1,
                                  "sha256": self.source, "kind": device.kind, "address": device.address,
                                  "action": action, **data}
        return error

    def execute(self, device, action, args, cancel):
        pause(cancel)
        with self.lock:
            if self.active:
                raise self.replay_error("parallel_replay", "Запись воспроизводится последовательно", device, action)
            if self.index == len(self.frames):
                raise self.replay_error("end_of_recording", "Запись обмена закончилась", device, action)
            frame = self.frames[self.index]
            received = {"kind": device.kind, "action": action, "args": args}
            expected = frame.request()
            if expected != received:
                raise self.replay_error("replay_mismatch",
                                        f"Кадр {self.index + 1} · ожидалось {frame.kind}/{frame.action}, "
                                        f"получено {device.kind}/{action} · проверьте параметры",
                                        device, action, expected=expected, received=deepcopy(received))
            self.active = True
            number = self.index + 1
        try:
            for delay, response in frame.responses:
                pause(cancel, delay / self.speed if self.speed else 0)
                result = deepcopy(response)
                if original := result.values.get("Источник симуляции"):
                    result.values["Источник исходного показания"] = original
                result.values.update({"Источник симуляции": "Запись обмена", "Запись обмена SHA256": self.source,
                                      "Номер кадра записи": number})
                yield result
            pause(cancel, frame.tail / self.speed if self.speed else 0)
            with self.lock:
                error = (self.replay_error("recorded_error", f"Кадр {number} · {frame.error['message']}",
                                           device, action, mode=frame.error["mode"]) if frame.error else None)
                self.index = number
            if error:
                raise error
        finally:
            with self.lock:
                self.active = False


class ExchangeRecorder:
    """Records completed logical operations before calculation or report transforms."""

    def __init__(self, backend, path):
        self.backend = backend
        self.path = Path(path)
        if self.path.exists() or self.path.is_symlink() or not self.path.parent.is_dir():
            raise ValueError("Укажите новый файл в существующей папке для записи обмена")
        self.frames = []
        self.size = 0
        self.problem = ""

    def __getattr__(self, name):
        return getattr(self.backend, name)

    def encode(self, value):
        try:
            return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except (ValueError, TypeError) as error:
            self.problem = f"Показание не удалось записать · {error}"
            return b""

    def save_frame(self, request, responses, tail, error=None):
        if self.problem:
            return
        header = self.encode({**request, "tail_seconds": tail, "error": error})
        if self.problem:
            return
        raw = header[:-1] + b',"responses":[' + b",".join(responses) + b"]}"
        if self.size + len(raw) + 32 > MAX_RECORDING_BYTES:
            self.problem = "Запись достигла предела 64 МиБ"
            return
        self.frames.append(raw)
        self.size += len(raw) + 1

    def execute(self, device, action, args, cancel, register_output=None):
        request = {"kind": device.kind, "action": action, "args": deepcopy(args)}
        responses = []
        size = self.size
        reader = iter(self.backend.execute(device, action, args, cancel, register_output))
        try:
            while True:
                began = monotonic()
                try:
                    result = next(reader)
                except StopIteration:
                    break
                if not self.problem:
                    response = self.encode({"seconds": monotonic() - began, "result": asdict(result)})
                    if size + len(response) > MAX_RECORDING_BYTES:
                        self.problem = "Запись достигла предела 64 МиБ"
                        responses.clear()
                    else:
                        responses.append(response)
                        size += len(response) + 1
                yield result
        except Cancelled:
            raise
        except Exception as error:
            if not self.problem:
                mode = getattr(error, "simulation_event", {}).get("mode")
                if mode not in RECORDED_ERRORS:
                    mode = "timeout" if isinstance(error, TimeoutError) else (
                        "disconnect" if isinstance(error, ConnectionError) else "error")
                self.save_frame(request, responses, monotonic() - began, {"mode": mode, "message": str(error)})
            raise
        finally:
            reader.close()
        if not self.problem:
            self.save_frame(request, responses, monotonic() - began)

    def save(self):
        if not self.frames:
            return None
        with NamedTemporaryFile(dir=self.path.parent, prefix=".rfe-exchange-", delete=False) as file:
            temporary = Path(file.name)
            try:
                file.write(b'{"schema":2,"frames":[' + b",".join(self.frames) + b"]}\n")
                file.close()
                os.link(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)
        return self.path
