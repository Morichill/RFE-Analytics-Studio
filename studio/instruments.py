from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, closing
from dataclasses import replace
from math import atan2, cos, degrees, exp, isfinite, log, sin, tau
import os
import platform
import re
import struct
from threading import Lock
from time import monotonic

import pyvisa
import serial
from serial.tools import list_ports

from .model import Device, Result, pause
from .e7_status import E7Frame, E7_STATUS_UNITS, RANGES, bias_code, decode_frame, segment_frequencies
from .gw_lcr import CORRECTIONS, configure, decoded_reading, profile_for, receive_until, setup_values
from .gw_load import LoadConditions, UNITS as LOAD_UNITS, load_reading, process_load
from .power import active_limits, check_setpoint
from .resource_lock import ResourceBusy, resource_lease
from .spectrum import SpectrumBridge
from .services import ObservedConnection, observe, settings as service_settings
from .scope_tools import require_frozen, scope_model, trigger_setup, waveform_metrics
from .scpi_profiles import (
    KINDS as SCPI_KINDS, generator_commands, measurements as scpi_measurements, number as scpi_number, scpi_profile,
)
from .transport import TERMINATORS, is_serial_address, parse_address, validate_visa


def identify_scpi(reply, allow_generic=True):
    name = reply.upper()
    if "OWON" in name and re.search(r"\b(?:ODP|OPD)3063\b", name):
        return "owon"
    if re.search(r"\b(?:LCR[ -]?)?76100\b", name):
        return "gw"
    if "RIGOL" in name and re.search(r"\bDS1202(?:Z-E|CA)?\b", name):
        return "rigol"
    profile = scpi_profile(reply)
    return profile.kind if profile and (profile.kind != "scpi" or allow_generic) else None


def open_serial(address, rate, timeout, profile=None):
    if profile is None:
        port = serial.Serial(baudrate=rate, timeout=timeout, write_timeout=timeout)
    else:
        port = serial.Serial(baudrate=profile.baud, bytesize=profile.data_bits, parity=profile.parity,
                             stopbits=profile.stop_bits, timeout=profile.timeout, write_timeout=profile.timeout)
    port.port = address
    port.dtr = False
    port.rts = False
    port.open()
    return port


class SerialScpi:
    def __init__(self, port, profile=None):
        self.port = port
        self.read_end = TERMINATORS[profile.read_end] if profile else b"\n"
        self.write_end = TERMINATORS[profile.write_end] if profile else b"\n"
        self.response_bytes = 0

    def write(self, command):
        self.port.write(command.encode("ascii") + self.write_end)

    def receive(self):
        payload = self.port.read_until(self.read_end, size=4096)
        if not payload or not payload.endswith(self.read_end):
            raise TimeoutError(f"{self.port.port}: нет полного сообщения")
        return payload.decode("ascii", "replace").strip()

    def query(self, command):
        self.port.reset_input_buffer()
        self.write(command)
        self.response_bytes = 0
        for _ in range(3):
            payload = self.port.read_until(self.read_end, size=4096)
            self.response_bytes += len(payload)
            if payload and not payload.endswith(self.read_end):
                implicit_cr = self.read_end == b"\n" and payload.endswith(b"\r")
                if not implicit_cr:
                    raise TimeoutError(f"{self.port.port}: неполный ответ на {command}")
            line = payload.decode("ascii", "replace").strip()
            if not line:
                break
            if line.upper() == command.upper():
                continue
            if line.upper().startswith(command.upper()):
                return line[len(command):].lstrip(" :")
            return line
        raise TimeoutError(f"{self.port.port}: нет ответа на {command}")


def read_e7_name(port):
    port.reset_input_buffer()
    port.write(b"\xAA\x40")
    response = port.read(6)
    if response in (b"\xAA\x40E728", b"\xAA\x40\xC5728"):
        return "Е7-28"
    return None


def probe_serial(address, rates, profile=None, allow_generic=False):
    try:
        with resource_lease(address, "Опрос COM"):
            return _probe_serial(address, rates, profile, allow_generic)
    except (OSError, ResourceBusy) as error:
        return None, str(error)


def _probe_serial(address, rates, profile, allow_generic=False):
    issues = []
    if profile is None or (profile.baud, profile.data_bits, profile.parity, profile.stop_bits) == (9600, 8, "N", 1):
        try:
            with open_serial(address, 9600, 0.30) as port:
                if name := read_e7_name(port):
                    return Device("e7", address, name, "serial", 9600, serial_profile=profile), None
        except serial.SerialException as error:
            return None, f"{address} · {error}"
    for rate in rates:
        try:
            with open_serial(address, rate, 0.30, profile) as port:
                scpi = ObservedConnection(SerialScpi(port, profile), address)
                for command in ("*IDN?", "IDN?"):
                    try:
                        started = monotonic()
                        reply = scpi.query(command)
                    except TimeoutError:
                        continue
                    if kind := identify_scpi(reply, allow_generic):
                        return Device(
                            kind, address, reply, "serial", rate, command, serial_profile=profile,
                            id_milliseconds=round(1000 * (monotonic() - started), 1),
                            id_bytes=scpi.response_bytes,
                        ), None
                    issues.append(reply)
        except (serial.SerialException, ValueError) as error:
            issues.append(str(error))
    return None, f"{address} · " + (" / ".join(dict.fromkeys(issues)) if issues else "нет ответа")


def visa_manager(backend="auto"):
    if backend != "auto":
        return pyvisa.ResourceManager(backend)
    try:
        return pyvisa.ResourceManager("@ivi")
    except (OSError, ValueError):
        return pyvisa.ResourceManager("@py")


def open_visa(manager, address, timeout):
    return manager.open_resource(
        address, open_timeout=timeout, timeout=timeout,
        read_termination="\n", write_termination="\n",
    )


def binary_block(scpi, command, *, newline):
    termination = scpi.read_termination
    try:
        scpi.read_termination = None
        scpi.write(command)
        header = scpi.read_bytes(2)
        if header[:1] != b"#" or not header[1:2].isdigit() or header[1:2] == b"0":
            raise ValueError(f"Rigol: неожиданный заголовок двоичного блока {header!r}")
        length = int(scpi.read_bytes(int(header[1:2])))
        if not 0 < length <= 24000000:
            raise ValueError(f"Rigol: недопустимый размер двоичного блока {length}")
        data = scpi.read_bytes(length + int(newline))
        if len(data) != length + int(newline) or (newline and data[-1:] != b"\n"):
            raise ValueError("Rigol: неполный двоичный блок")
        return data[:length]
    finally:
        scpi.read_termination = termination


def probe_visa(manager, address):
    try:
        with resource_lease(address, "Опрос VISA"), closing(open_visa(manager, address, 750)) as connection:
            scpi = ObservedConnection(connection, address)
            started = monotonic()
            scpi.write("*IDN?")
            payload = scpi.read_raw()
            reply = payload.decode("ascii", "replace").strip()
        if kind := identify_scpi(reply):
            return Device(kind, address, reply, "visa",
                          id_milliseconds=round(1000 * (monotonic() - started), 1), id_bytes=len(payload)), None
        return None, f"{address} · неподдерживаемый прибор · {reply}"
    except Exception as error:
        return None, f"{address} · {error}"


def parse_e7_frame(frame):
    parsed = decode_frame(frame)
    if parsed.overload:
        raise ValueError("Е7-28 сообщает о перегрузке")
    return parsed.frequency, parsed.magnitude, parsed.phase, parsed.bias, parsed.flags


def impedance_result(frame, pair, circuit, raw_frame=None):
    frequency, magnitude, phase, bias, flags = frame
    impedance = complex(magnitude * cos(phase), magnitude * sin(phase))
    admittance = 1 / impedance if impedance else None
    resistance, reactance = impedance.real, impedance.imag
    if circuit == "P":
        conductance = admittance if admittance is not None else 0j
        resistance = 1 / conductance.real if conductance.real else None
        reactance = -1 / conductance.imag if conductance.imag else None
    omega = tau * frequency
    loss = None
    if resistance is not None and reactance is not None:
        if circuit == "S" and reactance:
            loss = resistance / abs(reactance)
        elif circuit == "P" and resistance:
            loss = abs(reactance) / resistance
    pairs = {
        "Z–θ": ("|Z|", magnitude, "Ом", "θ", degrees(phase), "°"),
        "C–D": (f"C{circuit.lower()}", -1 / (omega * reactance) if reactance else None,
                 "Ф", "D", loss, ""),
        "L–Q": (f"L{circuit.lower()}", reactance / omega if reactance is not None else None,
                 "Гн", "Q", 1 / loss if loss else None, ""),
        "R–X": (f"R{circuit.lower()}", resistance, "Ом", f"X{circuit.lower()}", reactance, "Ом"),
        "Y–θ": ("|Y|", abs(admittance) if admittance is not None else None, "См",
                 "θ(Y)", -degrees(phase) if admittance is not None else None, "°"),
        "G–B": ("G", admittance.real if admittance is not None else None, "См",
                 "B", admittance.imag if admittance is not None else None, "См"),
        "R–Q": (f"R{circuit.lower()}", resistance, "Ом", "Q", 1 / loss if loss else None, ""),
    }
    key1, val1, unit1, key2, val2, unit2 = pairs[pair]
    status = raw_frame or E7Frame(frequency, magnitude, phase, bias, flags, 0, 0, 0)
    return Result(
        {key1: val1, key2: val2, "f": frequency, "Смещение": bias,
         **status.values(), "Модель расчёта": circuit,
         "Статус расчёта": "Деление на ноль" if val1 is None or val2 is None else "Готово"},
        {key1: unit1, key2: unit2, **E7_STATUS_UNITS},
    )


def e7_command(port, number, payload=b""):
    header = bytes((0xAA, number))
    port.reset_input_buffer()
    port.write(header + payload)
    if port.read(2) != header:
        raise RuntimeError(f"Е7-28 не подтвердил команду {number}")


def e7_frame(port, frequency, cancel, deadline=None):
    end = deadline if deadline is not None else monotonic() + 5
    while monotonic() < end:
        pause(cancel)
        e7_command(port, 72)
        flag = port.read(1)
        if not flag:
            raise TimeoutError("Е7-28: отсутствует статус измерения")
        if flag[0] & 0x80:
            frame = decode_frame(b"\xAA\x48" + flag + port.read(17))
            if frequency == 0 or frame.frequency == frequency or frame.overload and not frame.frequency:
                return frame
        pause(cancel, 0.05)
    raise TimeoutError(f"Е7-28: нет готового измерения на {frequency or 'текущей частоте'}")


def sweep_frequencies(args):
    start, stop, count = args["start"], args["stop"], args["points"]
    if args["scale"] == "log":
        frequencies = (round(exp(log(start) + log(stop / start) * i / (count - 1)))
                       for i in range(count))
    else:
        frequencies = (round(start + (stop - start) * i / (count - 1)) for i in range(count))
    return list(dict.fromkeys(frequencies))


def measure_e7(port, action, args, cancel):
    if action == "status":
        frame = e7_frame(port, 0, cancel)
        yield Result({"Статус": "Перегрузка" if frame.overload else "Готово", **frame.values()}, E7_STATUS_UNITS)
        return
    if action == "bias":
        code = bias_code(args["bias"])
        before = e7_frame(port, 0, cancel)
        if before.overload:
            raise ValueError("Исходное смещение нельзя проверить при перегрузке Е7-28")
        pause(cancel)
        e7_command(port, 70, struct.pack(">h", code))
        deadline = monotonic() + 5
        while monotonic() < deadline:
            after = e7_frame(port, 0, cancel, deadline)
            if not after.overload and round(after.bias * 10) == code:
                yield Result({"Смещение задано": args["bias"], "Смещение до": before.bias,
                              "Смещение считано": after.bias, "Статус": "Подтверждено кадром Е7-28"},
                             {"Смещение задано": "В", "Смещение до": "В", "Смещение считано": "В"})
                return
            pause(cancel, 0.05)
        raise ValueError("Е7-28 не подтвердил уставку смещения")
    if args["speed"] != "Текущая":
        e7_command(port, 73 if args["speed"] == "Быстро" else 74)
    if args["range"] == "Авто":
        e7_command(port, 65)
    elif args["range"] != "Текущий":
        e7_command(port, 66, bytes([RANGES.index(args["range"])]))
    frequencies = (segment_frequencies(args["segments"]) if action == "segments"
                   else sweep_frequencies(args) if action == "sweep" else [args["frequency"]])
    for frequency in frequencies:
        pause(cancel)
        if frequency:
            if frequency < 25:
                raise ValueError("Частота Е7-28 должна быть не менее 25 Гц")
            e7_command(port, 67, struct.pack(">I", frequency))
        pause(cancel, args["settle"])
        frames = []
        for index in range(args["averages"]):
            frame = e7_frame(port, frequency, cancel)
            if frame.overload:
                break
            if frames and frames[0].frequency != frame.frequency:
                raise ValueError("Рабочая частота изменилась во время усреднения")
            frames.append(frame)
            if index < args["averages"] - 1:
                pause(cancel, max(0.1, args["settle"]))
        if frame.overload:
            yield Result({"Статус": "Перегрузка", **frame.values(), "Частота задана": frequency or frame.frequency},
                         {**E7_STATUS_UNITS, "Частота задана": "Гц"})
            continue
        mean = sum((f.complex_value() for f in frames), 0j) / len(frames)
        result = impedance_result(
            (frame.frequency, abs(mean), atan2(mean.imag, mean.real), frame.bias, frame.flags),
            args["pair"], args["circuit"], frame,
        )
        if action in ("sweep", "segments"):
            key = next(iter(result.values))
            if result.values[key] is not None:
                result.x = [frame.frequency]
                result.y = [result.values[key]]
                result.x_label = "Частота, Гц"
                result.y_label = f"{key}, {result.units[key]}"
                result.x_log = args.get("scale") == "log"
        yield result


def reading(text, *, missing=False):
    value = float(text)
    if not isfinite(value) or abs(value) >= 1e19:
        if missing:
            return None
        raise ValueError(f"Прибор вернул недопустимое значение {text}")
    return value


def output_states(scpi):
    states = scpi.query("CHAN:OUTP:ALL?").strip().upper().split(",")
    mapping = {"ON": True, "OFF": False, "1": True, "0": False}
    if len(states) != 3 or any(state.strip() not in mapping for state in states):
        raise ValueError("OWON: не удалось определить состояние трёх выходов")
    return [mapping[state.strip()] for state in states]


def owon_measurements(scpi, *, partial=False):
    def fields(command):
        values = []
        for value in scpi.query(command).split(","):
            try:
                values.append(reading(value, missing=partial))
            except ValueError:
                if not partial:
                    raise
                values.append(None)
        return values

    volts = fields("MEAS:VOLT:ALL?")
    amps = fields("MEAS:CURR:ALL?")
    if len(volts) != 3 or len(amps) != 3:
        raise ValueError("OWON: ожидалось три значения напряжения и тока")
    return tuple(zip(volts, amps, output_states(scpi), strict=True))


def owon_setpoints(scpi):
    volts = [reading(value) for value in scpi.query("APP:VOLT?").split(",")]
    amps = [reading(value) for value in scpi.query("APP:CURR?").split(",")]
    if len(volts) != 3 or len(amps) != 3 or any(value < 0 for value in (*volts, *amps)):
        raise ValueError("OWON: не удалось подтвердить уставки трёх каналов")
    return tuple(zip(volts, amps, strict=True))


def set_output(scpi, channel, enabled, states):
    states[channel - 1] = enabled
    scpi.write("CHAN:OUTP:ALL " + ",".join(str(int(state)) for state in states))
    if output_states(scpi) != states:
        raise RuntimeError("OWON не подтвердил состояние выходов")


def owon_modes(scpi):
    modes = {}
    for mode, name in (("SER", "Последовательно"), ("PAR", "Параллельно"), ("TRAC", "Tracking")):
        raw = scpi.query(f"OUTP:{mode}?").strip().upper()
        if raw not in ("0", "OFF", "1", "ON"):
            raise ValueError(f"OWON · состояние {name} не подтверждено")
        modes[name] = raw in ("1", "ON")
    return modes


def require_independent_outputs(scpi):
    active = [name for name, enabled in owon_modes(scpi).items() if enabled]
    if active:
        raise RuntimeError(f"OWON: одиночный канал недоступен при связке {' / '.join(active)}")


def owon_panel(measurements, setpoints, channel=None):
    values, units = {}, {}
    for index, ((volts, amps, output), (volts_set, amps_set)) in enumerate(zip(measurements, setpoints, strict=True), 1):
        if channel is not None and channel != index:
            continue
        prefix = "" if channel is not None else f"CH{index} "
        valid = volts is not None and amps is not None
        margin = amps_set - amps if valid and output else None
        mode = ("Недоступен" if not valid else "ВЫКЛ" if not output else
                "Около CC" if margin <= 0.002 else "Около CV" if abs(volts - volts_set) <= 0.01 else "Не определён")
        values.update({prefix + key: value for key, value in {"U": volts, "I": amps, "P": volts * amps if valid else None,
                       "U зад.": volts_set, "I зад.": amps_set, "Запас по току": margin, "Оценка режима": mode,
                       "Выход": "ВКЛ" if output else "ВЫКЛ"}.items()})
        units.update({prefix + key: unit for key, unit in {"U": "В", "I": "А", "P": "Вт",
                      "U зад.": "В", "I зад.": "А", "Запас по току": "А"}.items()})
    return Result(values, units)


def owon_action(scpi, action, args, register_output=None):
    if action == "modes":
        modes = owon_modes(scpi)
        return Result({name: "ВКЛ" if enabled else "ВЫКЛ" for name, enabled in modes.items()})
    if action in ("channels", "power"):
        return owon_panel(owon_measurements(scpi, partial=True), owon_setpoints(scpi), args.get("channel"))
    channel = args["channel"]
    limits = active_limits.get()
    if action in ("output_on", "output_off", "set"):
        require_independent_outputs(scpi)
    if action in ("output_on", "output_off"):
        states = output_states(scpi)
        enabled = action == "output_on"
        if enabled and limits and limits.configured:
            limits.check(channel, *owon_setpoints(scpi)[channel - 1])
        if enabled and not states[channel - 1] and register_output is not None:
            register_output(channel)
        set_output(scpi, channel, enabled, states)
        return Result({"Канал": channel, "Выход": "ВКЛ" if enabled else "ВЫКЛ"})
    if action == "measure":
        volts, amps, enabled = owon_measurements(scpi)[channel - 1]
        return Result({"U": volts, "I": amps, "Канал": channel, "Выход": "ВКЛ" if enabled else "ВЫКЛ"},
                      {"U": "В", "I": "А"})
    voltage_first = False
    if limits and limits.configured:
        check_setpoint(limits, args)
        if output_states(scpi)[channel - 1]:
            previous_voltage, previous_current = owon_setpoints(scpi)[channel - 1]
            limits.check(channel, previous_voltage, previous_current)
            voltage_first = args["volts"] < previous_voltage
    scpi.write(f"INST:NSEL {channel}")
    if int(scpi.query("INST:NSEL?")) != channel:
        raise RuntimeError(f"OWON не выбрал CH{channel}")
    voltage = f"VOLT {args['volts']:.3f}"
    current = f"CURR {args['amps']:.3f}"
    for command in ((voltage, current) if voltage_first else (current, voltage)):
        scpi.write(command)
    values = {"U зад.": reading(scpi.query("VOLT?")), "I зад.": reading(scpi.query("CURR?"))}
    if abs(values["U зад."] - args["volts"]) > 0.001 or abs(values["I зад."] - args["amps"]) > 0.001:
        raise RuntimeError("OWON не подтвердил уставки")
    if limits and limits.configured:
        limits.check(channel, values["U зад."], values["I зад."])
    units = {"U зад.": "В", "I зад.": "А"}
    return Result({**values, "Канал": channel, "Выход": "ВКЛ" if output_states(scpi)[channel - 1] else "ВЫКЛ"}, units)


def gw_sweep(args, cancel, configure_point, read_point):
    for frequency in sweep_frequencies(args):
        pause(cancel)
        configure_point({**args, "frequency": frequency, "pair": "R-X"})
        pause(cancel, args["settle"])
        result = read_point()
        impedance = load_reading(result.values, "развёртки")
        actual = result.values["Частота теста"]
        result.x, result.y = [actual], [abs(impedance)]
        result.x_label, result.y_label = "Частота, Гц", "|Z|, Ом"
        result.x_log = args["scale"] == "log"
        yield result


def gw_action(scpi, action, args, cancel, identity=""):
    if action == "load_measure" or action == "correction" and args["correction"] == "load":
        profile = profile_for(identity, args["profile"])

        def settings():
            mode, frequency, level = setup_values(scpi, profile)
            source = scpi.query("TRIG:SOUR?").strip().upper()
            if mode.upper() != "R-X" or source != "INT":
                raise ValueError("Для LOAD выберите на GW Instek пару R-X и внутренний запуск INT")
            states = [scpi.query(f"CORR:{name}:STAT?").strip().casefold() for name in ("OPEN", "SHOR")]
            if any(state not in {"on", "1"} for state in states):
                raise ValueError("Для LOAD выполните и включите OPEN и SHORT на тех же щупах")
            return LoadConditions(identity, frequency, level, args["load_fixture"].strip(), source)

        conditions = settings()

        def readings(count):
            captures = []
            for index in range(count):
                pause(cancel, 0.4 if index else 0)
                response = scpi.query("FETC?")
                captures.append(load_reading(decoded_reading(response, "R-X")[0]))
            if settings() != conditions:
                raise ValueError("Настройки GW Instek изменились во время чтения LOAD")
            pause(cancel)
            return captures

        return Result(process_load(action, args, conditions, readings), LOAD_UNITS)
    if action in ("profile", "configure", "trigger_setup", "trigger_read", "typed", "correction"):
        profile = profile_for(identity, args["profile"])
        profile_values = {"Профиль SCPI": profile.caption}
        units = {"Частота теста": "Гц", "Частота задана": "Гц", "Частота до": "Гц",
                 "Уровень теста": "В", "Уровень задан": "В", "Уровень до": "В"}

        def cancellation():
            pause(cancel)

        if action == "configure":
            return Result({**profile_values, **configure(scpi, profile, args, cancellation)}, units)
        if action == "trigger_setup":
            before = scpi.query("TRIG:SOUR?").upper()
            cancellation()
            scpi.write(f"TRIG:SOUR {args['trigger_source']}")
            actual = scpi.query("TRIG:SOUR?").upper()
            if actual != args["trigger_source"]:
                raise ValueError(f"GW Instek подтвердил источник {actual} вместо {args['trigger_source']}")
            return Result({**profile_values, "Источник до": before, "Источник запуска": actual})
        if action == "correction":
            kind = args["correction"]
            command = CORRECTIONS[kind]
            state = scpi.query(f"CORR:{command}:STAT?")
            cancellation()
            scpi.write(f"CORR:{command}")
            deadline = monotonic() + args["trigger_timeout"]
            messages = []
            while monotonic() < deadline:
                message = receive_until(scpi, max(0.01, deadline - monotonic()), cancellation)
                messages.append(message)
                outcome = message.strip().casefold()
                if outcome in ("pass", "fail"):
                    return Result({**profile_values, "Компенсация": kind, "Итог": outcome.upper(),
                                   "Состояние до": state, "Ответ": " | ".join(messages)})
                if len(messages) > 20:
                    break
            raise ValueError(f"Компенсация {kind} не подтверждена · {' | '.join(messages)}")
        mode, frequency, level = setup_values(scpi, profile)
        if action == "profile":
            return Result({**profile_values, "Режим": mode, "Частота теста": frequency,
                           "Уровень теста": level, "Источник запуска": scpi.query("TRIG:SOUR?"),
                           "Режим результата": scpi.query("SYST:RES?")}, units)
        extra = {}
        if action == "trigger_read":
            source = scpi.query("TRIG:SOUR?").upper()
            if source != args["trigger_source"]:
                raise ValueError(f"Фактический источник {source} · выберите {args['trigger_source']} отдельным действием")
            report_mode = scpi.query("SYST:RES?").upper()
            began = monotonic()
            if source in ("EXT", "MAN"):
                if report_mode != "AUTO":
                    raise ValueError("Для ожидания внешнего или ручного запуска выберите режим ответа AUTO на приборе")
                response = receive_until(scpi, args["trigger_timeout"], cancellation)
            elif source == "BUS":
                cancellation()
                scpi.write("*TRG")
                response = receive_until(scpi, args["trigger_timeout"], cancellation)
            else:
                response = scpi.query("FETC?")
            extra = {"Источник запуска": source, "Ожидание": monotonic() - began}
            units["Ожидание"] = "с"
        else:
            response = scpi.query("FETC?")
        values, reading_units = decoded_reading(response, mode)
        return Result({**values, **profile_values, **extra, "Частота теста": frequency, "Уровень теста": level},
                      {**reading_units, **units})
    if action == "command":
        scpi.write(args["command"])
        pause(cancel, args["settle"])
        query = args["query"]
    elif action == "query":
        query = args["query"]
    else:
        query = "FETC?"
    response = scpi.query(query).strip()
    if re.match(r"^(?:ERR(?:OR)?\b|\?)", response, re.IGNORECASE):
        raise RuntimeError(f"GW Instek: {response}")
    values = {}
    if query.upper().lstrip(":") in {"FETC?", "FETCH?"}:
        fields = response.split(",")
        try:
            values["Параметр 1"] = reading(fields[0], missing=True)
            if len(fields) > 1:
                values["Параметр 2"] = reading(fields[1], missing=True)
        except ValueError as error:
            raise ValueError(f"GW Instek: неожиданный формат FETC? — {response}") from error
    return Result({**values, "Ответ": response})


def rigol_auto_setup(scpi, channel, command):
    if scpi.query(":SYST:AUT?").strip().upper() not in {"1", "+1", "ON"}:
        raise ValueError("Rigol · функция AUTO отключена на приборе")
    scpi.write(command)
    if scpi.query("*OPC?").strip() not in {"1", "+1"}:
        raise ValueError("Rigol · завершение автонастройки не подтверждено")
    gain = reading(scpi.query(f":CHAN{channel}:SCAL?"))
    timebase = reading(scpi.query(":TIM:MAIN:SCAL?"))
    if min(gain, timebase) <= 0:
        raise ValueError("Rigol · прибор вернул неверную шкалу")
    return Result({"Канал": channel, "В/дел": gain, "с/дел": timebase})


def rigol_action(scpi, identity, action, args, cancel=None):
    model = scope_model(identity)
    z_series, ca_series = model == "DS1202Z-E", model == "DS1202CA"
    channel = f"CHAN{args.get('channel', 1)}"
    if action == "auto_setup":
        if not z_series:
            raise ValueError("Автонастройка доступна для DS1202Z-E")
        return rigol_auto_setup(scpi, args["channel"], ":AUToscale")
    if action == "profile":
        return Result({"Модель": model, "Идентификатор": identity, "Формат кадра": "Время и напряжение" if z_series else "Коды АЦП",
                       "Два канала и RAW": "Поддерживаются" if z_series else "Профиль CA"})
    if action in ("dual", "trigger", "metrics", "single_ready", "trigger_capture") and not z_series:
        raise ValueError(f"{model} · действие требует профиль DS1202Z-E")
    if action in ("single_ready", "trigger_capture"):
        expected = "WAIT" if action == "single_ready" else "STOP"
        if action == "single_ready":
            scpi.write(":SING")
        deadline = monotonic() + args["trigger_timeout"]
        while monotonic() < deadline:
            state = scpi.query(":TRIG:STAT?").strip().upper()
            if state == expected:
                if action == "single_ready":
                    return Result({"Триггер": "WAIT"})
                result = rigol_z_trace(scpi, args["channel"])
                result.values.update({"Триггер": "STOP", "Источник времени": "Отсчёт от триггера осциллографа"})
                return result
            if action == "single_ready" and state in {"TD", "STOP"}:
                raise RuntimeError("Rigol · триггер сработал до переключения питания")
            pause(cancel, 0.05)
        if action == "trigger_capture":
            scpi.write(":STOP")
        raise TimeoutError(f"Rigol · состояние {expected} не подтверждено")
    if action == "trigger":
        return trigger_setup(scpi, args)
    if action == "dual":
        require_frozen(scpi)
        if any(scpi.query(f":CHAN{index}:DISP?").strip() not in ("1", "ON") for index in (1, 2)):
            raise ValueError("Rigol · на замороженном кадре должны быть видны оба канала")
        first = rigol_z_trace(scpi, 1)
        require_frozen(scpi)
        second = rigol_z_trace(scpi, 2)
        require_frozen(scpi)
        if first.x != second.x:
            raise ValueError("Rigol · CH1 и CH2 вернули разные временные шкалы")
        return Result({"Идентификатор": identity, "Точек на канал": len(first.x), "Кадр": "STOP",
                       "CH1 Vpp": first.values["Vpp"], "CH2 Vpp": second.values["Vpp"]},
                      {"CH1 Vpp": "В", "CH2 Vpp": "В"}, first.x, first.y, first.x_label,
                      "CH1, В", traces={"CH2, В": second.y})
    if action == "metrics":
        trace = rigol_z_trace(scpi, args["channel"])
        result = waveform_metrics(trace.x, trace.y)
        result.values.update({"Идентификатор": identity, "Канал": args["channel"]})
        return result
    if action in ("run", "stop", "single"):
        if action == "single" and ca_series:
            raise ValueError("Для DS1202CA режим Single задаётся на передней панели")
        command = {"run": ":RUN", "stop": ":STOP", "single": ":SING"}[action]
        scpi.write(command)
        return Result({"Команда": action})
    if action == "setup":
        scpi.write(f":{channel}:SCAL {args['volt_div']:g}")
        timebase = ":TIM:MAIN:SCAL" if z_series else ":TIM:SCAL"
        scpi.write(f"{timebase} {args['time_div']:g}")
        return Result({"В/дел": reading(scpi.query(f":{channel}:SCAL?")),
                       "с/дел": reading(scpi.query(f"{timebase}?"))})
    if action == "measure":
        prefix = ":MEAS:ITEM? " if z_series else ":MEAS:"
        separator = "," if z_series else "? "
        return Result(
            {label: reading(scpi.query(f"{prefix}{command}{separator}{channel}"), missing=True)
             for label, command in (("Vpp", "VPP"), ("f", "FREQ"))},
            {"Vpp": "В", "f": "Гц"},
        )
    if ca_series:
        scpi.write(":WAV:POIN:MODE NORM")
        data = binary_block(scpi, f":WAV:DATA? {channel}", newline=False)
        return Result({"Канал": args["channel"], "Точек": len(data), "Идентификатор": identity}, {}, list(range(len(data))),
                      list(data), "Отсчёт", "Код АЦП")
    result = rigol_z_trace(scpi, args["channel"])
    result.values["Идентификатор"] = identity
    return result


def rigol_z_trace(scpi, channel, start=1, stop=1200, mode="NORM"):
    scpi.write(f":WAV:SOUR CHAN{channel}")
    scpi.write(f":WAV:MODE {mode}")
    scpi.write(":WAV:FORM BYTE")
    if stop is not None:
        scpi.write(":WAV:STAR 1")
        scpi.write(f":WAV:STOP {stop}")
    if start != 1:
        scpi.write(f":WAV:STAR {start}")
    if mode == "RAW" and (int(scpi.query(":WAV:STAR?")), int(scpi.query(":WAV:STOP?"))) != (start, stop):
        raise ValueError(f"Rigol · диапазон {start}–{stop} выходит за глубину замороженной памяти")
    preamble = [float(v) for v in scpi.query(":WAV:PRE?").split(",")]
    if len(preamble) != 10 or not all(isfinite(value) for value in preamble):
        raise ValueError("Rigol: некорректная преамбула осциллограммы")
    dt, t0, i0, dv, v0, ref = preamble[4:]
    data = binary_block(scpi, ":WAV:DATA?", newline=True)
    if not data or dt <= 0 or dv <= 0 or mode == "RAW" and len(data) != stop - start + 1:
        raise ValueError("Rigol: пустая осциллограмма или неверный масштаб")
    x = [(i - i0) * dt + t0 for i in range(start - 1, start - 1 + len(data))]
    y = [(v - v0 - ref) * dv for v in data]
    return Result({"Канал": channel, "Точек": len(y), "Vpp": max(y) - min(y)},
                  {"Vpp": "В"}, x, y, "Время, с", "Напряжение, В")


def rigol_memory(scpi, identity, args, cancel):
    if scope_model(identity) != "DS1202Z-E":
        raise ValueError("Глубокая память доступна для профиля DS1202Z-E")
    first, count = args["first_point"], args["point_count"]
    if first + count - 1 > 24_000_000:
        raise ValueError("Запрошенный диапазон превышает 24 млн отсчётов")
    for start in range(first, first + count, args["block_points"]):
        pause(cancel)
        stop = min(first + count - 1, start + args["block_points"] - 1)
        try:
            require_frozen(scpi)
            result = rigol_z_trace(scpi, args["channel"], start, stop, "RAW")
            require_frozen(scpi)
        except Exception as error:
            raise RuntimeError(f"Rigol · блок {start}–{stop} · {error}") from error
        result.values.update({"Идентификатор": identity, "Первый отсчёт": start, "Последний отсчёт": stop, "Формат": "RAW/BYTE"})
        yield result


def scpi_action(scpi, device, action, args):
    profile = scpi_profile(device.identity)
    if not profile or profile.kind != device.kind:
        raise ValueError("Идентификатор не соответствует профилю SCPI")
    if action == "profile":
        return Result({"Модель": profile.model, "Профиль SCPI": profile.dialect,
                       "Каналов": profile.channels if profile.kind != "scpi" else None,
                       "Идентификатор": device.identity, "Адрес": device.address})
    if action == "query":
        reply = scpi.query(args["request"]).strip()
        try:
            numeric = scpi_number(reply)
        except ValueError:
            numeric = None
        values = {"Ответ": reply}
        if numeric is not None:
            values["Отсчёт"] = numeric
        return Result(values)
    if action == "capture":
        if profile.dialect not in {"rigol", "rigol_dho"} or device.transport not in {"visa", "demo"}:
            raise ValueError("Кадр доступен для Rigol DS1000Z и DHO800/900 по VISA; для этого подключения используйте показания")
        if args["channel"] > profile.channels:
            raise ValueError(f"{profile.model} · доступно каналов: {profile.channels}")
        return rigol_z_trace(scpi, args["channel"], stop=None if profile.dialect == "rigol_dho" else 1200)
    if action == "auto_setup":
        if profile.dialect not in {"rigol", "rigol_dho"} or args["channel"] > profile.channels:
            raise ValueError("Для выбранного осциллографа или канала автонастройка недоступна")
        command = ":AUToset" if profile.dialect == "rigol_dho" else ":AUToscale"
        return rigol_auto_setup(scpi, args["channel"], command)
    if action == "configure":
        values, units = generator_commands(profile, args, scpi.query, scpi.write)
        return Result(values, units)
    values, units = scpi_measurements(profile, action, args, scpi.query, scpi.write)
    return Result(values, units)


class Instruments:
    def __init__(self, backend="auto"):
        self.spectrum = SpectrumBridge()
        self.visa = None
        self.visa_lock = Lock()
        self.visa_backend = validate_visa(backend)
        self.serial_profiles = {}

    def configure_visa(self, backend):
        backend = validate_visa(backend)
        if backend != self.visa_backend:
            if self.visa is not None:
                self.visa.close()
                self.visa = None
            self.visa_backend = backend

    def manager(self):
        with self.visa_lock:
            if self.visa is None:
                self.visa = visa_manager(self.visa_backend)
            return self.visa

    def discover(self, manual):
        tasks = []
        notes = []
        explicit_serial = set()
        rates = (9600, 115200, 38400, 57600, 1200, 19200)
        with ThreadPoolExecutor(max_workers=8) as pool:
            ports = {(entry.device.upper() if os.name == "nt" else entry.device): rates for entry in list_ports.comports()
                     if not re.search(r"BLUETOOTH|BTHENUM", f"{entry.hwid} {entry.description}", re.I)}
            visa_addresses = set()
            try:
                manager = self.manager()
                visa_addresses.update(address for address in manager.list_resources("?*")
                                      if re.search(r"::(?:INSTR|SOCKET)$", address, re.I) and not address.upper().startswith("ASRL"))
                engine = type(manager.visalib).__module__
                notes.append(f"VISA · PyVISA {pyvisa.__version__} · {platform.architecture()[0]} · {manager.visalib.library_path}")
                if engine.startswith("pyvisa_py"):
                    notes.append("VISA · используется PyVISA-py. Для USB нужны совместимый драйвер и доступ к устройству.")
            except Exception as error:
                manager = None
                notes.append(f"VISA · {error}")
            self.serial_profiles = {}
            for entry in manual:
                try:
                    address, profile = parse_address(entry)
                except ValueError as error:
                    notes.append(f"Адрес {entry} · {error}")
                    continue
                if is_serial_address(address):
                    explicit_serial.add(address)
                    ports[address] = (profile.baud,) if profile else rates
                    if profile:
                        self.serial_profiles[address] = profile
                        notes.append(f"{address} · профиль {profile.label}")
                else:
                    visa_addresses.add(address)
            for address, baudrates in sorted(ports.items()):
                tasks.append(pool.submit(probe_serial, address, baudrates, self.serial_profiles.get(address),
                                         address in explicit_serial))
            if manager is not None:
                for address in sorted(visa_addresses):
                    tasks.append(pool.submit(probe_visa, manager, address))
            try:
                devices = self.discover_spectrum()
            except Exception as error:
                devices = []
                notes.append(f"S-100 · {error}")
            for task in tasks:
                device, note = task.result()
                if device:
                    devices.append(device)
                if note:
                    notes.append(note)
        return sorted(devices, key=lambda device: (device.kind, device.address)), notes

    def discover_spectrum(self):
        with resource_lease("CCD::SDK", "Опрос S-100"):
            return self.spectrum.discover()

    @contextmanager
    def scpi(self, device, timeout=None):
        with resource_lease(device.address, "Обмен SCPI"):
            if device.transport == "serial":
                selected = timeout if timeout is not None else min(1.5, service_settings().io_seconds)
                profile = device.serial_profile
                if profile is not None and timeout is not None and profile.timeout > selected:
                    profile = replace(profile, timeout=selected)
                with observe(device.address, "Открытие COM", selected):
                    port = open_serial(device.address, device.baud, selected, profile)
                with port:
                    yield ObservedConnection(SerialScpi(port, profile), device.address)
            else:
                selected = timeout if timeout is not None else service_settings().io_seconds
                with observe(device.address, "Открытие VISA", selected):
                    scpi = open_visa(self.manager(), device.address, round(1000 * selected))
                try:
                    yield ObservedConnection(scpi, device.address)
                finally:
                    with observe(device.address, "Закрытие VISA", service_settings().cleanup_seconds):
                        scpi.close()

    def execute(self, device, action, args, cancel, register_output=None):
        pause(cancel)
        if device.kind == "s100":
            with resource_lease("CCD::SDK", "Регистрация S-100"):
                yield self.spectrum.capture(device, action, args, cancel)
        elif device.kind == "e7":
            with resource_lease(device.address, "Измерение Е7-28"), open_serial(
                device.address, device.baud, min(0.6, service_settings().io_seconds), device.serial_profile
            ) as port:
                connection = ObservedConnection(port, device.address)
                if not read_e7_name(connection):
                    raise RuntimeError("Е7-28 не отвечает на выбранном порту")
                yield from measure_e7(connection, action, args, cancel)
        else:
            with self.scpi(device) as scpi:
                if device.kind == "owon":
                    reply = scpi.query("*IDN?").strip()
                    if reply != device.identity:
                        raise RuntimeError(f"OWON: изменился идентификатор прибора · {reply}")
                    yield owon_action(scpi, action, args, register_output)
                elif device.kind == "gw":
                    reply = scpi.query(device.id_query).strip()
                    if reply != device.identity:
                        raise RuntimeError(f"GW Instek: изменился идентификатор прибора · {reply}")
                    if action == "sweep":
                        yield from gw_sweep(args, cancel,
                                           lambda point: gw_action(scpi, "configure", point, cancel, device.identity),
                                           lambda: gw_action(scpi, "trigger_read", {
                                               **args, "trigger_source": "INT", "trigger_timeout": 3.0,
                                           }, cancel, device.identity))
                    else:
                        yield gw_action(scpi, action, args, cancel, device.identity)
                elif device.kind == "rigol":
                    reply = scpi.query("*IDN?").strip()
                    if reply != device.identity:
                        raise RuntimeError(f"Rigol: изменился идентификатор прибора · {reply}")
                    if action == "memory":
                        yield from rigol_memory(scpi, device.identity, args, cancel)
                    else:
                        yield rigol_action(scpi, device.identity, action, args, cancel)
                elif device.kind in SCPI_KINDS:
                    reply = scpi.query(device.id_query).strip()
                    if reply != device.identity:
                        raise RuntimeError(f"SCPI · изменился идентификатор прибора · {reply}")
                    yield scpi_action(scpi, device, action, args)

    def disable_output(self, device, channel):
        with self.scpi(device, timeout=service_settings().cleanup_seconds) as scpi:
            if scpi.query("*IDN?").strip() != device.identity:
                raise RuntimeError("Идентификатор OWON изменился")
            require_independent_outputs(scpi)
            set_output(scpi, channel, False, output_states(scpi))

    def power_snapshot(self, device):
        with self.scpi(device) as connection:
            if connection.query(device.id_query).strip() != device.identity:
                raise RuntimeError(f"{device.address} · идентификатор OWON изменился")
            return output_states(connection)

    def ready_for_read(self, device):
        with self.scpi(device) as connection:
            return connection.query(device.id_query).strip() == device.identity

    def close(self):
        self.spectrum.close()
        if self.visa is not None:
            self.visa.close()
            self.visa = None
