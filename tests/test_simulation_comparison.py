import csv
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from studio.datasets import file_digest
from studio.experiment import Recipe, Step, run_recipe
from studio.results import X, Y, describe_run, index_run
from studio.simulation_comparison import ComparisonRequest, apply_simulation_fit, compare_simulation, fit_reference
from studio.simulation_comparison_dialog import SimulationFitDialog, SimulationOptionsDialog
from studio.simulator import Simulator


class SimulationComparisonTests(unittest.TestCase):
    def test_uneven_grid_duplicate_model_points_and_no_extrapolation(self):
        model = SimpleNamespace(x=[4, 2, 0, 2, float("nan")], y=[4, 1, 0, 3, 5], total=5)
        reference = SimpleNamespace(x=[5, 0, 1, 2, -1, 3, 4, 9], y=[13, 3, 5, 7, 1, 9, 11, None], total=8)
        result = fit_reference(model, reference, "Время, с", "Напряжение, В")
        report = result.report
        self.assertAlmostEqual(report["gain"], 2)
        self.assertAlmostEqual(report["offset"], 3)
        self.assertEqual((report["points"], report["outside"], report["invalid_reference"]), (5, 2, 1))
        self.assertEqual((report["merged_model_points"], report["invalid_model"]), (1, 1))
        self.assertGreater(report["before"]["rmse"], 0)
        self.assertAlmostEqual(report["after"]["rmse"], 0)
        self.assertEqual(report["valid_input_range"], [0, 4])
        self.assertEqual(result.outside_x, [-1, 5])
        self.assertIsNone(apply_simulation_fit(report, 5, 5))
        self.assertEqual(apply_simulation_fit(report, 4, 4), 11)

    def test_narrow_range_and_single_parameter_modes(self):
        series = SimpleNamespace(x=[0, 1, 2, 3], y=[1, 2, 3, 4])
        shifted = SimpleNamespace(x=[0, 1, 2, 3], y=[3, 4, 5, 6])
        report = fit_reference(series, shifted, "x", "V", "offset").report
        self.assertEqual((report["gain"], report["offset"], report["rmse"]), (1, 2, 0))
        scaled = SimpleNamespace(x=[0, 1, 2, 3], y=[3, 6, 9, 12])
        report = fit_reference(series, scaled, "x", "V", "gain").report
        self.assertAlmostEqual(report["gain"], 3)
        self.assertEqual(report["offset"], 0)
        outside = SimpleNamespace(x=[2, 3, 4, 5, 6], y=[0, 1, 2, 3, 4])
        with self.assertRaisesRegex(ValueError, "три различные.*вне диапазона модели: 3"):
            fit_reference(series, outside, "x", "V")

    def simulator_archives(self, root):
        source = Simulator(0)
        devices, _ = source.discover(())
        recipe = Recipe("RC пример", 2, (Step("rigol", "capture", {}),))
        _, _, model = run_recipe(recipe, devices, source, root / "demo", Event(), lambda *_: None)
        _, _, reference = run_recipe(recipe, devices, Simulator(0), root / "demo", Event(), lambda *_: None)
        path = reference / "results.csv"
        with path.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.reader(file, delimiter=";"))
        for row in rows[1:]:
            if row[X] and row[Y]:
                row[Y] = str(1.25 * float(row[Y]) + 0.1)
        with path.open("w", encoding="utf-8-sig", newline="") as file:
            csv.writer(file, delimiter=";").writerows(rows)
        return describe_run(model), describe_run(reference)

    def test_simulator_archives_preview_and_export_with_bound_provenance(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as work:
            root = Path(work)
            model, reference = self.simulator_archives(root)
            series = next(row for row in index_run(model.directory) if row.trace)
            dialog = SimulationOptionsDialog(None, model, series, 1, reference, index_run(reference.directory), None)
            self.assertFalse(dialog.build.isEnabled())
            dialog.virtual_reference.setChecked(True)
            dialog.cycle.setCurrentIndex(dialog.cycle.findData(2))
            self.assertTrue(dialog.build.isEnabled())
            request = dialog.request()
            dialog.close()
            fit = compare_simulation(request)
            self.assertAlmostEqual(fit.report["gain"], 1.25)
            self.assertAlmostEqual(fit.report["offset"], 0.1)
            self.assertEqual(fit.report["points"], 1200)
            self.assertEqual(fit.report["sources"]["reference"]["cycle"], 2)
            self.assertEqual(fit.report["sources"]["model"]["results_sha256"], file_digest(model.directory / "results.csv"))
            self.assertEqual(fit.report["assumptions"]["extrapolation"], "disabled")
            preview = SimulationFitDialog(None, fit)
            path = root / "fit.json"
            with patch("studio.simulation_comparison_dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")):
                preview.save()
            preview.close()
            app.processEvents()
            exported = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(exported, fit.report)
            self.assertEqual(exported["reference_kind"], "virtual")
            with self.assertRaisesRegex(ValueError, "отдельные прогоны"):
                compare_simulation(ComparisonRequest(model, series, 1, model, series, 1, allow_virtual_reference=True))
