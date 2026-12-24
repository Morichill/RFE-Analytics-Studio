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
from studio.experiment import Recipe, Step, run_recipe, step_results
from studio.flow import Monitor, Threshold
from studio.flow_dialog import ReactionDialog
from studio.instruments import rigol_auto_setup
from studio.model import Cancelled, Result
from studio.projects import prepare_project
from studio.simulator import Simulator


class WaitingModeTests(unittest.TestCase):
    def test_waits_for_window_after_drift_and_round_trips_recipe(self):
        wait = Monitor(Threshold("U", "<=", 0.05, "В"), interval=0.05, timeout=1, confirmations=3, mode="stable")
        step = Step("owon", "measure", {"channel": 1}, monitor=wait)
        with TemporaryDirectory() as work:
            path = Path(work) / "recipe.json"
            Recipe("Ждущий режим", 1, (step,)).save(path)
            step = Recipe.load(path).steps[0]
        self.assertEqual(step.monitor, wait)
        inputs = iter((1.0, 1.04, 1.08, 1.07, 1.09))
        events = []
        readings = list(step_results(step, lambda: [Result({"U": next(inputs)}, {"U": "В"})], Event(),
                                     lambda event, data: events.append(data), 1))
        self.assertEqual(readings[0].values["U"], 1.07)
        self.assertEqual([row["matched"] for row in events], [1, 2, 2, 3])
        self.assertLessEqual(events[-1]["spread"], 0.05)

    def test_timeout_and_rigol_auto_setup_readback(self):
        wait = Monitor(Threshold("U", "<=", 0, "В"), interval=0.05, timeout=0.12, confirmations=3, mode="stable")
        values = iter(range(50))
        with self.assertRaisesRegex(TimeoutError, "не стабилизировалось"):
            list(step_results(Step("owon", "measure", {}, monitor=wait),
                              lambda: [Result({"U": next(values)}, {"U": "В"})], Event(), lambda *_: None, 1))
        replies = {":SYST:AUT?": "1", "*OPC?": "1", ":CHAN2:SCAL?": "0.5", ":TIM:MAIN:SCAL?": "0.001"}
        class FakeScope:
            commands = []

            def query(self, command):
                return replies[command]

            def write(self, command):
                self.commands.append(command)

        scope = FakeScope()
        self.assertEqual(rigol_auto_setup(scope, 2, ":AUToset").values["В/дел"], 0.5)
        self.assertEqual(scope.commands, [":AUToset"])
        replies[":SYST:AUT?"] = "0"
        with self.assertRaisesRegex(ValueError, "отключена"):
            rigol_auto_setup(scope, 2, ":AUToset")
        self.assertEqual(scope.commands, [":AUToset"])

    def test_waiting_run_can_be_cancelled_before_confirmation(self):
        wait = Monitor(Threshold("U", "<=", 0, "В"), interval=0.05, timeout=2, confirmations=3, mode="stable")
        cancelled = Event()
        with self.assertRaises(Cancelled):
            list(step_results(Step("owon", "measure", {}, monitor=wait),
                              lambda: [Result({"U": 1.0}, {"U": "В"})], cancelled,
                              lambda *_: cancelled.set(), 1))


class DesktopOperatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])
        cls.application.setStyle("Fusion")

    def wait_for_job(self, studio):
        deadline = monotonic() + 10
        while studio.busy and monotonic() < deadline:
            self.application.processEvents()
            sleep(0.01)
        self.assertFalse(studio.busy, studio.status.text())

    def test_find_device_history_and_attach_waiting_mode(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "Lab", "Lab")
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            with patch("studio.app.QSettings", return_value=settings):
                studio = Studio(demo=True, initial_scan=False, project=project)
            studio.simulation = Simulator(0)
            devices, _ = studio.simulation.discover([])
            studio.update_devices(devices)
            try:
                studio.nav_filter.setText("34465A")
                self.assertFalse(studio.navigation["dmm"].isHidden())
                self.assertTrue(studio.navigation["rigol"].isHidden())
                studio.nav_filter.returnPressed.emit()
                studio.move_navigation(-1)
                self.assertTrue(studio.navigation["bench"].isChecked())
                studio.move_navigation(1)
                self.assertTrue(studio.navigation["dmm"].isChecked())

                panel = studio.panels["dmm"]
                panel.select_auto_range()
                step = panel.get_step()
                self.assertEqual(step.args["range_mode"], "auto")
                device = step.bind(devices)
                [reading] = studio.simulation.execute(device, step.action, step.args, Event())
                self.assertEqual(reading.values["Диапазон"], "Авто")

                lcr = studio.panels["e7"]
                lcr.select_auto_range()
                step = lcr.get_step()
                [reading] = studio.simulation.execute(step.bind(devices), step.action, step.args, Event())
                self.assertEqual(reading.values["Автодиапазон"], "Да")
                self.assertIn("Диапазон", reading.values)

                wait = Monitor(Threshold("U", "<=", 0.01, "В"), confirmations=3, mode="stable")
                options = ReactionDialog(wait, None, studio)
                options.apply()
                self.assertEqual(options.monitor, wait)
                panel = studio.panels["owon"]
                panel.reactions["measure"] = wait, None
                studio.add_current("owon")
                self.assertEqual(studio.steps[-1].monitor, wait)

                scope = studio.panels["rigol"]
                scope.select_trigger_wait()
                self.assertEqual(scope.get_step().action, "single_ready")
                scope.select_auto_range()
                step = scope.get_step()
                [reading] = studio.simulation.execute(step.bind(devices), step.action, step.args, Event())
                self.assertGreater(reading.values["В/дел"], 0)
            finally:
                studio.close()
                self.application.processEvents()

    def test_demo_workbench_applies_exposure_and_archives_waiting_run(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "Lab", "Lab")
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            with patch("studio.app.QSettings", return_value=settings):
                studio = Studio(demo=True, initial_scan=False, project=project, ui_language="ru")
            simulator = studio.simulation = Simulator(0)
            devices, _ = simulator.discover([])
            studio.update_devices(devices)
            try:
                # The UI and the recipe share the same simulator and waiting implementation.
                self.assertIs(studio.instruments, simulator)
                s100 = studio.panels["s100"]
                s100.select_auto_range()
                studio.run_manual("s100")
                self.wait_for_job(studio)
                self.assertIsNotNone(s100.exposure_suggestion)
                address, recommended = s100.exposure_suggestion
                self.assertEqual(address, "DEMO::S100")
                s100.use_exposure()
                capture = s100.get_step()
                self.assertEqual((capture.action, capture.args["exposure_ms"]), ("capture", recommended))

                owon = studio.panels["owon"]
                owon.reactions["measure"] = Monitor(Threshold("U", "<=", 0.01, "В"), 0.05, 2, 3, "stable"), None
                studio.run_manual("owon")
                self.wait_for_job(studio)
                self.assertEqual(len(studio.records["owon"]), 1)

                steps = []
                for kind in ("rigol", "e7", "dmm"):
                    panel = studio.panels[kind]
                    panel.select_auto_range()
                    steps.append(panel.get_step())
                recipe = Recipe("Operator smoke", 1, (*steps, owon.get_step(), capture))
                state, details, run = run_recipe(recipe, devices, simulator, project.archive, Event(), lambda *_: None)
                self.assertEqual(state, "completed", details)
                rows = (run / "journal.jsonl").read_text(encoding="utf-8").splitlines()
                journal = [json.loads(row) for row in rows]
                monitored = [row for row in journal if row["event"] == "monitor"]
                self.assertEqual([row["matched"] for row in monitored], [1, 2, 3])
                self.assertEqual(monitored[-1]["mode"], "stable")
                results = [row for row in journal if row["event"] == "result"]
                self.assertEqual(len(results), 5)
                self.assertGreater(results[0]["values"]["В/дел"], 0)
                self.assertEqual(results[1]["values"]["Автодиапазон"], "Да")
                self.assertEqual(results[2]["values"]["Диапазон"], "Авто")
                self.assertGreater(results[-1]["samples"], 0)
            finally:
                if studio.busy:
                    studio.stop_job()
                    self.wait_for_job(studio)
                studio.close()
                self.application.processEvents()
