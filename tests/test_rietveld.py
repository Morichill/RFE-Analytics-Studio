import csv
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from studio.app import Studio
from studio.crystal import powder_lines, read_cif
from studio.diffraction_dialog import DiffractionDialog
from studio.projects import prepare_project
from studio.rietveld import refine, simulated_mixture
from studio.rietveld_dialog import RietveldDialog


CIF = Path(__file__).resolve().parents[1] / "examples/diffraction/Si-SiC.cif"


class RefinementTests(unittest.TestCase):
    def test_silicon_extinctions_and_multiplicity(self):
        si, sic = read_cif(CIF)
        self.assertEqual(len(si.positions), 8)
        self.assertAlmostEqual(si.mass, 224.68, places=1)
        self.assertAlmostEqual(sic.mass, 160.38, places=1)
        g, strength = powder_lines(si, 1.5406, 20, 85)
        np.testing.assert_allclose((g * 5.431)**2, [3, 8, 11, 16, 19], atol=1e-6)
        # 111 has 8 equivalents and a diamond basis factor |F/f|² = 32.
        from periodictable.cromermann import fxrayatq
        amplitude = fxrayatq("Si", 2 * np.pi * g[0]) * np.exp(-0.45 * (g[0] / 2)**2)
        self.assertAlmostEqual(strength[0] / amplitude**2, 256, places=5)

    def test_explicit_operations_and_partial_occupation(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "Фаза.cif"
            data = """data_model
_cell_length_a 5.0(1)
_cell_length_b 6
_cell_length_c 7
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
loop_
_space_group_symop_operation_xyz
'x,y,z'
'-x,-y,-z'
loop_
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
_atom_site_U_iso_or_equiv
C 0.1 0.2 0.3 0.5 0.01
"""
            path.write_text(data)
            phase, = read_cif(path)
            self.assertAlmostEqual(phase.mass, 12.011, places=2)
            self.assertAlmostEqual(phase.b_iso[0], 8 * np.pi**2 / 100)
            for bad in (data.replace("0.5 0.01", "1.5 0.01"), "data_empty\n_cell_length_a 2\n"):
                path.write_text(bad)
                with self.assertRaises(ValueError):
                    read_cif(path)

    def test_quantification_and_invalid_models(self):
        scan, phases = simulated_mixture()
        result = refine(scan, phases, 1.5406, cells=True)
        np.testing.assert_allclose(result.fractions, [0.62, 0.38], atol=0.005)
        np.testing.assert_allclose(result.cell_scale, [1.0003, 0.9996], atol=2e-5)
        self.assertAlmostEqual(result.zero, 0.03, delta=0.002)
        self.assertAlmostEqual(result.fwhm, 0.175, delta=0.002)
        self.assertAlmostEqual(result.eta, 0.42, delta=0.02)
        self.assertLess(result.rwp, 0.06)
        np.testing.assert_allclose(result.calculated, result.background + result.contributions.sum(axis=1))
        np.testing.assert_allclose(result.difference, scan.intensity - result.calculated)
        with self.assertRaises(ValueError):
            refine(scan, [phases[0]] * 2, 1.5406)
        with self.assertRaises(ValueError):
            refine(scan, phases, 1.5406, limits=(24, 24.05))

    def test_demo_ui_cif_graphs_export_and_reset(self):
        app = QApplication.instance() or QApplication([])
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        settings = QSettings(str(root / "test.ini"), QSettings.Format.IniFormat)
        with patch("studio.app.QSettings", return_value=settings):
            studio = Studio(demo=True, initial_scan=False, project=prepare_project(root / "demo", "Demo"))
        self.addCleanup(studio.close)
        parent = DiffractionDialog(studio)
        self.addCleanup(parent.close)
        dialog = RietveldDialog(parent)
        self.addCleanup(dialog.close)
        dialog.show()

        def wait():
            until = monotonic() + 30
            while dialog.timer.isActive() and monotonic() < until:
                app.processEvents()
                sleep(0.01)
            self.assertFalse(dialog.timer.isActive(), dialog.status.text())

        dialog.demo()
        wait()
        self.assertEqual(dialog.summary.rowCount(), 2, dialog.status.text())
        dialog.calculate.click()
        wait()
        self.assertTrue(dialog.export.isEnabled(), dialog.status.text())
        self.assertEqual(len(dialog.curve.listDataItems()), 3)
        self.assertEqual(len(dialog.residual.listDataItems()), 1)
        out = root / "refined.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(out), "")):
            dialog.export.click()
        with out.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        self.assertAlmostEqual(float(rows[4][-1]), 62, delta=0.5)
        self.assertAlmostEqual(float(rows[-1][1]) - float(rows[-1][2]), float(rows[-1][3]))
        dialog.width.setValue(0.35)
        self.assertFalse(dialog.export.isEnabled())
        self.assertFalse(dialog.residual.listDataItems())
