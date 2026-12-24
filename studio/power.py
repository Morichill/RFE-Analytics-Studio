from dataclasses import dataclass
from contextvars import ContextVar
from contextlib import contextmanager
from math import isfinite
from threading import Timer
from time import monotonic, sleep

from .resource_lock import ResourceBusy


POWER_CHANGES = frozenset({"set", "output_on", "output_off"})
active_limits = ContextVar("active_power_limits", default=None)


@dataclass(frozen=True)
class PowerLimits:
    volts: float | None = None
    amps: float | None = None
    watts: float | None = None

    def normalized(self):
        if any(value is not None and (type(value) not in (int, float) or not isfinite(value) or value < 0)
               for value in (self.volts, self.amps, self.watts)):
            raise ValueError("Предельные напряжение, ток и мощность должны быть неотрицательными числами")
        return self

    def combined(self, other):
        def strict(first, second):
            return min((value for value in (first, second) if value is not None), default=None)
        return PowerLimits(strict(self.volts, other.volts), strict(self.amps, other.amps),
                           strict(self.watts, other.watts))

    @property
    def configured(self):
        return any(value is not None for value in (self.volts, self.amps, self.watts))

    def check(self, channel, volts, amps):
        for value, limit, unit in ((volts, self.volts, "В"), (amps, self.amps, "А"),
                                   (volts * amps, self.watts, "Вт")):
            if limit is not None and value > limit and not abs(value - limit) <= 1e-12 * max(1.0, limit):
                raise ValueError(f"OWON CH{channel} · {value:g} {unit} превышает предел {limit:g} {unit}")


@dataclass(frozen=True)
class ChannelRule:
    target: str
    channel: int
    load: str
    allow_set: bool = True
    allow_on: bool = True
    allow_off: bool = True
    max_on_seconds: float = 0

    def normalized(self):
        if not isinstance(self.target, str) or not 1 <= len(self.target.strip()) <= 250:
            raise ValueError("Укажите роль или экземпляр источника")
        if type(self.channel) is not int or self.channel not in (1, 2, 3):
            raise ValueError("Укажите канал OWON от 1 до 3")
        if not isinstance(self.load, str) or not 1 <= len(self.load.strip()) <= 100:
            raise ValueError("Укажите имя подключённой нагрузки")
        if any(type(value) is not bool for value in (self.allow_set, self.allow_on, self.allow_off)):
            raise ValueError("Укажите разрешённые переходы")
        if type(self.max_on_seconds) not in (int, float) or not 0 <= self.max_on_seconds <= 86400:
            raise ValueError("Длительность включения должна быть от 0 до 86 400 с")
        return ChannelRule(self.target.strip(), self.channel, self.load.strip(), self.allow_set, self.allow_on,
                           self.allow_off, self.max_on_seconds)


def channel_rule(stand, device, channel, action, devices):
    if stand is None or not stand.channel_rules:
        return None
    bindings = stand.bindings(devices)
    matches = [
        rule for rule in stand.channel_rules if rule.channel == channel
        and (rule.target in (device.address, device.stable_id) or bindings.get(rule.target, (None,))[0] == device)
    ]
    if len(matches) != 1:
        raise ValueError(f"{device.address} · CH{channel} · требуется одна однозначная привязка нагрузки")
    rule, = matches
    permitted = {"set": rule.allow_set, "output_on": rule.allow_on, "output_off": rule.allow_off}
    if not permitted[action]:
        raise ValueError(f"{device.address} · CH{channel} · действие {action} запрещено для «{rule.load}»")
    return rule


def confirm_channel(backend, device, rule, action, cancel, ask, report):
    if rule is None:
        return False
    before = backend.power_snapshot(device)
    name = {"set": "изменение уставок", "output_on": "подача питания", "output_off": "отключение"}[action]
    approved = bool(ask and ask(f"{device.identity}\nCH{rule.channel} · {rule.load}\n"
                                f"Подтвердите подключение нагрузки и действие «{name}».", cancel))
    report({"address": device.address, "identity": device.identity, "channel": rule.channel, "load": rule.load,
            "action": action, "approved": approved, "observed": before})
    if not approved:
        raise ValueError(f"CH{rule.channel} · действие для нагрузки «{rule.load}» требует подтверждения")
    if backend.power_snapshot(device) != before:
        raise ValueError(f"CH{rule.channel} · состояния выходов изменились после подтверждения")
    return before[rule.channel - 1]


def channel_timer(rule, cancel, control=None, disable=None):
    if rule is None or not rule.max_on_seconds:
        return None

    def expired():
        if control is not None:
            control.cancel_reason = f"Истёк лимит включения CH{rule.channel} · {rule.load}"
        if cancel is not None:
            cancel.set()
        if disable is not None:
            disable()

    timer = Timer(rule.max_on_seconds, expired)
    timer.daemon = True
    timer.start()
    return timer


def stop_managed_outputs(backend, targets, timeout=5.0):
    results = []
    for device, channel in sorted(set(targets), key=lambda item: (item[0].address, item[1])):
        deadline = monotonic() + timeout
        reason = ""
        confirmed = False
        while True:
            try:
                backend.disable_output(device, channel)
            except ResourceBusy as error:
                reason = str(error)
                if monotonic() >= deadline:
                    break
                sleep(min(0.1, max(0, deadline - monotonic())))
            except Exception as error:
                reason = str(error)
                break
            else:
                confirmed, reason = True, ""
                break
        results.append((device, channel, confirmed, reason))
    return results


def power_limits(recipe, stand):
    base = stand.power_limits if stand else PowerLimits()
    return base.combined(recipe.sample.power_limits) if recipe.sample else base


def check_setpoint(limits, args):
    limits.check(args["channel"], float(f"{args['volts']:.3f}"), float(f"{args['amps']:.3f}"))


@contextmanager
def enforce_limits(limits):
    token = active_limits.set(limits)
    try:
        yield
    finally:
        active_limits.reset(token)
