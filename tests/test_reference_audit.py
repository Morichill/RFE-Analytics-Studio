"""Reference-scale diagnostics on synthetic and archived Ge measurements, without hardware."""
import csv
import os
import unittest
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from periodictable.xsf import xray_wavelength

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QWidget

from studio.energy_calibration import ClockSettings, MultiPointCalibration, ReferencePoint, read_points
from studio.energy_calibration_dialog import CalibrationDialog
from studio.localization import language, set_language
from studio.reference_audit import audit_reference, audit_rows
from studio.reference_audit_dialog import ReferenceAuditDialog


def ge_reference():
    points = list(read_points(Path(__file__).resolve().parents[1] / "examples/diffraction/Ge-time-drift.csv"))
    points[7] = replace(points[7], measured_ev=points[7].measured_ev - .096)
    return MultiPointCalibration("Ge", points, quadratic_drift=True)


class ReferenceTests(unittest.TestCase):
    def test_linear_scale_against_ordinary_projection(self):
        x = np.arange(6, dtype=float)
        raw = 8000 + 10*x
        reference = 8000.4 + 10.1*x
        reference[3] += .12
        points = [ReferencePoint(e, r, .02, 0., 0.) for e, r in zip(raw, reference)]
        model = MultiPointCalibration("linear", points, quadratic=False, drift=False)
        design = np.column_stack((np.ones_like(x), x))
        projection = design @ np.linalg.pinv(design)
        residual = reference - projection @ reference
        for i, check in enumerate(audit_reference(model)):
            self.assertEqual(check.status, "extrapolation" if i in (0, 5) else "inside")
            h = projection[i, i]
            self.assertAlmostEqual(check.leverage, h)
            self.assertAlmostEqual(check.error_ev, residual[i]/(1-h))
            keep = np.arange(len(x)) != i
            slope = np.polyfit(raw[keep], reference[keep], 1)[0]
            self.assertAlmostEqual(check.sigma_ev, slope * .02 / np.sqrt(1-h))
            expected = abs(projection[:, i] * residual[i]/(1-h))
            expected[i] = 0.
            self.assertAlmostEqual(check.max_change_ev, max(expected))
            self.assertAlmostEqual(check.max_change_ev, expected[check.affected_index])

    def test_repeated_certified_line_cancels_common_error(self):
        pair = tuple(ReferencePoint(e, e + .1 + .01*(e - 8050), .02, .05, 0.) for e in (8000., 8100.))
        model = MultiPointCalibration("pair", pair*4, quadratic=False, drift=False)
        independent = (.02 * 1.01)**2
        for check in audit_reference(model):
            # One reading minus the mean of its three replicas.
            self.assertAlmostEqual(check.sigma_ev**2, independent * (1 + 1/3))
            self.assertAlmostEqual(check.leverage, independent / (4*(independent+3*.05**2)))
            self.assertAlmostEqual(check.score, 0.)

    def test_quadratic_drift_uncertainty_against_direct_perturbations(self):
        # With an exact scale, differentiating the weights contributes no
        # first-order error. Perturb each reading and each certified line.
        points = read_points(Path(__file__).resolve().parents[1] / "examples/diffraction/Ge-time-drift.csv")
        model = MultiPointCalibration("Ge", points, quadratic_drift=True)
        i = 7

        def error(changed):
            reduced = replace(model, points=changed[:i] + changed[i+1:])
            p = changed[i]
            return p.reference_ev - p.measured_ev - reduced.correction(p.measured_ev, p.minutes)[0]

        def perturbed(index, shift):
            return tuple(replace(p, measured_ev=p.measured_ev + shift*p.measured_sigma_ev) if j == index else p
                         for j, p in enumerate(points))

        def shared(line, shift):
            return tuple(replace(p, reference_ev=p.reference_ev + shift*p.reference_sigma_ev)
                         if p.reference_ev == line else p for p in points)

        h = 1e-3
        derivatives = [(error(perturbed(j, h)) - error(perturbed(j, -h))) / (2*h) for j in range(len(points))]
        for line in {p.reference_ev for p in points}:
            derivatives.append((error(shared(line, h)) - error(shared(line, -h))) / (2*h))
        self.assertAlmostEqual(audit_reference(model)[i].sigma_ev, np.linalg.norm(derivatives), delta=1e-8)

    def test_references_stay_on_original_time_axis(self):
        model = ge_reference()
        checks = audit_reference(model)
        shift = replace(model, clock=ClockSettings(24., True, -45., 45., .8, False, 60.))
        self.assertEqual(checks, audit_reference(shift))
        self.assertEqual(max(checks, key=lambda c: abs(c.score)).index, 7)
        omitted = model.points[7]
        reduced = replace(model, points=model.points[:7] + model.points[8:])
        predicted = omitted.measured_ev + reduced.correction(omitted.measured_ev, omitted.minutes)[0]
        self.assertAlmostEqual(checks[7].error_ev, omitted.reference_ev - predicted)
        self.assertGreater(checks[7].score, 3.)
        self.assertEqual(len(model.points), 15)
        self.assertFalse(model.residuals.flags.writeable)

    def test_insufficient_rows_and_dependent_columns_do_not_report_zero(self):
        points = tuple(ReferencePoint(8000.+e, 8000.+e, .02, 0., t)
                       for e, t in ((0, 0), (10, 1), (20, 2), (10, 3)))
        linear = MultiPointCalibration("=linear", points[:2], quadratic=False, drift=False)
        short = audit_reference(linear)
        self.assertEqual([c.status for c in short], ["critical", "critical"])
        header, row, _ = audit_rows(linear, short)
        values = dict(zip(header, row, strict=True))
        self.assertEqual(values["calibration"], "'=linear")
        for name in ("loo_predicted_eV", "loo_error_eV", "loo_1sigma_eV", "loo_z", "affected_row"):
            self.assertIsNone(values[name])
        model = MultiPointCalibration("rank", points, quadratic=False)
        checks = audit_reference(model)
        self.assertEqual(checks[3].status, "critical")
        self.assertTrue(checks[3].reason)
        self.assertIsNone(checks[3].score)
        self.assertIsNone(checks[3].leverage)
        self.assertEqual(checks[0].status, "extrapolation")
        self.assertEqual(checks[1].status, "inside")

    def test_cancellation_between_folds(self):
        stopped = Event()
        progress = []

        def cancel(i):
            progress.append(i)
            if i == 2:
                stopped.set()

        with self.assertRaises(CancelledError):
            audit_reference(ge_reference(), cancel=stopped, progress=cancel)
        self.assertEqual(progress, [1, 2])


class ReferenceDialogTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.addCleanup(set_language, language())
        set_language("ru")
        self.parent = QWidget()
        self.parent.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.parent.pool.shutdown)
        self.addCleanup(self.parent.close)

    def wait(self, window):
        window.show()
        until = monotonic() + 30
        while window.timer.isActive() and monotonic() < until:
            self.app.processEvents()
            sleep(.01)
        self.assertFalse(window.timer.isActive(), window.status.text())
        self.assertTrue(window.export.isEnabled(), window.status.text())

    def test_no_score_available_and_cancel_before_start(self):
        pair = tuple(ReferencePoint(e, e, .02, .05, 0.) for e in (8000., 8100.))
        model = MultiPointCalibration("pair", pair, quadratic=False, drift=False)
        release = Event()
        self.parent.pool.submit(release.wait, 15)
        window = ReferenceAuditDialog(self.parent, model)
        future = window.future
        try:
            self.assertFalse(window.export.isEnabled())
            window.reject()
            self.assertTrue(future.cancelled())
            self.assertFalse(window.timer.isActive())
        finally:
            release.set()
        window = ReferenceAuditDialog(self.parent, model)
        self.addCleanup(window.close)
        self.wait(window)
        self.assertTrue(window.graph.isHidden())
        self.assertEqual(window.grid.item(0, 5).text(), "—")
        self.assertTrue(window.go.isEnabled())
        self.assertIn(window.checks[0].reason, window.detail.text())

    def test_calibration_navigation_plot_and_csv(self):
        model = ge_reference()
        self.parent.scans = [SimpleNamespace(calibration=model, timeline=None, time_min=4., name="Ge",
                                            scan=SimpleNamespace(angle=np.arange(128)))]
        self.parent.xrr = []
        self.parent.params = {"wavelength2": None}
        self.parent.wavelength = xray_wavelength(11.103)
        window = CalibrationDialog(self.parent)
        self.addCleanup(window.close)
        window.show()
        self.assertTrue(window.audit.isEnabled())
        window.times[0].setValue(41)
        self.assertFalse(window.apply.isEnabled())
        self.assertTrue(window.audit.isEnabled())
        window.times[0].setValue(4)
        self.assertEqual(window.calibration, model)
        window.points.grid.item(0, 0).setText("bad")
        self.assertFalse(window.audit.isEnabled())
        window.points.grid.item(0, 0).setText(str(model.points[0].measured_ev))
        self.assertTrue(window.audit.isEnabled())

        def inspect(d):
            self.wait(d)
            self.assertEqual(d.selected_index, 7)
            d.order.setCurrentIndex(1)
            self.assertEqual(d.grid.currentRow(), 0)
            self.assertEqual(d.grid.item(0, 0).text(), "8")
            for mode in range(4):
                d.quantity.setCurrentIndex(mode)
                self.app.processEvents()
                self.assertEqual(d.bars.isVisible(), mode == 1)
                self.assertEqual(len(d.dots.points()), 15)
                self.assertFalse(d.grab().isNull())
            d.pick(None, [d.dots.points()[4]])
            self.assertEqual(d.selected_index, 4)
            d.order.setCurrentIndex(3)
            self.assertEqual(d.selected_index, 4)
            with TemporaryDirectory() as work:
                path = Path(work) / "audit.csv"
                with patch("studio.reference_audit_dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")):
                    d.export.click()
                with path.open(encoding="utf-8-sig", newline="") as stream:
                    rows = list(csv.DictReader(stream, delimiter=";"))
                self.assertEqual([int(r["row"]) for r in rows], list(range(1, 16)))
                self.assertAlmostEqual(float(rows[7]["loo_error_eV"]), d.checks[7].error_ev)
                self.assertEqual(rows[7]["terms"], "offset,x,x2,t,t2")
            d.go.click()
            return d.result()

        with patch.object(ReferenceAuditDialog, "exec", inspect):
            window.audit_reference()
        self.assertEqual(window.points.grid.currentRow(), 4)
        self.assertEqual(window.calibration, model)
        self.assertEqual(window.points.grid.rowCount(), 15)


if __name__ == "__main__":
    unittest.main()
