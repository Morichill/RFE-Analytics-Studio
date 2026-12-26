from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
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
from studio.lab_analysis import Analysis, BatchResult, BatchRow, ComparisonLimits, SavedFunction, archive_source, compare_to_reference
from studio.lab_history import CheckHistoryRow, load_check_history
from studio.lab_math import LabFunction
from studio.lab_templates import save_batch_template
from studio.lot_quality import BASELINE, SHIFT, lot_quality
from studio.lot_quality_dialog import LotQualityDialog
from studio.projects import prepare_project
from studio.results import Run, describe_run, discover_runs, index_run
from studio.samples import Lot, Sample
from studio.simulator import Simulator


class LotQualityTests(unittest.TestCase):
    def test_control_limits_shift_gaps_and_comparable_groups(self):
        readings = [0.9, 1.1] * (BASELINE // 2) + [1.2] * (SHIFT - 1) + [None] + [1.2] * (SHIFT + 1) + [2.0]
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        rows = tuple(CheckHistoryRow(Run(Path(f"run-{index:02}"), "Check", "completed", True),
                                     start + timedelta(minutes=index), "unavailable" if value is None else "within_tolerance",
                                     "Control", "a" * 64, value, value, rmse_limit=5, max_abs_limit=5,
                                     lot="L-01", stand_id="bench", stand_name="Bench")
                     for index, value in enumerate(readings))
        [summary] = lot_quality(reversed(rows))
        chart = summary.charts["rmse"]
        lower, center, upper = chart.limits
        self.assertAlmostEqual(center, 1)
        self.assertAlmostEqual(upper - center, 3 * 0.2 / 1.128)
        self.assertAlmostEqual(center - lower, upper - center)
        self.assertEqual(sum(point.baseline for point in chart.points), BASELINE)
        self.assertEqual([(point.row.run.directory, point.signals) for point in chart.points if point.signals],
                         [(rows[-3].run.directory, ("shift",)), (rows[-1].run.directory, ("outside",))])
        self.assertEqual(summary.pass_rate, 1)
        self.assertEqual(summary.counts["unavailable"], 1)

        latest = rows[-1]
        extra = (replace(latest, lot="L-02"), replace(latest, digest="b" * 64),
                 replace(latest, stand_id="other"), replace(latest, run=replace(latest.run, demo=False)),
                 replace(latest, lot=""))
        summaries = lot_quality((*rows, *extra))
        self.assertEqual(len(summaries), 6)
        self.assertEqual(sum(bool(item.alerts) for item in summaries), 1)
        self.assertEqual(next(item.charts for item in summaries if not item.lot), {})

    def test_simulator_archives_cards_and_notifies_operator_inside_tolerance(self):
        application = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "Lab", "Lab")
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            with patch("studio.app.QSettings", return_value=settings):
                app = Studio(demo=True, initial_scan=False, project=project, ui_language="en")
            sim = app.simulation = Simulator(0)
            devices, _ = sim.discover([])
            app.update_devices(devices)
            lot = Lot("LOT-01", "Incoming material")
            recipe = Recipe("Quality check", 1, (Step("scope", "capture", {}),), sample=Sample("S-01", lot=lot))
            output = project.archive / "demo"
            args = devices, sim, output, Event(), lambda *_: None, app.active_stand
            try:
                status, detail, reference = run_recipe(recipe, *args)
                self.assertEqual(status, "completed", detail)
                run = describe_run(reference)
                series = next(item for item in index_run(reference) if item.trace)
                analysis = Analysis.prepare(SavedFunction(LabFunction("signal", ("y",), "out = y")), ())
                source = archive_source(run, series, 1, None, False, lambda: None)
                x, y, xlabel, ylabel, metrics = analysis.evaluate(source)
                batch = BatchResult(analysis, series, 1, None, False,
                                    (BatchRow(run, source[2], (x, y, xlabel, ylabel), metrics=metrics),))
                template = project.resources / "control.lab-template.json"
                save_batch_template(template, batch, compare_to_reference(batch, 0), ComparisonLimits(100, 100))
                recipe = replace(recipe, analysis_template=str(template))

                def baseline_run(_):
                    return run_recipe(recipe, *args)

                with ThreadPoolExecutor(max_workers=2) as pool:
                    for status, detail, _ in pool.map(baseline_run, range(BASELINE)):
                        self.assertEqual(status, "completed", detail)

                app.simulation = Simulator(0, profile=replace(sim.profile, signal_peak_v=sim.profile.signal_peak_v * 2))
                app.launch_recipe(recipe, project.archive, app.active_stand)
                deadline = monotonic() + 30
                while app.busy and monotonic() < deadline:
                    application.processEvents()
                    sleep(0.01)
                self.assertFalse(app.busy)
                target = Path(app.last_directory).resolve()
                self.assertTrue(app.drift_notice.isVisibleTo(app))
                self.assertIn("Drift alert · LOT-01", app.log.toPlainText())

                [summary] = lot_quality(load_check_history(discover_runs(project.archive)))
                self.assertEqual(summary.lot, lot.code)
                self.assertEqual(summary.counts["within_tolerance"], BASELINE + 1)
                self.assertEqual({field for field, _ in summary.alerts}, {"rmse", "max_abs"})
                dialog = LotQualityDialog((summary,), app)
                self.assertEqual(dialog.lots.item(0, 7).text(), "100.0%")
                self.assertEqual(dialog.alerts.rowCount(), 2)
                self.assertEqual(len(dialog.curve.getData()[0]), BASELINE + 1)
                dialog.metric.setCurrentIndex(1)
                self.assertTrue(all(line.isVisible() for line in dialog.lines))
                dialog.open_alert(0)
                self.assertEqual(dialog.target_run, target)
                dialog.deleteLater()
            finally:
                app.close()
                application.processEvents()
