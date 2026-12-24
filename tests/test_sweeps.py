from itertools import islice
import json
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.experiment import Recipe, Step, run_recipe
from studio.results import index_run, read_series
from studio.simulator import Simulator
from studio.sweeps import Axis, SweepPlan


class SweepTests(unittest.TestCase):
    def test_linked_grid_return_and_original_order_through_normal_run(self):
        steps = (Step("e7", "measure", {"settle": 0}).copied(), Step("wait", "wait", {"seconds": 0}).copied())
        plan = SweepPlan((
            Axis(steps[0].id, "frequency", "режим", "log", "100 Гц", "10 кГц", 3),
            Axis(steps[0].id, "averages", "режим", "list", values=(1, 2, 1)),
            Axis(steps[1].id, "seconds", scale="list", values=(0, 0.001)),
        ), True, False, seed=42, shuffle="inner")
        compiled = plan.compile(steps)
        first = list(compiled.points())
        self.assertEqual(first, list(compiled.points()))
        self.assertEqual(len(first), 11)
        self.assertNotEqual(first[5]["original_index"], first[6]["original_index"])
        self.assertEqual([point["original_index"] for point in first[6:]],
                         [point["original_index"] for point in reversed(first[:5])])
        recipe = Recipe("Развёртка", 1, steps, sweep_plan=plan).normalized()
        simulator = Simulator(delay_scale=0)
        devices, _ = simulator.discover([])
        with TemporaryDirectory() as work:
            status, detail, directory = run_recipe(recipe, devices, simulator, work, Event(), lambda *_: None)
            self.assertEqual(status, "completed", detail)
            self.assertEqual(Recipe.load(directory / "recipe.json"), recipe)
            journal = [json.loads(row) for row in (directory / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(sum(row["event"] == "cycle" for row in journal), 11)
            series = next(item for item in index_run(directory) if item.parameter == "f")
            restored = read_series(directory, series, 1, restore_order=True)
            self.assertEqual(restored.x, sorted(restored.x))
            self.assertEqual(restored.axis_x, "Исходная точка")

    def test_duplicate_integer_points_and_mismatched_tied_rows(self):
        step = Step("e7", "measure", {}).copied()
        with self.assertRaisesRegex(ValueError, "совпадающие"):
            SweepPlan((Axis(step.id, "frequency", first=100, last=101, count=4),)).compile((step,))
        with self.assertRaisesRegex(ValueError, "одинаковое"):
            SweepPlan((Axis(step.id, "frequency", "row", first=100, last=200, count=4),
                       Axis(step.id, "settle", "row", first=0, last=0.1, count=3))).compile((step,))
        plan = SweepPlan((Axis(step.id, "frequency", first=100, last=200, count=100),
                          Axis(step.id, "settle", first=0, last=1, count=100)))
        self.assertEqual(len(tuple(islice(plan.compile((step,)).points(), 2))), 2)
        with self.assertRaisesRegex(ValueError, "циклов"):
            SweepPlan(plan.axes, return_pass=True).compile((step,))
