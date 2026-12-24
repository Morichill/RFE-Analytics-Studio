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


def scpi_profile(identity):
    if not identity.isascii() or not 1 <= len(identity) <= 512 or any(ord(char) < 32 for char in identity):
        return None
    parts = [part.strip().upper() for part in identity.split(",")]
    if len(parts) != 4 or not all(parts[:2]):
        return None
    vendor, model = parts[:2]
    if vendor.startswith(("KEYSIGHT", "AGILENT", "HEWLETT-PACKARD")):
        if model in {"34401A", "34410A", "34411A", "34460A", "34461A", "34465A", "34470A"}:
            return ScpiProfile("dmm", "keysight", model)
        if model in {"E36311A", "E36312A", "E36313A"}:
            return ScpiProfile("supply", "keysight", model, 3)
        if re.fullmatch(r"33(?:5(?:09|10|11|12|19|20|21|22)|6(?:11|12|21|22))[AB]", model):
            return ScpiProfile("generator", "keysight", model, 2 if model[-2] in "02" else 1)
    if vendor.startswith("RIGOL"):
        if model in {"DM3058", "DM3058E", "DM3068"}:
            return ScpiProfile("dmm", "rigol_3058" if model.startswith("DM3058") else "rigol", model)
        if re.fullmatch(r"(?:DS10(?:54|74|84|94)|MSO10(?:74|94)|(?:DS|MSO)1104)Z(?:-S| PLUS)?", model):
            return ScpiProfile("scope", "rigol", model, 4)
        if model in {"DP831", "DP831A", "DP832", "DP832A"}:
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


def siglent_fields(reply, header):
    parts = reply.strip().split(maxsplit=1)
    if len(parts) != 2 or parts[0].upper() != header:
        raise ValueError(f"Неожиданный ответ на {header}")
    return [field.strip() for field in parts[1].split(",")]


def generator_commands(profile, args, query, write):
    channel = args["channel"]
    if channel > profile.channels:
        raise ValueError(f"{profile.model} · доступно каналов: {profile.channels}")
    siglent = profile.dialect == "siglent"
    state = query(f"C{channel}:OUTP?" if siglent else f"OUTP{channel}?")
    if siglent:
        state = siglent_fields(state, f"C{channel}:OUTP")[0]
    if output_state(state) != "ВЫКЛ":
        raise ValueError("Выключите выход генератора перед изменением настроек")
    source = f"C{channel}:BSWV " if siglent else f"SOUR{channel}:"
    short, long = WAVEFORMS[args["waveform"]]
    settings = ((f"WVTP,{long}", f"FRQ,{args['frequency']:g}", f"AMP,{args['vpp']:g}", f"OFST,{args['offset']:g}")
                if siglent else (f"FUNC {short}", f"FREQ {args['frequency']:g}", "VOLT:UNIT VPP",
                                 f"VOLT {args['vpp']:g}", f"VOLT:OFFS {args['offset']:g}"))
    for setting in settings:
        write(source + setting)
    values, units = measurements(profile, "measure", args, query)
    expected = {"f": args["frequency"], "Амплитуда": args["vpp"], "Смещение": args["offset"]}
    if (values["Выход"] != "ВЫКЛ" or values["Форма сигнала"].upper() not in {short, long}
            or units["Амплитуда"] != "Вpp" or any(
                values[key] is None or not isclose(value, values[key], rel_tol=1e-4, abs_tol=0.001)
                for key, value in expected.items()
            )):
        raise ValueError("Генератор не подтвердил заданные параметры")
    return values, units


def measurements(profile, action, args, query):
    if profile.kind == "dmm":
        mode, label, unit = DMM_MODES[args.get("mode", "VDC")]
        if action == "fetch":
            # FETCh? returns the instrument's current function and unit implicitly.
            value = number(query("VAL1?" if profile.dialect == "rigol_3058" else "FETC?"))
            return {"Отсчёт": value}, {}
        return {label: number(query(f"MEAS:{mode}?")), "Режим": args["mode"]}, {label: unit}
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
            else:
                values[label] = number(query(f":MEAS:ITEM? {item},CHAN{channel}"))
        return {**values, "Канал": channel}, {"Vpp": "В", "f": "Гц"}
    if profile.kind == "supply":
        voltage = number(query(f"MEAS:VOLT? CH{channel}"))
        current = number(query(f"MEAS:CURR? CH{channel}"))
        selector = f" (@{channel})" if profile.dialect == "keysight" else f" CH{channel}"
        state = output_state(query("OUTP?" + selector))
        return {"U": voltage, "I": current, "P": voltage * current if None not in (voltage, current) else None,
                "Канал": channel, "Выход": state}, {"U": "В", "I": "А", "P": "Вт"}
    if profile.dialect == "siglent":
        fields = siglent_fields(query(f"C{channel}:BSWV?"), f"C{channel}:BSWV")
        options = dict(zip(fields[::2], fields[1::2], strict=True))
        state = siglent_fields(query(f"C{channel}:OUTP?"), f"C{channel}:OUTP")[0]
        wave = options["WVTP"]
        freq, level, offset = (number(options.get(key, ""), suffix)
                               for key, suffix in (("FRQ", "Hz"), ("AMP", "V"), ("OFST", "V")))
        unit = "Вpp"
    else:
        source = f"SOUR{channel}:"
        wave = query(source + "FUNC?").strip()
        freq, level, offset = (number(query(source + command)) for command in ("FREQ?", "VOLT?", "VOLT:OFFS?"))
        unit = query(source + "VOLT:UNIT?").strip().upper()
        unit = {"VPP": "Вpp", "VRMS": "В RMS", "DBM": "дБм"}.get(unit, unit)
        state = query(f"OUTP{channel}?")
    return {"f": freq, "Амплитуда": level, "Смещение": offset, "Форма сигнала": wave,
            "Канал": channel, "Выход": output_state(state)}, {"f": "Гц", "Амплитуда": unit, "Смещение": "В"}
