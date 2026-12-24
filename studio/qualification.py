import argparse
import csv
from dataclasses import dataclass, replace
import json
from math import hypot, isclose, log, tau
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from .experiment import Recipe, Step, bind_recipe, run_recipe
from .planning import Limit, RunMetadata, load_cycle_table
from .results import describe_run, index_run, match_series, read_series
from .simulator import Simulator


@dataclass(frozen=True)
class Scenario:
    number: int

    @property
    def frequency(self):
        return 100 * self.number

    @property
    def exposure(self):
        return 20 + 5 * self.number

    @property
    def voltage(self):
        return round(0.5 + 0.1 * self.number, 2)

    @property
    def channel(self):
        return 1 + (self.number - 1) % 3

    @property
    def scope_channel(self):
        return 1 + (self.number - 1) % 2

    @property
    def fault(self):
        return ("completed", "continue", "limit", "cancelled", "failed")[(self.number - 1) % 5]

    @property
    def caption(self):
        return (f"{self.frequency}→{2 * self.frequency} Гц, {self.exposure}→{self.exposure + 10} мс, "
                f"OWON CH{self.channel} {self.voltage:g} В, Rigol CH{self.scope_channel}, контроль {self.fault}")


SCENARIOS = tuple(Scenario(index) for index in range(1, 21))
CHECKS = (
    "Распознать виртуальный Е7-28", "Распознать виртуальный S-100", "Распознать виртуальный OWON",
    "Распознать виртуальный GW Instek", "Распознать виртуальный Rigol",
    "Привязать шаги к адресам режима DEMO", "Сохранить и повторно открыть план", "Считать две строки таблицы CSV",
    "Записать имя образца", "Записать оператора и заметку",
    "Завершить базовый эксперимент", "Записать частоту первого цикла", "Записать частоту второго цикла",
    "Проверить модуль импеданса на первой частоте", "Проверить уменьшение импеданса при росте частоты",
    "Прочитать тёмный кадр S-100", "Вычесть тёмный кадр", "Проверить координату пика",
    "Проверить рост амплитуды при большей экспозиции", "Записать реальную экспозицию обоих циклов",
    "Получить 1200 отсчётов Rigol", "Записать выбранный канал Rigol", "Проверить размах сигнала",
    "Проверить временную шкалу осциллограммы", "Проверить частоту Rigol",
    "Подтвердить уставку OWON", "Зафиксировать включение нужного канала", "Считать напряжение OWON",
    "Считать ток OWON", "Выключить управляемый выход после прогона",
    "Получить основной параметр GW Instek", "Получить дополнительный параметр GW Instek",
    "Сохранить ответ GW Instek", "Пропустить отключённый шаг в обоих циклах", "Исключить отключённый шаг из CSV",
    "Зафиксировать прохождение допуска в обоих циклах", "Прочитать финальный статус архива",
    "Восстановить спектр второго цикла по CSV", "Распознать оси спектра для сравнения",
    "Различить физическую и несовместимую ось", "Зафиксировать ожидаемый статус контрольного прогона",
    "Сохранить журнал до контрольного события", "Сохранить данные OWON до завершения контрольного прогона",
    "Зафиксировать ожидаемый результат контрольного допуска", "Проверить выполнение или пропуск следующего шага",
    "Выключить только выход, включённый контрольным прогоном", "Сохранить состояние ранее включённого выхода",
    "Записать факт выключения нужного канала", "Сохранить промежуточный CSV контрольного прогона",
    "Согласовать итог контрольного прогона с числом выходов за допуск",
)


def baseline_recipe(scenario, table):
    channel = scenario.channel
    steps = (
        Step("e7", "measure", {"settle": 0}),
        Step("s100", "background", {}),
        Step("s100", "capture", {"subtract": "Вкл"}),
        Step("rigol", "capture", {"channel": scenario.scope_channel}),
        Step("owon", "set", {"channel": channel, "volts": scenario.voltage, "amps": 0.02}),
        Step("owon", "output_on", {"channel": channel}),
        Step("owon", "measure", {"channel": channel}),
        Step("gw", "measure", {}),
        Step("wait", "wait", {"seconds": 0}, enabled=False),
        Step("rigol", "measure", {"channel": scenario.scope_channel}, limit=Limit("f", 999, 1001)),
    )
    metadata = RunMetadata(f"Образец {scenario.number:02d}", "Демо", scenario.caption)
    return Recipe(f"Проверка {scenario.number:02d}", 2, steps, metadata=metadata, cycle_table=table).normalized()


def stress_recipe():
    steps = []
    for scenario in SCENARIOS:
        block = [
            Step("e7", "measure", {"frequency": scenario.frequency, "settle": 0}),
            Step("rigol", "capture", {"channel": scenario.scope_channel}),
            Step("s100", "capture", {"exposure_ms": scenario.exposure}),
            Step("gw", "measure", {}),
            Step("owon", "measure", {"channel": scenario.channel}),
        ]
        for index in range(45):
            position = index % 5
            frequency = scenario.frequency + (index + 1) * 25
            block.append((
                Step("e7", "measure", {"frequency": frequency, "settle": 0, "pair": "C–D"}),
                Step("rigol", "measure", {"channel": scenario.scope_channel}, limit=Limit("f", 990, 1010)),
                Step("gw", "measure", {}),
                Step("owon", "measure", {"channel": scenario.channel}),
                Step("wait", "wait", {"seconds": 0}),
            )[position])
        steps.extend(block)
    return Recipe("Пять приборов · 1000 шагов", 1, tuple(steps),
                  metadata=RunMetadata("Демонстрационный стенд", "Демо", "20 режимов × 50 шагов")).normalized()


class FaultSimulator(Simulator):
    def execute(self, device, action, args, cancel, register_output=None):
        if device.kind == "gw":
            raise TimeoutError("Демонстрационный обрыв обмена")
        yield from super().execute(device, action, args, cancel, register_output)


def journal(directory):
    with (directory / "journal.jsonl").open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def result(events, cycle, step):
    return next(event["values"] for event in events
                if event["event"] == "result" and event["cycle"] == cycle and event["step"] == step)


def run_fault(scenario, directory):
    fault, channel = scenario.fault, scenario.channel
    simulation = FaultSimulator(0) if fault == "failed" else Simulator(0)
    other = channel % 3 + 1
    simulation.output[other - 1] = True
    devices, _ = simulation.discover([])
    cancel = Event()
    steps = [
        Step("owon", "set", {"channel": channel, "volts": scenario.voltage, "amps": 0.02}),
        Step("owon", "output_on", {"channel": channel}),
        Step("owon", "measure", {"channel": channel}),
    ]
    if fault == "cancelled":
        steps.append(Step("wait", "wait", {"seconds": 60}))
    elif fault == "failed":
        steps.append(Step("gw", "measure", {}))
    else:
        threshold = Limit("U", 4, 5, fault != "continue") if fault in {"limit", "continue"} else Limit("U", 0.1, 3)
        steps.append(Step("owon", "measure", {"channel": channel}, limit=threshold))
    steps.append(Step("e7", "measure", {"settle": 0}))

    def notify(event, data):
        if fault == "cancelled" and event == "step" and data[1] == 4:
            cancel.set()

    state, _, output = run_recipe(Recipe(f"Контроль {fault}", 1, tuple(steps)), devices, simulation,
                                  directory, cancel, notify)
    return state, output, journal(output), simulation.output[channel - 1], simulation.output[other - 1]


def scenario_results(scenario, parent):
    table_path = parent / "cycles.csv"
    f, exposure, channel = scenario.frequency, scenario.exposure, scenario.channel
    table_path.write_text(f"1.frequency;2.exposure_ms;3.exposure_ms\n{f};{exposure};{exposure}\n"
                          f"{2*f};{exposure+10};{exposure+10}\n", encoding="utf-8")
    table = load_cycle_table(table_path)
    recipe = baseline_recipe(scenario, table)
    simulator = Simulator(0)
    devices, _ = simulator.discover([])
    found = {device.kind: device.address for device in devices}
    bound = bind_recipe(recipe, devices)
    state, _, output = run_recipe(recipe, devices, simulator, parent, Event(), lambda *_: None)
    events = journal(output)
    before, after = result(events, 1, 1), result(events, 2, 1)
    dark, spectrum, brighter = result(events, 1, 2), result(events, 1, 3), result(events, 2, 3)
    scope, readout = result(events, 1, 4), result(events, 1, 10)
    settings, on, power = (result(events, 1, index) for index in range(5, 8))
    meter = result(events, 1, 8)
    dataset = index_run(output)
    spectrum_key = next(key for key in dataset if key.step == "3" and key.trace)
    waveform_key = next(key for key in dataset if key.step == "4" and key.trace)
    restored = read_series(output, spectrum_key, 2)
    waveform = read_series(output, waveform_key, 1)
    fault_state, fault_dir, fault_events, controlled, existing = run_fault(scenario, parent)
    expected_state = "out_of_limit" if scenario.fault in {"limit", "continue"} else scenario.fault
    passes = [row["pass"] for row in fault_events if row["event"] == "limit"]
    expected_passes = [True] if scenario.fault == "completed" else [False] if scenario.fault in {"limit", "continue"} else []
    impedance = hypot(180 + 2 * log(f), 1 / (tau * f * 47e-9))
    with (output / "results.csv").open("r", encoding="utf-8-sig", newline="") as stream:
        csv_steps = {row["Шаг"] for row in csv.DictReader(stream, delimiter=";")}
    alternate_address = replace(spectrum_key, address="DEMO::ALT")
    alternate_axis = replace(spectrum_key, axis_x="Канал")
    return (
        found["e7"] == "DEMO::E7", found["s100"] == "DEMO::S100", found["owon"] == "DEMO::OWON",
        found["gw"] == "DEMO::GW", found["rigol"] == "DEMO::RIGOL",
        all(device is None or device.transport == "demo" for device in bound),
        Recipe.load(output / "recipe.json") == recipe, len(table) == 2,
        events[0]["metadata"]["sample"] == recipe.metadata.sample,
        (events[0]["metadata"]["operator"], events[0]["metadata"]["notes"]) == ("Демо", scenario.caption),
        state == "completed", before["f"] == f, after["f"] == 2 * f,
        isclose(before["|Z|"], impedance, rel_tol=1e-10), after["|Z|"] < before["|Z|"],
        210 <= dark["Интенсивность"] <= 233, spectrum["Интенсивность"] > 5 * dark["Интенсивность"],
        isclose(spectrum["Пик"], 454.22, abs_tol=0.01),
        isclose(brighter["Интенсивность"] / spectrum["Интенсивность"], (exposure + 10) / exposure),
        (spectrum["Экспозиция"], brighter["Экспозиция"]) == (exposure, exposure + 10),
        scope["Точек"] == waveform.total == 1200, scope["Канал"] == scenario.scope_channel,
        isclose(scope["Vpp"], max(waveform.y) - min(waveform.y), abs_tol=1e-12)
        and isclose(scope["Vpp"], 2.0 if scenario.scope_channel == 1 else 1.2, abs_tol=0.001),
        waveform.x[0] < 0 < waveform.x[-1] and isclose(waveform.x[1] - waveform.x[0], 1e-5),
        readout["f"] == 1000,
        settings["U зад."] == scenario.voltage and settings["I зад."] == 0.02,
        on["Канал"] == channel and on["Выход"] == "ВКЛ",
        power["U"] == scenario.voltage, isclose(power["I"], scenario.voltage / 1000),
        simulator.output == [False, False, False],
        isclose(meter["Параметр 1"], 47.15e-9), isclose(meter["Параметр 2"], 0.0143),
        meter["Ответ"].endswith(",OK"),
        [(row["cycle"], row["step"]) for row in events if row["event"] == "skipped"] == [(1, 9), (2, 9)],
        "9" not in csv_steps,
        [row["pass"] for row in events if row["event"] == "limit"] == [True, True],
        describe_run(output).status == "Завершён",
        restored.total == 3648 and isclose(restored.maximum, brighter["Интенсивность"]),
        match_series(alternate_address, dataset) == spectrum_key,
        match_series(alternate_axis, dataset) is None,
        fault_state == expected_state,
        fault_events[0]["event"] == "start" and fault_events[-1]["event"] == "finish",
        result(fault_events, 1, 3)["U"] == scenario.voltage,
        passes == expected_passes,
        any(row.get("step") == 5 and row["event"] == "step" for row in fault_events)
        == (scenario.fault in {"completed", "continue"}),
        controlled is False, existing is True,
        [row["channel"] for row in fault_events if row["event"] == "output_off"] == [channel],
        (fault_dir / "results.csv").stat().st_size > 100,
        fault_events[-1]["limit_failures"] == int(scenario.fault in {"continue", "limit"}),
    )


def write_plan(path):
    with path.open("w", encoding="utf-8") as stream:
        stream.write("# Матрица из 1000 автоматизированных проверок RFE Analytics Studio\n\n"
                     "20 конфигураций × 50 проверок. Используются реальные файлы приложения и виртуальные приборы. "
                     "В каждом блоке есть базовый прогон и отдельная проверка завершения или восстановления.\n\n"
                     "## Реализация\n\n"
                     "- Модель сценария. Хранить допуск, состояние шага и сведения об образце в JSON. Сохранить чтение прежних сценариев.\n"
                     "- Таблица параметров. Привязать столбцы CSV к конкретным шагам и проверить пределы до запуска.\n"
                     "- Редактор. Показать план, отключённые шаги и допуски. Сохранять связи при перестановке, удалении и дублировании строк.\n"
                     "- Исполнение. Применять допуски к измерениям и завершать прогон или продолжать по настройке. Сохранять данные и состояние выходов.\n"
                     "- Архив. Показывать исход прогона и восстанавливать измеренные ряды для сравнения.\n"
                     "- Воспроизводимость. Выполнить матрицу проверок и отдельный сценарий из 1000 приборных шагов в демо-режиме.\n\n"
                     "Источники: [OpenTAP](https://doc.opentap.io/Developer%20Guide/What%20is%20OpenTAP/Readme.html), "
                     "[SweepMe!](https://wiki.sweep-me.net/wiki/Branch), "
                     "[QCoDeS](https://microsoft.github.io/Qcodes/examples/basic_examples/15_minutes_to_QCoDeS.html), "
                     "[PyMeasure](https://pymeasure.readthedocs.io/en/latest/api/display/manager.html).\n\n")
        for scenario in SCENARIOS:
            stream.write(f"## Конфигурация {scenario.number:02d}\n\n{scenario.caption}\n\n")
            for index, check in enumerate(CHECKS, 1):
                number = (scenario.number - 1) * len(CHECKS) + index
                stream.write(f"- **{number:04d}** {check}\n")
            stream.write("\n")


def qualify(directory):
    directory.mkdir(parents=True, exist_ok=True)
    passed = 0
    report = directory / "qualification-1000.csv"
    with TemporaryDirectory() as temporary, report.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(("Шаг", "Конфигурация", "Проверка", "Исход", "Детали"))
        for scenario in SCENARIOS:
            parent = Path(temporary) / str(scenario.number)
            parent.mkdir()
            detail = ""
            try:
                results = scenario_results(scenario, parent)
                if len(results) != len(CHECKS):
                    raise ValueError(f"Выполнено {len(results)} проверок вместо {len(CHECKS)}")
            except Exception as error:
                results = (False,) * len(CHECKS)
                detail = str(error)
            for index, (check, success) in enumerate(zip(CHECKS, results, strict=True), 1):
                number = (scenario.number - 1) * len(CHECKS) + index
                writer.writerow((number, scenario.caption, check, "PASS" if success else "FAIL", detail))
                passed += bool(success)
    return passed, report


def main(argv=None):
    parser = argparse.ArgumentParser(description="RFE qualification and demo runner")
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("path", type=Path)
    build = commands.add_parser("stress-plan")
    build.add_argument("path", type=Path)
    verify = commands.add_parser("qualify")
    verify.add_argument("output", type=Path)
    run = commands.add_parser("demo-run")
    run.add_argument("recipe", type=Path)
    run.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    if args.command == "plan":
        write_plan(args.path)
    elif args.command == "stress-plan":
        stress_recipe().save(args.path)
    elif args.command == "qualify":
        count, report = qualify(args.output)
        print(f"PASS {count}/1000 · {report}")
        return 0 if count == 1000 else 1
    else:
        simulation = Simulator(0)
        devices, _ = simulation.discover([])
        completed = 0

        def notify(event, data):
            nonlocal completed
            if event in {"step_done", "step_limit", "step_skipped"}:
                completed += 1

        state, detail, directory = run_recipe(Recipe.load(args.recipe), devices, simulation,
                                              args.output, Event(), notify)
        print(f"{state} · {completed} steps · {directory}")
        if detail:
            print(detail)
        return {"completed": 0, "out_of_limit": 2, "cancelled": 130, "failed": 1}[state]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
