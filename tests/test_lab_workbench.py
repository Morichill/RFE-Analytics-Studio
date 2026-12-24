import csv
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from studio.experiment import Recipe, Step, run_recipe
from studio.file_io import file_digest
from studio.lab_dialog import LabDialog
from studio.localized_widgets import QFileDialog
from studio.projects import prepare_project
from studio.results import index_run, read_series
from studio.simulator import Simulator


class AnalysisWorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def test_analysis_export_of_simulated_scope_and_project_copy(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "Lab", "Lab")
            sim = Simulator(0)
            devices, _ = sim.discover([])
            recipe = Recipe("Sample scope", 1, (Step("scope", "capture", {}),))
            status, details, run = run_recipe(recipe, devices, sim, project.archive, Event(), lambda *_: None)
            self.assertEqual(status, "completed", details)
            [trace] = [series for series in index_run(run) if series.trace]
            source = read_series(run, trace, 1, exact_limit=2000)
            digest = file_digest(run / "results.csv")
            library = project.state / "lab-functions.json"
            dialog = LabDialog(library, (source.x, source.y, {"title": recipe.name, "x_label": trace.axis_x,
                                                             "results_sha256": digest}), None)
            self.addCleanup(dialog.close)
            dialog.name.setText("remove_dc")
            dialog.arguments.setText("y")
            dialog.code.setPlainText("out = y - mean(y)")
            dialog.save_function()
            dialog.name.setText("sample_psd")
            dialog.arguments.setText("x, y")
            dialog.code.setPlainText("signal = remove_dc(y)\naxis = freqaxis(x, 256)\n"
                                     "out = welch(x, signal, 256)\nmetric_rms = rms(signal)")
            dialog.axis_label.setText("Frequency, Hz")
            dialog.run_analysis()
            self.assertIsNotNone(dialog.result)
            output = root / "processed.csv"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(output), "")):
                dialog.export()
            metadata = json.loads(output.with_suffix(".lab.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["function"]["name"], "sample_psd")
            self.assertEqual(metadata["functions"][0]["name"], "remove_dc")
            self.assertEqual(metadata["input"]["results_sha256"], digest)
            self.assertGreater(metadata["metrics"]["rms"], 0)
            with output.open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual(len(list(csv.reader(stream, delimiter=";"))), 130)
            document = prepare_project(root / "Copy", "Copy", project)
            self.assertEqual(library.read_bytes(), (document.state / library.name).read_bytes())

    def test_saved_vectors_with_domain_errors_do_not_overwrite_results(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            dialog = LabDialog(root / "functions.json", ([1, 2, 3], [3, 5, 7], {"title": "Trace", "x_label": "X"}), None)
            self.addCleanup(dialog.close)
            dialog.code.setPlainText("out = y * 2")
            dialog.run_analysis()
            self.assertEqual(list(dialog.result[1]), [6, 10, 14])
            with patch("studio.lab_dialog.QMessageBox.warning") as warning:
                dialog.code.setPlainText("out = y / 0")
                dialog.run_analysis()
            warning.assert_called_once()
            self.assertIsNone(dialog.result)
