import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import sleep
import unittest
from unittest.mock import patch

from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication

from studio.app import Studio
from studio.experiment import MAX_RECIPE_STEPS, Recipe, Step, run_recipe
from studio.model import Cancelled
from studio.performance import RecordingRead, Timings, read_recording_parts
from studio.plot_cache import PlotCache
from studio.projects import prepare_project
from studio.recording import RecordingPlan, run_recording
from studio.results import read_series
from studio.simulator import Simulator
from studio.stands import Stand
from studio.telemetry import TelemetrySettings
from studio.trace_windows import window_rows


def wait_until(predicate):
    for _ in range(2000):
        QApplication.processEvents()
        if predicate():
            return
        sleep(0.01)
    raise AssertionError("Desktop did not finish the operation")


class PerformanceWorkflows(unittest.TestCase):
    def desktop(self, root):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        project = prepare_project(root / "bench", "Performance test")
        with patch("studio.app.QSettings", return_value=QSettings(str(root / "settings.ini"),
                                                                  QSettings.Format.IniFormat)):
            window = Studio(demo=True, initial_scan=False, project=project, ui_language="en")
        return app, window

    def test_long_desktop_recipe_moves_a_block_and_keeps_real_step_numbers(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            row = Step("wait", "wait", {"seconds": 0})
            plan = Recipe("Long recipe", 1, (row,) * MAX_RECIPE_STEPS,
                          cycle_table=({f"{MAX_RECIPE_STEPS}.seconds": 0.001},))
            path = root / "long.json"
            plan.save(path)
            app, window = self.desktop(root)
            try:
                window.show()
                with patch("studio.app.QFileDialog.getOpenFileName", return_value=(str(path), "")):
                    window.load_long_recipe()
                wait_until(lambda: not window.busy and len(window.steps) == MAX_RECIPE_STEPS)
                model = window.table.model()
                original = tuple(step.id for step in window.steps)
                self.assertEqual(model.headerData(MAX_RECIPE_STEPS - 1, Qt.Orientation.Vertical,
                                                  Qt.ItemDataRole.DisplayRole), MAX_RECIPE_STEPS)
                changes = QSignalSpy(model.dataChanged)
                window.active_cycle = None
                window.mark_cycle(1)
                self.assertEqual(changes.count(), 1)
                self.assertFalse(model.states)
                window.select_steps(range(MAX_RECIPE_STEPS - 3, MAX_RECIPE_STEPS))
                window.reorder_block(MAX_RECIPE_STEPS - 3, MAX_RECIPE_STEPS, 2)
                self.assertEqual(tuple(step.id for step in window.steps[2:5]), original[-3:])
                self.assertEqual(window.selected_steps(), (2, 3, 4))
                self.assertEqual(window.cycle_table, ({"5.seconds": 0.001},))
                window.undo_steps()
                self.assertEqual(tuple(step.id for step in window.steps), original)
                self.assertLessEqual(model.text.cache_info().currsize, 256)
            finally:
                window.close()
                wait_until(lambda: not window.busy)
                app.processEvents()

    def test_large_simulator_trace_keeps_extrema_and_only_renders_latest_zoom(self):
        with TemporaryDirectory() as work:
            app, window = self.desktop(Path(work))
            try:
                window.show()
                simulator = Simulator(0)
                devices, _ = simulator.discover(())
                plan = Recipe("Deep scope memory", 1, (
                    Step("rigol", "memory", {"point_count": 65_536, "block_points": 4096}),
                ), telemetry=TelemetrySettings(profile_every=4))
                state, _, location = run_recipe(plan, devices, simulator, window.archive_path / "demo",
                                                Event(), lambda *_: None)
                self.assertEqual(state, "completed")
                report = json.loads((location / "performance.json").read_text(encoding="utf-8"))
                self.assertEqual(report["sample_every"], 4)
                exchange = report["components"]["exchange"]
                self.assertEqual((exchange["total"], exchange["measured"]), (16, 4))
                self.assertLessEqual(exchange["median_ms"], exchange["p99_ms"])
                window.open_archive_folder(location)
                results = window.results
                wait_until(lambda: not window.busy)
                self.assertTrue(results.active_index, (window.status.text(), results.summary.text(),
                                                       results.run.count(), str(location)))
                trace = next(row for row in results.active_index if row.trace)
                results.series.setCurrentIndex(results.series.findData(trace))
                wait_until(lambda: results.has_plot and not results.plot_pending)
                overview = results.last_baseline
                self.assertEqual(overview.numeric, 65_536)
                self.assertLessEqual(len(overview.x), results.detail.currentData())
                self.assertEqual((min(overview.y), max(overview.y)), (overview.minimum, overview.maximum))
                self.assertEqual(overview.x[0], 0)
                latest = (0.521, 0.522)
                with patch("studio.results.window_rows", wraps=window_rows) as indexed:
                    plot = results.plot.getViewBox()
                    plot.setXRange(0.1, 0.2, padding=0)
                    results.schedule_zoom([True, False])
                    results.zoom_series()
                    plot.setXRange(*latest, padding=0)
                    results.schedule_zoom([True, False])
                    wait_until(lambda: not results.plot_pending and results.rendered_region == latest)
                    self.assertTrue(indexed.called)
                exact = read_series(location, trace, 1, region=latest, exact_limit=1000)
                self.assertEqual(results.last_baseline.x, exact.x)
                self.assertEqual(results.last_baseline.y, exact.y)
                self.assertEqual(tuple(results.plot.getViewBox().viewRange()[0]), latest)
                run = results.visible_run
                results.show_layers(run, trace, [(run.title, overview)])
                self.assertIs(results.last_baseline, overview)
                self.assertFalse(results.zoom_enabled)
            finally:
                window.close()
                wait_until(lambda: not window.busy)
                app.processEvents()

    def test_recording_parts_stream_totals_and_detect_late_change(self):
        with TemporaryDirectory() as work:
            sim = Simulator(0)
            devices, _ = sim.discover(())
            plan = RecordingPlan(interval_s=0.05, count=8, rotate_mib=0.001)
            recipe = Recipe("Stream", 1, (Step("owon", "measure", {"channel": 1}),))
            state, _, path = run_recording(recipe, plan, devices, sim, work, Event(), lambda *_: None,
                                          Stand("test", "Test bench"))
            self.assertEqual(state, "completed")
            updates = []
            result = read_recording_parts(path, 2, 7, options=RecordingRead(4, 5),
                                          partial=lambda *event: updates.append(event))
            self.assertEqual(result["records"], 6)
            self.assertEqual(updates[-1][2], 6)
            self.assertGreater(len(updates), 1)
            self.assertEqual(sorted(row["part"] for row in result["parts"]),
                             [row["part"] for row in result["parts"]])

            def on_partial(done, total, *_):
                if done == total:
                    changed = path / result["parts"][0]["part"]
                    changed.write_bytes(changed.read_bytes() + b"\n")

            with self.assertRaisesRegex(ValueError, "файл изменился"):
                read_recording_parts(path, 2, 7, partial=on_partial)
            def cancel():
                raise Cancelled

            with self.assertRaises(Cancelled):
                read_recording_parts(path, check_cancel=cancel)

    def test_memory_budget_and_profiling_sampling_limits(self):
        cache = PlotCache(budget=10)
        cache.put("a", "first", 6)
        cache.put("b", "second", 4)
        self.assertEqual(cache.get("a"), "first")
        cache.put("c", "third", 4)
        cache.put("d", "oversize", 11)
        self.assertIsNone(cache.get("b"))
        self.assertEqual((cache.report()["used_bytes"], cache.report()["evicted"], cache.report()["oversize"]),
                         (10, 1, 1))
        timings = Timings(cap=3, sample_every=2)
        for seconds in range(1, 10):
            timings.add("exchange", seconds / 1000)
        row = timings.summary()["exchange"]
        self.assertEqual((row["total"], row["measured"], row["window"]), (9, 5, 3))
        self.assertEqual((row["median_ms"], row["p95_ms"], row["p99_ms"]), (7, 9, 9))
        timings = Timings(sample_every=0)
        timings.add("exchange", 1)
        self.assertEqual(timings.report()["components"], {})
