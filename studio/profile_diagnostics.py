from dataclasses import dataclass
from math import isclose
from threading import Event

from .channel_profiles import model_key, single_query
from .gw_lcr import profile_for, setup_values
from .instruments import identify_scpi, owon_action, rigol_action, scpi_action
from .model import Device, pause
from .scpi_profiles import DEMO_IDENTITIES, ScpiProfile, generator_output, generator_readings, number, output_state, scpi_profile


EXAMPLE_IDENTITIES = (*DEMO_IDENTITIES.values(), *(
    f"{vendor},{model},SIM,1.0"
    for vendor, models in (
        ("OWON", ("ODP3063", "XDM1041", "SDS1202", "SPE3051", "AG1022F")),
        ("RIGOL", ("DS1202Z-E", "DM858", "DHO804", "DP932A", "DG1022Z")),
        ("UNI-T", ("UT8805E", "UPO1084HD", "UDP3305S", "UTG962E")),
    ) for model in models
), "GW INSTEK,LCR-76100,SIM,REV E8.12")


@dataclass(frozen=True)
class Check:
    channel: int | None
    command: str
    reply: str
    status: str


def describe_profile(identity):
    model_key(identity)
    builtin = scpi_profile(identity)
    kind = identify_scpi(identity)
    if kind == "owon":
        return ScpiProfile(kind, "owon_odp", builtin.model, 3)
    if kind == "rigol":
        return ScpiProfile(kind, "rigol_ds1202", builtin.model, 2)
    if kind == "gw":
        return ScpiProfile(kind, "gw_lcr", builtin.model)
    return builtin


class ReadProbe:
    def __init__(self, channel, replies, checks):
        self.channel, self.replies, self.checks = channel, replies, checks

    def query(self, command):
        command = single_query(command)
        if command not in self.replies:
            raise ValueError(f"В симуляторе нет ответа на {command}")
        reply = self.replies[command]
        self.checks.append(Check(self.channel, command, reply, "passed"))
        return reply

    def write(self, command):
        raise ValueError(f"Команда записи заблокирована · {command}")


def live_identity(backend, device, cancel):
    if device.transport not in {"serial", "visa"} or device.kind in {"e7", "s100"}:
        raise ValueError("Для сверки выберите подключённый прибор SCPI")
    # Commands from imported descriptions never enter the transport path.
    command = "IDN?" if device.id_query.upper() == "IDN?" else "*IDN?"
    pause(cancel)
    with backend.scpi(device, timeout=1.5) as connection:
        pause(cancel)
        reply = connection.query(command).strip()
    pause(cancel)
    return Check(None, command, reply, "passed" if reply == device.identity else "failed")


def scope_replies(profile, channel, values):
    volts, hz = values["Vpp"], values["f"]
    if profile.dialect == "siglent":
        return {f"C{channel}:PAVA? PKPK": f"C{channel}:PAVA PKPK,{volts}V",
                f"C{channel}:PAVA? FREQ": f"C{channel}:PAVA FREQ,{hz}Hz"}
    if profile.dialect == "owon_scope":
        return {f":MEASU:CH{channel}:PKPK?": f"{volts}V", f":MEASU:CH{channel}:FREQ?": f"{hz}Hz"}
    if profile.dialect == "rigol_ds1202" and profile.model != "DS1202Z-E":
        return {f":MEAS:VPP? CHAN{channel}": str(volts), f":MEAS:FREQ? CHAN{channel}": str(hz)}
    return {f":MEAS:ITEM? VPP,CHAN{channel}": str(volts), f":MEAS:ITEM? FREQ,CHAN{channel}": str(hz)}


def supply_replies(profile, channel, values):
    voltage, current = str(values["U"]), str(values["I"])
    output = "1" if values["Выход"] == "ВКЛ" else "0"
    if profile.dialect == "owon_single":
        return {"MEAS:VOLT?": voltage, "MEAS:CURR?": current, "MEAS:POW?": str(values["P"]), "OUTP?": output}
    selector = f" (@{channel})" if profile.dialect == "keysight" else f" CH{channel}"
    return {f"MEAS:VOLT? CH{channel}": voltage, f"MEAS:CURR? CH{channel}": current, "OUTP?" + selector: output}


def generator_replies(profile, channel, values):
    f, level, offset = (values[key] for key in ("f", "Амплитуда", "Смещение"))
    if profile.dialect == "siglent":
        prefix = f"C{channel}:"
        return {prefix + "BSWV?": f"{prefix}BSWV WVTP,SINE,FRQ,{f}HZ,AMP,{level}V,OFST,{offset}V",
                prefix + "OUTP?": f"{prefix}OUTP OFF,LOAD,HZ"}
    if profile.dialect == "owon_ag":
        return {":CHAN?": "CH1", ":FUNC?": "SINE", ":FUNC:SINE:FREQ?": str(f),
                ":FUNC:SINE:AMPL?": str(level), ":FUNC:SINE:OFFS?": str(offset), f":CHAN:CH{channel}?": "OFF"}
    if profile.dialect == "unit_utg":
        prefix = f":CHAN{channel}:"
        return {prefix + key: value for key, value in (("BASE:WAV?", "SIN"), ("BASE:FREQ?", str(f)),
                ("BASE:AMPL?", str(level)), ("BASE:OFFS?", str(offset)), ("AMPL:UNIT?", "VPP"), ("OUTP?", "OFF"))}
    prefix = f"SOUR{channel}:"
    return {prefix + "FUNC?": "SIN", prefix + "FREQ?": str(f), prefix + "VOLT?": str(level),
            prefix + "VOLT:OFFS?": str(offset), prefix + "VOLT:UNIT?": "VPP", f"OUTP{channel}?": "0"}


def simulate_channel(simulator, device, profile, channel, checks, cancel):
    kind = profile.kind
    options = {} if kind == "dmm" else {"channel": channel}
    if kind == "gw":
        firmware = profile_for(device.identity)
        values = {"FUNC?": simulator.gw_pair, "FREQ?": str(simulator.gw_frequency),
                  "LEV:VOLT?": str(simulator.gw_level)}
        probe = ReadProbe(channel, values, checks)
        pair, frequency, level = setup_values(probe, firmware)
        if (pair, frequency, level) != (simulator.gw_pair, simulator.gw_frequency, simulator.gw_level):
            raise ValueError("Разобранные параметры не совпали с состоянием симулятора")
        return
    action = "fetch" if kind == "dmm" else "measure"
    [result] = simulator.execute(device, action, options, cancel)
    expected = result.values
    if kind == "dmm":
        command = {"owon_xdm": "MEAS1?", "rigol_3058": "VAL1?"}.get(profile.dialect, "FETC?")
        replies = {command: str(expected["Отсчёт"])}
        fields = ("Отсчёт",)
    elif kind in {"scope", "rigol"}:
        replies = scope_replies(profile, channel, expected)
        fields = ("Vpp", "f")
    elif kind == "owon":
        readings = [simulator.profile.dc_reading(*values) for values in
                    zip(simulator.volts, simulator.amps, simulator.output, strict=True)]
        replies = {"MEAS:VOLT:ALL?": ",".join(str(item[0]) for item in readings),
                   "MEAS:CURR:ALL?": ",".join(str(item[1]) for item in readings),
                   "CHAN:OUTP:ALL?": ",".join(str(int(item[2])) for item in readings)}
        fields = ("U", "I")
    elif kind == "supply":
        replies = supply_replies(profile, channel, expected)
        fields = ("U", "I", "P")
    else:
        replies = generator_replies(profile, channel, expected)
        fields = ("f", "Амплитуда", "Смещение")
    probe = ReadProbe(channel, replies, checks)
    if kind == "owon":
        observed = owon_action(probe, action, options).values
    elif kind == "rigol":
        observed = rigol_action(probe, device.identity, action, options).values
    elif profile.dialect == "owon_ag":
        if channel != 1:
            if generator_output(profile, channel, probe.query) != expected["Выход"]:
                raise ValueError("Разобранное состояние выхода не совпало с симулятором")
            checks.append(Check(channel, "Параметры сигнала", "Требуется выбор канала на приборе", "skipped"))
            return
        observed, _ = generator_readings(profile, channel, probe.query)
    else:
        observed = scpi_action(probe, device, action, options).values
    if any(observed[key] is None or not isclose(observed[key], expected[key], abs_tol=1e-12) for key in fields):
        raise ValueError("Разобранные показания не совпали с результатом симулятора")


def parse_sample(kind, reply, suffix):
    if kind == "number" and number(reply, suffix) is None:
        raise ValueError("В образце ответа нет конечного измерения")
    if kind == "state":
        output_state(reply)
    if kind == "text" and not reply.strip():
        raise ValueError("Пустой ответ")


def simulate_profile(identity, description=None, *, sample=None, cancel=None):
    from .simulator import Simulator

    cancel = Event() if cancel is None else cancel
    profile = describe_profile(identity)
    simulator = Simulator(0, profile=sample)
    device = Device(profile.kind, "DEMO::PROFILE", identity, "demo")
    checks = []
    ReadProbe(None, {"*IDN?": identity}, checks).query("*IDN?")
    if profile.kind != "scpi":
        for channel in range(1, profile.channels + 1):
            pause(cancel)
            try:
                simulate_channel(simulator, device, profile, channel, checks, cancel)
            except (KeyError, ValueError, TypeError) as error:
                checks.append(Check(channel, "Разбор команд профиля", str(error), "failed"))

    if description is not None:
        if model_key(description.identity) != model_key(identity):
            raise ValueError("Описание каналов относится к другой модели")
        modeled = {(check.channel, check.command.upper()): check.reply for check in checks if check.status == "passed"}
        for channel in description.channels:
            pause(cancel)
            if profile.kind != "scpi" and channel.number > profile.channels:
                checks.append(Check(channel.number, "Описание канала", "Канал отсутствует во встроенном профиле", "failed"))
                continue
            for entry in channel.checks:
                status, reply = "sample", entry.reply
                try:
                    parse_sample(entry.format, reply, channel.unit)
                    virtual_reply = modeled.get((channel.number, entry.query.upper()))
                    if virtual_reply is not None:
                        parse_sample(entry.format, virtual_reply, channel.unit)
                        status, reply = "passed", virtual_reply
                except ValueError as error:
                    status, reply = "failed", f"{entry.reply} · {error}"
                checks.append(Check(channel.number, entry.query, reply, status))
    return tuple(checks)
