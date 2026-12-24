import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from studio.app import Studio
from studio.experiment import Step
from studio.learning import LearningProgress
from studio.projects import prepare_project


class LearningRouteTests(unittest.TestCase):
    def test_progress_migrates_and_reset_is_local_to_selected_route(self):
        with TemporaryDirectory() as work:
            path = str(Path(work) / "settings.ini")
            settings = QSettings(path, QSettings.Format.IniFormat)
            settings.setValue("tutorial_index", 2)
            progress = LearningProgress(settings)
            self.assertEqual(progress.lesson.key, "run")
            self.assertFalse(progress.complete("archive"))
            self.assertTrue(progress.complete("run"))
            progress.select("reference")
            self.assertTrue(progress.complete("trace"))
            progress.reset()
            restored = LearningProgress(QSettings(path, QSettings.Format.IniFormat))
            self.assertEqual(restored.current, "reference")
            self.assertEqual(restored.lesson.key, "trace")
            restored.select("first-run")
            self.assertEqual(restored.lesson.key, "archive")
            self.assertEqual(restored.count, 3)
            settings.setValue(LearningProgress.KEY, '{"schema":1,"route":"first-run","completed":{"first-run":["run"]}}')
            invalid = LearningProgress(settings)
            self.assertEqual(invalid.lesson.key, "devices")
            self.assertTrue(invalid.issue)

    def test_modeless_training_checks_a_real_simulator_result(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "demo", "Учебный проект")
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            with patch("studio.app.QSettings", return_value=settings):
                window = Studio(demo=True, initial_scan=False, project=project, ui_language="ru")
            try:
                window.show()
                window.tutorial()
                dialog = window.learning_dialog
                self.assertTrue(dialog.isVisible())
                self.assertFalse(dialog.isModal())
                dialog.advance()
                self.assertEqual(dialog.progress.count, 0)
                devices, _ = window.simulation.discover(())
                window.update_devices(devices)
                dialog.advance()
                self.assertEqual(dialog.progress.lesson.key, "capture")
                scope = next(item for item in devices if item.kind == "rigol")
                step = Step("rigol", "capture", {"channel": 1}).normalized()
                reading = next(window.simulation.execute(scope, step.action, step.args, Event()))
                window.on_event("manual_result", ("rigol", "capture", 1,
                                ("2000-01-01T12:00:00", 1, 1, scope.identity, scope.address, "capture", 1), reading))
                dialog.advance()
                self.assertEqual(dialog.progress.lesson.key, "run")
                with patch("studio.learning_dialog.QMessageBox.question",
                           return_value=QMessageBox.StandardButton.No):
                    dialog.reset()
                self.assertEqual(dialog.progress.count, 2)
                with patch("studio.learning_dialog.QMessageBox.question",
                           return_value=QMessageBox.StandardButton.Yes):
                    dialog.reset()
                self.assertEqual(LearningProgress(settings).count, 0)
            finally:
                window.close()
                app.processEvents()
