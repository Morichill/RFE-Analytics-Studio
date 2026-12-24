from dataclasses import dataclass
from math import floor, isfinite, log10
import re
from time import perf_counter

GW_PROFILE = "LCR-76100"
PAIRS = ("Cs-Rs", "Cs-D", "Cp-Rp", "Cp-D", "Lp-Rp", "Lp-Q", "Ls-Rs", "Ls-Q",
         "Rs-Q", "Rp-Q", "R-X", "Z-Thr", "Z-Thd", "Z-D", "Z-Q")
TRIGGERS = ("INT", "MAN", "EXT", "BUS")
UNITS = {"CS": "Ф", "CP": "Ф", "LS": "Гн", "LP": "Гн", "RS": "Ом", "RP": "Ом",
         "R": "Ом", "X": "Ом", "Z": "Ом", "DCR": "Ом", "THR": "рад", "THD": "°"}
CORRECTIONS = {"open": "OPEN", "short": "SHOR"}


@dataclass(frozen=True)
class GwProfile:
    model: str
    revision: str
    max_frequency: int = 100_000
    correction: tuple[str, ...] = ("open", "short")

    @property
    def caption(self):
        return f"{self.model} · {self.revision}"


def profile_for(identity, expected=GW_PROFILE):
    fields = [part.strip() for part in identity.split(",")]
    model = next((part.upper() for part in fields if re.fullmatch(r"LCR-\d+", part, re.IGNORECASE)), "")
    revision = next((part.upper() for part in fields if part.upper().startswith("REV ")), "")
    if model != expected or model != GW_PROFILE or revision != "REV E8.12":
        raise ValueError(f"Действие требует профиль {GW_PROFILE} REV E8.12 · ответ прибора: {identity}")
    return GwProfile(model, revision)


def pair_key(value):
    return value.upper().replace("Θ", "TH").replace("É", "TH").replace("\ufffd", "TH")


def number(reply, suffix=""):
    value = float(reply.strip().removesuffix(suffix).strip())
    if not isfinite(value):
        raise ValueError(f"Некорректное числовое значение «{reply}»")
    return value


def setup_values(scpi, profile):
    pair = scpi.query("FUNC?").strip()
    frequency = number(scpi.query("FREQ?"))
    volts = number(scpi.query("LEV:VOLT?"), "V")
    return pair, frequency, volts


def configure(scpi, profile, args, pause):
    previous_pair, previous_frequency, previous_volts = setup_values(scpi, profile)
    if not 10 <= args["frequency"] <= profile.max_frequency:
        raise ValueError(f"{profile.model} · частота должна быть от 10 до {profile.max_frequency} Гц")
    commands = (("FUNC", args["pair"]), ("FREQ", f"{args['frequency']:g}"),
                ("LEV:VOLT", f"{args['test_level']:g}"))
    for command, value in commands:
        pause()
        scpi.write(f"{command} {value}")
    actual_pair, actual_frequency, actual_volts = setup_values(scpi, profile)
    quantum = 10 ** (floor(log10(args["frequency"])) - 3)
    if pair_key(actual_pair) != pair_key(args["pair"]):
        raise ValueError(f"GW Instek подтвердил режим {actual_pair} вместо {args['pair']}")
    if abs(actual_frequency - args["frequency"]) > quantum / 2 + 1e-8:
        raise ValueError(f"Подтверждена частота {actual_frequency:g} Гц вместо {args['frequency']:g} Гц")
    if abs(actual_volts - args["test_level"]) > 0.00051:
        raise ValueError(f"Подтверждён уровень {actual_volts:g} В вместо {args['test_level']:g} В")
    return {"Режим": actual_pair, "Частота теста": actual_frequency, "Уровень теста": actual_volts,
            "Частота задана": args["frequency"], "Уровень задан": args["test_level"],
            "Режим до": previous_pair, "Частота до": previous_frequency, "Уровень до": previous_volts,
            "Округление частоты": actual_frequency != args["frequency"]}


def decoded_reading(response, mode):
    fields = [part.strip() for part in response.split(",")]
    labels = mode.split("-")[:2]
    values, units = {"Режим": mode, "Ответ": response}, {}
    cursor = 0
    for index, label in enumerate(labels, 1):
        if cursor >= len(fields):
            raise ValueError("GW Instek вернул неполный результат")
        try:
            value = number(fields[cursor])
        except ValueError as error:
            raise ValueError(f"GW Instek · параметр {index} · «{fields[cursor]}»") from error
        value = value if abs(value) < 1e19 else None
        values[label] = value
        values[f"Параметр {index}"] = value
        unit = UNITS.get(pair_key(label))
        if unit:
            units[label] = units[f"Параметр {index}"] = unit
        cursor += 1
    for index, status in enumerate(fields[cursor:], 1):
        values[f"Код результата {index}"] = status
    return values, units


def receive_until(scpi, seconds, pause):
    deadline = perf_counter() + seconds
    while perf_counter() < deadline:
        pause()
        try:
            return scpi.receive()
        except TimeoutError:
            continue
    raise TimeoutError("GW Instek · время ожидания результата истекло")
