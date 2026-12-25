import csv
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from studio.app import Studio
from studio.experiment import Recipe, Step, run_recipe
from studio.file_io import file_digest
from studio.lab_dialog import LabDialog
from studio.localized_widgets import QFileDialog, QMessageBox
from studio.projects import prepare_project
from studio.results import describe_run, index_run, read_series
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

    def test_function_editor_to_selected_archive_cycle(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "Lab", "Lab")
            sim = Simulator(0)
            devices, _ = sim.discover([])
            recipe = Recipe("Scope cycles", 2, (Step("scope", "capture", {}),))
            status, details, run = run_recipe(recipe, devices, sim, project.archive, Event(), lambda *_: None)
            self.assertEqual(status, "completed", details)
            index = index_run(run)
            trace = next(series for series in index if series.trace)
            original = file_digest(run / "results.csv")
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            with patch("studio.app.QSettings", return_value=settings):
                app = Studio(demo=True, initial_scan=False, project=project, ui_language="en")

            def edit(dialog):
                self.assertEqual(dialog.windowTitle(), "Custom function editor")
                dialog.new_function()
                dialog.name.setText("windowed")
                dialog.arguments.setText("time, signal, width")
                dialog.inputs.setText("x,y,5")
                dialog.axis_label.setText("Time")
                dialog.result_label.setText("Filtered amplitude")
                dialog.code.setPlainText("axis = time\nout = movmean(signal, width)\nmetric_peak = max(out)")
                dialog.check_syntax()
                self.assertIn("Syntax is valid", dialog.note.text())
                dialog.run_analysis()
                self.assertIsNotNone(dialog.result)
                dialog.save_function()

            applications = []

            def apply(dialog):
                try:
                    dialog.saved.setCurrentIndex(dialog.saved.findData("windowed"))
                    self.assertEqual(dialog.inputs.text(), "x,y,5")
                    self.assertEqual(dialog.result_label.text(), "Filtered amplitude")
                    dialog.run_analysis()
                    axis, values, _, _, metadata = dialog.result
                    self.assertEqual(metadata["bindings"], {"time": "x", "signal": "y", "width": 5.0})
                    self.assertEqual(metadata["input"]["cycle"], 2)
                    self.assertTrue(metadata["input"]["demo"])
                    self.assertEqual(metadata["input"]["results_sha256"], original)
                    self.assertGreater(len(values), 5)
                    self.assertLess(float(axis.max()), full.x[-1])
                    self.assertGreater(float(axis.min()), full.x[0])
                    with self.assertRaisesRegex(ValueError, "вне исходного прогона"):
                        dialog.write_export(run / "results.csv")
                    dialog.write_export(root / "filtered.csv")
                except Exception as error:
                    applications.append(error)
                else:
                    applications.append(None)

            try:
                with patch.object(LabDialog, "exec", new=edit), patch.object(QMessageBox, "warning") as warning:
                    app.open_lab(editor=True)
                    self.assertFalse(warning.called, warning.call_args)
                app.results.set_index(describe_run(run), index)
                app.results.series.setCurrentIndex(app.results.series.findData(trace))
                app.results.cycle.setCurrentIndex(app.results.cycle.findData(2))
                full = read_series(run, trace, 2, exact_limit=200_000)
                app.results.scope_region = (full.x[10], full.x[-10])
                with (
                    patch.object(LabDialog, "exec", new=apply),
                    patch.object(QMessageBox, "warning") as warning,
                ):
                    app.results.lab_requested.emit()
                    deadline = monotonic() + 10
                    while not applications and not warning.called and monotonic() < deadline:
                        self.application.processEvents()
                        sleep(0.01)
                    warning.assert_not_called()
                self.assertEqual(applications, [None])
                self.assertEqual(file_digest(run / "results.csv"), original)
                csv_path = root / "filtered.csv"
                exported = json.loads(csv_path.with_suffix(".lab.json").read_text(encoding="utf-8"))
                self.assertEqual(exported["export_sha256"], file_digest(csv_path))
            finally:
                app.close()
                self.application.processEvents()

    def test_reads_legacy_library_and_protects_function_dependencies(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "lab-functions.json"
            path.write_text(json.dumps({"schema": 1, "functions": [
                {"name": "helper", "arguments": ["y"], "source": "out = y * 2"},
                {"name": "dependent", "arguments": ["y"], "source": "out = helper(y)"},
            ]}), encoding="utf-8")
            dialog = LabDialog(path, ([1, 2, 3], [3, 5, 7], {"title": "Trace", "x_label": "X"}), None)
            self.addCleanup(dialog.close)
            dialog.saved.setCurrentIndex(dialog.saved.findData("helper"))
            dialog.run_analysis()
            self.assertEqual(list(dialog.result[1]), [6, 10, 14])
            with (
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
                patch.object(QMessageBox, "warning") as warning,
            ):
                dialog.delete_function()
                self.assertIn("dependent", warning.call_args.args[-1])
                dialog.saved.setCurrentIndex(dialog.saved.findData("dependent"))
                dialog.delete_function()
                dialog.saved.setCurrentIndex(dialog.saved.findData("helper"))
                dialog.delete_function()
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["functions"], [])
