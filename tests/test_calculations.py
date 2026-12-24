import csv
import json
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.experiment import Recipe, Step, run_recipe
from studio.formulas import Calculation, evaluate, ordered_calculations
from studio.quantities import Quantity
from studio.simulator import Simulator


class CalculationTests(unittest.TestCase):
    def test_quantity_formula_and_dimension(self):
        watts = evaluate('q(500, "мВ") * q(2, "А")', {})
        self.assertAlmostEqual(watts.to_unit("Вт"), 1)
        with self.assertRaisesRegex(ValueError, "размерность"):
            evaluate('q(1, "В") + q(1, "А")', {})
        with self.assertRaisesRegex(ValueError, "ноль"):
            evaluate("4 / zero", {"zero": Quantity(0)})
        with self.assertRaises(ValueError):
            evaluate("variable.real", {"variable": Quantity(1)})
        with self.assertRaisesRegex(ValueError, "размерность"):
            Step("owon", "set", {"volts": "2 мА"}).normalized()

    def test_normal_run_exports_computed_rows_and_preserves_input_units(self):
        step = Step("owon", "set", {"volts": "800 мВ", "amps": "20 мА"},
                    formulas={"volts": 'q(1.5, "В")'},
                    calculations=(Calculation("power", "u * i", "Вт", {"u": "U зад.", "i": "I зад."}),
                                  Calculation("power_mw", "p", "мВт", {"p": "power"})))
        recipe = Recipe("Расчёт", 1, (step,)).normalized()
        self.assertEqual(recipe.steps[0].args["amps"], 0.02)
        self.assertEqual(recipe.steps[0].unit_inputs["amps"], "20 мА")
        simulator = Simulator(delay_scale=0)
        devices, _ = simulator.discover([])
        with TemporaryDirectory() as work:
            status, detail, directory = run_recipe(recipe, devices, simulator, work, Event(), lambda *_: None)
            self.assertEqual(status, "completed", detail)
            self.assertEqual(Recipe.load(directory / "recipe.json"), recipe)
            with (directory / "results.csv").open(encoding="utf-8-sig", newline="") as stream:
                rows = {row["Параметр"]: row for row in csv.DictReader(stream, delimiter=";")}
            self.assertAlmostEqual(float(rows["power_mw"]["Значение"]), 30)
            self.assertEqual(rows["power"]["Источник значения"], "Вычислено")
            journal = [json.loads(row) for row in (directory / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
            configured = next(row for row in journal if row["event"] == "step")
            self.assertEqual(configured["formulas"]["volts"]["value"], 1.5)

    def test_calculated_column_cycles_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Циклическая"):
            ordered_calculations((Calculation("p", "n", "", {"n": "q"}),
                                  Calculation("q", "n", "", {"n": "p"})))
