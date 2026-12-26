from dataclasses import asdict
from math import atan2, cos, degrees, exp, sin, tau
from threading import Lock

from .instruments import gw_sweep, impedance_result, owon_panel, sweep_frequencies
from .e7_status import E7Frame, E7_STATUS_UNITS, RANGES, segment_frequencies
from .gw_lcr import decoded_reading
from .gw_load import LoadConditions, UNITS as LOAD_UNITS, parse_pair, process_load
from .scope_tools import waveform_metrics
from .scpi_profiles import DEMO_IDENTITIES, DMM_MODES, WAVEFORMS, measurements as scpi_measurements, scpi_profile
from .services import record_exchange
from .model import Device, NAMES, Result, pause
from .power import active_limits, check_setpoint
from .run_events import replay_journal
from .spectrum import apply_background, apply_dark_file, spectrum_result, wavelengths
from .spectrum_processing import pick_exposure, spectrum_roi, wavelength_profile
from .simulation_tools import MODEL_ID, PROFILES


class Simulator:
    replay_journal = staticmethod(replay_journal)

    def __init__(self, delay_scale=1.0, profile=None, fault=None, replay=None):
        self.delay_scale = delay_scale
        self.profile = profile or next(iter(PROFILES.values()))
        if fault is not None and replay is not None:
            raise ValueError("Выберите либо имитацию отказа, либо повтор обмена")
        self.fault = fault.normalized() if fault is not None else None
        self.replay = replay
        self.fault_calls = 0
        self.lock = Lock()
        self.output = [False] * 3
        self.volts = [0.0] * 3
        self.amps = [0.01] * 3
        self.frequency = 1000
        self.e7_range = 3
        self.e7_auto_range = False
        self.bias = 0.0
        self.gw_frequency = 1000.0
        self.gw_level = 1.0
        self.gw_pair = "Cp-D"
        self.gw_trigger = "INT"
        self.scope_volts = 1.0
        self.scope_time = 0.001
        self.armed = False
        self.trigger = {}
        self.supply_edges = {}
        self.generator_settings = {}
        self.backgrounds = {}

    def discover(self, manual):
        return [
            Device(kind, f"DEMO::{kind.upper()}", DEMO_IDENTITIES.get(kind, NAMES[kind] + ("Z-E" if kind == "rigol" else "")), "demo")
            for kind in NAMES if kind != "wait"
        ], []

    def repeat_context(self):
        with self.lock:
            profile = asdict(self.profile)
            profile["spectrum_peaks"] = [list(peak) for peak in self.profile.spectrum_peaks]
            return {"model": MODEL_ID, "profile": profile,
                    "fault": {**asdict(self.fault), "already_called": self.fault_calls}
                    if self.fault else None,
                    "replay": self.replay.context() if self.replay else None}

    def execute(self, device, action, args, cancel, register_output=None):
        with record_exchange("simulate", f"{device.kind}.{action}"):
            yield from self.acquire(device, action, args, cancel, register_output)

    def acquire(self, device, action, args, cancel, register_output):
        if device.transport != "demo" and (self.fault is not None or self.replay is not None):
            raise ValueError("Симулятор принимает только виртуальные приборы")
        pause(cancel)
        if self.replay:
            yield from self.replay.execute(device, action, args, cancel)
            return
        fault = self.fault
        if fault and device.kind == fault.kind and (not fault.action or fault.action == action):
            with self.lock:
                self.fault_calls += 1
                occurrence = self.fault_calls
            if fault.after <= occurrence < fault.after + fault.times:
                fault.fail(device, action, occurrence, cancel)
        for result in self.generate(device, action, args, cancel, register_output):
            result.values["Источник симуляции"] = self.profile.name
            result.values["Модель симуляции"] = MODEL_ID
            yield result

    def scope_signal(self, times, channel):
        response = self.profile.scope_transfer(channel)
        amplitude = self.profile.signal_peak_v * abs(response)
        offset, _, _ = self.profile.dc_reading(self.volts[0], self.amps[0], self.output[0])
        phase = atan2(response.imag, response.real) if isinstance(response, complex) else 0
        return [offset + amplitude * sin(t * tau * self.profile.signal_hz + phase) for t in times]

    def lcr_reading(self):
        omega = tau * self.gw_frequency
        impedance = self.profile.impedance(self.gw_frequency)
        admittance = 1 / impedance
        loss = impedance.real / abs(impedance.imag)
        phase = atan2(impedance.imag, impedance.real)
        parameters = {
            "R": impedance.real, "Rs": impedance.real, "X": impedance.imag,
            "Rp": 1 / admittance.real, "Cs": self.profile.capacitance_f, "Cp": admittance.imag / omega,
            "Ls": impedance.imag / omega, "Lp": -1 / (admittance.imag * omega),
            "D": loss, "Q": 1 / loss, "Z": abs(impedance), "Thr": phase, "Thd": degrees(phase),
        }
        first, second = self.gw_pair.split("-")
        # Preserve numeric readings even when a value is outside the physical instrument's display resolution.
        return decoded_reading(f"{parameters[first]:.16g},{parameters[second]:.16g},OK", self.gw_pair)

    def generate(self, device, action, args, cancel, register_output=None):
        pause(cancel, 0.12 * self.delay_scale)
        kind = device.kind
        if kind in {"rigol", "scope"} and action == "auto_setup":
            selected = args["channel"]
            if kind == "scope":
                profile = scpi_profile(device.identity)
                if profile.dialect not in {"rigol", "rigol_dho"} or selected > profile.channels:
                    raise ValueError("Для выбранного осциллографа или канала автонастройка недоступна")
            self.scope_volts = max(0.001, abs(self.profile.signal_peak_v) / 3)
            self.scope_time = 1 / max(1, self.profile.signal_hz) / 2
            yield Result({"Канал": selected, "В/дел": self.scope_volts, "с/дел": self.scope_time})
            return
        if kind in DEMO_IDENTITIES:
            yield self.extra_scpi(device, action, args)
            return
        if kind == "e7":
            if action == "bias":
                before, self.bias = self.bias, args["bias"]
                yield Result({"Смещение задано": self.bias, "Смещение до": before, "Смещение считано": self.bias,
                              "Статус": "Демо"}, {key: "В" for key in ("Смещение задано", "Смещение до", "Смещение считано")})
                return
            if action == "status":
                z = self.profile.impedance(self.frequency)
                frame = E7Frame(self.frequency, abs(z), atan2(z.imag, z.real), self.bias,
                                0x80 | self.e7_auto_range, 0, 1, self.e7_range)
                yield Result({"Статус": "Готово", **frame.values()}, E7_STATUS_UNITS)
                return
            range_setting = args.get("range", "Текущий")
            if range_setting != "Текущий":
                self.e7_auto_range = range_setting == "Авто"
                if not self.e7_auto_range:
                    self.e7_range = RANGES.index(range_setting)
            frequencies = (segment_frequencies(args["segments"]) if action == "segments"
                           else sweep_frequencies(args) if action == "sweep"
                           else [args["frequency"] or self.frequency])
            for frequency in frequencies:
                pause(cancel, args["settle"] * self.delay_scale)
                self.frequency = frequency
                impedance = self.profile.impedance(frequency)
                magnitude = abs(impedance)
                if self.e7_auto_range:
                    self.e7_range = next((index for index in reversed(range(len(RANGES)))
                                          if magnitude <= 10 ** (len(RANGES) - 1 - index)), 0)
                frame = frequency, magnitude, atan2(impedance.imag, impedance.real), self.bias, 0x80 | self.e7_auto_range
                result = impedance_result(frame, args["pair"], args["circuit"],
                                          E7Frame(*frame, 0, 0, self.e7_range))
                if action in ("sweep", "segments") and result.values[next(iter(result.values))] is not None:
                    key = next(iter(result.values))
                    result.x, result.y = [frequency], [result.values[key]]
                    result.x_label, result.y_label = "Частота, Гц", f"{key}, {result.units[key]}"
                    result.x_log = args.get("scale") == "log"
                yield result
            return
        if kind == "s100":
            if action == "auto_exposure":
                if args["sync"] != "ПК":
                    raise ValueError("Подбор экспозиции требует запуск от ПК")
                yield pick_exposure(lambda exposure: next(self.generate(
                    device, "capture", {**args, "exposure_ms": exposure, "subtract": "Выкл", "roi": "", "averages": 1}, cancel)),
                    args["exposure_min"], args["exposure_max"], args["peak_target"], args["noise_floor"])
                return
            metadata, bounds = {}, None
            wavelengths_nm = [350 + index * 0.18 for index in range(3648)]
            if args["x_axis"] == "нм":
                if args["calibration"]:
                    wavelengths_nm, metadata, bounds = wavelength_profile(
                        args["calibration"], device.address.split("::")[-1], wavelengths)
                x = wavelengths_nm
                axis = "λ, нм"
            else:
                x, axis = list(range(3648)), "Канал"
            dark = [210 + 22 * cos(i / 12) for i in range(len(x))]
            y = dark if action == "background" else [dark[i] + sum(
                height * exp(-((wavelengths_nm[i] - center) / width) ** 2)
                for center, width, height in self.profile.spectrum_peaks
            ) * args["exposure_ms"] / 100 * self.profile.spectrum_scale for i in range(len(x))]
            if args.get("dark_file"):
                y, details = apply_dark_file(device, action, args, y)
                metadata.update(details)
            else:
                y = apply_background(self.backgrounds, device, action, args, y)
            if args.get("roi"):
                metadata.update(spectrum_roi(x, y, args["roi"], bounds))
            if action == "arm":
                metadata.update({"Режим": "Внешний фронт (демо)", "Статус запуска": "Кадр получен"})
            result = spectrum_result(x, y, axis, args)
            result.values.update(metadata)
            yield result
            return
        if kind == "owon":
            if action == "modes":
                yield Result({"Последовательно": "ВЫКЛ", "Параллельно": "ВЫКЛ", "Tracking": "ВЫКЛ"})
                return
            if action in ("channels", "power"):
                samples = []
                for volts, amps, output in zip(self.volts, self.amps, self.output, strict=True):
                    samples.append(self.profile.dc_reading(volts, amps, output))
                yield owon_panel(samples, tuple(zip(self.volts, self.amps, strict=True)), args.get("channel"))
                return
            index = args["channel"] - 1
            before, _, _ = self.profile.dc_reading(self.volts[index], self.amps[index], self.output[index])
            limits = active_limits.get()
            if action == "set":
                if limits and limits.configured:
                    check_setpoint(limits, args)
                self.volts[index], self.amps[index] = args["volts"], args["amps"]
            if action == "output_on":
                if limits and limits.configured:
                    limits.check(index + 1, self.volts[index], self.amps[index])
                if not self.output[index] and register_output:
                    register_output(index + 1)
                self.output[index] = True
            elif action == "output_off":
                self.output[index] = False
            volts, amps, _ = self.profile.dc_reading(self.volts[index], self.amps[index], self.output[index])
            if self.armed and action in ("output_on", "output_off") and before != volts:
                self.supply_edges.setdefault(index + 1, (before, volts))
            yield Result({"U": volts, "I": amps, "Канал": index + 1,
                          "Выход": "ВКЛ" if self.output[index] else "ВЫКЛ",
                          "U зад.": self.volts[index], "I зад.": self.amps[index]},
                         {"U": "В", "I": "А", "U зад.": "В", "I зад.": "А"})
            return
        if kind == "gw":
            if action == "sweep":
                def configure_point(point):
                    self.gw_frequency, self.gw_level, self.gw_pair = point["frequency"], point["test_level"], "R-X"

                def read_point():
                    if self.gw_trigger != "INT":
                        raise ValueError("Для развёртки выберите внутренний запуск INT на GW Instek")
                    values, units = self.lcr_reading()
                    return Result({**values, "Частота теста": self.gw_frequency}, {**units, "Частота теста": "Гц"})

                yield from gw_sweep({**args, "settle": args["settle"] * self.delay_scale}, cancel,
                                    configure_point, read_point)
                return
            if action == "load_measure" or action == "correction" and args["correction"] == "load":
                if self.gw_pair != "R-X" or self.gw_trigger != "INT":
                    raise ValueError("Для LOAD выберите на GW Instek пару R-X и внутренний запуск INT")
                conditions = LoadConditions(device.identity, self.gw_frequency, self.gw_level,
                                            args["load_fixture"].strip(), self.gw_trigger, simulation=True)
                impedance = (parse_pair(args["load_nominal"]) if action == "correction" else
                             self.profile.impedance(self.gw_frequency))
                yield Result(process_load(action, args, conditions, lambda count: [impedance * (1.012 + 0.009j)] * count),
                             LOAD_UNITS)
                return
            if action in ("profile", "configure", "trigger_setup", "trigger_read", "typed", "correction"):
                if action == "configure":
                    self.gw_frequency, self.gw_level, self.gw_pair = args["frequency"], args["test_level"], args["pair"]
                if action == "trigger_setup":
                    self.gw_trigger = args["trigger_source"]
                if action == "trigger_read" and args["trigger_source"] != self.gw_trigger:
                    raise ValueError(f"В демо-стенде выбран источник {self.gw_trigger}")
                values = {"Профиль SCPI": "LCR-76100 · REV E8.12 (демо)", "Режим": self.gw_pair,
                          "Частота теста": self.gw_frequency, "Уровень теста": self.gw_level,
                          "Источник запуска": self.gw_trigger}
                units = {"Частота теста": "Гц", "Уровень теста": "В"}
                if action in ("typed", "trigger_read"):
                    measured, measured_units = self.lcr_reading()
                    values.update(measured)
                    units.update(measured_units)
                if action == "correction":
                    values.update({"Компенсация": args["correction"], "Итог": "PASS", "Ответ": "Демо"})
                yield Result(values, units)
                return
            values, units = self.lcr_reading()
            yield Result(values, units)
            return
        if action == "profile":
            yield Result({"Модель": "DS1202Z-E (демо)", "Идентификатор": device.identity, "Два канала и RAW": "Поддерживаются"})
        elif action == "trigger":
            self.trigger = dict(args)
            yield Result({"Источник триггера": f"CHAN{args['channel']}", "Фронт": args["slope"],
                          "Развёртка": args["trigger_mode"], "Порог задан": args["trigger_level"],
                          "Порог считан": args["trigger_level"]}, {"Порог задан": "В", "Порог считан": "В"})
        elif action == "memory":
            first, count = args["first_point"], args["point_count"]
            if first + count - 1 > 24_000_000:
                raise ValueError("Диапазон превышает демо-память")
            for start in range(first, first + count, args["block_points"]):
                pause(cancel)
                end = min(first + count, start + args["block_points"])
                x = [(index - 1) * self.scope_time / 100 for index in range(start, end)]
                y = self.scope_signal(x, args["channel"])
                yield Result({"Идентификатор": device.identity, "Формат": "Демо RAW/BYTE", "Первый отсчёт": start,
                              "Последний отсчёт": end - 1}, {}, x, y, "Время, с", "Напряжение, В")
        elif action == "single_ready":
            self.armed = True
            self.supply_edges.clear()
            yield Result({"Триггер": "WAIT"})
        elif action in ("capture", "dual", "metrics", "trigger_capture"):
            if action == "trigger_capture" and not self.armed:
                raise TimeoutError("Демо · триггер не взведён")
            self.armed = False
            x = [(i - 600) * self.scope_time / 100 for i in range(1200)]
            selected = args.get("channel", 1)
            y = self.scope_signal(x, selected)
            if action == "trigger_capture":
                supply = args.get("supply_channel", 0)
                if supply:
                    before, after = self.supply_edges.get(supply, (0, 0))
                    level = self.trigger.get("trigger_level", 0)
                    positive = self.trigger.get("slope") == "POS"
                    crossed = before < level <= after if positive else after <= level < before
                    if selected != self.trigger.get("channel") or not crossed:
                        raise TimeoutError("Демо · триггер пропущен: фронт не пересёк порог")
                else:
                    dc, _, output = self.profile.dc_reading(self.volts[0], self.amps[0], self.output[0])
                    before, after = 0, dc if output else self.profile.signal_peak_v
                y = [before if t < 0 else after + (before - after) * exp(-t / self.profile.time_constant) for t in x]
            if action == "metrics":
                yield waveform_metrics(x, y)
            else:
                alternate = {"CH2, В": self.scope_signal(x, 2)} if action == "dual" else {}
                values = {"Канал": selected, "Точек": len(x), "Vpp": max(y) - min(y), "Идентификатор": device.identity}
                if action == "trigger_capture":
                    values["Триггер"] = "STOP"
                yield Result(values,
                             {"Vpp": "В"}, x, y, "Время, с", "CH1, В" if alternate else "Напряжение, В", traces=alternate)
        elif action == "measure":
            yield Result({"Vpp": 2 * self.profile.signal_peak_v * abs(self.profile.scope_transfer(args["channel"])),
                          "f": self.profile.signal_hz},
                         {"Vpp": "В", "f": "Гц"})
        elif action == "setup":
            self.scope_volts, self.scope_time = args["volt_div"], args["time_div"]
            yield Result({"В/дел": self.scope_volts, "с/дел": self.scope_time})
        else:
            yield Result({"Команда": action})

    def extra_scpi(self, device, action, args):
        profile = scpi_profile(device.identity)
        if action == "profile":
            return Result({"Модель": profile.model, "Каналов": profile.channels, "Идентификатор": device.identity})
        if action == "query":
            if args["request"].upper() != "*IDN?":
                raise ValueError("У виртуального прибора SCPI доступен запрос *IDN?")
            return Result({"Ответ": device.identity})
        channel = args.get("channel", 1)
        if channel > profile.channels:
            raise ValueError(f"{profile.model} · доступно каналов: {profile.channels}")
        if device.kind == "dmm":
            mode = args.get("mode", "VDC")
            _, label, unit = DMM_MODES[mode]
            dc, amps, _ = self.profile.dc_reading(self.volts[0], self.amps[0], self.output[0])
            peak = self.profile.signal_peak_v
            resistance = self.profile.impedance(self.profile.signal_hz).real
            value = {"VDC": dc, "VAC": peak / 2**0.5, "IDC": amps, "IAC": peak / 2**0.5 / resistance,
                     "RES": resistance, "FRES": resistance, "FREQ": self.profile.signal_hz}[mode]
            if action == "fetch":
                return Result({"Отсчёт": value})
            if args.get("range_mode") == "auto":
                replies = {"FUNC1?": {"VDC": "VOLT", "VAC": "VOLT AC", "IDC": "CURR", "IAC": "CURR AC"}.get(mode, mode),
                           "AUTO?": "1", "MEAS1?": str(value), f"MEAS:{DMM_MODES[mode][0]}? AUTO": str(value)}
                values, units = scpi_measurements(profile, action, args, replies.__getitem__, lambda command: None)
                return Result(values, units)
            return Result({label: value, "Режим": mode}, {label: unit})
        if device.kind == "scope":
            times = [(i - 600) * self.scope_time / 100 for i in range(1200)]
            signal = self.scope_signal(times, min(channel, 2))
            values = {"Канал": channel, "Vpp": max(signal) - min(signal), "f": self.profile.signal_hz}
            units = {"Vpp": "В", "f": "Гц"}
            return (Result(values, units, times, signal, "Время, с", "Напряжение, В")
                    if action == "capture" else Result(values, units))
        if device.kind == "supply":
            dc, amps, _ = self.profile.dc_reading(3.3, 0.1, True)
            return Result({"U": dc, "I": amps, "P": dc * amps, "Канал": channel, "Выход": "ВКЛ"},
                          {"U": "В", "I": "А", "P": "Вт"})
        if action == "configure":
            self.generator_settings[channel] = {"f": args["frequency"], "Амплитуда": args["vpp"],
                                                "Смещение": args["offset"], "Форма сигнала": WAVEFORMS[args["waveform"]][1]}
        readings = self.generator_settings.get(channel, {"f": self.profile.signal_hz, "Амплитуда": self.profile.signal_peak_v * 2,
                                                         "Смещение": 0.0, "Форма сигнала": "SINE"})
        return Result({**readings, "Канал": channel, "Выход": "ВЫКЛ"},
                      {"f": "Гц", "Амплитуда": "Вpp", "Смещение": "В"})

    def disable_output(self, device, channel):
        self.output[channel - 1] = False

    def power_snapshot(self, device):
        return list(self.output)

    def ready_for_read(self, device):
        return device in self.discover(())[0]

    def close(self):
        pass
