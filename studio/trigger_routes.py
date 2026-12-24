from dataclasses import dataclass
from math import isfinite


EDGES = {"rising": "нарастающий", "falling": "спадающий", "both": "оба"}


@dataclass(frozen=True)
class TriggerPort:
    role: str
    name: str
    direction: str
    signal: str
    low: float
    high: float
    edge: str = "both"

    @property
    def key(self):
        return f"{self.role}:{self.name}".casefold()

    def normalized(self, roles):
        if self.role not in roles or not isinstance(self.name, str) or not 1 <= len(self.name.strip()) <= 60 or ":" in self.name:
            raise ValueError("Разъём триггера должен принадлежать известной роли")
        if self.direction not in ("out", "in") or not isinstance(self.signal, str) or not 1 <= len(self.signal.strip()) <= 40:
            raise ValueError("Укажите направление и тип сигнала разъёма")
        if (type(self.low) not in (int, float) or type(self.high) not in (int, float)
                or not isfinite(self.low) or not isfinite(self.high) or self.low >= self.high or self.edge not in EDGES):
            raise ValueError("Укажите допустимое окно напряжения и фронт")
        return TriggerPort(self.role, self.name.strip(), self.direction, self.signal.strip(), self.low, self.high, self.edge)


@dataclass(frozen=True)
class TriggerRoute:
    source: str
    receiver: str
    edge: str

    def normalized(self, ports):
        if not isinstance(self.source, str) or not isinstance(self.receiver, str) or self.edge not in ("rising", "falling"):
            raise ValueError("Укажите источник, приёмник и конкретный фронт")
        source, receiver = ports.get(self.source.strip().casefold()), ports.get(self.receiver.strip().casefold())
        if source is None or receiver is None:
            raise ValueError("Маршрут триггера ссылается на отсутствующий разъём")
        if source.direction != "out" or receiver.direction != "in" or source.role == receiver.role:
            raise ValueError("Маршрут должен идти от выхода одной роли к входу другой")
        if source.signal.casefold() != receiver.signal.casefold():
            raise ValueError(f"{source.name} → {receiver.name} · типы сигналов не совпадают")
        if not receiver.low <= source.low <= source.high <= receiver.high:
            raise ValueError(f"{source.name} → {receiver.name} · напряжение выходит за допустимое окно приёмника")
        if any(port.edge not in (self.edge, "both") for port in (source, receiver)):
            raise ValueError(f"{source.name} → {receiver.name} · фронт не поддерживается")
        return TriggerRoute(source.key, receiver.key, self.edge)


def normalize_trigger_ports(ports, routes, roles):
    if not isinstance(ports, (tuple, list)) or not isinstance(routes, (tuple, list)) or len(ports) > 100 or len(routes) > 100:
        raise ValueError("Допустимо до 100 разъёмов и маршрутов триггера")
    try:
        ports = tuple((TriggerPort(**port) if isinstance(port, dict) else port).normalized(roles) for port in ports)
        index = {port.key: port for port in ports}
        if len(ports) != len(index):
            raise ValueError("Разъём триггера описан дважды")
        routes = tuple((TriggerRoute(**route) if isinstance(route, dict) else route).normalized(index) for route in routes)
    except (TypeError, AttributeError) as error:
        raise ValueError("Некорректная декларация маршрута триггера") from error
    if len({route.receiver for route in routes}) != len(routes):
        raise ValueError("На один триггерный вход объявлено несколько источников")
    return ports, routes
