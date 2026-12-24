import csv
from dataclasses import replace
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.e7_status import decode_frame
from studio.experiment import Recipe, Step, run_recipe
from studio.instruments import binary_block, identify_scpi, impedance_result, parse_e7_frame
from studio.planning import Limit, load_cycle_table
from studio.results import TABLE_LIMIT, describe_run, index_run, match_series, read_series
from studio.simulator import Simulator


class ProtocolTests(unittest.TestCase):
    def test_e7_big_endian_signed_offset_and_ready_status(self):
        body = struct.pack(">hIff", -12, 1000, 100.0, -0.5)
        frame = b"\xAA\x48\x80\x00\x01\x00" + body
        self.assertEqual(parse_e7_frame(frame), (1000, 100, -0.5, -1.2, 128))
        with self.assertRaises(ValueError):
            parse_e7_frame(frame[:2] + b"\x84" + frame[3:])
        with self.assertRaises(ValueError):
            parse_e7_frame(frame[:3])

    def test_scope_binary_payload_can_contain_linefeeds(self):
        class FakeVisa:
            read_termination = "\n"
            buffer = b"#14\x08\x0A\x0D\x00\n"

            def write(self, command):
                self.last_command = command

            def read_bytes(self, count):
                data, self.buffer = self.buffer[:count], self.buffer[count:]
                return data

        scpi = FakeVisa()
        self.assertEqual(binary_block(scpi, ":WAV:DATA?", newline=True), b"\x08\x0A\x0D\x00")
        self.assertEqual(scpi.last_command, ":WAV:DATA?")
        self.assertEqual(scpi.read_termination, "\n")

    def test_e7_extended_admittance_and_full_status(self):
        payload = b"\xAA\x48\x91\x02\x01\x03" + struct.pack(">hIff", 5, 1000, 100.0, -0.5)
        frame = decode_frame(payload)
        self.assertEqual(frame.values()["Режим"], "F3")
        self.assertEqual(frame.values()["Диапазон"], "1 кОм")
        self.assertEqual(frame.values()["Скорость"], "Норма")
        result = impedance_result(parse_e7_frame(payload), "G–B", "P", frame)
        self.assertGreater(result.values["B"], 0)
        self.assertAlmostEqual(result.values["Исходный Im(Z)"], -47.94255386)
        self.assertEqual(result.units["G"], "См")
        self.assertIsNone(impedance_result((1000, 0, 0, 0, 128), "Y–θ", "P").values["|Y|"])
        overload = decode_frame(payload[:2] + b"\x84" + payload[3:])
        self.assertTrue(overload.overload)
        self.assertIsNone(overload.values()["Исходный Re(Z)"])

    def test_identification(self):
        self.assertEqual(identify_scpi("RIGOL TECHNOLOGIES,DS1202Z-E,DS1Z,00.04"), "rigol")
        self.assertEqual(identify_scpi("RIGOL,DS1202CA,SERIAL,00.01"), "rigol")
        self.assertEqual(identify_scpi("OWON,ODP3063,X,1"), "owon")
        self.assertEqual(identify_scpi("LCR-76100 RevC1.0"), "gw")
        self.assertIsNone(identify_scpi("RIGOL,DS1202X"))


class ExperimentTests(unittest.TestCase):
    def test_version_one_recipe_loads_without_metadata_or_limits(self):
        with TemporaryDirectory() as parent:
            file = Path(parent) / "old.json"
            file.write_text('{"version":1,"name":"old","repeats":1,'
                            '"steps":[{"kind":"wait","action":"wait","args":{}}]}', encoding="utf-8")
            recipe = Recipe.load(file)
            self.assertTrue(recipe.steps[0].enabled)
            self.assertIsNone(recipe.steps[0].limit)
            self.assertFalse(recipe.cycle_table)

    def test_cycle_override_validates_channel_specific_owon_limit(self):
        with TemporaryDirectory() as parent:
            file = Path(parent) / "cycles.csv"
            file.write_text("1.volts;1.amps\n5,5;2,25\n", encoding="utf-8-sig")
            table = load_cycle_table(file)
            step = Step("owon", "set", {"channel": 3})
            valid = Recipe("table", 1, (step,), cycle_table=table).normalized()
            self.assertEqual(valid.cycle_table, ({"1.volts": 5.5, "1.amps": 2.25},))
            for values in ({"1.volts": 6.01}, {"1.channel": 1}, {"2.volts": 5}, {"1.amps": "nan"}):
                with self.subTest(values=values), self.assertRaises(ValueError):
                    Recipe("table", 1, (step,), cycle_table=(values,)).normalized()

    def test_inclusive_tolerance_and_missing_parameter(self):
        limit = Limit("U", 1.0, 3.0).normalized()
        self.assertEqual(limit.evaluate({"U": 1.0}), (1.0, True))
        self.assertEqual(limit.evaluate({"U": 3.0}), (3.0, True))
        self.assertEqual(limit.evaluate({"U": 3.01}), (3.01, False))
        with self.assertRaises(ValueError):
            limit.evaluate({"U": None})

    def test_multiple_instruments_and_sweep_saved_per_cycle(self):
        simulation = Simulator()
        devices, _ = simulation.discover([])
        recipe = Recipe("Совместное измерение", 2, (
            Step("e7", "measure", {"settle": 0}),
            Step("s100", "background", {}),
            Step("s100", "capture", {"subtract": "Вкл"}),
            Step("owon", "measure", {}),
            Step("gw", "measure", {}),
            Step("rigol", "capture", {}),
        ), (1000, 2000, "linear"))
        with TemporaryDirectory() as parent:
            state, detail, directory = run_recipe(recipe, devices, simulation, parent, Event(), lambda *_: None)
            self.assertEqual((state, detail), ("completed", ""))
            self.assertEqual(Recipe.load(directory / "recipe.json"), recipe.normalized())
            with (directory / "results.csv").open(newline="", encoding="utf-8-sig") as stream:
                rows = list(csv.DictReader(stream, delimiter=";"))
            self.assertEqual({row["Прибор"] for row in rows},
                             {"Е7-28", "S-100", "OWON ODP3063", "GW Instek LCR-76100", "Rigol DS1202"})
            self.assertEqual([row["Значение"] for row in rows if row["Прибор"] == "Е7-28"
                              and row["Параметр"] == "f"], ["1000", "2000"])
            self.assertTrue(any(row["Прибор"] == "S-100" and row["Ось X"] == "λ, нм" for row in rows))
            self.assertTrue(any(row["Прибор"] == "Rigol DS1202" and row["Ось Y"] == "Напряжение, В" for row in rows))
            run = describe_run(directory)
            self.assertTrue(run.demo)
            self.assertEqual(run.status, "Завершён")
            index = index_run(run.directory)
            spectrum = next(key for key in index if key.instrument == "S-100" and key.trace and key.step == "3")
            self.assertEqual(index[spectrum], (1, 2))
            curve = read_series(run.directory, spectrum, cycle=2)
            self.assertEqual((curve.total, len(curve.x), len(curve.rows)), (3648, 3648, TABLE_LIMIT))
            self.assertGreater(curve.maximum, curve.mean)
            self.assertEqual(match_series(replace(spectrum, address="DEMO::OTHER"), index), spectrum)
            self.assertIsNone(match_series(replace(spectrum, axis_x="Канал"), index))

    def test_cancel_keeps_data_and_disables_only_newly_enabled_outputs(self):
        simulation = Simulator()
        simulation.output[0] = True
        devices, _ = simulation.discover([])
        cancel = Event()
        recipe = Recipe("Остановка", 1, (
            Step("owon", "output_on", {"channel": 1}),
            Step("owon", "output_on", {"channel": 2}),
            Step("wait", "wait", {"seconds": 1}),
        ))

        def events(event, data):
            if event == "step" and data[1] == 3:
                cancel.set()

        with TemporaryDirectory() as parent:
            state, _, directory = run_recipe(recipe, devices, simulation, parent, cancel, events)
            self.assertEqual(state, "cancelled")
            self.assertEqual(simulation.output, [True, False, False])
            journal = [json.loads(line) for line in (Path(directory) / "journal.jsonl").read_text(
                encoding="utf-8"
            ).splitlines()]
            self.assertEqual([item["channel"] for item in journal if item["event"] == "output_off"], [2])
            self.assertEqual(journal[-1]["status"], "cancelled")
