import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest

from studio.experiment import Recipe, Step, run_recipe
from studio.methods import build_method, compare_methods, sample_run_groups, sample_series
from studio.results import describe_run, index_run, read_series
from studio.samples import Sample
from studio.simulator import Simulator


class ResearchMethods(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.simulator = Simulator(0)
        self.devices, _ = self.simulator.discover([])
        self.base = Recipe("План", 1, (Step("wait", "wait", {"seconds": 0}),))
        self.settings = {"channel": 1, "current": 0.02, "volts": [1.0], "hold_s": 0,
                         "optical": {"exposure_ms": 10}}

    def run_method(self, method, **settings):
        recipe = build_method(method, self.base, {**self.settings, **settings})
        status, detail, path = run_recipe(recipe, self.devices, self.simulator, self.root, Event(), lambda *_: None)
        records = [json.loads(row) for row in (path / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertFalse(any(self.simulator.output))
        return status, detail, path, [row for row in records if row["event"] == "result"]

    def test_optical_bias_and_drift_abort(self):
        original = self.simulator.generate
        captures = 0

        def degrading(device, action, args, cancel, register_output=None):
            nonlocal captures
            for result in original(device, action, args, cancel, register_output):
                if device.kind == "s100":
                    captures += 1
                    if captures == 3:
                        result.y = [value * 0.8 for value in result.y]
                        result.values["Интенсивность"] *= 0.8
                yield result

        self.simulator.generate = degrading
        status, detail, _, records = self.run_method("electro_optical", volts=[1.0, 1.5], drift_percent=5)
        self.assertEqual(status, "out_of_limit")
        self.assertIn("Оптический сигнал", detail)
        spectra = [row for row in records if row["samples"] == 3648]
        self.assertEqual([row["method"]["volts_set"] for row in spectra], [1.0, 1.5, 1.0])
        self.assertAlmostEqual(spectra[-1]["values"]["Дрейф пика, %"], 20)
        self.assertGreater(spectra[1]["method"]["volts_read"], 1.4)

    def test_light_gate_impedance_and_exact_comparison(self):
        settings = {"meter": "gw", "frequency": {"start": 100, "stop": 1000, "points": 5}, "settle_s": 0}
        status, detail, _, records = self.run_method("light_impedance", intensity_min=1e7, **settings)
        self.assertEqual(status, "out_of_limit")
        self.assertIn("Световой канал", detail)
        self.assertFalse(any(row["values"].get("Частота теста") for row in records))
        status, _, first, records = self.run_method("light_impedance", intensity_min=100, **settings)
        self.assertEqual(status, "completed")
        readings = [row for row in records if row["samples"] == 1]
        self.assertEqual(len(readings), 5)
        self.assertTrue(all(row["method"]["light_step"] < row["step"] for row in readings))
        self.assertEqual(readings[0]["method"]["channel"], 1)
        status, _, second, _ = self.run_method("light_impedance", intensity_min=100, **settings)
        self.assertEqual(status, "completed")
        traces = [next(item for item in index_run(path) if item.axis_x == "Частота, Гц") for path in (first, second)]
        data = [read_series(path, trace, 1, exact_limit=20) for path, trace in zip((first, second), traces)]
        result = compare_methods(*data, indicator="max_absolute_delta")
        self.assertEqual((result["matched"], result["value"]), (5, 0))
        with self.assertRaisesRegex(ValueError, "нет сопоставимых частот"):
            compare_methods(data[0], SimpleNamespace(x=[10], y=[1]))

    def test_cope_with_missing_trigger_and_sample_repeats(self):
        for slope in ("POS", "NEG"):
            status, _, _, records = self.run_method("supply_transient", scope_channel=2, channel=2,
                                                     trigger_v=0.5, slope=slope)
            self.assertEqual(status, "completed")
            point = next(row["method"] for row in records if row["samples"])
            self.assertEqual(point["trigger_time_s"], 0)
            self.assertEqual(point["scope_channel"], 2)
            self.assertLess(point["armed_at"], point["supply_command_completed_at"])
        status, detail, _, _ = self.run_method("supply_transient", scope_channel=1, trigger_v=2)
        self.assertEqual(status, "failed")
        self.assertIn("Триггер пропущен", detail)
        plans = sample_series(self.base, [Sample("A"), Sample("B"), Sample("A")], "Operator")
        runs = [describe_run(run_recipe(plan, self.devices, self.simulator, self.root, Event(),
                                       lambda *_: None)[2]) for plan in plans]
        group = next(iter(sample_run_groups(reversed(runs)).values()))
        self.assertEqual(group["planned"], 3)
        self.assertEqual([row["repeat"] for row in group["samples"]["A"]], [1, 2])
        self.assertEqual(group["samples"]["B"][0]["operator"], "Operator")
