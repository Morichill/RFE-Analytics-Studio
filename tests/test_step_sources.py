from dataclasses import replace
import json
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.experiment import Recipe, Step, run_recipe
from studio.reading_sources import ReadingSource
from studio.simulator import Simulator
from studio.variables import Variable


class ReadingSourceTests(unittest.TestCase):
    def test_reads_same_cycle_and_preserves_template_and_provenance(self):
        source = Step("owon", "measure", {"channel": 1}, bindings={"channel": "output"}).copied()
        next_step = Step("owon", "set", {"channel": 1, "volts": 2, "amps": 0.1},
                         sources={"volts": ReadingSource(source.id, "U", "В")}).copied()
        recipe = Recipe("Работа с показанием", 2, (source, next_step),
                        variables=(Variable("output", "integer", 1),)).normalized()
        copied = Step.copy_steps(recipe.steps)
        self.assertNotEqual(copied[0].id, source.id)
        self.assertEqual(copied[1].sources["volts"].step_id, copied[0].id)
        with TemporaryDirectory() as work:
            backend = Simulator(delay_scale=0)
            devices, _ = backend.discover([])
            status, _, folder = run_recipe(recipe, devices, backend, work, Event(), lambda *_: None)
            self.assertEqual(status, "completed")
            journal = [json.loads(row) for row in (folder / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(journal[0]["variables"]["output"]["value"], 1)
            entries = [row for row in journal if row["event"] == "step" and row["step"] == 2]
            self.assertEqual(len(entries), 2)
            self.assertTrue(all(entry["args"]["volts"] == 0 for entry in entries))
            self.assertTrue(all(entry["reading_sources"]["volts"]["step_id"] == source.id for entry in entries))
            self.assertEqual(recipe.steps[1].args["volts"], 2)

    def test_disabled_source_cannot_run_dependent_step(self):
        source = Step("owon", "measure", {"channel": 1}, enabled=False).copied()
        dependent = Step("owon", "set", {"channel": 1, "volts": 2, "amps": 0.1},
                         sources={"volts": ReadingSource(source.id, "U", "В")})
        recipe = Recipe("Обработка пропуска", 1, (source, dependent)).normalized()
        with self.assertRaisesRegex(ValueError, "предыдущий приборный шаг"):
            replace(recipe, steps=(dependent, source)).normalized()
        with TemporaryDirectory() as work:
            backend = Simulator(delay_scale=0)
            devices, _ = backend.discover([])
            status, detail, _ = run_recipe(recipe, devices, backend, work, Event(), lambda *_: None)
        self.assertEqual(status, "failed")
        self.assertIn("Шаг 1 не дал результата", detail)
