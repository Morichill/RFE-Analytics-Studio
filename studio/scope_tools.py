from math import sqrt
from statistics import median

from .model import Result


def scope_model(identity):
    fields = [part.strip() for part in identity.split(",")]
    model = next((part.upper() for part in fields if part.upper() in ("DS1202Z-E", "DS1202CA")), "")
    if not model:
        raise ValueError(f"Неподдерживаемый идентификатор Rigol · {identity}")
    return model


def require_frozen(scpi):
    state = scpi.query(":TRIG:STAT?").strip().upper()
    if state != "STOP":
        raise ValueError(f"Rigol · требуется замороженный кадр, текущий статус {state}. Остановите запись на приборе")


def trigger_setup(scpi, args):
    channel = f"CHAN{args['channel']}"
    slope = args["slope"]
    sweep = args["trigger_mode"]
    level = args["trigger_level"]
    previous = {key: scpi.query(key + "?").strip() for key in
                (":TRIG:MODE", ":TRIG:EDGE:SOUR", ":TRIG:EDGE:SLOP", ":TRIG:EDGE:LEV", ":TRIG:SWE")}
    try:
        for key, value in ((":TRIG:MODE", "EDGE"), (":TRIG:EDGE:SOUR", channel),
                           (":TRIG:EDGE:SLOP", slope), (":TRIG:EDGE:LEV", f"{level:g}"), (":TRIG:SWE", sweep)):
            scpi.write(f"{key} {value}")
        source = scpi.query(":TRIG:EDGE:SOUR?").strip().upper()
        actual_slope = scpi.query(":TRIG:EDGE:SLOP?").strip().upper()
        actual_sweep = scpi.query(":TRIG:SWE?").strip().upper()
        actual_level = float(scpi.query(":TRIG:EDGE:LEV?"))
        actual_mode = scpi.query(":TRIG:MODE?").strip().upper()
        if (actual_mode != "EDGE" or not source.endswith(str(args["channel"])) or
                not actual_slope.startswith(slope) or not actual_sweep.startswith(sweep) or
                abs(actual_level - level) > max(0.001, abs(level) * 1e-4)):
            raise ValueError(f"Rigol не подтвердил триггер · {source}, {actual_slope}, {actual_sweep}, {actual_level:g} В")
    except Exception as error:
        restore_errors = []
        order = (":TRIG:EDGE:SOUR", ":TRIG:EDGE:SLOP", ":TRIG:EDGE:LEV", ":TRIG:SWE", ":TRIG:MODE")
        for key in order:
            try:
                scpi.write(f"{key} {previous[key]}")
            except Exception:
                restore_errors.append(key)
        if restore_errors:
            raise RuntimeError(f"{error} · не удалось восстановить {', '.join(restore_errors)}") from error
        raise
    return Result({"Источник триггера": source, "Фронт": actual_slope, "Развёртка": actual_sweep,
                   "Порог задан": level, "Порог считан": actual_level},
                  {"Порог задан": "В", "Порог считан": "В"})


def waveform_metrics(x, y):
    if len(x) != len(y) or len(x) < 3:
        raise ValueError("Для расчёта нужны не менее трёх отсчётов")
    low, high = min(y), max(y)
    span = high - low

    def crossings(level, rising):
        hits = []
        for index, (first, second) in enumerate(zip(y, y[1:])):
            crosses = first < level <= second if rising else second <= level < first
            if crosses:
                fraction = (level - first) / (second - first)
                hits.append(x[index] + fraction * (x[index + 1] - x[index]))
        return hits

    periods, widths, rises, falls = [], [], [], []
    if span > 0:
        rising = crossings(low + span * 0.5, True)
        falling = crossings(low + span * 0.5, False)
        index = 0
        for first, last in zip(rising, rising[1:]):
            periods.append(last - first)
            while index < len(falling) and falling[index] <= first:
                index += 1
            if index < len(falling) and falling[index] < last:
                widths.append((falling[index] - first) / (last - first) * 100)
        for positive, durations in ((True, rises), (False, falls)):
            starts = crossings(low + span * (0.1 if positive else 0.9), positive)
            ends = crossings(low + span * (0.9 if positive else 0.1), positive)
            position = 0
            for index, start in enumerate(starts):
                while position < len(ends) and ends[position] <= start:
                    position += 1
                if position < len(ends) and (index == len(starts) - 1 or ends[position] < starts[index + 1]):
                    durations.append(ends[position] - start)
                    position += 1
    values = {"RMS": sqrt(sum(value * value for value in y) / len(y)),
              "Период": median(periods) if periods else None,
              "Заполнение": median(widths) if widths else None,
              "Нарастание 10–90 %": median(rises) if rises else None,
              "Спад 90–10 %": median(falls) if falls else None,
              "Источник": "Расчёт по кадру", "Статус фронтов": "Найдены" if periods else "Нет двух пригодных фронтов"}
    return Result(values, {"RMS": "В", "Период": "с", "Заполнение": "%",
                           "Нарастание 10–90 %": "с", "Спад 90–10 %": "с"})
