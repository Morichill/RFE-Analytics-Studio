from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re

from .file_io import atomic_json
from .resource_lock import resource_lease
from .scpi_profiles import scpi_profile


MAX_PROFILE_FILE = 1024 * 1024
QUERY = re.compile(r"(?:\*[A-Z][A-Z0-9]*|:?[A-Z][A-Z0-9]*(?::[A-Z][A-Z0-9]*)*)\?(?: [A-Z0-9_.,()+@ \-]+)?", re.I | re.ASCII)


def single_query(command):
    if not isinstance(command, str) or not 1 <= len(command) <= 160 or not QUERY.fullmatch(command.strip(" ")):
        raise ValueError("Разрешён один запрос SCPI без управляющих символов и точек с запятой")
    return command.strip(" ")


def model_key(identity):
    if not isinstance(identity, str) or scpi_profile(identity) is None:
        raise ValueError("Укажите строку *IDN? из четырёх полей производителя, модели, номера и прошивки")
    vendor, model, _, _ = (part.strip().upper() for part in identity.split(","))
    return vendor, model


@dataclass(frozen=True)
class QuerySample:
    query: str
    reply: str
    format: str = "number"

    def normalized(self):
        if self.format not in ("number", "state", "text"):
            raise ValueError("Формат ответа должен быть number, state или text")
        if (not isinstance(self.reply, str) or not 1 <= len(self.reply) <= 256
                or any(not 32 <= ord(char) <= 126 for char in self.reply)):
            raise ValueError("Образец ответа должен быть одной строкой ASCII до 256 символов")
        return QuerySample(single_query(self.query), self.reply, self.format)


@dataclass(frozen=True)
class ChannelDescription:
    number: int
    name: str
    unit: str = ""
    description: str = ""
    checks: tuple[QuerySample, ...] = ()

    def normalized(self):
        if type(self.number) is not int or not 1 <= self.number <= 256:
            raise ValueError("Номер канала должен быть от 1 до 256")
        for value, maximum in ((self.name, 120), (self.unit, 32), (self.description, 500)):
            if not isinstance(value, str) or len(value) > maximum or any(ord(char) < 32 for char in value):
                raise ValueError("Некорректное имя, единица или описание канала")
        if not self.name.strip() or not isinstance(self.checks, (tuple, list)) or len(self.checks) > 24:
            raise ValueError("Укажите имя канала и до 24 проверок")
        checks = tuple((QuerySample(**entry) if isinstance(entry, dict) else entry).normalized() for entry in self.checks)
        if len({entry.query.upper() for entry in checks}) != len(checks):
            raise ValueError("Дублируется запрос в описании канала")
        return ChannelDescription(self.number, self.name.strip(), self.unit.strip(), self.description.strip(), checks)


@dataclass(frozen=True)
class ChannelProfile:
    identity: str
    channels: tuple[ChannelDescription, ...]

    @classmethod
    def from_record(cls, record):
        try:
            if set(record) != {"schema", "identity", "channels"} or type(record["schema"]) is not int or record["schema"] != 1:
                raise ValueError("Неизвестный формат описания каналов")
            model_key(record["identity"])
            entries = record["channels"]
            if not isinstance(entries, list) or not 1 <= len(entries) <= 256:
                raise ValueError("Укажите от 1 до 256 каналов")
            channels = tuple(ChannelDescription(**entry).normalized() for entry in entries)
        except (AttributeError, KeyError, TypeError) as error:
            raise ValueError("Некорректный файл описания каналов") from error
        if len({channel.number for channel in channels}) != len(channels):
            raise ValueError("Номера каналов должны быть уникальными")
        return cls(record["identity"], tuple(sorted(channels, key=lambda channel: channel.number)))

    def record(self):
        return {"schema": 1, **asdict(self)}


def read_profile_json(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_PROFILE_FILE + 1)
    if len(raw) > MAX_PROFILE_FILE:
        raise ValueError("Файл описаний каналов слишком велик")
    return json.loads(raw.decode("utf-8-sig"))


class ChannelProfiles:
    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        if not self.path.is_file():
            return {}
        data = read_profile_json(self.path)
        if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("profiles"), list):
            raise ValueError("Некорректная библиотека описаний каналов")
        profiles = {}
        for row in data["profiles"]:
            profile = ChannelProfile.from_record(row)
            key = model_key(profile.identity)
            if key in profiles:
                raise ValueError("Повторяется описание модели прибора")
            profiles[key] = profile
        return profiles

    def save(self, profile, *, expected=None):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with resource_lease(str(self.path.resolve()), "Импорт описаний каналов", self.path.parent / "locks"):
            profiles = self.load()
            key = model_key(profile.identity)
            if profiles.get(key) != expected:
                raise ValueError("Описание модели изменилось. Повторите импорт.")
            profiles[key] = profile
            data = {"schema": 1, "profiles": [item.record() for item in profiles.values()]}
            if len(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")) > MAX_PROFILE_FILE:
                raise ValueError("Файл описаний каналов слишком велик")
            atomic_json(self.path, data)
