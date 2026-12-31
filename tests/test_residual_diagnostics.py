import csv
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QApplication

from studio.energy_calibration import Timeline
from studio.epitaxy import ScanInput, fit_epitaxy_series, simulated_superlattice, simulated_xrr
from studio.epitaxy_refinement import LayerVariable
from studio.localization import language, set_language
from studio.residual_diagnostics import residual_rows, residual_scans, summarize
from studio.residual_dialog import ResidualDialog


def example():
    # Deliberately give the two scans the same name and different time orders.
    angles = np.linspace(10., 20., 11)
    observed = np.arange(11.) + 100
    weighted = np.array([-.8, -.5, .5, 1., 15., 2., -.5, -.8, -8., 1., .5])
    clock = SimpleNamespace(offset_s=12.)
    cal = SimpleNamespace(clock=clock)
    trace = SimpleNamespace(minutes=np.linspace(3., 4., 11))
    detector = SimpleNamespace(angle=angles, observed=observed, calculated=observed - 2*weighted,
                               waves=[SimpleNamespace(trace=trace)], time_min=3.5, calibration=cal)
    xrr = SimpleNamespace(angle=angles / 10, observed=observed, calculated=observed + 10*weighted,
                          trace=SimpleNamespace(minutes=np.linspace(7., 6., 11)))
    data = SimpleNamespace(name="=sample", time_min=6.5, calibration=cal, timeline=None)
    return SimpleNamespace(scans=[SimpleNamespace(name=data.name, fit=detector)],
                           xrr=[SimpleNamespace(data=data, fit=xrr)],
                           refinement=SimpleNamespace(residuals=(weighted, -weighted)))


class ResidualTests(unittest.TestCase):
    def test_statistics_and_runs_in_angle_order(self):
        y = np.array([0., 0., 0., 0., -1., 1., 1., 12., -1., 1., -12.])
        report = summarize(y)
        self.assertAlmostEqual(report.bias, 1 / 11)
        self.assertAlmostEqual(report.rms, np.sqrt(293 / 11))
        self.assertAlmostEqual(report.robust_scale, 1.4826022185)
        self.assertEqual((report.run_start, report.longest_run), (5, 3))
        self.assertEqual(np.flatnonzero(report.flagged(3.5)).tolist(), [7, 10])
        self.assertFalse(report.flagged(10).any())
        self.assertAlmostEqual(summarize([-1., 1., -1., 1.]).lag_one, -.75)
        for invalid in (np.nan, 0, -1, np.inf):
            with self.assertRaises(ValueError):
                report.flagged(invalid)
        for invalid in ([np.nan], [], [np.inf], [[2., -2.]]):
            with self.assertRaises(ValueError):
                summarize(invalid)

    def test_zero_mad_and_plateau(self):
        flat = summarize(np.zeros(25))
        self.assertIsNone(flat.lag_one)
        self.assertIsNone(flat.run_start)
        self.assertEqual(flat.longest_run, 0)
        self.assertFalse(flat.flagged(3.5).any())
        rare = summarize([1., 1., 1., 1., 2.])
        self.assertEqual(rare.robust_scale, 0.)
        self.assertEqual(rare.flagged(7.).tolist(), [False, False, False, False, True])
        fit = example()
        fit.refinement.residuals[0][:] = .25
        fit.refinement.residuals[0][0] = .5
        header, first, *_ = residual_rows(residual_scans(fit), 3.5)
        row = dict(zip(header, first, strict=True))
        self.assertIsNone(row["abs_robust_score"])
        self.assertIsNone(row["threshold"])
        self.assertEqual(row["flagged"], 1)

    def test_time_sources_and_single_scan(self):
        fit = example()
        detector = fit.scans[0].fit
        detector.waves[0].trace = None
        fit.xrr[0].fit.trace = None
        fit.xrr[0].data.timeline = Timeline((7., 6.))
        fit.xrr[0].data.calibration = None
        gi, xrr = residual_scans(fit)
        self.assertEqual(gi.time_source, "scan")
        np.testing.assert_allclose(gi.corrected, 3.7)
        self.assertEqual(xrr.time_source, "point")
        np.testing.assert_allclose(xrr.times, np.linspace(7., 6., 11))
        self.assertIsNone(xrr.corrected)
        detector.time_min = detector.calibration = None
        detector.scans = detector.xrr = ()
        detector.refinement = SimpleNamespace(residuals=(fit.refinement.residuals[0],))
        only, = residual_scans(detector)
        self.assertIsNone(only.times)
        detector.point_times_min = np.linspace(1., 2., 11)
        only, = residual_scans(detector)
        np.testing.assert_allclose(only.times, detector.point_times_min)
        detector.refinement.residuals = (np.ones(7),)
        with self.assertRaises(ValueError):
            residual_scans(detector)

    def test_simulated_gixrd_and_xrr_use_solver_residuals(self):
        detector, phases, stack, model = simulated_superlattice()
        xrr = simulated_xrr()
        # A counting anomaly in a copy of the input must remain in the fit.
        values = detector.intensity.copy()
        values[150] += 5000
        source = replace(detector, intensity=values)
        result = fit_epitaxy_series([ScanInput("SiGe", source, stack.incidence_deg)], phases, stack,
                                    model, source.wavelength, wavelength2=source.doublet.alpha2,
                                    fwhm=.045, eta=.15, xrr=(xrr,),
                                    variables=[LayerVariable(1, "strain_pct", 1.5, 2.)])
        gi, reflection = residual_scans(result)
        self.assertTrue(gi.summary.flagged(3.5)[150])
        np.testing.assert_allclose(gi.weighted, result.scans[0].fit.difference / np.sqrt(np.maximum(values, 1)))
        np.testing.assert_allclose(reflection.weighted, result.xrr[0].fit.difference / xrr.sigma())
        np.testing.assert_array_equal(gi.observed, values)
        np.testing.assert_allclose(reflection.angle, xrr.scan.angle / 2)
        self.assertEqual(sum(1 for _ in residual_rows((gi, reflection), 3.5)), 1 + len(values) + len(xrr.scan.angle))


class ResidualInterfaceTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.addCleanup(set_language, language())
        set_language("en")
        self.dialog = ResidualDialog(None, example())
        self.addCleanup(self.dialog.close)
        self.dialog.show()
        self.app.processEvents()

    def test_numeric_sort_filter_and_point_links(self):
        dialog = self.dialog
        self.assertEqual(dialog.current_point(), 4)
        dialog.grid.sortByColumn(4, Qt.SortOrder.AscendingOrder)
        self.assertEqual(dialog.current_point(), 4)
        self.assertEqual(dialog.model.rows[0], 8)
        dialog.only.click()
        self.assertEqual(dialog.model.rows.tolist(), [8, 4])
        dialog.threshold.setValue(100.)
        self.assertIsNone(dialog.current_point())
        dialog.jump.click()
        self.assertFalse(dialog.only.isChecked())
        self.assertEqual(dialog.current_point(), 2)
        self.assertTrue(dialog.run_region.isVisible())
        np.testing.assert_array_equal(dialog.run_region.getRegion(), [12., 15.])
        dialog.selector.setCurrentIndex(1)
        dialog.axis.setCurrentIndex(2)
        dialog.quantity.setCurrentIndex(1)
        self.app.processEvents()
        x, y = dialog.curve.getData()
        np.testing.assert_allclose(x, np.linspace(7.2, 6.2, 11))
        np.testing.assert_array_equal(y, dialog.scan.observed - dialog.scan.calculated)
        view = dialog.graph.plotItem.vb
        click = view.mapViewToScene(QPointF(x[7], y[7]))
        dialog.pick(SimpleNamespace(button=lambda: Qt.MouseButton.LeftButton, scenePos=lambda: click))
        self.assertEqual(dialog.current_point(), 7)
        self.assertFalse(dialog.run_region.isVisible())
        self.assertAlmostEqual(dialog.marker.getData()[0][0], x[7])

    def test_scans_with_missing_timestamps_and_degenerate_scale(self):
        fit = example()
        fit.xrr[0].fit.trace = None
        fit.xrr[0].data.time_min = None
        fit.refinement.residuals[1][:] = 0.
        other = ResidualDialog(None, fit)
        self.addCleanup(other.close)
        other.show()
        other.axis.setCurrentIndex(2)
        other.grid.sortByColumn(8, Qt.SortOrder.DescendingOrder)
        other.selector.setCurrentIndex(1)
        self.assertEqual(other.axis.count(), 1)
        self.assertTrue(other.grid.isColumnHidden(7))
        self.assertTrue(other.grid.isColumnHidden(8))
        self.assertEqual(other.model.sort_column, 6)
        self.assertFalse(other.threshold.isEnabled())
        self.assertFalse(other.jump.isEnabled())
        other.only.click()
        self.assertEqual(other.model.rowCount(), 0)
        other.selector.setCurrentIndex(0)
        self.assertTrue(other.threshold.isEnabled())
        self.assertEqual(other.model.rowCount(), 2)
        self.assertFalse(other.grid.isColumnHidden(8))

    def test_limit_change_keeps_zoom_and_selection(self):
        dialog = self.dialog
        dialog.axis.setCurrentIndex(1)
        dialog.graph.setXRange(3.3, 3.5, padding=0)
        dialog.threshold.setValue(4.)
        self.assertEqual(dialog.current_point(), 4)
        np.testing.assert_allclose(dialog.graph.viewRange()[0], [3.3, 3.5])
        dialog.select_point(8)
        a, b = dialog.graph.viewRange()[0]
        self.assertAlmostEqual(b - a, .2)
        self.assertLess(a, 3.8)
        self.assertGreater(b, 3.8)

    def test_export_is_complete_and_preserves_times(self):
        dialog = self.dialog
        dialog.only.click()
        dialog.threshold.setValue(4.)
        with TemporaryDirectory() as work:
            path = Path(work) / "residuals.csv"
            with patch("studio.residual_dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")):
                dialog.export.click()
            with path.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream, delimiter=";"))
        self.assertEqual(len(rows), 22)
        self.assertEqual(rows[0]["technique"], "GIXRD")
        self.assertEqual(rows[0]["scan_name"], "'=sample")
        self.assertEqual(rows[0]["alpha_deg"], "")
        self.assertEqual(rows[11]["technique"], "XRR")
        self.assertEqual(rows[11]["two_theta_deg"], "")
        self.assertAlmostEqual(float(rows[11]["alpha_deg"]), 1.)
        self.assertEqual([int(row["point_in_fit"]) for row in rows], list(range(1, 12)) * 2)
        self.assertEqual([int(row["point_in_fit"]) for row in rows if row["flagged"] == "1"], [5, 9] * 2)
        for row in rows:
            self.assertEqual(row["time_source"], "point")
            self.assertEqual(float(row["threshold"]), 4.)
            self.assertAlmostEqual(float(row["corrected_time_min"]) - float(row["time_min"]), .2)
            self.assertNotIn(None, row)
