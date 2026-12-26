from contextlib import redirect_stdout
import csv
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QDate, QSettings, Qt
from PySide6.QtWidgets import QApplication

from studio.app import Studio
from studio.archive_link_dialog import ArchiveLinkDialog
from studio.archive_links import REGISTRY, preview_archive_links, repair_archive_links
from studio.run_repeat import linked_run
from studio.run_dialogs import QueueDialog
from studio.resource_lock import ResourceBusy
from studio.cli import main as cli_main
from studio.experiment import Recipe, Step, run_recipe
from studio.file_io import file_digest
from studio.lab_analysis import (
    Analysis, BatchResult, BatchRow, ComparisonLimits, SavedFunction, analyze_batch, archive_source, compare_to_reference,
    export_batch,
)
from studio.lab_batch_dialog import BatchResultsDialog, BatchSelectionDialog
from studio.lab_dialog import LabDialog
from studio.lab_math import LabFunction
from studio.lab_history import CheckHistoryRow, export_check_history
from studio.lab_history_dialog import CheckHistoryDialog
from studio.lab_run import ANALYSIS_CHECK_FILE, ANALYSIS_TEMPLATE_FILE
from studio.lab_templates import BatchTemplate, save_batch_template
from studio.localized_widgets import QFileDialog, QMessageBox
from studio.localization import tr
from studio.planning import RunMetadata
from studio.methods import sample_run_groups, sample_series, sample_series_marker
from studio.projects import prepare_project
from studio.results import Run, Series, describe_run, index_run, read_series
from studio.simulator import Simulator
from studio.sample_dialog import LotDialog, SampleDialog
from studio.samples import Lot, Sample
from studio.series_report_dialog import SeriesReportDialog
from studio.series_preview import preview_series
from studio.series_preview_dialog import SeriesPreviewDialog
from studio.series_reports import read_series_report, report_search_entries, verify_series_report
from studio.variable_dialog import VariableDialog
from studio.variables import Variable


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

    def test_batch_applies_function_compares_curves_and_exports_metrics(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "Lab", "Lab")
            template = Simulator(0).profile
            runs = []
            for name, peak, repeats, step in (
                ("Scope A", 1.0, 2, Step("scope", "capture", {})),
                ("Scope B", 2.0, 2, Step("scope", "capture", {})),
                ("Missing cycle", 1.0, 1, Step("scope", "capture", {})),
                ("Missing series", 1.0, 2, Step("owon", "measure", {"channel": 1})),
            ):
                sim = Simulator(0, profile=replace(template, signal_peak_v=peak))
                devices, _ = sim.discover([])
                status, details, directory = run_recipe(Recipe(name, repeats, (step,)), devices, sim,
                                                        project.archive, Event(), lambda *_: None)
                self.assertEqual(status, "completed", details)
                runs.append(describe_run(directory))
            digests = {run.directory.name: file_digest(run.directory / "results.csv") for run in runs}
            index = index_run(runs[0].directory)
            trace = next(series for series in index if series.trace)
            full = read_series(runs[0].directory, trace, 2, exact_limit=200_000)
            region = full.x[20], full.x[-20]
            preset = SavedFunction(LabFunction("scaled", ("signal", "gain"), "out = apply_gain(signal, gain)\nmetric_rms = rms(out)"),
                                   "y, 2", result_label="Amplitude")
            dependency = SavedFunction(LabFunction("apply_gain", ("signal", "gain"), "out = signal * gain"))
            library = project.state / "lab-functions.json"
            library.write_text(json.dumps({"schema": 1, "functions": [preset.record(), dependency.record()]}), encoding="utf-8")
            template_path = project.resources / "lab-templates" / "scope.lab-template.json"
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            with patch("studio.app.QSettings", return_value=settings):
                app = Studio(demo=True, initial_scan=False, project=project, ui_language="en")

            def select(dialog):
                dialog.function.setCurrentIndex(dialog.function.findData("scaled"))
                self.assertEqual(dialog.function.currentData(), "scaled")
                dialog.inputs.setText("y, 3")
                dialog.listing.selectAll()
                dialog.apply()
                return dialog.result()

            finished = []

            def compare(dialog):
                try:
                    self.assertEqual(len(dialog.plot.listDataItems()), 2)
                    dialog.table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
                    self.assertEqual(len(dialog.plot.listDataItems()), 1)
                    dialog.table.item(0, 0).setCheckState(Qt.CheckState.Checked)
                    self.assertEqual(len(dialog.plot.listDataItems()), 2)
                    left, right, missing_cycle, missing_series = dialog.result.rows
                    self.assertAlmostEqual(right.metrics["rms"], 2 * left.metrics["rms"])
                    self.assertEqual(left.provenance["region"], region)
                    self.assertIn("cycle", missing_cycle.error)
                    self.assertIn("compatible series", missing_series.error)
                    dialog.reference.setCurrentIndex(dialog.reference.findData(0))
                    self.assertAlmostEqual(dialog.comparison.rows[1].metrics()["rmse"], left.metrics["rms"])
                    dialog.differences.setChecked(True)
                    self.assertEqual(len(dialog.plot.listDataItems()), 1)
                    np.testing.assert_allclose(dialog.plot.listDataItems()[0].getOriginalDataset()[1], left.curve[1])
                    dialog.reference.setCurrentIndex(dialog.reference.findData(1))
                    np.testing.assert_allclose(dialog.comparison.rows[0].delta, -left.curve[1])
                    dialog.reference.setCurrentIndex(dialog.reference.findData(0))
                    metrics = dialog.comparison.rows[1].metrics()
                    column = dialog.comparison_column
                    dialog.rmse_limit.setText(repr(metrics["rmse"]))
                    dialog.max_abs_limit.setText(repr(metrics["max_abs"]))
                    self.assertEqual(dialog.table.item(1, column).text(), "Within tolerance")
                    for index in (0, 2, 3):
                        self.assertEqual(dialog.table.item(index, column).text(), "")
                    with patch.object(QFileDialog, "getSaveFileName", return_value=(str(root / "within.csv"), "")):
                        dialog.export_metrics()
                    dialog.rmse_limit.setText("0")
                    self.assertEqual(dialog.table.item(1, column).text(), "Out of tolerance")
                    dialog.rmse_limit.clear()
                    dialog.max_abs_limit.setText("-1")
                    self.assertFalse(dialog.export_button.isEnabled())
                    self.assertIn("nonnegative", dialog.tolerance_note.text())
                    dialog.max_abs_limit.setText("0")
                    self.assertTrue(dialog.export_button.isEnabled())
                    self.assertEqual(dialog.table.item(1, column).text(), "Out of tolerance")
                    with patch.object(QFileDialog, "getSaveFileName", return_value=(str(root / "metrics.csv"), "")):
                        dialog.export_metrics()
                    dialog.rmse_limit.setText("0.1")
                    dialog.max_abs_limit.setText("0.5")
                    with patch.object(QFileDialog, "getSaveFileName", return_value=(str(template_path), "")):
                        dialog.save_template()
                    with self.assertRaisesRegex(ValueError, "вне исходного прогона"):
                        export_batch(runs[1].directory / "results.csv", dialog.result)
                except Exception as error:
                    finished.append(error)
                else:
                    finished.append(None)

            try:
                app.results.runs = runs
                app.results.set_index(runs[0], index)
                app.results.series.setCurrentIndex(app.results.series.findData(trace))
                app.results.cycle.setCurrentIndex(app.results.cycle.findData(2))
                app.results.scope_region = region
                with (
                    patch.object(BatchSelectionDialog, "exec", new=select),
                    patch.object(BatchResultsDialog, "exec", new=compare),
                    patch.object(QMessageBox, "warning") as warning,
                ):
                    app.results.lab_batch_requested.emit()
                    deadline = monotonic() + 15
                    while not finished and not warning.called and monotonic() < deadline:
                        self.application.processEvents()
                        sleep(0.01)
                    self.assertFalse(warning.called, warning.call_args)
                if finished and finished[0] is not None:
                    raise finished[0]
                self.assertEqual(finished, [None])
                with (root / "metrics.csv").open(newline="", encoding="utf-8-sig") as file:
                    rows = list(csv.DictReader(file, delimiter=";"))
                self.assertEqual([row["status"] for row in rows], ["ok", "ok", "error", "error"])
                self.assertEqual([row["cycle"] for row in rows], ["2"] * 4)
                self.assertAlmostEqual(float(rows[1]["metric_rms"]), 2 * float(rows[0]["metric_rms"]))
                self.assertEqual(rows[2]["metric_rms"], "")
                self.assertEqual([row["comparison_status"] for row in rows], ["reference", "ok", "unavailable", "unavailable"])
                self.assertAlmostEqual(float(rows[1]["comparison_rmse"]), float(rows[0]["metric_rms"]))
                self.assertEqual(rows[1]["reference_run"], runs[0].directory.name)
                self.assertEqual([row["tolerance_status"] for row in rows], ["", "Out of tolerance", "", ""])
                self.assertEqual(rows[1]["tolerance_rmse"], "")
                self.assertEqual(float(rows[1]["tolerance_max_abs"]), 0)
                with (root / "within.csv").open(newline="", encoding="utf-8-sig") as file:
                    accepted = list(csv.DictReader(file, delimiter=";"))[1]
                self.assertEqual(accepted["tolerance_status"], "Within tolerance")
                self.assertEqual(float(accepted["tolerance_rmse"]), float(accepted["comparison_rmse"]))
                self.assertEqual(float(accepted["tolerance_max_abs"]), float(accepted["comparison_max_abs"]))
                meta = json.loads((root / "metrics.lab.json").read_text(encoding="utf-8"))
                self.assertEqual(meta["bindings"], {"signal": "y", "gain": 3.0})
                self.assertEqual(meta["export_sha256"], file_digest(root / "metrics.csv"))
                self.assertEqual(meta["runs"][0]["input"]["results_sha256"], digests[runs[0].directory.name])
                self.assertEqual(meta["comparison"]["grid"], "reference_samples")
                self.assertFalse(meta["comparison"]["extrapolation"])
                self.assertEqual(meta["comparison"]["tolerances"], {"rmse": None, "max_abs": 0.0})
                self.assertEqual(meta["runs"][1]["comparison"]["tolerance_status"], "out_of_tolerance")
                self.assertIsNone(meta["runs"][2]["comparison"]["tolerance_status"])
                self.assertEqual(meta["runs"][1]["comparison"]["range"], list(region))
                for run in runs:
                    self.assertEqual(file_digest(run.directory / "results.csv"), digests[run.directory.name])

                scalar = Analysis.prepare(SavedFunction(LabFunction("peak", ("y",), "out = max(y)")), ())
                result = analyze_batch(scalar, runs[:2], trace, 2, region, False, check_cancel=lambda: None,
                                       progress=lambda *_: None)
                self.assertTrue(all(row.curve is None for row in result.rows))
                self.assertAlmostEqual(result.rows[1].scalar, 2 * result.rows[0].scalar)

                saved = BatchTemplate.load(template_path)
                self.assertEqual(saved.analysis.sources, ("y", 3.0))
                self.assertEqual(saved.analysis.functions, (dependency.function,))
                self.assertEqual((saved.cycle, saved.region, saved.limits), (2, region, ComparisonLimits(0.1, 0.5)))
                self.assertEqual(saved.reference.provenance["results_sha256"], digests[runs[0].directory.name])
                broken = json.loads(template_path.read_text(encoding="utf-8"))
                broken["reference"]["x"] = [0, 0, 1]
                damaged_path = root / "damaged.json"
                damaged_path.write_text(json.dumps(broken), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Неверный формат шаблона"):
                    BatchTemplate.load(damaged_path)
                runs[0].directory.rename(root / "Archived reference")
                library.unlink()
                fresh = Simulator(0, profile=replace(template, signal_peak_v=1.2))
                devices, _ = fresh.discover([])
                status, details, fresh_run = run_recipe(Recipe("New scope", 2, (Step("scope", "capture", {}),)),
                                                        devices, fresh, project.archive, Event(), lambda *_: None)
                self.assertEqual(status, "completed", details)

                def select_fresh(dialog):
                    position = next(i for i, run in enumerate(dialog.runs) if run.directory == fresh_run)
                    dialog.listing.setCurrentRow(position)
                    dialog.apply()
                    return dialog.result()

                def compare_template(dialog):
                    try:
                        self.assertEqual(len(dialog.result.rows), 2)
                        self.assertTrue(dialog.result.rows[0].reference_snapshot)
                        self.assertEqual(dialog.result.rows[1].run.directory, fresh_run)
                        self.assertEqual(dialog.reference.currentData(), 0)
                        self.assertEqual(dialog.limits, ComparisonLimits(0.1, 0.5))
                        self.assertEqual(dialog.table.item(1, dialog.comparison_column).text(), "Out of tolerance")
                        self.assertAlmostEqual(dialog.comparison.rows[1].metrics()["max_abs"], 0.6)
                        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(root / "from-template.csv"), "")):
                            dialog.export_metrics()
                    except Exception as error:
                        finished.append(error)
                    else:
                        finished.append(None)

                finished.clear()
                with (
                    patch.object(QFileDialog, "getOpenFileName", return_value=(str(template_path), "")),
                    patch.object(BatchSelectionDialog, "exec", new=select_fresh),
                    patch.object(BatchResultsDialog, "exec", new=compare_template),
                    patch.object(QMessageBox, "warning") as warning,
                ):
                    app.results.lab_template_requested.emit()
                    deadline = monotonic() + 15
                    while not finished and not warning.called and monotonic() < deadline:
                        self.application.processEvents()
                        sleep(0.01)
                    self.assertFalse(warning.called, warning.call_args)
                if finished and finished[0] is not None:
                    raise finished[0]
                self.assertEqual(finished, [None])
                exported = json.loads((root / "from-template.lab.json").read_text(encoding="utf-8"))
                self.assertEqual(exported["template"], "scope")
                self.assertTrue(exported["runs"][0]["input"]["reference_snapshot"])
                self.assertEqual(exported["comparison"]["tolerances"], {"rmse": 0.1, "max_abs": 0.5})
            finally:
                app.close()
                self.application.processEvents()

    def test_reference_comparison_uses_only_acquired_reference_coordinates(self):
        axes = ("Time", "Amplitude")

        def row(name, x, y, labels=axes):
            return BatchRow(Run(Path(name), name, "completed", True), curve=(np.asarray(x), np.asarray(y), *labels))

        reference = row("reference", [0, 1, 2, 3, 4, 5], [0, 2, 4, 6, 8, 10])
        shifted = row("shifted", [0.5, 2, 3.5, 4.5], [4, 7, 10, 12])
        far = row("far", [6, 7, 8], [0, 1, 2])
        duplicate = row("duplicate", [1, 1, 3], [0, 1, 2])
        other_axes = row("other_axes", [1, 2, 3], [0, 1, 2], ("Frequency", "Amplitude"))
        preset = SavedFunction(LabFunction("copy_series", ("y",), "out = y"))
        series = Series("Scope", "1", "DEMO::SCOPE", "Capture", "", *axes, True)
        batch = BatchResult(Analysis.prepare(preset, ()), series, 1, None, False,
                            (reference, shifted, far, duplicate, other_axes))
        base, deviation, no_overlap, bad_x, mismatch = compare_to_reference(batch, 0).rows
        self.assertIsNone(base)
        np.testing.assert_array_equal(deviation.x, [1, 2, 3, 4])
        np.testing.assert_allclose(deviation.delta, [3, 3, 3, 3])
        self.assertEqual(deviation.metrics(), {"points": 4, "rmse": 3, "bias": 3, "max_abs": 3})
        self.assertIn("меньше трёх", no_overlap)
        self.assertIn("возрастать", bad_x)
        self.assertIn("отличаются", mismatch)
        with self.assertRaisesRegex(ValueError, "возрастать"):
            compare_to_reference(batch, 3)

    def test_scenario_checks_template_and_archives_the_outcome(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "Lab", "Lab")
            sim = Simulator(0)
            devices, _ = sim.discover([])
            recipe = Recipe("Scope check", 1, (Step("scope", "capture", {}),), metadata=RunMetadata(sample="A"))
            state, detail, reference_dir = run_recipe(recipe, devices, sim, project.archive, Event(), lambda *_: None)
            self.assertEqual(state, "completed", detail)
            run = describe_run(reference_dir)
            series = next(series for series in index_run(reference_dir) if series.trace)
            analysis = Analysis.prepare(SavedFunction(LabFunction("signal", ("y",), "out = y")), ())
            source = archive_source(run, series, 1, None, False, lambda: None)
            x, y, xlabel, ylabel, metrics = analysis.evaluate(source)
            row = BatchRow(run, source[2], (x, y, xlabel, ylabel), metrics=metrics)
            batch = BatchResult(analysis, series, 1, None, False, (row,))
            resource = project.resources / "control.lab-template.json"
            save_batch_template(resource, batch, compare_to_reference(batch, 0), ComparisonLimits(0.01, 0.02))
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            with patch("studio.app.QSettings", return_value=settings):
                app = Studio(demo=True, initial_scan=False, project=project, ui_language="en")

            def read_report(directory):
                report_path = directory / ANALYSIS_CHECK_FILE
                snapshot = directory / ANALYSIS_TEMPLATE_FILE
                report = json.loads(report_path.read_text(encoding="utf-8"))
                self.assertEqual(report["template_sha256"], file_digest(snapshot))
                manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["assets"][ANALYSIS_CHECK_FILE]["sha256"], file_digest(report_path))
                self.assertEqual(manifest["assets"][ANALYSIS_TEMPLATE_FILE]["sha256"], file_digest(snapshot))
                journal = [json.loads(line) for line in (directory / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertEqual(journal[-2]["event"], "analysis_check")
                self.assertEqual(journal[-2]["status"], report["status"])
                self.assertEqual(journal[-1]["event"], "finish")
                return report

            try:
                app.apply_recipe(recipe)
                app.simulation = sim
                app.update_devices(devices)
                with patch.object(QFileDialog, "getOpenFileName", return_value=(str(resource), "")):
                    app.bind_lab_template()
                path = project.plans / "checked.json"
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
                    app.save_recipe()
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["analysis_template"],
                                 "project:/resources/control.lab-template.json")
                app.detach_lab_template()
                self.assertEqual(app.recipe().analysis_template, "")
                app.apply_recipe(Recipe.load(path))
                app.run_experiment()
                deadline = monotonic() + 15
                while app.busy and monotonic() < deadline:
                    self.application.processEvents()
                    sleep(0.01)
                self.assertFalse(app.busy)
                self.assertTrue(app.last_directory)
                passed_dir = Path(app.last_directory)
                report = read_report(passed_dir)
                self.assertEqual(report["status"], "within_tolerance")
                self.assertAlmostEqual(report["metrics"]["rmse"], 0.0)
                self.assertEqual(report["input"]["results_sha256"], file_digest(passed_dir / "results.csv"))
                with patch.object(app, "show_json") as show:
                    app.results.lab_check_requested.emit(describe_run(passed_dir))
                    self.assertEqual(show.call_args.args[1]["status"], "within_tolerance")

                profile = root / "outside.json"
                replace(sim.profile, signal_peak_v=sim.profile.signal_peak_v * 2).save(profile)
                failed_plan = project.plans / "checked-b.json"
                replace(Recipe.load(path), metadata=RunMetadata(sample="B")).save(failed_plan, project.root)
                output = StringIO()
                with redirect_stdout(output):
                    code = cli_main(["run", str(failed_plan), "--demo", "--sample-profile", str(profile), "--format", "events"])
                events = [json.loads(line) for line in output.getvalue().splitlines()]
                self.assertEqual((code, events[-1]["status"], events[-1]["analysis_status"]),
                                 (3, "out_of_limit", "out_of_tolerance"))
                self.assertEqual(next(event["status"] for event in events if event["event"] == "analysis_check"),
                                 "out_of_tolerance")
                failed_dir = Path(events[-1]["archive"])
                self.assertEqual(read_report(failed_dir)["status"], "out_of_tolerance")
                self.assertEqual(Path(events[-1]["analysis_check"]), failed_dir / ANALYSIS_CHECK_FILE)

                incompatible = replace(recipe, steps=(Step("owon", "measure", {"channel": 1}),),
                                       analysis_template=str(resource))
                state, _, unmatched = run_recipe(incompatible, devices, sim, project.archive, Event(), lambda *_: None)
                self.assertEqual(state, "failed")
                self.assertEqual(read_report(unmatched)["status"], "unavailable")

                resource.unlink()
                snapshot_recipe = Recipe.load(passed_dir / "recipe.json")
                self.assertEqual(Path(snapshot_recipe.analysis_template), passed_dir / ANALYSIS_TEMPLATE_FILE)
                cancel = Event()
                state, _, cancelled = run_recipe(snapshot_recipe, devices, sim, project.archive, cancel,
                                                  lambda event, _: cancel.set() if event == "directory" else None)
                self.assertEqual(state, "cancelled")
                self.assertEqual(read_report(cancelled)["status"], "skipped")

                revised = project.resources / "revised.lab-template.json"
                save_batch_template(revised, batch, compare_to_reference(batch, 0), ComparisonLimits(2, 2))
                state, _, revised_run = run_recipe(replace(recipe, analysis_template=str(revised)), devices, sim,
                                                   project.archive, Event(), lambda *_: None)
                self.assertEqual(state, "completed")
                self.assertNotEqual(read_report(revised_run)["template_sha256"], report["template_sha256"])
                broken = project.archive / "20261225-010000-damaged"
                broken.mkdir()
                (broken / "results.csv").write_bytes((reference_dir / "results.csv").read_bytes())
                (broken / ANALYSIS_CHECK_FILE).write_text("{", encoding="utf-8")
                histories = []

                def review(dialog):
                    try:
                        self.assertEqual(dialog.model.rowCount(), 6)
                        self.assertEqual(dialog.templates.count(), 3)
                        self.assertTrue(dialog.plot.isHidden())
                        digest = report["template_sha256"]
                        dialog.templates.setCurrentIndex(dialog.templates.findData(digest))
                        self.assertEqual(dialog.model.rowCount(), 4)
                        self.assertFalse(dialog.plot.isHidden())
                        self.assertEqual(dialog.model.rows[0].run.directory, passed_dir)
                        self.assertEqual(dialog.model.rows[1].run.directory, failed_dir)
                        rmse_values = dialog.rmse_curve.getOriginalDataset()[1]
                        max_values = dialog.max_curve.getOriginalDataset()[1]
                        self.assertAlmostEqual(rmse_values[0], 0)
                        self.assertGreater(rmse_values[1], 0.01)
                        self.assertGreater(max_values[1], 0.02)
                        self.assertTrue(np.isnan(rmse_values[2:]).all())
                        np.testing.assert_array_equal(dialog.rmse_limit_curve.getOriginalDataset()[1], [0.01] * 4)
                        np.testing.assert_array_equal(dialog.max_limit_curve.getOriginalDataset()[1], [0.02] * 4)
                        dialog.samples.setCurrentIndex(dialog.samples.findData("B"))
                        self.assertEqual(dialog.model.rowCount(), 1)
                        date = dialog.model.rows[0].started.date()
                        day = QDate(date.year, date.month, date.day)
                        dialog.since.setDate(day)
                        dialog.until.setDate(day)
                        dialog.period.setChecked(True)
                        dialog.only_outside.setChecked(True)
                        self.assertEqual(dialog.model.rowCount(), 1)
                        self.assertEqual(dialog.model.rows[0].run.directory, failed_dir)
                        self.assertEqual(len(dialog.rmse_curve.getOriginalDataset()[0]), 1)
                        with self.assertRaisesRegex(ValueError, "вне исходного прогона"):
                            export_check_history(passed_dir / "results.csv", dialog.model.rows, dialog.rows)
                        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(root / "history.csv"), "")):
                            dialog.export()
                        for filename, export in (("samples.xlsx", dialog.export_xlsx), ("trends.pdf", dialog.export_pdf)):
                            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(root / filename), "")):
                                export()
                        dialog.table.activated.emit(dialog.model.index(0, 1))
                        self.assertEqual(dialog.target_run, failed_dir)
                    except Exception as error:
                        histories.append(error)
                    else:
                        histories.append(None)

                with patch.object(CheckHistoryDialog, "exec", new=review):
                    app.results.lab_history_requested.emit()
                    deadline = monotonic() + 15
                    while not histories and app.busy and monotonic() < deadline:
                        self.application.processEvents()
                        sleep(0.01)
                if histories and histories[0] is not None:
                    raise histories[0]
                self.assertEqual(histories, [None])
                with (root / "history.csv").open(newline="", encoding="utf-8-sig") as file:
                    [entry] = list(csv.DictReader(file, delimiter=";"))
                stored = read_report(failed_dir)
                self.assertEqual((entry["run"], entry["status_label"]), (failed_dir.name, "Out of tolerance"))
                self.assertEqual(entry["sample"], "B")
                self.assertEqual(float(entry["rmse"]), stored["metrics"]["rmse"])
                self.assertEqual(float(entry["max_abs"]), stored["metrics"]["max_abs"])
                from openpyxl import load_workbook

                with (root / "samples.xlsx").open("rb") as stream:
                    workbook = load_workbook(stream)
                    self.assertEqual(list(workbook["By sample"].values)[1], ("B", 0, 1, 0, 0))
                    self.assertEqual(workbook["By sample"]["E2"].number_format, "0.0%")
                    exported_runs = list(workbook["Runs"].values)
                    self.assertEqual(len(exported_runs), 2)
                    self.assertEqual(exported_runs[1][1:3], (failed_dir.name, "B"))
                    self.assertIn(("Out of tolerance only", tr("Да")), list(workbook["History filters"].values))
                    workbook.close()
                pdf = (root / "trends.pdf").read_bytes()
                self.assertTrue(pdf.startswith(b"%PDF-"))
                self.assertEqual(len(re.findall(rb"/Type /Page\b", pdf)), 1)
                self.assertGreater(len(pdf), 3000)

                def wait_selected(directory):
                    deadline = monotonic() + 15
                    while monotonic() < deadline:
                        self.application.processEvents()
                        visible = app.results.visible_run
                        if not app.busy and visible and visible.directory == directory:
                            break
                        sleep(0.01)
                    self.assertFalse(app.busy)
                    self.assertTrue(app.navigation["results"].isChecked())
                    self.assertEqual(app.results.visible_run.directory, directory)

                wait_selected(failed_dir)

                def open_from_plot(dialog):
                    try:
                        dialog.templates.setCurrentIndex(dialog.templates.findData(report["template_sha256"]))
                        dialog.samples.setCurrentIndex(dialog.samples.findData("A"))
                        point = next(point for point in dialog.rmse_curve.scatter.points() if point.data() == passed_dir)
                        dialog.rmse_curve.sigPointsClicked.emit(dialog.rmse_curve, [point], None)
                        self.assertEqual(dialog.target_run, passed_dir)
                    except Exception as error:
                        histories.append(error)
                    else:
                        histories.append(None)

                with patch.object(CheckHistoryDialog, "exec", new=open_from_plot):
                    app.results.lab_history_requested.emit()
                    wait_selected(passed_dir)
                if histories[-1] is not None:
                    raise histories[-1]
                self.assertEqual(histories, [None, None])

                plans = sample_series(snapshot_recipe, [Sample("QC-1"), Sample("QC-2"), Sample("QC-1")], "Operator")
                archived_runs = app.archive_runs(str(project.archive))
                rows, storage = preview_series(plans, archived_runs, devices, app.active_stand, True, project.archive)
                self.assertEqual([(row.sample, row.repeat) for row in rows], [("QC-1", 1), ("QC-2", 1), ("QC-1", 2)])
                self.assertFalse(storage)
                self.assertTrue(all(row.estimate is not None and row.observations for row in rows))
                self.assertTrue(all(not row.problems for row in rows))
                unavailable, _ = preview_series(
                    (replace(plans[0], analysis_template=str(root / "missing.json")),),
                    (), (), app.active_stand, True, project.archive,
                )
                self.assertIsNone(unavailable[0].estimate)
                self.assertEqual(len(unavailable[0].problems), 2)
                blocked = SeriesPreviewDialog(unavailable, (), app)
                self.assertFalse(blocked.enqueue.isEnabled())
                blocked.deleteLater()

                app.apply_recipe(snapshot_recipe)
                app.sample_library.save((Sample("QC-1"), Sample("QC-2")))
                def confirm_preview(dialog):
                    self.assertTrue(dialog.enqueue.isEnabled())
                    self.assertEqual(dialog.table.rowCount(), 2)
                    self.assertEqual(dialog.table.item(0, 1).text(), "QC-1")
                    dialog.enqueue.click()
                    return dialog.result()

                with (
                    patch("studio.app.QInputDialog.getMultiLineText", return_value=("QC-1\nQC-2", True)),
                    patch("studio.app.QInputDialog.getText", return_value=("Operator", True)),
                    patch.object(SeriesPreviewDialog, "exec", new=confirm_preview),
                    patch.object(app, "open_queue"),
                    patch.object(QMessageBox, "warning") as warn,
                ):
                    app.enqueue_samples()
                    warn.assert_not_called()
                queued = [job for job in app.run_queue.jobs() if job.state == "queued"]
                self.assertEqual(len(queued), 2)
                job_ids = [job.id for job in queued]
                first_recipe, _ = app.run_queue.load(queued[0])
                _, _, series_id, _ = sample_series_marker(first_recipe.metadata.notes)
                self.assertNotIn(series_id, app.run_queue.finished_series())
                measurements = iter((Simulator(0, profile=replace(sim.profile, signal_peak_v=sim.profile.signal_peak_v * 2)),
                                     Simulator(0, profile=sim.profile)))

                def confirm(*_):
                    app.simulation = next(measurements)
                    return QMessageBox.StandardButton.Yes

                with patch.object(QMessageBox, "question", side_effect=confirm):
                    app.start_queue()
                    deadline = monotonic() + 20
                    while (app.busy or app.queue_active) and monotonic() < deadline:
                        self.application.processEvents()
                        sleep(0.01)
                self.assertFalse(app.busy or app.queue_active)
                jobs = {job.id: job for job in app.run_queue.jobs()}
                self.assertEqual([jobs[key].state for key in job_ids], ["out_of_limit", "completed"])
                folder = project.archive / "series-reports" / series_id
                manifest = json.loads((folder / "series.json").read_text(encoding="utf-8"))
                self.assertEqual([row["sample"] for row in manifest["jobs"]], ["QC-1", "QC-2"])
                self.assertEqual(manifest["reports"], ["samples.xlsx", "trends.pdf"])
                with (folder / "samples.xlsx").open("rb") as stream:
                    book = load_workbook(stream)
                    self.assertEqual(list(book["By sample"].values)[1:], [("QC-1", 0, 1, 0, 0), ("QC-2", 1, 0, 0, 1)])
                    self.assertEqual(book["Runs"].max_row, 3)
                    book.close()
                self.assertTrue((folder / "trends.pdf").read_bytes().startswith(b"%PDF-"))
                stamp = (folder / "trends.pdf").stat().st_mtime_ns
                app.finish_series_reports()
                self.assertEqual((folder / "trends.pdf").stat().st_mtime_ns, stamp)
                original_report = read_series_report(folder, series_id)
                verified = verify_series_report(project.archive, original_report)
                self.assertEqual(verified["outputs"]["samples.xlsx"]["status"], "verified")
                self.assertEqual(verified["inputs"][0]["files"]["analysis-template.json"]["status"], "verified")
                legacy = verify_series_report(project.archive, replace(original_report, inputs={}, outputs={}))
                self.assertEqual(legacy["outputs"]["trends.pdf"]["status"], "unrecorded")
                legacy_entries = report_search_entries(project.archive, replace(original_report, inputs={}), {})
                self.assertEqual(legacy_entries[0][1:3], ("Operator", original_report.inputs["1"]["template"]))
                first_run = Path(jobs[job_ids[0]].result)
                changed_path = first_run / ANALYSIS_CHECK_FILE
                changed = json.loads(changed_path.read_text(encoding="utf-8"))
                changed["metrics"]["rmse"] += 0.1
                changed_path.write_text(json.dumps(changed), encoding="utf-8")
                verified = verify_series_report(project.archive, original_report)
                self.assertEqual(verified["inputs"][0]["files"][ANALYSIS_CHECK_FILE]["status"], "changed")

                def review_series(dialog):
                    self.assertEqual(dialog.table.rowCount(), 1)
                    dialog.status.setCurrentIndex(dialog.status.findData("completed"))
                    self.assertEqual(dialog.table.rowCount(), 0)
                    dialog.status.setCurrentIndex(dialog.status.findData("out_of_limit"))
                    dialog.period.setChecked(True)
                    self.assertEqual(dialog.table.rowCount(), 1)
                    dialog.search.setText(series_id[:12].upper())
                    dialog.sample.setText("qc-1")
                    dialog.operator.setText("OPER")
                    dialog.template.setText(original_report.inputs["1"]["template_sha256"][:12])
                    self.assertEqual(dialog.table.rowCount(), 1)
                    dialog.operator.setText("unknown")
                    self.assertEqual(dialog.table.rowCount(), 0)
                    dialog.operator.setText("OPER")
                    query = dialog.query()
                    with patch("studio.series_report_dialog.QInputDialog.getText", return_value=("QC filter", True)):
                        dialog.save_current_query()
                    reopened = SeriesReportDialog(project.archive, app, query_path=project.state / "series-searches.json")
                    try:
                        reopened.saved_queries.setCurrentIndex(reopened.saved_queries.findData("QC filter"))
                        reopened.apply_saved_query()
                        self.assertEqual(reopened.query(), query)
                        self.assertEqual(reopened.table.rowCount(), 1)
                    finally:
                        reopened.deleteLater()
                    with patch("studio.series_report_dialog.QDesktopServices.openUrl", return_value=True) as opened:
                        dialog.excel.click()
                        dialog.pdf.click()
                    self.assertEqual([Path(call.args[0].toLocalFile()).name for call in opened.call_args_list],
                                     ["samples.xlsx", "trends.pdf"])
                    dialog.rebuild.click()
                    self.assertEqual(dialog.table.rowCount(), 2)
                    revision = dialog.visible[0]
                    self.assertTrue(revision.revision)
                    self.assertTrue((revision.folder / "trends.pdf").read_bytes().startswith(b"%PDF-"))
                    self.assertEqual((folder / "trends.pdf").stat().st_mtime_ns, stamp)
                    with patch.object(app, "show_json") as show:
                        dialog.verify.click()
                        self.assertEqual(show.call_args.args[1]["inputs"][0]["files"][ANALYSIS_CHECK_FILE]["status"],
                                         "verified")
                    with (
                        patch("studio.series_report_dialog.QInputDialog.getItem",
                              side_effect=lambda *args, **kwargs: (args[3][0], True)),
                        patch.object(app, "show_json") as show,
                    ):
                        dialog.compare.click()
                        changes = show.call_args.args[1]["changed_runs"]
                        self.assertEqual([item["position"] for item in changes], [1])
                        self.assertAlmostEqual(changes[0]["input"]["rmse"]["after"], changed["metrics"]["rmse"])
                    dialog.until.setDate(dialog.since.date().addDays(-1))
                    self.assertEqual(dialog.table.rowCount(), 0)
                    dialog.period.setChecked(False)
                    with patch("studio.series_report_dialog.QInputDialog.getItem",
                               side_effect=lambda *args, **kwargs: (args[3][0], True)):
                        dialog.sources.click()
                    self.assertEqual(dialog.target_run, first_run)

                with patch.object(SeriesReportDialog, "exec", new=review_series), \
                        patch.object(QMessageBox, "warning") as warn:
                    app.open_series_report_history()
                    warn.assert_not_called()
                wait_selected(first_run)
                moved = root / "Moved archive"
                shutil.copytree(project.archive, moved)
                moved_report = moved / folder.relative_to(project.archive)
                manifest_path = moved_report / "series.json"
                moved_data = json.loads(manifest_path.read_text(encoding="utf-8"))
                for entry in moved_data["jobs"]:
                    entry["result"] = str(project.archive / entry["result"])
                manifest_path.write_text(json.dumps(moved_data), encoding="utf-8")
                retained = file_digest(manifest_path)
                moved_run = moved / first_run.relative_to(project.archive)
                archive_recipe = moved_run / "recipe.json"
                raw_recipe = json.loads(archive_recipe.read_text(encoding="utf-8"))
                raw_recipe["repeat_of"] = str(passed_dir)
                archive_recipe.write_text(json.dumps(raw_recipe), encoding="utf-8")
                journal = moved_run / "journal.jsonl"
                start, _, events = journal.read_text(encoding="utf-8").partition("\n")
                journal.write_text(json.dumps({**json.loads(start), "repeat_of": str(passed_dir)}) + "\n" + events,
                                   encoding="utf-8")
                dialog = ArchiveLinkDialog(moved, app)
                dialog.former.setText(str(project.archive))
                dialog.preview()
                self.assertTrue(dialog.apply_button.isEnabled())
                self.assertFalse((moved / REGISTRY).exists())
                dialog.apply()
                self.assertEqual(file_digest(manifest_path), retained)
                moved_reference = (moved / passed_dir.relative_to(project.archive)).resolve()
                self.assertEqual(Path(Recipe.load(archive_recipe).repeat_of), moved_reference)
                self.assertEqual(linked_run(moved_run), moved_reference)
                relocated = read_series_report(moved_report, series_id)
                with patch.object(app, "show_json") as verify:
                    dialog.verify()
                    summary = verify.call_args.args[1]
                self.assertGreater(summary["verified_checksums"], 0)
                self.assertTrue(any(row["file"] == "journal.jsonl" for row in summary["checksum_problems"]))
                self.assertEqual(verify_series_report(moved, relocated)["outputs"]["trends.pdf"]["status"], "verified")
                self.assertFalse(any(row.status == "proposed" for row in preview_archive_links(moved, str(project.archive))))
                dialog.deleteLater()

                foreign = root / "Foreign archive"
                foreign.mkdir()
                target = foreign / "series-reports" / series_id
                target.mkdir(parents=True)
                fake_run = foreign / "demo" / "shot"
                fake_run.mkdir(parents=True)
                (fake_run / "results.csv").write_text("data", encoding="utf-8")
                foreign_manifest = {"jobs": [{"result": "C:/OLD ARCHIVE/demo/shot"}]}
                file = target / "series.json"
                file.write_text(json.dumps(foreign_manifest), encoding="utf-8")
                preview = preview_archive_links(foreign, "c:/old archive")
                self.assertEqual([row.status for row in preview], ["proposed"])
                file.write_text(json.dumps({"jobs": []}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "изменились"):
                    repair_archive_links(foreign, "c:/old archive", preview)
                self.assertFalse((foreign / REGISTRY).exists())
            finally:
                app.close()
                self.application.processEvents()

    def test_series_lot_and_bounded_parameters_survive_queue_and_archive(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "Lab", "Lab")
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            with patch("studio.app.QSettings", return_value=settings):
                app = Studio(demo=True, initial_scan=False, project=project, ui_language="en")
            simulator = app.simulation = Simulator(0)
            devices, _ = simulator.discover([])
            app.update_devices(devices)
            base = Recipe("Series conditions", 1, (
                Step("wait", "wait", {"seconds": 0}, bindings={"seconds": "settle"}),
                Step("scope", "measure", {}),
            ), variables=(Variable("settle", "number", 0.01, 0, 0.02),))
            primary = Lot("LOT-01", "Incoming material", "Supplier A")
            try:
                # The original library has no lot catalog.
                app.sample_library.path.write_text('{"version":1,"samples":[{"code":"A"},{"code":"B"}]}', encoding="utf-8")
                self.assertEqual(app.sample_library.load(), (Sample("A"), Sample("B")))

                def save_card(dialog):
                    dialog.code.setText(primary.code)
                    dialog.name.setText(primary.name)
                    dialog.supplier.setText(primary.supplier)
                    dialog.apply()
                    return dialog.result()

                with patch.object(LotDialog, "exec", new=save_card):
                    app.edit_lots()
                self.assertEqual(app.sample_library.load_lots(), (primary,))
                with self.assertRaises(ValueError):
                    app.sample_library.save_lot(Lot("lot-01"))

                def attach_card(dialog):
                    dialog.picker.setCurrentIndex(1)
                    dialog.lot_picker.setCurrentIndex(1)
                    dialog.apply()
                    return dialog.result()

                with patch.object(SampleDialog, "exec", new=attach_card):
                    app.select_sample()
                app.apply_recipe(base)

                def configure_series(dialog):
                    dialog.table.item(0, 2).setText("0,03")
                    with patch.object(QMessageBox, "warning") as warn:
                        dialog.apply()
                        warn.assert_called_once()
                    self.assertEqual(dialog.result(), 0)
                    dialog.table.item(0, 2).setText("0,02")
                    dialog.apply()
                    return dialog.result()

                def confirm_preview(dialog):
                    self.assertTrue(dialog.enqueue.isEnabled())
                    self.assertIn("settle = 0.02", dialog.parameters.toPlainText())
                    self.assertEqual([dialog.table.item(row, 2).text() for row in range(2)], ["LOT-01", "—"])
                    dialog.enqueue.click()
                    return dialog.result()

                with (patch("studio.app.QInputDialog.getMultiLineText", return_value=("A\nB", True)),
                      patch("studio.app.QInputDialog.getText", return_value=("Operator", True)),
                      patch.object(VariableDialog, "exec", new=configure_series),
                      patch.object(SeriesPreviewDialog, "exec", new=confirm_preview), patch.object(app, "open_queue")):
                    app.enqueue_samples()
                queued = app.run_queue.jobs()
                self.assertEqual(len(queued), 2)
                self.assertEqual(app.recipe().variables, base.variables)
                updated = replace(primary, supplier="Supplier B")
                app.sample_library.save_lot(updated, primary)
                self.assertEqual(next(sample.lot for sample in app.sample_library.load() if sample.code == "A"), updated)
                first, stand = app.run_queue.load(queued[0])
                second, _ = app.run_queue.load(queued[1])
                self.assertEqual(first.variables, second.variables)
                self.assertEqual(first.sample.lot, primary)
                self.assertIsNone(second.sample.lot)
                state, detail, directory = run_recipe(first, devices, simulator, project.archive / "demo",
                                                      Event(), lambda *_: None, stand)
                self.assertEqual(state, "completed", detail)
                archived = Recipe.load(directory / "recipe.json")
                self.assertEqual(archived.variables, (Variable("settle", "number", 0.02, 0, 0.02),))
                self.assertEqual(archived.sample.lot, primary)
                [series] = sample_run_groups((describe_run(directory),)).values()
                [row] = series["samples"]["A"]
                self.assertEqual(row["lot"]["supplier"], primary.supplier)
                self.assertEqual(row["parameters"]["settle"]["maximum"], 0.02)
                records = [json.loads(line) for line in (directory / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertEqual(next(row["args"]["seconds"] for row in records if row["event"] == "step"), 0.02)
                for override in ("settle=-0.01", "settle=0.03"):
                    response = StringIO()
                    with redirect_stdout(response):
                        code = cli_main(["validate", str(directory / "recipe.json"), "--demo", "--set", override])
                    self.assertEqual((code, json.loads(response.getvalue())["code"]), (2, "invalid_parameter"))
                params = root / "params.json"
                params.write_text('{"settle":0}', encoding="utf-8")
                response = StringIO()
                with redirect_stdout(response):
                    code = cli_main(["validate", str(directory / "recipe.json"), "--demo", "--params", str(params)])
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(response.getvalue())["overrides"]["settle"]["value"], 0)
            finally:
                app.close()
                self.application.processEvents()

    def test_queue_recovers_after_process_exit_and_runs_only_independent_jobs(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "Lab", "Lab")
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            with patch("studio.app.QSettings", return_value=settings):
                app = Studio(demo=True, initial_scan=False, project=project, ui_language="en")
            sim = app.simulation = Simulator(0)
            devices, _ = sim.discover([])
            app.update_devices(devices)
            read = Recipe("Read", 1, (Step("scope", "measure", {}),))
            capture = Recipe("Capture", 1, (Step("scope", "capture", {}),))
            stand = app.active_stand
            queue = app.run_queue
            try:
                running = queue.add(read, stand, True, project.archive)
                changing = queue.add(capture, stand, True, project.archive)
                other_mode = queue.add(read, stand, False, project.archive)
                dependent = queue.add(replace(read, repeat_of=str(root / "previous")), stand, True, project.archive)
                remaining = queue.add(read, stand, True, project.archive)
                partial = project.archive / "demo" / "partial"
                partial.mkdir(parents=True)
                # The child leaves its queue row and OS lease in the state of a hard crash.
                body = """
import os
import sys
from studio.run_queue import RunQueue

queue = RunQueue(sys.argv[1])
with queue.execution_lease():
    assert queue.claim(int(sys.argv[2]))
    queue.attach_archive(int(sys.argv[2]), sys.argv[3])
    os._exit(0)
"""
                subprocess.run([sys.executable, "-c", body, str(queue.path), str(running), str(partial)],
                               cwd=Path(__file__).resolve().parents[1], check=True, timeout=30)
                self.assertEqual(queue.jobs()[0].state, "running")
                with queue.execution_lease(), self.assertRaises(ResourceBusy):
                    queue.recover()
                app.open_queue()
                self.assertIsInstance(app.queue_dialog, QueueDialog)
                app.queue_dialog.only_recovery.setChecked(True)
                self.assertEqual([(job.id, job.state) for job in app.queue_dialog.visible], [(running, "interrupted")])
                self.assertEqual(app.queue_dialog.visible[0].result, str(partial))
                app.queue_dialog.independent_requested.emit()
                deadline = monotonic() + 15
                while (app.busy or app.queue_active) and monotonic() < deadline:
                    self.application.processEvents()
                    sleep(0.01)
                self.assertFalse(app.busy or app.queue_active)
                jobs = {job.id: job for job in queue.jobs()}
                self.assertEqual(jobs[running].state, "interrupted")
                self.assertEqual(jobs[remaining].state, "completed")
                self.assertTrue((Path(jobs[remaining].result) / "manifest.json").is_file())
                for identity, expected in ((changing, "state"), (other_mode, "mode"), (dependent, "archive")):
                    self.assertEqual(jobs[identity].state, "skipped")
                    self.assertIn(expected, jobs[identity].reason)
                self.assertEqual({job.id for job in app.queue_dialog.visible}, {running, changing, other_mode, dependent})
                recorded = queue.add(read, stand, True, project.archive)
                with queue.execution_lease():
                    self.assertTrue(queue.claim(recorded))
                    queue.attach_archive(recorded, jobs[remaining].result)
                self.assertEqual(queue.recover(), ((recorded, "completed"),))
                queue.requeue_skipped(changing)
                self.assertEqual(next(row.state for row in queue.jobs() if row.id == changing), "queued")
            finally:
                app.close()
                self.application.processEvents()

    def test_check_history_period_includes_both_dates_and_combines_filters(self):
        timezone_fixture = timezone(timedelta(hours=3))
        observations = (
            (1, 23, 59, "A", "out_of_tolerance"),
            (2, 0, 0, "A", "out_of_tolerance"),
            (2, 12, 0, "", "within_tolerance"),
            (2, 23, 59, "B", "out_of_tolerance"),
            (3, 0, 0, "A", "out_of_tolerance"),
        )
        rows = tuple(CheckHistoryRow(Run(Path(f"run-{index}"), str(index), "completed", True, sample),
                                     datetime(2026, 1, day, hour, minute, tzinfo=timezone_fixture),
                                     status, "Template", "a" * 64, 1.0, 2.0)
                     for index, (day, hour, minute, sample, status) in enumerate(observations))
        dialog = CheckHistoryDialog(rows, None)
        self.addCleanup(dialog.close)
        dialog.since.setDate(QDate(2026, 1, 2))
        dialog.until.setDate(QDate(2026, 1, 2))
        dialog.period.setChecked(True)
        self.assertEqual([row.run.title for row in dialog.model.rows], ["1", "2", "3"])
        self.assertEqual(len(dialog.max_curve.getOriginalDataset()[0]), 3)
        dialog.only_outside.setChecked(True)
        self.assertEqual([row.run.title for row in dialog.model.rows], ["1", "3"])
        dialog.samples.setCurrentIndex(dialog.samples.findData("A"))
        self.assertEqual([row.run.title for row in dialog.model.rows], ["1"])
        dialog.until.setDate(QDate(2026, 1, 1))
        self.assertFalse(dialog.export_button.isEnabled())
        self.assertTrue(dialog.plot.isHidden())
        dialog.period.setChecked(False)
        self.assertEqual([row.run.title for row in dialog.model.rows], ["0", "1", "4"])
        dialog.only_outside.setChecked(False)
        dialog.samples.setCurrentIndex(dialog.samples.findData(""))
        self.assertEqual([row.run.title for row in dialog.model.rows], ["2"])

    def test_check_history_limit_lines_markers_and_sample_pass_rates(self):
        x = datetime(2026, 1, 2, tzinfo=timezone.utc)
        observations = (
            ("A", "within_tolerance", 0.1, 0.2, 0.1, 0.2),
            ("A", "out_of_tolerance", 0.3, 0.25, 0.15, 0.3),
            ("A", "skipped", None, None, None, None),
            ("B", "out_of_tolerance", 0.05, 0.3, None, 0.2),
            ("B", "within_tolerance", 0.05, 0.1, None, 0.2),
            ("Z", "unavailable", None, None, None, None),
        )
        rows = tuple(CheckHistoryRow(Run(Path(f"run-{index}"), str(index), "completed", True, sample),
                                     x + timedelta(minutes=index), status, "Template", "a" * 64,
                                     rmse, max_abs, rmse_limit, max_limit)
                     for index, (sample, status, rmse, max_abs, rmse_limit, max_limit) in enumerate(observations))
        dialog = CheckHistoryDialog(rows, None)
        self.addCleanup(dialog.close)
        np.testing.assert_allclose(dialog.rmse_limit_curve.getOriginalDataset()[1],
                                   [0.1, 0.15, np.nan, np.nan, np.nan, np.nan], equal_nan=True)
        np.testing.assert_allclose(dialog.max_limit_curve.getOriginalDataset()[1],
                                   [0.2, 0.3, np.nan, 0.2, 0.2, np.nan], equal_nan=True)
        self.assertEqual(list(dialog.rmse_curve.opts["symbol"])[:4], ["o", "t", "o", "o"])
        self.assertEqual(list(dialog.max_curve.opts["symbol"])[:4], ["o", "o", "o", "t"])
        self.assertEqual(dialog.rmse_curve.scatter.points()[1].data(), rows[1].run.directory)

        def table_values():
            return [[dialog.sample_table.item(row, col).text() for col in range(5)]
                    for row in range(dialog.sample_table.rowCount())]

        counts = [["A", "1", "1", "1", "50.0%"], ["B", "1", "1", "0", "50.0%"], ["Z", "0", "0", "1", "—"]]
        self.assertEqual(table_values(), counts)
        dialog.only_outside.setChecked(True)
        self.assertEqual(dialog.model.rows, (rows[1], rows[3]))
        self.assertEqual(table_values(), counts)
        dialog.samples.setCurrentIndex(dialog.samples.findData("B"))
        self.assertEqual(table_values(), [counts[1]])
        self.assertEqual(list(dialog.max_limit_curve.getOriginalDataset()[1]), [0.2, 0.2])

    def test_comparison_limits_are_inclusive_and_can_be_set_independently(self):
        metrics = {"rmse": 0.25, "max_abs": 0.5}
        self.assertIsNone(ComparisonLimits().verdict(metrics))
        self.assertIsNone(ComparisonLimits(rmse=0).verdict({}))
        self.assertEqual(ComparisonLimits.from_text("0,25", "5e-1").verdict(metrics), "within_tolerance")
        self.assertEqual(ComparisonLimits.from_text("0.24", "").verdict(metrics), "out_of_tolerance")
        self.assertEqual(ComparisonLimits.from_text("", "0.499").verdict(metrics), "out_of_tolerance")
        for invalid in ("-1", "nan", "inf", "1e1000", "bad"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                ComparisonLimits.from_text(invalid, "")
