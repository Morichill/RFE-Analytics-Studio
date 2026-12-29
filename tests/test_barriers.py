from concurrent.futures import ThreadPoolExecutor
import csv
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QWidget

from studio.barrier_dialog import BarrierDialog
from studio.barriers import analyze, EPS, example, FORMATS, K, read_rows


class StructureTests(unittest.TestCase):
    def test_cheung_two_independent_resistances(self):
        fit = analyze("iv", example("iv"), richardson=43.21)
        self.assertAlmostEqual(fit.metrics["Φ IV, eV"], .676955, places=6)
        self.assertAlmostEqual(fit.metrics["n"], 1.15)
        self.assertAlmostEqual(fit.metrics["Rs dV, Ω"], 35)
        self.assertAlmostEqual(fit.metrics["Rs H, Ω"], 35)
        self.assertAlmostEqual(fit.metrics["R² H"], 1)
        with self.assertRaises(ValueError):
            analyze("iv", example("iv"), limits=(0, 0.001))

    def test_temperature_and_published_rounded_endpoints(self):
        for mode in ("ivt", "richardson", "gaussian"):
            fit = analyze(mode, example(mode), richardson=43.21)
            self.assertAlmostEqual(fit.metrics["Φ mean, eV"], .82)
            self.assertAlmostEqual(fit.metrics["σ, meV"], 86)
            if mode != "gaussian":
                self.assertAlmostEqual(fit.metrics["A*, A/(cm² K²)"], 43.21)
            if mode == "ivt":
                self.assertEqual(len(fit.series), 10)
        # Compare the model with the rounded observations, not the synthetic input values.
        predicted = .82 - .086**2 / (2 * K * np.array([286, 448]))
        np.testing.assert_allclose(predicted, [.67, .73], atol=.006)
        with self.assertRaises(ValueError):
            analyze("gaussian", [[200, .9], [300, .8], [400, .7]])

    def test_cv_layer_capacitance_and_activation(self):
        rows = example("cv")
        layer = 9.7 * EPS * .0027 / 30e-7
        rows[:, 1] = 1e12 / (1e12 / rows[:, 1] + 1 / layer)
        cv = analyze("cv", rows, thickness=30).metrics
        self.assertAlmostEqual(cv["ND, cm⁻³"] / 1e12, 5)
        self.assertAlmostEqual(cv["Vbi, V"], .75)
        self.assertAlmostEqual(cv["W(0), µm"], 13.68535, places=4)
        self.assertGreater(cv["Φ CV, eV"], cv["Vbi, V"])
        result = analyze("activation", example("activation"), limits=(15, 30))
        self.assertAlmostEqual(result.metrics["Ea, meV"], 4)
        self.assertAlmostEqual(result.metrics["σ₀, S/cm"], 2.5)
        with self.assertRaises(ValueError):
            analyze("cv", [[-2, 5], [-1, 4], [0, 3]])

    def test_square_well_eigenvalues_and_normalization(self):
        # Independent check for a 10 nm finite well with constant m*=0.067m₀.
        layers = [[20, .3, .067], [10, 0, .067], [20, .3, .067]]
        result = analyze("wells", layers, step=.025)
        ground = result.metrics["E1, eV"]
        k = np.sqrt(ground * .067 / .0380998212)
        self.assertAlmostEqual(np.tan(k * 5), np.sqrt((.3 - ground) / ground), delta=.025)
        self.assertGreater(result.metrics["ν2→1, THz"], 0)
        for psi in result.plots[1][2].values():
            self.assertAlmostEqual(np.sum(psi) * .025, 1)
        self.assertAlmostEqual(analyze("wells", example("wells"), step=.05).metrics["E1, eV"],
                               analyze("wells", example("wells"), step=.1).metrics["E1, eV"], delta=.0003)
        with self.assertRaises(ValueError):
            analyze("wells", layers, step=0)

    def test_paste_decimal_comma_and_invalid_rows(self):
        data = read_rows("T;phi\n300;0,7\n310;0,72\n", "gaussian")
        self.assertAlmostEqual(data[-1, -1], .72)
        for text in ("V,I\n0.2,nan", "0.1;2;3", "V,I\n0.2;bad", ""):
            with self.assertRaises(ValueError):
                read_rows(text, "iv")

    def test_all_dialog_models_and_export(self):
        app = QApplication.instance() or QApplication([])
        parent = QWidget()
        self.addCleanup(app.sendPostedEvents, None, QEvent.Type.DeferredDelete)
        self.addCleanup(parent.deleteLater)
        parent.pool = ThreadPoolExecutor(1)
        self.addCleanup(parent.pool.shutdown)
        dialog = BarrierDialog(parent)
        self.addCleanup(dialog.close)
        for graph in dialog.graphs:
            self.addCleanup(graph.close)
        dialog.show()
        for mode in FORMATS:
            dialog.models.setCurrentIndex(dialog.models.findData(mode))
            dialog.demo()
            until = monotonic() + 15
            while dialog.timer.isActive() and monotonic() < until:
                app.processEvents()
                sleep(.01)
            self.assertTrue(dialog.export.isEnabled(), (mode, dialog.status.text()))
            self.assertTrue(all(g.listDataItems() for g in dialog.graphs))
            if mode == "ivt":
                self.assertEqual(dialog.series.rowCount(), 10)
                with TemporaryDirectory() as work:
                    out = Path(work) / "report.csv"
                    with patch("studio.barrier_dialog.QFileDialog.getSaveFileName", return_value=(str(out), "")):
                        dialog.export.click()
                    with out.open(encoding="utf-8-sig", newline="") as stream:
                        rows = list(csv.reader(stream, delimiter=";"))
                    self.assertIn(["model", "ivt"], rows)
                    self.assertAlmostEqual(float(next(row[1] for row in rows if row and row[0] == "σ, meV")), 86,
                                           places=4)
            dialog.data.setPlainText("changed")
            self.assertFalse(dialog.export.isEnabled())
