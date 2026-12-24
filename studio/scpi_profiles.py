from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from math import isclose, isfinite
import re


@dataclass(frozen=True)
class ScpiProfile:
    kind: str
    dialect: str
    model: str
    channels: int = 1


KINDS = ("dmm", "scope", "supply", "generator", "scpi")
DEMO_IDENTITIES = {
    "dmm": "Keysight Technologies,34465A,DEMO-DMM,1.0",
    "scope": "RIGOL TECHNOLOGIES,DS1054Z,DEMO-SCOPE,1.0",
    "supply": "RIGOL TECHNOLOGIES,DP832,DEMO-PSU,1.0",
    "generator": "SIGLENT TECHNOLOGIES,SDG1032X,DEMO-AWG,1.0",
    "scpi": "Studio,SCPI instrument,DEMO-SCPI,1.0",
}
WAVEFORMS = {"sine": ("SIN", "SINE"), "square": ("SQU", "SQUARE")}
DMM_MODES = {
    "VDC": ("VOLT:DC", "U", "В"),
    "VAC": ("VOLT:AC", "U", "В"),
    "IDC": ("CURR:DC", "I", "А"),
    "IAC": ("CURR:AC", "I", "А"),
    "RES": ("RES", "R", "Ом"),
    "FRES": ("FRES", "R", "Ом"),
    "FREQ": ("FREQ", "f", "Гц"),
}
EXPLICIT_AUTO_RANGE = {"XDM1041", "XDM2041", "DM858", "DM858E", "UT8805E", "34465A"}
OWON_DMM_FUNCTIONS = {"VDC": "VOLT", "VAC": "VOLT AC", "IDC": "CURR", "IAC": "CURR AC",
                      "RES": "RES", "FRES": "FRES", "FREQ": "FREQ"}
OWON_AG_FUNCTIONS = {"SINE": "SINE", "SQU": "SQU", "SQUARE": "SQU", "RAMP": "RAMP",
                     "PULS": "PULS", "PULSE": "PULS", "NOIS": "NOIS", "NOISE": "NOIS", "ARB": "ARB"}


def scpi_profile(identity):
    if not identity.isascii() or not 1 <= len(identity) <= 512 or any(ord(char) < 32 for char in identity):
        return None
    parts = [part.strip().upper() for part in identity.split(",")]
    if len(parts) != 4 or not all(parts[:2]):
        return None
    vendor, model = parts[:2]
    if vendor.startswith(("OWON", "LILLIPUT")):
        if model in {"XDM1041", "XDM2041"}:
            return ScpiProfile("dmm", "owon_xdm", model)
        if model in {"SDS1022", "SDS1052", "SDS1102", "SDS1202", "XDS2102", "XDS2102A", "XDS2202",
                     "XDS3062A", "XDS3102", "XDS3102A", "XDS3202", "XDS3202A", "XDS3202E", "XDS3302"}:
            return ScpiProfile("scope", "owon_scope", model, 2)
        if model in {"SP3051", "SP3101", "SP6101", "SP6053", "SP3103", "SP6103",
                     "SPE3051", "SPE3102", "SPE6102", "SPE6053", "SPE3103", "SPE6103",
                     "SPS3051", "SPS6051", "SPS3081", "SPS6081", "SPS8081"}:
            return ScpiProfile("supply", "owon_single", model)
        if model in {"AG1012", "AG1022", "AG1012F", "AG1022F", "AG2052F", "AG2062F"}:
            return ScpiProfile("generator", "owon_ag", model, 2)
    if vendor.startswith(("UNI-T", "UNI T", "UNITREND")) or vendor == "UNIT":
        if model == "UT8805E":
            return ScpiProfile("dmm", "unit", model)
        if re.fullmatch(r"UPO1(?:08|15)[24]HD", model):
            return ScpiProfile("scope", "unit_hd", model, int(model[6]))
        if model in {"UDP3305S", "UDP3305S-E"}:
            return ScpiProfile("supply", "unit", model, 3)
        if model in {"UTG932E", "UTG962E", "UTG900E", "UTG900"}:
            return ScpiProfile("generator", "unit_utg", model, 2)
    if vendor.startswith(("KEYSIGHT", "AGILENT", "HEWLETT-PACKARD")):
        if model in {"34401A", "34410A", "34411A", "34460A", "34461A", "34465A", "34470A"}:
            return ScpiProfile("dmm", "keysight", model)
        if model in {"E36311A", "E36312A", "E36313A"}:
            return ScpiProfile("supply", "keysight", model, 3)
        if re.fullmatch(r"33(?:5(?:09|10|11|12|19|20|21|22)|6(?:11|12|21|22))[AB]", model):
            return ScpiProfile("generator", "keysight", model, 2 if model[-2] in "02" else 1)
    if vendor.startswith("RIGOL"):
        if model in {"DM3058", "DM3058E", "DM3068", "DM858", "DM858E"}:
            return ScpiProfile("dmm", "rigol_3058" if model.startswith("DM3058") else "rigol", model)
        if re.fullmatch(r"(?:DS10(?:54|74|84|94)|MSO10(?:74|94)|(?:DS|MSO)1104)Z(?:-S| PLUS)?", model):
            return ScpiProfile("scope", "rigol", model, 4)
        if re.fullmatch(r"DHO(?:80[24]|81[24]|9[12]4S?)", model):
            return ScpiProfile("scope", "rigol_dho", model, int(model[5]))
        if model in {"DP831", "DP831A", "DP832", "DP832A", "DP932A", "DP932U", "DP932E"}:
            return ScpiProfile("supply", "rigol", model, 3)
        if model in {"DG1022Z", "DG1032Z", "DG1062Z"}:
            return ScpiProfile("generator", "rigol", model, 2)
    if vendor.startswith("SIGLENT"):
        if model in {"SDM3045X", "SDM3055", "SDM3055X", "SDM3065X"}:
            return ScpiProfile("dmm", "siglent", model)
        if re.fullmatch(r"SDS1[12]0[24]X-E", model):
            return ScpiProfile("scope", "siglent", model, int(model[6]))
        if model in {"SDG1032X", "SDG1062X", "SDG2042X", "SDG2082X", "SDG2122X"}:
            return ScpiProfile("generator", "siglent", model, 2)
    return ScpiProfile("scpi", "generic", parts[1])


def number(reply, suffix=""):
    value = str(reply).strip()
    if suffix and value.upper().endswith(suffix.upper()):
        value = value[:-len(suffix)].rstrip()
    if value.strip("*") == "":
        return None
    value = float(value)
    return value if isfinite(value) and abs(value) < 9e36 else None


def output_state(reply):
    state = reply.strip().upper()
    if state not in {"0", "1", "ON", "OFF"}:
        raise ValueError(f"Неизвестное состояние выхода · {state}")
    return "ВКЛ" if state in {"1", "ON"} else "ВЫКЛ"


@contextmanager
def owon_ag_channel(channel, query, write):
    former = query(":CHAN?").strip().upper()
    if former not in {"CH1", "CH2"}:
        raise ValueError("OWON AG · текущий канал не подтверждён")
    wanted = f"CH{channel}"
    if former == wanted:
        yield
        return
    try:
        write(f":CHAN {wanted}")
        if query(":CHAN?").strip().upper() != wanted:
            raise ValueError(f"OWON AG · канал {wanted} не подтверждён")
        yield
    finally:
        write(f":CHAN {former}")
        if query(":CHAN?").strip().upper() != former:
            raise ValueError(f"OWON AG · не удалось вернуть исходный канал {former}")


def siglent_fields(reply, header):
    parts = reply.strip().split(maxsplit=1)
    if len(parts) != 2 or parts[0].upper() != header:
        raise ValueError(f"Неожиданный ответ на {header}")
    return [field.strip() for field in parts[1].split(",")]


def generator_commands(profile, args, query, write):
    channel = args["channel"]
    if channel > profile.channels:
        raise ValueError(f"{profile.model} · доступно каналов: {profile.channels}")
    if generator_output(profile, channel, query) != "ВЫКЛ":
        raise ValueError("Выключите выход генератора перед изменением настроек")
    short, long = WAVEFORMS[args["waveform"]]
    freq, level, offset = (f"{args[key]:g}" for key in ("frequency", "vpp", "offset"))
    if profile.dialect == "siglent":
        settings = [f"C{channel}:BSWV {item}" for item in
                    (f"WVTP,{long}", f"FRQ,{freq}", f"AMP,{level}", f"OFST,{offset}")]
    elif profile.dialect == "unit_utg":
        settings = [f":CHAN{channel}:{item}" for item in (f"BASE:WAV {short}", f"BASE:FREQ {freq}",
                    "AMPL:UNIT VPP", f"BASE:AMPL {level}", f"BASE:OFFS {offset}")]
    elif profile.dialect == "owon_ag":
        wave = OWON_AG_FUNCTIONS[long]
        settings = [f":FUNC {wave}", f":FUNC:{wave}:FREQ {freq}", f":FUNC:{wave}:AMPL {level}", f":FUNC:{wave}:OFFS {offset}"]
    else:
        settings = [f"SOUR{channel}:{item}" for item in (f"FUNC {short}", f"FREQ {freq}",
                    "VOLT:UNIT VPP", f"VOLT {level}", f"VOLT:OFFS {offset}")]
    selector = owon_ag_channel(channel, query, write) if profile.dialect == "owon_ag" else nullcontext()
    with selector:
        for setting in settings:
            write(setting)
        values, units = generator_readings(profile, channel, query)
    expected = {"f": args["frequency"], "Амплитуда": args["vpp"], "Смещение": args["offset"]}
    if (values["Выход"] != "ВЫКЛ" or values["Форма сигнала"].upper() not in {short, long}
            or units["Амплитуда"] != "Вpp" or any(
                values[key] is None or not isclose(value, values[key], rel_tol=1e-4, abs_tol=0.001)
                for key, value in expected.items()
            )):
        raise ValueError("Генератор не подтвердил заданные параметры")
    return values, units


def measurements(profile, action, args, query, write=None):
    if profile.kind == "dmm":
        mode, label, unit = DMM_MODES[args.get("mode", "VDC")]
        automatic = args.get("range_mode") == "auto"
        if automatic and (profile.model not in EXPLICIT_AUTO_RANGE or args["mode"] == "FREQ"):
            raise ValueError(f"{profile.model} · явный автодиапазон для этого режима не предусмотрен в профиле")
        if profile.dialect == "owon_xdm":
            if action == "fetch":
                return {"Отсчёт": number(query("MEAS1?"))}, {}
            write(f"CONF:{mode}")
            if automatic:
                write("AUTO")
                if query("AUTO?").strip() not in {"1", "+1", "ON"}:
                    raise ValueError("OWON XDM · прибор не подтвердил автодиапазон")
            actual = query("FUNC1?").strip().strip('"').upper()
            if actual != OWON_DMM_FUNCTIONS[args["mode"]]:
                raise ValueError(f"OWON XDM · режим {args['mode']} не подтверждён · {actual}")
            values = {label: number(query("MEAS1?")), "Режим": args["mode"]}
            if automatic:
                values["Диапазон"] = "Авто"
            return values, {label: unit}
        if action == "fetch":
            # FETCh? returns the instrument's current function and unit implicitly.
            value = number(query("VAL1?" if profile.dialect == "rigol_3058" else "FETC?"))
            return {"Отсчёт": value}, {}
        values = {label: number(query(f"MEAS:{mode}?" + (" AUTO" if automatic else ""))), "Режим": args["mode"]}
        if automatic:
            values["Диапазон"] = "Авто"
        return values, {label: unit}
    channel = args["channel"]
    if channel > profile.channels:
        raise ValueError(f"{profile.model} · доступно каналов: {profile.channels}")
    if profile.kind == "scope":
        values = {}
        for label, item, suffix in (("Vpp", "VPP", "V"), ("f", "FREQ", "Hz")):
            if profile.dialect == "siglent":
                parameter = "PKPK" if item == "VPP" else item
                fields = siglent_fields(query(f"C{channel}:PAVA? {parameter}"), f"C{channel}:PAVA")
                if len(fields) != 2 or fields[0].upper() != parameter:
                    raise ValueError(f"Осциллограф не подтвердил параметр {parameter}")
                values[label] = number(fields[1], suffix)
            elif profile.dialect == "owon_scope":
                parameter = "PKPK" if item == "VPP" else item
                values[label] = number(query(f":MEASU:CH{channel}:{parameter}?"), suffix)
            else:
                values[label] = number(query(f":MEAS:ITEM? {item},CHAN{channel}"))
        return {**values, "Канал": channel}, {"Vpp": "В", "f": "Гц"}
    if profile.kind == "supply":
        selector = "" if profile.dialect == "owon_single" else f" CH{channel}"
        voltage = number(query("MEAS:VOLT?" + selector))
        current = number(query("MEAS:CURR?" + selector))
        output_selector = f" (@{channel})" if profile.dialect == "keysight" else selector
        state = output_state(query("OUTP?" + output_selector))
        power = (number(query("MEAS:POW?")) if profile.dialect == "owon_single" else
                 voltage * current if None not in (voltage, current) else None)
        return {"U": voltage, "I": current, "P": power,
                "Канал": channel, "Выход": state}, {"U": "В", "I": "А", "P": "Вт"}
    selector = owon_ag_channel(channel, query, write) if profile.dialect == "owon_ag" else nullcontext()
    with selector:
        return generator_readings(profile, channel, query)


def generator_output(profile, channel, query):
    if profile.dialect == "siglent":
        header = f"C{channel}:OUTP"
        reading = siglent_fields(query(header + "?"), header)[0]
    else:
        command = {"unit_utg": f":CHAN{channel}:OUTP?", "owon_ag": f":CHAN:CH{channel}?"}
        reading = query(command.get(profile.dialect, f"OUTP{channel}?"))
    return output_state(reading)


def generator_readings(profile, channel, query):
    if profile.dialect == "siglent":
        fields = siglent_fields(query(f"C{channel}:BSWV?"), f"C{channel}:BSWV")
        options = dict(zip(fields[::2], fields[1::2], strict=True))
        wave = options["WVTP"]
        freq, level, offset = (number(options.get(key, ""), suffix)
                               for key, suffix in (("FRQ", "Hz"), ("AMP", "V"), ("OFST", "V")))
        unit = "Вpp"
    elif profile.dialect == "owon_ag":
        wave = query(":FUNC?").strip().upper()
        token = OWON_AG_FUNCTIONS.get(wave)
        freq = number(query(f":FUNC:{token}:FREQ?")) if token and token != "NOIS" else None
        level, offset = (number(query(f":FUNC:{token}:{cmd}?")) if token else None for cmd in ("AMPL", "OFFS"))
        if wave == "DC":
            offset = number(query(":FUNC:DC:VOLT?"))
        unit = "Вpp"
    elif profile.dialect == "unit_utg":
        source = f":CHAN{channel}:"
        wave = query(source + "BASE:WAV?").strip()
        freq, level, offset = (number(query(source + command)) for command in ("BASE:FREQ?", "BASE:AMPL?", "BASE:OFFS?"))
        unit = query(source + "AMPL:UNIT?").strip().upper()
    else:
        source = f"SOUR{channel}:"
        wave = query(source + "FUNC?").strip()
        freq, level, offset = (number(query(source + command)) for command in ("FREQ?", "VOLT?", "VOLT:OFFS?"))
        unit = query(source + "VOLT:UNIT?").strip().upper()
    unit = {"VPP": "Вpp", "VRMS": "В RMS", "DBM": "дБм"}.get(unit, unit)
    return {"f": freq, "Амплитуда": level, "Смещение": offset, "Форма сигнала": wave,
            "Канал": channel, "Выход": generator_output(profile, channel, query)}, {"f": "Гц", "Амплитуда": unit, "Смещение": "В"}
