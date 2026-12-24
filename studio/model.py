from dataclasses import dataclass, field
from math import isfinite

from .transport import SerialProfile
from .quantities import parse_setting
from .e7_status import E728_BIAS_MAX, bias_code, segment_frequencies
from .gw_lcr import GW_PROFILE, PAIRS, TRIGGERS
from .scpi_profiles import DMM_MODES, WAVEFORMS


NAMES = {
    "e7": "Е7-28",
    "s100": "S-100",
    "owon": "OWON ODP3063",
    "gw": "GW Instek LCR-76100",
    "rigol": "Rigol DS1202",
    "dmm": "Мультиметры SCPI",
    "scope": "Осциллографы SCPI",
    "supply": "Источники питания SCPI",
    "generator": "Генераторы SCPI",
    "scpi": "Другие приборы SCPI",
    "wait": "Пауза",
}
PARAMETER_UNITS = {"frequency": "Гц", "start": "Гц", "stop": "Гц", "settle": "с", "seconds": "с",
                   "exposure_ms": "мс", "volts": "В", "amps": "А", "volt_div": "В", "time_div": "с", "bias": "В",
                   "test_level": "В", "trigger_timeout": "с", "trigger_level": "В", "vpp": "В", "offset": "В"}


@dataclass(frozen=True)
class Parameter:
    key: str
    label: str
    default: object
    limits: tuple | None = None
    choices: tuple = ()

    @property
    def unit(self):
        return PARAMETER_UNITS.get(self.key, "")

    def parse(self, value):
        if self.choices:
            if value not in self.choices or type(value) is not type(self.default):
                raise ValueError(f"{self.label}: выберите допустимое значение")
            return value
        if isinstance(self.default, str):
            if not isinstance(value, str):
                raise ValueError(f"{self.label}: требуется строка")
            return value
        if isinstance(value, bool):
            raise ValueError(f"{self.label}: требуется число")
        try:
            value = parse_setting(value, self.unit)
        except ValueError as error:
            raise ValueError(f"{self.label} · {error}") from error
        try:
            number = float(value)
        except (ValueError, TypeError, OverflowError) as error:
            raise ValueError(f"{self.label}: требуется число") from error
        low, high = self.limits
        if not isfinite(number) or not low <= number <= high:
            raise ValueError(f"{self.label}: допустимо от {low:g} до {high:g}")
        if isinstance(self.default, int):
            if not number.is_integer():
                raise ValueError(f"{self.label}: требуется целое число")
            return int(number)
        return number


@dataclass(frozen=True)
class Action:
    label: str
    parameters: tuple = ()

    def parse(self, values):
        if not isinstance(values, dict):
            raise ValueError("Настройки шага должны быть объектом JSON")
        unknown = values.keys() - {parameter.key for parameter in self.parameters}
        if unknown:
            raise ValueError(f"Неизвестные параметры: {', '.join(unknown)}")
        result = {p.key: p.parse(values.get(p.key, p.default)) for p in self.parameters}
        if "segments" in result:
            segment_frequencies(result["segments"])
        if "bias" in result:
            bias_code(result["bias"])
        if "stop" in result and result["stop"] <= result["start"]:
            raise ValueError("Конечная частота должна превышать начальную")
        sv, si = result.get("volts"), result.get("amps")
        if result.get("channel") == 3 and sv is not None and (sv > 6 or si > 3):
            raise ValueError("Для CH3 допустимо до 6 В и 3 А")
        if "query" in result:
            query = result["query"].strip()
            if (not query.endswith("?") or query.count("?") != 1
                    or not query.isascii() or any(ord(char) < 32 or char == ";" for char in query)):
                raise ValueError("Введите один ASCII-запрос SCPI вида FETC?")
            result["query"] = query
        if "command" in result:
            command = result["command"].strip()
            if (not command or not command.isascii()
                    or any(ord(char) < 32 or char in ";?" for char in command)):
                raise ValueError("Введите одну ASCII-команду SCPI без запроса")
            result["command"] = command
        if "request" in result:
            request = result["request"].strip()
            if (not request or len(request) > 160 or request.count("?") != 1
                    or not request.isascii() or any(not 32 <= ord(char) <= 126 or char == ";" for char in request)
                    or "?" not in request.split(" ", 1)[0]):
                raise ValueError("Введите один ASCII-запрос SCPI, например MEAS:VOLT? CH1")
            result["request"] = request
        return result


def lcr_parameters(low, high):
    return (
        Parameter("frequency", "Частота, Гц (0 — текущая)", 1000, (0, high)),
        Parameter("pair", "Пара параметров", "Z–θ", choices=("Z–θ", "C–D", "L–Q", "R–X", "Y–θ", "G–B", "R–Q")),
        Parameter("circuit", "Схема замещения", "S", choices=("S", "P")),
        Parameter("settle", "Установление, с", 0.3, (0, 60)),
    ), (
        Parameter("start", "Начальная частота, Гц", 100, (low, high)),
        Parameter("stop", "Конечная частота, Гц", 10000, (low, high)),
        Parameter("points", "Число точек", 21, (2, 2001)),
        Parameter("scale", "Шкала частоты", "log", choices=("log", "linear")),
    )


e7_point, e7_sweep = lcr_parameters(25, 10_000_000)
channel = Parameter("channel", "Канал", 1, choices=(1, 2, 3))
scope_channel = Parameter("channel", "Канал", 1, choices=(1, 2))
generic_scope_channel = Parameter("channel", "Канал", 1, choices=(1, 2, 3, 4))
single_scpi_query = Action("Выполнить запрос SCPI", (Parameter("request", "Запрос ASCII", "*IDN?"),))
gw_profile = Parameter("profile", "Профиль SCPI", GW_PROFILE, choices=(GW_PROFILE,))
gw_trigger = Parameter("trigger_source", "Источник запуска", "INT", choices=TRIGGERS)
gw_load_file = Parameter("load_file", "Файл поправки LOAD (JSON)", "")
gw_load_fixture = Parameter("load_fixture", "Идентификатор оснастки LOAD", "")
averages = Parameter("averages", "Измерений на точку", 1, (1, 100))
e7_settings = (
    Parameter("speed", "Скорость", "Текущая", choices=("Текущая", "Быстро", "Норма")),
    Parameter("range", "Диапазон", "Текущий", choices=(
        "Текущий", "Авто", "1 МОм", "100 кОм", "10 кОм", "1 кОм", "100 Ом", "10 Ом", "1 Ом",
    )),
)
ccd_parameters = (
    Parameter("exposure_ms", "Экспозиция, мс", 100.0, (0.1, 60000)),
    Parameter("averages", "Кадров для усреднения", 1, (1, 64)),
    Parameter("x_axis", "Ось X", "нм", choices=("нм", "канал")),
    Parameter("calibration", "Файл калибровки", ""),
    Parameter("sync", "Синхронизация", "ПК", choices=(
        "ПК", "Внешний фронт", "Выходной импульс",
    )),
)
ccd_background = (
    Parameter("dark_file", "Файл эталонного фона JSON", ""),
    Parameter("temperature", "Температура оператора, °C (пусто, если неизвестна)", ""),
    Parameter("temperature_window", "Окно температуры, °C", 2.0, (0, 100)),
)
ccd_capture = ccd_parameters + ccd_background + (
    Parameter("subtract", "Вычитание фона", "Выкл", choices=("Выкл", "Вкл")),
    Parameter("roi", "Окна спектра: от до; от до", ""),
)

ACTIONS = {
    "e7": {
        "measure": Action("Измерить", e7_point + e7_settings + (averages,)),
        "sweep": Action("Развёртка", e7_sweep + e7_point[1:] + e7_settings + (averages,)),
        "status": Action("Показать статус прибора"),
        "bias": Action("Настроить смещение", (Parameter("bias", "Смещение, В", 0.0, (0, E728_BIAS_MAX)),)),
        "segments": Action("Частотный обзор по сегментам",
                           (Parameter("segments", "Начало, конец, точки, шкала", "100 1000 10 log; 1000 10000 20 linear"),)
                           + e7_point[1:] + e7_settings + (averages,)),
    },
    "s100": {
        "capture": Action("Регистрация спектра", ccd_capture),
        "background": Action("Сохранить эталонный фон", ccd_parameters + ccd_background),
        "auto_exposure": Action("Подобрать экспозицию", ccd_capture + (
            Parameter("exposure_min", "Минимум выдержки, мс", 1.0, (0.1, 60000)),
            Parameter("exposure_max", "Максимум выдержки, мс", 200.0, (0.1, 60000)),
            Parameter("peak_target", "Порог пика, отсчёты", 12000.0, (1, 100000000)),
            Parameter("noise_floor", "Порог шума, отсчёты", 10.0, (0, 100000000)),
        )),
        "arm": Action("Вооружить спектрометр", ccd_capture + (
            Parameter("trigger_timeout", "Ожидание внешнего фронта, с", 10.0, (0.1, 120)),
        )),
    },
    "owon": {
        "measure": Action("Показания канала", (channel,)),
        "channels": Action("Панель каналов"),
        "power": Action("Показать мощность", (channel,)),
        "modes": Action("Показать режим выхода"),
        "set": Action("Задать напряжение и ток", (
            channel, Parameter("volts", "Напряжение, В", 0.0, (0, 30)),
            Parameter("amps", "Предел тока, А", 0.01, (0, 6)),
        )),
        "output_on": Action("Включить выход канала", (channel,)),
        "output_off": Action("Выключить выход канала", (channel,)),
    },
    "gw": {
        "measure": Action("Считать измерение"),
        "profile": Action("Показать профиль и настройки LCR", (gw_profile,)),
        "configure": Action("Настроить LCR", (gw_profile,
                            Parameter("frequency", "Частота теста, Гц", 1000.0, (10, 100000)),
                            Parameter("test_level", "Уровень AC, В", 1.0, (0.01, 2)),
                            Parameter("pair", "Пара и схема замещения", "Cp-D", choices=PAIRS))),
        "sweep": Action("Частотная развёртка R-X", (*lcr_parameters(10, 100000)[1], gw_profile,
                            Parameter("test_level", "Уровень AC, В", 1.0, (0.01, 2)),
                            Parameter("settle", "Установление, с", 0.3, (0, 60)))),
        "trigger_setup": Action("Выбрать источник запуска", (gw_profile, gw_trigger)),
        "trigger_read": Action("Запуск и чтение LCR", (gw_profile, gw_trigger,
                               Parameter("trigger_timeout", "Ожидание запуска, с", 5.0, (0.2, 60)))),
        "typed": Action("Показать все параметры LCR", (gw_profile,)),
        "correction": Action("Запустить компенсацию", (gw_profile,
                             Parameter("correction", "Эталон", "open", choices=("open", "short", "load")),
                             Parameter("trigger_timeout", "Ожидание компенсации, с", 30.0, (1, 60)),
                             gw_load_file, gw_load_fixture, Parameter("load_reference", "Паспорт эталона LOAD", ""),
                             Parameter("load_nominal", "Номинал LOAD: R X, Ом", ""),
                             Parameter("load_repeats", "Отсчётов эталона LOAD", 5, (3, 25)),
                             Parameter("load_spread", "Допустимый разброс LOAD, %", 1.0, (0.01, 10)))),
        "load_measure": Action("Измерить с поправкой LOAD", (gw_profile, gw_load_file, gw_load_fixture)),
        "query": Action("Запрос SCPI", (Parameter("query", "Запрос", "FETC?"),)),
        "command": Action("Команда SCPI", (
            Parameter("command", "Команда", ""),
            Parameter("settle", "Установление, с", 0.25, (0, 60)),
            Parameter("query", "Запрос для проверки", "FETC?"),
        )),
    },
    "rigol": {
        "capture": Action("Осциллограмма", (scope_channel,)),
        "profile": Action("Показать режим доступа"),
        "dual": Action("Показать CH1 и CH2"),
        "trigger": Action("Настроить триггер", (scope_channel,
                          Parameter("slope", "Фронт", "POS", choices=("POS", "NEG", "RFAL")),
                          Parameter("trigger_level", "Порог, В", 0.0, (-10000, 10000)),
                          Parameter("trigger_mode", "Развёртка", "NORM", choices=("AUTO", "NORM", "SING")))),
        "memory": Action("Считать память", (scope_channel,
                         Parameter("first_point", "Первый отсчёт", 1, (1, 24_000_000)),
                         Parameter("point_count", "Число отсчётов", 1200, (1, 24_000_000)),
                         Parameter("block_points", "Отсчётов в блоке", 50_000, (1, 125_000)))),
        "metrics": Action("Измерения по осциллограмме", (scope_channel,)),
        "measure": Action("Vpp и частота", (scope_channel,)),
        "setup": Action("Настроить шкалы", (
            scope_channel, Parameter("volt_div", "Вольт на деление", 1.0, (0.00001, 10000)),
            Parameter("time_div", "Секунд на деление", 0.001, (0.000000001, 50)),
        )),
        "auto_setup": Action("Автонастройка осциллографа", (scope_channel,)),
        "run": Action("Run"),
        "stop": Action("Stop"),
        "single": Action("Single"),
        "single_ready": Action("Ожидать взвода Single", (
            Parameter("trigger_timeout", "Ожидание взвода, с", 3.0, (0.2, 60)),)),
        "trigger_capture": Action("Считать кадр по триггеру", (scope_channel,
            Parameter("supply_channel", "Связанный канал OWON (0 — нет)", 0, choices=(0, 1, 2, 3)),
            Parameter("trigger_timeout", "Ожидание кадра, с", 3.0, (0.2, 60)))),
    },
    "dmm": {
        "measure": Action("Измерить мультиметром", (Parameter("mode", "Режим мультиметра", "VDC", choices=tuple(DMM_MODES)),
                          Parameter("range_mode", "Диапазон мультиметра", "default", choices=("default", "auto")))),
        "fetch": Action("Считать готовый отсчёт"),
        "profile": Action("Сведения о профиле SCPI"),
        "query": single_scpi_query,
    },
    "scope": {
        "measure": Action("Прочитать Vpp и частоту", (generic_scope_channel,)),
        "capture": Action("Считать осциллограмму SCPI", (generic_scope_channel,)),
        "auto_setup": Action("Автонастройка осциллографа", (generic_scope_channel,)),
        "profile": Action("Сведения о профиле SCPI"),
        "query": single_scpi_query,
    },
    "supply": {
        "measure": Action("Показания выхода SCPI", (channel,)),
        "profile": Action("Сведения о профиле SCPI"),
        "query": single_scpi_query,
    },
    "generator": {
        "measure": Action("Считать настройки генератора", (scope_channel,)),
        "configure": Action("Настроить генератор при выключенном выходе", (scope_channel,
                            Parameter("waveform", "Форма сигнала", "sine", choices=tuple(WAVEFORMS)),
                            Parameter("frequency", "Частота, Гц", 1000.0, (1, 1_000_000)),
                            Parameter("vpp", "Амплитуда, Вpp", 1.0, (0.02, 5)),
                            Parameter("offset", "Смещение, В", 0.0, (-2, 2)))),
        "profile": Action("Сведения о профиле SCPI"),
        "query": single_scpi_query,
    },
    "scpi": {
        "profile": Action("Сведения о профиле SCPI"),
        "query": single_scpi_query,
    },
    "wait": {
        "wait": Action("Выждать", (Parameter("seconds", "Задержка, с", 1.0, (0, 3600)),)),
        "operator": Action("Пауза оператора", (Parameter("message", "Подсказка оператору", "Подтвердите продолжение"),)),
    },
}


@dataclass(frozen=True)
class Device:
    kind: str
    address: str
    identity: str
    transport: str
    baud: int = 0
    id_query: str = "*IDN?"
    stable_id: str = ""
    alias: str = ""
    serial_profile: SerialProfile | None = None
    id_milliseconds: float | None = None
    id_bytes: int | None = None

    @property
    def label(self):
        prefix = f"{self.alias}  ·  " if self.alias else ""
        return f"{prefix}{self.identity}  ·  {self.address}"


@dataclass
class Result:
    values: dict = field(default_factory=dict)
    units: dict = field(default_factory=dict)
    x: list = field(default_factory=list)
    y: list = field(default_factory=list)
    x_label: str = ""
    y_label: str = ""
    x_log: bool = False
    traces: dict = field(default_factory=dict)


class Cancelled(Exception):
    pass


def pause(cancel, seconds=0):
    if cancel.wait(seconds):
        raise Cancelled("Остановлено оператором")
