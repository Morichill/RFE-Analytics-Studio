from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
from uuid import uuid4

from .model import NAMES
from .power import ChannelRule, PowerLimits
from .transport import parse_address
from .trigger_routes import TriggerPort, TriggerRoute, normalize_trigger_ports


@dataclass(frozen=True)
class Role:
    name: str
    kind: str
    target: str
    model: str = ""
    required: bool = True

    @property
    def key(self):
        return "role:" + self.name.casefold()

    def normalized(self):
        if not isinstance(self.name, str) or not re.fullmatch(r"[\w][\w -]{0,39}", self.name.strip()):
            raise ValueError("Имя роли должно содержать от 1 до 40 букв, цифр, пробелов или дефисов")
        if self.kind not in NAMES or self.kind == "wait":
            raise ValueError("Выберите тип прибора для роли")
        if not isinstance(self.target, str) or len(self.target) > 250 or self.target.startswith("role:"):
            raise ValueError("Привязка роли должна указывать на экземпляр прибора или его адрес")
        if not isinstance(self.model, str) or len(self.model) > 100 or type(self.required) is not bool:
            raise ValueError("Некорректное требование к модели")
        return Role(self.name.strip(), self.kind, self.target.strip(), self.model.strip(), self.required)

    def resolve(self, devices):
        candidates = [
            device for device in devices if device.kind == self.kind
            and (not self.target or self.target in (device.address, device.stable_id))
            and (not self.model or self.model.casefold() in device.identity.casefold())
        ]
        if len(candidates) != 1:
            detail = "укажите один экземпляр" if candidates else "подходящий экземпляр не обнаружен"
            raise ValueError(f"Роль «{self.name}» · {detail}")
        return candidates[0]


@dataclass(frozen=True)
class Route:
    source: str
    destination: str
    signal: str = "сигнал"
    required: bool = True

    @staticmethod
    def endpoint(text):
        role, separator, port = text.strip().partition(":")
        if not separator or not role.strip() or not port.strip() or ":" in port or len(port) > 40:
            raise ValueError(f"Используйте формат «роль:канал» · {text}")
        return "role:" + role.strip().casefold(), port.strip()

    def normalized(self, role_keys):
        if not all(isinstance(item, str) for item in (self.source, self.destination, self.signal)):
            raise ValueError("Укажите строковые имена каналов")
        source, destination = self.endpoint(self.source), self.endpoint(self.destination)
        if source == destination:
            raise ValueError(f"Маршрут закольцован на одном канале · {self.source}")
        if any(key not in role_keys and key != "role:образец" for key, _ in (source, destination)):
            raise ValueError(f"Маршрут ссылается на отсутствующую роль · {self.source} → {self.destination}")
        if len(self.signal.strip()) > 60 or type(self.required) is not bool:
            raise ValueError("Некорректный тип маршрута")
        return Route(self.source.strip(), self.destination.strip(), self.signal.strip() or "сигнал", self.required)


@dataclass(frozen=True)
class Stand:
    id: str
    name: str
    addresses: tuple = ()
    visa_backend: str = "auto"
    roles: tuple = ()
    routes: tuple = ()
    power_limits: PowerLimits = PowerLimits()
    power_start: str = "any"
    channel_rules: tuple[ChannelRule, ...] = ()
    trigger_ports: tuple[TriggerPort, ...] = ()
    triggers: tuple[TriggerRoute, ...] = ()

    def normalized(self):
        if not isinstance(self.id, str) or not re.fullmatch(r"[-a-zA-Z0-9_]{1,60}", self.id):
            raise ValueError("Некорректный ID стенда")
        if not isinstance(self.name, str) or not 1 <= len(self.name.strip()) <= 60:
            raise ValueError("Имя стенда должно содержать от 1 до 60 символов")
        if any(not isinstance(value, (tuple, list)) for value in (self.addresses, self.roles, self.routes)):
            raise ValueError("Некорректный список адресов или ролей")
        endpoints = [parse_address(value)[0] for value in self.addresses]
        if len(set(endpoints)) != len(endpoints):
            raise ValueError("Оставьте один профиль на физический адрес")
        roles = tuple((Role(**role) if isinstance(role, dict) else role).normalized() for role in self.roles)
        if len({role.key for role in roles}) != len(roles):
            raise ValueError("Каждая роль на стенде должна иметь уникальное имя")
        targets = [role.target.casefold() for role in roles if role.target and role.required]
        if len(set(targets)) != len(targets):
            raise ValueError("Один экземпляр назначен двум обязательным ролям")
        backend = self.visa_backend
        if not isinstance(backend, str) or (backend not in {"auto", "@ivi", "@py"}
                                             and (not Path(backend).is_absolute() or Path(backend).suffix.casefold() != ".dll")):
            raise ValueError("Некорректная библиотека VISA")
        role_keys = {role.key for role in roles}
        routes = tuple((Route(**route) if isinstance(route, dict) else route).normalized(role_keys) for route in self.routes)
        limits = PowerLimits(**self.power_limits) if isinstance(self.power_limits, dict) else self.power_limits
        if not isinstance(limits, PowerLimits) or self.power_start not in ("any", "off"):
            raise ValueError("Некорректная политика питания стенда")
        if not isinstance(self.channel_rules, (tuple, list)) or len(self.channel_rules) > 60:
            raise ValueError("Допустимо до 60 привязок питания")
        try:
            rules = tuple((ChannelRule(**rule) if isinstance(rule, dict) else rule).normalized()
                          for rule in self.channel_rules)
        except (TypeError, AttributeError) as error:
            raise ValueError("Некорректная привязка питания") from error
        if len({(rule.target.casefold(), rule.channel) for rule in rules}) != len(rules):
            raise ValueError("Канал источника привязан к двум нагрузкам")
        if any(rule.target.startswith("role:") and rule.target not in {role.key for role in roles if role.kind == "owon"}
               for rule in rules):
            raise ValueError("Привязка питания требует существующую роль OWON")
        trigger_ports, triggers = normalize_trigger_ports(self.trigger_ports, self.triggers, {role.key for role in roles})
        return Stand(self.id, self.name.strip(), tuple(self.addresses), backend, roles, routes,
                     limits.normalized(), self.power_start, rules, trigger_ports, triggers)

    def role_map(self):
        return {role.key: role for role in self.roles}

    def bindings(self, devices):
        bindings = {}
        claimed = {}
        for role in self.roles:
            try:
                device = role.resolve(devices)
            except ValueError as error:
                bindings[role.key] = (None, str(error))
                continue
            key = device.stable_id or device.address
            if role.required and key in claimed:
                other = claimed[key]
                message = f"Один экземпляр назначен ролям «{other.name}» и «{role.name}»"
                bindings[other.key] = (None, message)
                bindings[role.key] = (None, message)
            else:
                bindings[role.key] = (device, "")
                if role.required:
                    claimed[key] = role
        return bindings

    def route_issues(self, bindings):
        for route in self.routes:
            if not route.required:
                continue
            for endpoint in (route.source, route.destination):
                key, _ = route.endpoint(endpoint)
                if key != "role:образец" and (key not in bindings or bindings[key][0] is None):
                    error = bindings.get(key, (None, "роль не определена"))[1]
                    yield f"Маршрут {route.source} → {route.destination} · {error}"
        ports = {port.key: port for port in self.trigger_ports}
        for route in self.triggers:
            for key in (route.source, route.receiver):
                role = ports[key].role
                device, issue = bindings.get(role, (None, "роль не определена"))
                if device is None:
                    yield f"Маршрут триггера {route.source} → {route.receiver} · {issue}"
                elif device.kind == "rigol" and "DS1202Z-E" in device.identity.upper():
                    port = ports[key]
                    names = {"out": {"trigger out", "trig out"}, "in": {"ext", "external trigger", "ext trigger"}}
                    if port.name.casefold() not in names[port.direction]:
                        yield f"{device.address} · разъём «{port.name}» не соответствует направлению триггера DS1202Z-E"


class StandStore:
    def __init__(self, path):
        self.path = Path(path)

    def load(self, default):
        if not self.path.is_file():
            return (default.normalized(),), default.id
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if data["version"] != 1:
                raise ValueError("Неизвестная версия списка стендов")
            return self.validated(tuple(Stand(**item) for item in data["stands"]), data["active"])
        except (AttributeError, KeyError, TypeError) as error:
            raise ValueError("Некорректный файл стендов") from error

    @staticmethod
    def validated(stands, active):
        result = tuple(stand.normalized() for stand in stands)
        if len({row.id for row in result}) != len(result):
            raise ValueError("ID стендов должны быть уникальными")
        if len({row.name.casefold() for row in result}) != len(result):
            raise ValueError("Названия стендов должны быть уникальными")
        if active not in {row.id for row in result}:
            raise ValueError("Активный стенд отсутствует в списке")
        return result, active

    def save(self, stands, active):
        stands, active = self.validated(stands, active)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{uuid4().hex}")
        data = {"version": 1, "active": active, "stands": [asdict(stand) for stand in stands]}
        try:
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)
        return stands, active
