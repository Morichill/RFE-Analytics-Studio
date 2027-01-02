import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget

from studio.__main__ import main
from studio.epitaxy import ScanInput, simulated_superlattice, simulated_xrr
from studio.epitaxy_refinement import LayerVariable
from studio.localization import language, set_language
from studio.structure_batch import export_batch_xlsx, run_batch
from studio.structure_batch_dialog import StructureBatchDialog
from studio.structure_compare import (Comparison, Tolerance, load_comparison_template, parameter_key,
                                      save_comparison_template)
from studio.projects import load_project, prepare_project
from studio.structure_check_history import HISTORY_FOLDER, load_check_history, record_batch_checks
from studio.structure_check_history_dialog import StructureCheckHistoryDialog
from studio.structure_series import StructureSeries, save_series


class StructureBatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scan, phases, geometry, model = simulated_superlattice()
        scan = replace(scan, angle=scan.angle[::4], intensity=scan.intensity[::4])
        cls.series = StructureSeries(
            phases=tuple(phases), geometry=geometry, model=model,
            scans=(ScanInput("=1+1", scan, geometry.incidence_deg),), xrr=(simulated_xrr(),),
            variables=(LayerVariable(1, "strain_pct", 1.4, 2.2),),
            wavelength=scan.wavelength, wavelength2=scan.doublet.alpha2, ratio=scan.doublet.ratio,
            fwhm=.045, eta=.15, zero=0., limits=(52., 59.), poisson=True,
            substrate_formula=None, anomalous=True, curves=())
        cls.reference = cls.series.refine()

    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.good = self.root / "SiGe.rfefit"
        self.bad = self.root / "broken.rfefit"
        self.bad.write_text("invalid", encoding="utf-8")
        self.addCleanup(set_language, language())
        set_language("en")

    def test_batch_continues_and_distinguishes_fixed_and_unreadable_inputs(self):
        report = self.reference.refinement
        good = replace(self.series, solution=(report.estimates[0].value,), rwp=report.final_rwp)
        save_series(self.good, good)
        fixed = self.root / "fixed.rfefit"
        fixed_series = replace(self.series, variables=())
        save_series(fixed, fixed_series)
        short = self.root / "short.rfefit"
        save_series(short, replace(self.series, limits=(52., 52.1)))
        queue = (self.bad, self.good, short, fixed)
        rows = run_batch(queue, use_saved=True)
        self.assertEqual([r.status for r in rows], ["invalid", "completed", "failed", "fixed"])
        self.assertEqual([r.path for r in rows], list(map(str, queue)))
        row = rows[1]
        self.assertEqual(row.start, "saved")
        self.assertEqual(row.saved_rwp, report.final_rwp)
        self.assertAlmostEqual(row.rwp, report.final_rwp)
        self.assertNotEqual(row.rwp, row.primary_rwp)
        p, = row.parameters
        e, = report.estimates
        self.assertEqual((p.target, p.parameter, p.unit), (2, "strain_pct", "%"))
        self.assertAlmostEqual(p.value, e.value)
        self.assertAlmostEqual(p.sigma, e.stderr)
        self.assertEqual(rows[3].start, "original")
        self.assertEqual(rows[3].parameters, ())
        self.assertIsNone(rows[3].initial_rwp)
        self.assertAlmostEqual(rows[3].rwp, fixed_series.refine().joint_rwp)
        self.assertNotEqual(rows[3].rwp, rows[3].primary_rwp)

    def test_cancelled_and_unstarted_series_are_distinct(self):
        save_series(self.good, self.series)
        event = Event()

        def progress(index, total, path, calls, rwp):
            if calls == 1:
                event.set()

        result = run_batch((self.good, self.bad), cancel=event, progress=progress)
        self.assertEqual([r.status for r in result], ["cancelled", "not_run"])
        self.assertIsNone(result[0].rwp)

    def test_reference_comparison_within_outside_and_missing(self):
        save_series(self.good, self.series)
        changed = self.root / "different.rfefit"
        save_series(changed, replace(self.series, variables=(LayerVariable(1, "strain_pct", 1.4, 1.79),),
                                     geometry=replace(self.series.geometry, layers=(
                                         self.series.geometry.layers[0], replace(self.series.geometry.layers[1], strain_pct=1.77)))))
        results = run_batch((self.good, self.good, changed, self.bad))
        key = parameter_key(results[0].parameters[0])
        config = Comparison(0, (Tolerance(None, .00001), Tolerance(key, .001)))
        statuses, checks = config.evaluate(results)
        self.assertEqual(statuses, ("reference", "within", "outside", "unavailable"))
        self.assertEqual(checks[0][9:12], (results[0].rwp*100, 0., .00001))
        self.assertAlmostEqual(checks[3][10], results[2].parameters[0].value-results[0].parameters[0].value)
        different_phase = replace(results[1], parameters=(replace(results[1].parameters[0], phase="Different"),))
        self.assertEqual(config.evaluate((results[0], different_phase))[0], ("reference", "unavailable"))
        with self.assertRaises(ValueError):
            Tolerance(key, float("nan"))

        # Candidates may be in a new order and the original .rfefit is not needed.
        path = self.root / "template.rfecompare"
        template = config.snapshot(results)
        save_comparison_template(path, template)
        self.good.unlink()
        restored = load_comparison_template(path)
        self.assertEqual(restored, template)
        statuses, rows = restored.evaluate((results[2], results[1], results[3]))
        self.assertEqual(statuses, ("outside", "within", "unavailable"))
        self.assertEqual(rows[0][-1], str(self.good))
        invalid = json.loads(path.read_text(encoding="utf-8"))
        for edit in ({"version": 2}, {"values": []}, {"limits": invalid["limits"] * 2}):
            path.write_text(json.dumps({**invalid, **edit}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_comparison_template(path)

    def test_excel_cells_and_partial_cli_results(self):
        from openpyxl import load_workbook

        save_series(self.good, self.series)
        xlsx = self.root / "report.xlsx"
        args = ["fit-series-batch", str(self.bad), str(self.good), "--xlsx", str(xlsx)]
        stream = StringIO()
        with redirect_stdout(stream), patch("studio.cli.Instruments", side_effect=AssertionError):
            self.assertEqual(main(args), 1)
        result = json.loads(stream.getvalue())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["xlsx"], str(xlsx.resolve()))
        self.assertEqual([r["status"] for r in result["entries"]], ["invalid", "completed"])
        workbook = load_workbook(xlsx)
        self.addCleanup(workbook.close)
        summary, parameters = workbook.worksheets
        self.assertEqual((summary.max_row, parameters.max_row), (3, 2))
        self.assertEqual(summary["C3"].value, "=1+1")
        self.assertEqual(summary["C3"].data_type, "s")
        self.assertEqual(summary["I3"].data_type, "n")
        self.assertIn("%", summary["I3"].number_format)
        self.assertIsNone(summary["I2"].value)
        parameter = result["entries"][1]["parameters"][0]
        self.assertEqual(parameters["A2"].value, 2)
        self.assertAlmostEqual(parameters["L2"].value, parameter["sigma"])
        self.assertIsNone(parameters["N2"].value)
        self.assertEqual(parameters["L2"].data_type, "n")
        self.assertEqual(parameters.freeze_panes, "C2")
        self.assertEqual(parameters.auto_filter.ref, parameters.dimensions)
        # A failed export must retain the previous workbook.
        previous = xlsx.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError("cannot replace")), self.assertRaises(OSError):
            export_batch_xlsx(xlsx, run_batch((self.bad,)))
        self.assertEqual(xlsx.read_bytes(), previous)
        self.assertEqual(list(self.root.glob("*.xlsx")), [xlsx])

    def test_cli_template_statuses_workbook_and_exit_codes(self):
        from openpyxl import load_workbook

        save_series(self.good, self.series)
        changed = self.root / "different.rfefit"
        v = replace(self.series.variables[0], upper=1.79)
        geometry = replace(self.series.geometry, layers=(
            self.series.geometry.layers[0], replace(self.series.geometry.layers[1], strain_pct=1.77)))
        save_series(changed, replace(self.series, geometry=geometry, variables=(v,)))
        fixed = self.root / "fixed.rfefit"
        save_series(fixed, replace(self.series, variables=()))
        ref, = run_batch([self.good])
        key = parameter_key(ref.parameters[0])
        template = self.root / "test.rfecompare"
        save_comparison_template(template, Comparison(0, (Tolerance(None, 100.), Tolerance(key, .001))).snapshot((ref,)))

        def invoke(*args):
            output = StringIO()
            with redirect_stdout(output):
                code = main(["fit-series-batch", "--template", str(template), *map(str, args)])
            records = [json.loads(row) for row in output.getvalue().splitlines()]
            self.assertEqual(records[-1]["exit_code"], code)
            return code, records[-1]

        code, result = invoke(self.good)
        self.assertEqual(code, 0)
        self.assertEqual(result["entries"][0]["tolerance_status"], "within")
        xlsx = self.root / "tolerances.xlsx"
        code, result = invoke(self.good, changed, "--xlsx", xlsx, "--format", "events")
        self.assertEqual((code, result["status"], result["code"]), (3, "out_of_limit", "tolerance_exceeded"))
        row = result["entries"][1]
        self.assertEqual(row["tolerance_status"], "outside")
        rwp, strain = row["tolerance_checks"]
        self.assertEqual((rwp["parameter"], rwp["unit"], rwp["status"]), ("rwp", "pp", "within"))
        self.assertAlmostEqual(rwp["value"], row["rwp"] * 100)
        self.assertEqual((strain["target"], strain["parameter"], strain["status"]), (2, "strain_pct", "outside"))
        self.assertLess(strain["deviation"], -.001)
        self.assertEqual(result["comparison"]["reference_source"], str(self.good))
        book = load_workbook(xlsx, read_only=True)
        try:
            self.assertEqual(book.worksheets[0]["N3"].value, "Out of tolerance")
            self.assertAlmostEqual(book.worksheets[2]["K5"].value, strain["deviation"])
        finally:
            book.close()
        code, result = invoke(fixed)
        self.assertEqual(code, 1)
        self.assertEqual(result["entries"][0]["tolerance_status"], "unavailable")
        self.assertEqual(result["diagnostics"][0]["code"], "tolerance_unavailable")
        self.assertEqual(invoke(changed, self.bad)[0], 1)
        template.write_text("invalid", encoding="utf-8")
        with patch("studio.structure_batch.run_batch", side_effect=AssertionError):
            code, result = invoke(self.good)
        self.assertEqual((code, result["code"]), (2, "invalid_comparison_template"))

    def test_project_history_reopens_and_filters_simulated_batches(self):
        project = prepare_project(self.root / "project", "Checks")
        save_series(self.good, self.series)
        variant = self.root / "limited.rfefit"
        geometry = replace(self.series.geometry, layers=(
            self.series.geometry.layers[0], replace(self.series.geometry.layers[1], strain_pct=1.77)))
        save_series(variant, replace(self.series, geometry=geometry,
                                     variables=(replace(self.series.variables[0], upper=1.79),)))
        ref, = run_batch([self.good])
        key = parameter_key(ref.parameters[0])
        template = self.root / "control.rfecompare"
        snapshot = Comparison(0, (Tolerance(None, .0001), Tolerance(key, .001))).snapshot((ref,))
        save_comparison_template(template, snapshot)
        output = StringIO()
        with redirect_stdout(output):
            code = main(["fit-series-batch", str(self.good), str(variant), "--template", str(template),
                         "--project", str(project.root)])
        self.assertEqual(code, 3)
        self.assertTrue(Path(json.loads(output.getvalue())["history_record"]).is_file())
        changed = replace(snapshot, limits=(Tolerance(None, 100.),))
        record_batch_checks(project.archive, changed, template.name, (ref,))
        reopened = load_project(project.root)
        (reopened.archive / HISTORY_FOLDER / "damaged.json").write_text("{", encoding="utf-8")
        records, unreadable = load_check_history(reopened.archive)
        self.assertEqual((len(records), unreadable), (2, 1))
        self.assertNotEqual(records[0].template_id, records[1].template_id)
        self.assertEqual([row.status for row in records[0].series], ["within", "outside"])
        from studio.archive_backup import BackupPlan, create_backup, restore_project

        backup = create_backup(reopened.archive, BackupPlan(self.root / "backup", project=reopened.root))
        recovered = self.root / "recovered"
        restore_project(backup, recovered)
        self.assertEqual(load_check_history(load_project(recovered).archive), (records, unreadable))
        self.good.unlink()
        template.unlink()
        app = QApplication.instance() or QApplication([])
        parent = QWidget()
        parent.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(parent.pool.shutdown)
        self.addCleanup(parent.close)
        dialog = StructureCheckHistoryDialog(parent, reopened.archive)
        self.addCleanup(dialog.close)
        until = monotonic() + 30
        while dialog.timer.isActive() and monotonic() < until:
            app.processEvents()
            sleep(.01)
        self.assertFalse(dialog.timer.isActive())
        dialog.templates.setCurrentIndex(dialog.templates.findData(records[0].template_id))
        self.assertEqual(dialog.metrics.count(), 2)
        self.assertIn("Rwp", dialog.metrics.currentText())
        self.assertEqual(dialog.grid.rowCount(), 2)
        dialog.outside.click()
        self.assertEqual(dialog.grid.rowCount(), 1)
        self.assertEqual(dialog.grid.item(0, 0).text(), "2")
        expected = records[0].series[1].checks
        self.assertAlmostEqual(float(dialog.grid.item(0, 8).text()), expected[0].deviation, places=7)
        dialog.metrics.setCurrentIndex(1)
        self.assertAlmostEqual(float(dialog.grid.item(0, 8).text()), expected[1].deviation, places=7)

    def test_dialog_queue_comparison_and_export(self):
        from openpyxl import load_workbook

        app = QApplication.instance() or QApplication([])
        save_series(self.good, self.series)
        fixed = self.root / "fixed.rfefit"
        save_series(fixed, replace(self.series, variables=()))
        parent = QWidget()
        parent.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(parent.pool.shutdown)
        self.addCleanup(parent.close)
        dialog = StructureBatchDialog(parent, history_archive=self.root / "archive")
        self.addCleanup(dialog.close)
        dialog.show()

        def wait():
            until = monotonic() + 60
            while dialog.timer.isActive() and monotonic() < until:
                app.processEvents()
                sleep(.01)
            self.assertFalse(dialog.timer.isActive(), dialog.status.text())

        with patch("studio.structure_batch_dialog.QFileDialog.getOpenFileNames",
                   return_value=([str(self.good), str(fixed), str(self.bad), str(self.good)], "")):
            dialog.add_files.click()
        self.assertEqual(dialog.summary.rowCount(), 3)
        dialog.calculate.click()
        wait()
        self.assertEqual([r.status for r in dialog.results], ["completed", "fixed", "invalid"])
        self.assertEqual(dialog.details.rowCount(), 1)
        self.assertEqual(dialog.summary.item(0, 1).text(), self.good.name)
        self.assertEqual(dialog.summary.item(0, 1).toolTip(), str(self.good.resolve()))
        self.assertTrue(dialog.summary.item(2, 2).toolTip())
        self.assertAlmostEqual(float(dialog.details.item(0, 5).text()), self.reference.refinement.estimates[0].value, places=7)
        dialog.summary.setCurrentCell(1, 0)
        dialog.selected.click()
        self.assertEqual(dialog.details.rowCount(), 0)
        def set_limits(window):
            window.inputs[None].setText("0,1")
            key = next(key for key in window.inputs if key is not None)
            window.inputs[key].setText("-1")
            window.apply.click()
            self.assertTrue(window.status.text())
            window.inputs[key].setText("0.001")
            window.apply.click()
            return window.result()

        with patch("studio.structure_batch_dialog.ToleranceDialog.exec", set_limits):
            dialog.configure.click()
        self.assertTrue(dialog.tabs.isTabVisible(2))
        self.assertEqual(dialog.checks.rowCount(), 4)
        self.assertEqual(dialog.comparison.limits[0].maximum, .1)
        target = self.root / "from-dialog.xlsx"
        with patch("studio.structure_batch_dialog.QFileDialog.getSaveFileName", return_value=(str(target), "")):
            dialog.export.click()
        wait()
        workbook = load_workbook(target, read_only=True)
        self.addCleanup(workbook.close)
        self.assertEqual(workbook.worksheets[0].max_row, 4)
        self.assertEqual(workbook.worksheets[1].max_row, 2)
        self.assertEqual(workbook.worksheets[2].max_row, 5)
        check = workbook.worksheets[2]
        self.assertEqual(check["L2"].value, .1)
        self.assertEqual(check["L2"].data_type, "n")
        self.assertIsNone(check["J3"].value)

        template = self.root / "comparison.rfecompare"
        with patch("studio.structure_batch_dialog.QFileDialog.getSaveFileName", return_value=(str(template), "")):
            dialog.write_template.click()
        self.assertTrue(template.exists())
        dialog.clear.click()
        self.assertIsNone(dialog.comparison)
        with patch("studio.structure_batch_dialog.QFileDialog.getOpenFileName", return_value=(str(template), "")):
            dialog.open_template.click()
        self.assertTrue(dialog.configure.isEnabled())
        dialog.reset_files()
        self.assertIsNotNone(dialog.comparison)
        with patch("studio.structure_batch_dialog.QFileDialog.getOpenFileNames",
                   return_value=([str(self.good), str(fixed)], "")):
            dialog.add_files.click()
        dialog.calculate.click()
        wait()
        self.assertEqual(dialog.comparison.evaluate(dialog.results)[0], ("within", "unavailable"))
        history, missing = load_check_history(self.root / "archive")
        self.assertEqual((len(history), missing), (1, 0))
        self.assertEqual(history[0].template_name, template.name)
        self.assertFalse(dialog.record.isEnabled())
        self.assertEqual(dialog.checks.rowCount(), 4)
        with patch("studio.structure_batch_dialog.ToleranceDialog.exec", set_limits):
            dialog.configure.click()
        self.assertEqual(dialog.comparison.source, str(self.good.resolve()))
        target = self.root / "new-batch.xlsx"
        with patch("studio.structure_batch_dialog.QFileDialog.getSaveFileName", return_value=(str(target), "")):
            dialog.export.click()
        wait()
        exported = load_workbook(target, read_only=True)
        try:
            self.assertEqual(exported.worksheets[0]["N2"].value, "Within tolerance")
            self.assertEqual(exported.worksheets[2]["M2"].value, str(self.good.resolve()))
        finally:
            exported.close()
