"""Exercise the desktop profile viewer with controlled numerical work."""
import csv
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtWidgets import QApplication, QWidget

from studio.energy_calibration import ClockSettings
from studio.epitaxy_refinement import LayerVariable, ParameterSpace
from studio.fit_profile import ProfileProblem
from studio.gixrd_optics import Layer, Stack
from studio.localization import language, set_language
from studio.profile_dialog import ProfileDialog


class Owner(QWidget):
    def identify(self, variable):
        return "SiGe" if variable.layer is not None else "Series"

    def parameter_name(self, variable):
        return "t (nm)" if variable.layer is not None else "Δt (s)"


def reference_problem():
    stack = Stack(.3, (Layer(5, .2, 150, 0),), .25, 300)
    var = LayerVariable(0, "thickness_nm", 1., 9.)
    clock = ClockSettings(0., True, -3., 3.)
    space = ParameterSpace(stack, (var,), 1, clock=clock)

    def evaluate(unit, stop):
        x, dt = space.decode(unit)
        return np.array([x-5 + dt, x-5, 2.])

    problem = ProfileProblem(space, space.initial, evaluate(space.initial, None),
                             np.array([[8., 6.], [8., 0.], [0., 0.]]), evaluate)
    return SimpleNamespace(estimates=[SimpleNamespace(variable=v) for v in space.variables],
                           clock=clock, profile_problem=problem)


class ProfileDialogTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.addCleanup(set_language, language())
        set_language("en")
        self.parent = Owner()
        self.parent.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.parent.pool.shutdown)
        self.addCleanup(self.parent.close)
        self.report = reference_problem()
        self.dialog = ProfileDialog(self.parent, self.report)
        self.addCleanup(self.dialog.close)
        self.dialog.show()
        self.app.processEvents()

    def wait(self):
        limit = monotonic() + 10
        while self.dialog.timer.isActive() and monotonic() < limit:
            self.app.processEvents()
            sleep(.005)
        self.assertFalse(self.dialog.timer.isActive(), self.dialog.status.text())

    def test_graph_threshold_table_cache_and_export(self):
        d = self.dialog
        self.assertEqual(d.variable.currentIndex(), 1)
        self.assertTrue(d.refit.isChecked())
        d.full.click()
        d.count.setValue(7)
        d.run_button.click()
        self.wait()
        self.assertEqual(d.grid.rowCount(), 7, d.status.text())
        self.assertTrue(d.save.isEnabled())
        self.assertIn("Δχ²", d.summary.text())
        d.pick(None, [SimpleNamespace(data=lambda: 4)])
        self.assertEqual(d.grid.currentRow(), 4)
        self.assertIn("4.5", d.details.text())
        d.level.setValue(3.841459)
        d.zoom.click()
        self.assertEqual(d.grid.currentRow(), 4)
        self.assertAlmostEqual(d.cut.value(), 3.841459)
        with TemporaryDirectory() as work:
            path = Path(work) / "profile.csv"
            with patch("studio.profile_dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")):
                d.save.click()
            with path.open(encoding="utf-8-sig", newline="") as src:
                rows = list(csv.reader(src, delimiter=";"))
            self.assertIn("3.841459", rows[1])
            self.assertAlmostEqual(float(rows[-3][-2]), 4.5)
            self.assertAlmostEqual(float(rows[-3][-1]), 1.)
        cached = ProfileDialog(self.parent, self.report, d.cache)
        self.addCleanup(cached.close)
        self.assertEqual(cached.grid.rowCount(), 7)
        d.use.click()
        np.testing.assert_allclose(d.start_values, (4.5, 1.))
        np.testing.assert_allclose(self.report.profile_problem.values, (5., 0.))

    def test_invalid_range_and_cancel_resume(self):
        d = self.dialog
        d.low.setValue(.5)
        d.run_button.click()
        self.assertIsNone(d.view)
        self.assertFalse(d.save.isEnabled())
        d.full.click()
        d.refit.setChecked(False)
        started = Event()
        original = d.problem.evaluate

        def pause(unit, stop):
            started.set()
            stop.wait(3)
            return original(unit, stop)

        d.problem.evaluate = pause
        d.run_button.click()
        self.assertTrue(started.wait(2))
        d.poll()
        self.assertIn("1", d.status.text())
        d.halt.click()
        self.wait()
        self.assertTrue(d.view.stopped)
        self.assertEqual(sum(p.objective is not None for p in d.view.points), 1)
        d.problem.evaluate = original
        d.run_button.click()
        self.wait()
        self.assertFalse(d.view.stopped)
        self.assertTrue(all(p.objective is not None for p in d.view.points))
        d.variable.setCurrentIndex(0)
        self.assertFalse(d.save.isEnabled())
        self.assertEqual(d.grid.rowCount(), 0)
        self.assertEqual(d.start_values, ())
