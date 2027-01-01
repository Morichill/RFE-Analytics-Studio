import csv
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QLabel

from studio.app import Studio
from studio.crystal import Crystal, Reflections, Texture, powder_lines, read_cif
from studio.diffraction_dialog import DiffractionDialog
from studio.diffraction_io import CU_KA, Scan
from studio.film_geometry import FilmGeometry
from studio.localization import language, set_language
from studio.projects import prepare_project
from studio.rietveld import Substrate, profile, refine, refinement_rows, simulated_gixrd, simulated_mixture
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

    def test_texture_weights_each_equivalent_and_uses_reciprocal_metric(self):
        si, _ = read_cif(CIF)
        g, random = powder_lines(si, 1.5406, 20, 85)
        r = 0.6
        _, textured = powder_lines(si, 1.5406, 20, 85, Texture((1, 1, 1), r))
        # Two of the eight Si 111 normals are parallel, the other six have cos² = 1/9.
        expected = (2 * r**-3 + 6 * (r**2 / 9 + 8 / (9 * r))**-1.5) / 8
        self.assertAlmostEqual(textured[0] / random[0], expected)
        np.testing.assert_allclose(powder_lines(si, 1.5406, 20, 85, Texture((-1, 1, 0), 1)), (g, random))
        phase = Crystal("P1", np.diag([4., 5., 6.]), np.zeros((1, 3)), ("Si",), np.ones(1), np.zeros(1), 28.)
        g, random = powder_lines(phase, 1.54, 22, 23)
        np.testing.assert_allclose(g, [0.25])
        _, oriented = powder_lines(phase, 1.54, 22, 23, Texture((1, 1, 0), r))
        self.assertAlmostEqual(oriented[0] / random[0], (r**2 * 25/41 + 16/(41*r))**-1.5)

    def test_bragg_doublet_positions_and_source_ratio(self):
        lines = (np.array([1.0]), np.ones(1))
        waves = np.array([1.5406, 1.5444])
        theta = np.arcsin(waves / 2)
        centers = np.rad2deg(2 * theta) + 0.05
        ratio = 0.43
        split = profile(centers, lines, waves[0], 0.05, 0.02, 0, wavelength2=waves[1], ratio=ratio)
        lp = (1 + np.cos(2 * theta)**2) / (np.sin(theta)**2 * np.cos(theta))
        np.testing.assert_allclose(split / lp, np.array([1, ratio]) / (1 + ratio) *
                                   np.sqrt(4 * np.log(2) / np.pi) / 0.02)
        # Only the Kα2 line lies in this narrow window.
        si, _ = read_cif(CIF)
        g, _ = powder_lines(si, 1.5406, 28.49, 28.55, wavelength2=1.5444)
        np.testing.assert_allclose(g, [np.sqrt(3) / 5.431])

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
        self.assertTrue(np.all(result.fraction_sigma > 0))
        self.assertIsNone(result.doublet)
        np.testing.assert_allclose(result.calculated, result.background + result.contributions.sum(axis=1))
        np.testing.assert_allclose(result.difference, scan.intensity - result.calculated)
        with self.assertRaises(ValueError):
            refine(scan, [phases[0]] * 2, 1.5406)
        with self.assertRaises(ValueError):
            refine(scan, phases, 1.5406, limits=(24, 24.05))

    def test_film_fit_and_fraction_uncertainties(self):
        scan, phases = simulated_mixture(film=True)
        settings = dict(cells=True, wavelength2=1.5444)
        variable = (Texture((1, 1, 1), 0.85, True), Texture((0, 0, 1), 0.85, True))
        result = refine(scan, phases, 1.5406, textures=variable, **settings)
        self.assertEqual(result.doublet, CU_KA)
        np.testing.assert_allclose(result.emission.sum(axis=0) + result.background, result.calculated)
        np.testing.assert_allclose(result.fractions, [0.62, 0.38], atol=0.002)
        np.testing.assert_allclose([t.r for t in result.textures], [0.68, 0.78], atol=0.005)
        self.assertLess(result.rwp, 0.055)
        # The two complementary mass fractions have identical standard uncertainties.
        self.assertAlmostEqual(*result.fraction_sigma, places=12)
        self.assertAlmostEqual(result.fraction_sigma[0], 0.00053, delta=0.00005)
        fixed = (Texture((1, 1, 1), 0.68), Texture((0, 0, 1), 0.78))
        known = refine(scan, phases, 1.5406, textures=fixed, **settings)
        self.assertEqual(known.textures, fixed)
        self.assertGreater(result.fraction_sigma[0], known.fraction_sigma[0])
        self.assertGreater(refine(scan, phases, 1.5406, **settings).rwp, 2 * result.rwp)
        self.assertGreater(refine(scan, phases, 1.5406, textures=fixed, cells=True).rwp, 2 * result.rwp)

    def test_weighted_uncertainties_scale_with_noise_and_report_limits(self):
        scan, phases = simulated_mixture()
        fit = refine(scan, phases, 1.5406, cells=True, poisson=False)
        quiet = Scan(scan.angle, fit.calculated + fit.difference / 2)
        result = refine(quiet, phases, 1.5406, cells=True, poisson=False)
        np.testing.assert_allclose(result.fraction_sigma * 2, fit.fraction_sigma, rtol=0.001)
        single = refine(scan, phases[:1], 1.5406)
        self.assertIsNone(single.fraction_sigma)
        self.assertTrue(single.uncertainty_note)
        row = list(refinement_rows(single, phases[:1], 1.5406, True))[4]
        self.assertEqual(row[-2], "")
        # Make room for a second phase but force its NNLS scale to zero.
        pure = Scan(scan.angle, fit.background + fit.contributions[:, 0] - 0.001 * fit.contributions[:, 1])
        bound = refine(pure, phases, 1.5406, cells=True, poisson=False)
        self.assertTrue(bound.boundary)
        self.assertIsNone(bound.fraction_sigma)
        self.assertTrue(bound.uncertainty_note)

    def test_invalid_film_and_source_settings(self):
        scan, phases = simulated_mixture()
        for axis, r in (((0, 0, 0), 0.8), ((1.5, 1, 1), 1), ((1, 1, 0), 0), ((1, 0, 0), np.nan)):
            with self.assertRaises(ValueError):
                Texture(axis, r)
        for params in (dict(wavelength2=1.54), dict(wavelength2=1.545, ratio=0),
                       dict(wavelength2=np.nan), dict(textures=[None])):
            with self.assertRaises(ValueError):
                refine(scan, phases, 1.5406, **params)
        with self.assertRaisesRegex(ValueError, "ориентации"):
            refine(scan, phases[:1], 1.5406, limits=(24, 35), wavelength2=1.5444,
                   textures=[Texture((1, 1, 1), 0.8, True)])

    def test_layer_paths_against_depth_integral_and_limits(self):
        from scipy.integrate import quad
        x = np.array([4., 25., 70., 120.])
        for incidence in (None, 1.5):
            for mu in (0., 1e-10, 240., 5e4):
                paths = FilmGeometry(800., mu, incidence).paths(x)
                for j, angle in enumerate(x):
                    alpha = incidence or angle / 2
                    beta = angle - alpha
                    sin_in, sin_out = np.sin(np.deg2rad([alpha, beta]))
                    rate = mu * 1e-4 * (1/sin_in + 1/sin_out)
                    integral = quad(lambda z: np.exp(-rate*z) / sin_in, 0, 0.8)[0]
                    self.assertAlmostEqual(paths.film_path_um[j], integral, places=9)
                    self.assertAlmostEqual(paths.transmission[j], np.exp(-rate*0.8))
                    self.assertAlmostEqual(paths.bulk_factor[j], 2*sin_out / (sin_in + sin_out))
                    self.assertAlmostEqual(paths.exit_deg[j], beta)
        thick = FilmGeometry(100000., 10000.).paths(x)
        np.testing.assert_allclose(thick.film_path_um, 0.5)
        np.testing.assert_allclose(thick.transmission, 0, atol=1e-80)
        np.testing.assert_allclose(thick.bulk_factor, 1)

    def test_tilted_texture_against_independent_azimuth_integral(self):
        from scipy.integrate import quad
        psi = np.deg2rad([13., 44., 25.])
        gamma = np.deg2rad([0., 38., 90.])
        lines = Reflections(np.array([1., 2., 3.]), np.ones(3), np.arange(3), np.cos(gamma)**2)
        for r in (0.2, 0.72, 1., 1.4, 5.):
            _, intensity = lines.lines(r, psi)
            for i, (tilt, pole) in enumerate(zip(psi, gamma)):
                def density(phi):
                    cos = np.cos(tilt)*np.cos(pole) + np.sin(tilt)*np.sin(pole)*np.cos(phi)
                    return (r*r*cos**2 + (1 - cos**2)/r)**-1.5
                self.assertAlmostEqual(intensity[i], quad(density, 0, np.pi)[0] / np.pi, places=7)
            np.testing.assert_allclose(lines.lines(r, np.zeros(3))[1], lines.lines(r)[1])

    def test_gixrd_with_scan_substrate_and_fixed_or_free_scale(self):
        scan, phases, layer, ref = simulated_gixrd()
        settings = dict(cells=True, wavelength2=1.5444, geometry=layer,
                        textures=[Texture((1, 1, 1), 0.85, True), Texture((0, 0, 1), 0.85, True)])
        fit = refine(scan, phases, 1.5406, substrate=ref, **settings)
        np.testing.assert_allclose(fit.fractions, [0.62, 0.38], atol=0.002)
        np.testing.assert_allclose([t.r for t in fit.textures], [0.68, 0.78], atol=0.006)
        self.assertAlmostEqual(fit.substrate_scale, 1.25, delta=0.005)
        self.assertLess(fit.rwp, 0.05)
        self.assertEqual(fit.scale.shape, (2,))
        self.assertTrue(np.all(fit.fraction_sigma > 0))
        np.testing.assert_allclose(fit.emission.sum(axis=0), fit.contributions.sum(axis=1))
        np.testing.assert_allclose(fit.calculated, fit.background + fit.emission.sum(axis=0) + fit.substrate_curve)
        np.testing.assert_allclose(fit.substrate_curve, np.interp(fit.angle, ref.data.angle, ref.data.intensity)
                                   * fit.paths.transmission * fit.substrate_scale)
        fixed = refine(scan, phases, 1.5406, substrate=replace(ref, scale=1.25), **settings)
        self.assertEqual(fixed.substrate_scale, 1.25)
        self.assertAlmostEqual(*fixed.fraction_sigma, places=12)
        self.assertLess(fixed.fraction_sigma[0], fit.fraction_sigma[0])
        self.assertGreater(refine(scan, phases, 1.5406, **settings).rwp, 5 * fit.rwp)

    def test_cif_substrate_in_grazing_and_symmetric_geometry(self):
        phases = read_cif(CIF)
        # A separate, cubic polycrystalline substrate with sharper lines than the film.
        crystal = Crystal("Al", np.eye(3)*4.0495, np.array([[0, 0, 0], [0, .5, .5], [.5, 0, .5], [.5, .5, 0]]),
                          ("Al",)*4, np.ones(4), np.full(4, .3), 107.926)
        substrate = Substrate(crystal, "Al", fwhm=0.09)
        x = np.arange(20., 95., 0.03)
        def pattern(p, width):
            return profile(x, powder_lines(p, 1.5406, 16, x[-1]+4), 1.5406, 0, width, 0.5)
        mixture = sum(100 * f * pattern(p, 0.15) / (p.mass * p.volume)
                      for f, p in zip([0.42, 0.58], phases))
        for incidence in (None, 2.0):
            a = x/2 if incidence is None else incidence
            sa, sb = np.sin(np.radians(a)), np.sin(np.radians(x-a))
            transmission = np.exp(-0.035 * (1/sa + 1/sb))
            bulk = 2 * sb / (sa + sb)
            support = 0.01 * pattern(crystal, 0.09) * bulk * transmission
            film = mixture * (1-transmission)*bulk/(2 * 0.035)
            scan = Scan(x, 100 + 0.1*x + film + support)
            fit = refine(scan, phases, 1.5406, geometry=FilmGeometry(1000, 350, incidence), substrate=substrate)
            np.testing.assert_allclose(fit.fractions, [0.42, 0.58], atol=1e-6)
            np.testing.assert_allclose(fit.substrate_curve, support, rtol=1e-6)
            self.assertAlmostEqual(fit.substrate_scale, 0.01, places=8)
            self.assertLess(fit.rwp, 1e-7)

    def test_invalid_film_geometry_and_incompatible_references(self):
        for values in ((0, 200), (800, -1), (800, np.nan), (800, 200, 0), (800, 200, 90),
                       (800, 200, 0.25, 0.3)):
            with self.assertRaises(ValueError):
                FilmGeometry(*values)
        scan, phases, layer, ref = simulated_gixrd()
        with self.assertRaises(ValueError):
            layer.paths(np.array([1.55, 10]))
        for other in (replace(ref.data, wavelength=0.71), replace(ref.data, incidence_deg=0.5),
                      Scan(scan.angle[1:], scan.intensity[1:]), Scan(scan.angle, np.ones_like(scan.angle))):
            with self.assertRaises(ValueError):
                refine(scan, phases, 1.5406, geometry=layer, substrate=replace(ref, data=other))
        with self.assertRaises(ValueError):
            refine(scan, phases, 1.5406, substrate=ref)
        with self.assertRaises(ValueError):
            refine(scan, phases, 1.5406, geometry=replace(layer, mu_cm=1e6), substrate=ref)

    def simulator_dialog(self, locale="ru"):
        app = QApplication.instance() or QApplication([])
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        settings = QSettings(str(root / "test.ini"), QSettings.Format.IniFormat)
        self.addCleanup(set_language, language())
        with patch("studio.app.QSettings", return_value=settings):
            studio = Studio(demo=True, initial_scan=False, project=prepare_project(root / "demo", "Demo"),
                            ui_language=locale)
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

        return dialog, root, wait

    def test_portable_series_roundtrip_from_structure_editor(self):
        from studio.series_dialog import SeriesPreview
        from studio.structure_fit_dialog import StructureFitDialog
        from studio.structure_series import load_series

        dialog, root, wait = self.simulator_dialog("en")
        dialog.epitaxy.demo.click()
        wait()
        editor = StructureFitDialog(dialog, dialog.profile_params())
        self.addCleanup(editor.close)

        def finish():
            until = monotonic() + 30
            while editor.timer.isActive() and monotonic() < until:
                QApplication.processEvents()
                sleep(.01)
            self.assertFalse(editor.timer.isActive(), editor.status.text())

        editor.demo_xrr.click()
        finish()
        self.assertEqual(len(editor.xrr), 1)
        for variable, selected, initial, low, high in editor.inputs:
            active = (variable.layer, variable.field) == (1, "strain_pct")
            selected.setChecked(active)
            if active:
                initial.setValue(1.7)
                low.setValue(1.4)
                high.setValue(2.2)
        editor.run_button.click()
        finish()
        self.assertTrue(editor.apply.isEnabled(), editor.status.text())
        fit = editor.fit
        path = root / "SiGe portable.rfefit"
        with patch("studio.structure_fit_dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")):
            editor.save_series_button.click()
        finish()
        self.assertIs(editor.fit, fit)
        self.assertTrue(editor.apply.isEnabled())
        series = load_series(path)
        self.assertEqual(series.solution, (fit.refinement.estimates[0].value,))
        self.assertEqual(series.geometry.layers[1].strain_pct, 1.7)
        editor.reject()

        def preview(window):
            self.assertEqual(window.scans.rowCount(), 2)
            self.assertEqual(window.grid.rowCount(), 1)
            self.assertIn("Checksum verified", window.findChildren(QLabel)[0].text())
            self.assertTrue(window.resume.isChecked())
            if proceed:
                window.open_button.click()
            else:
                window.reject()
            return window.result()

        before = dialog.scan
        with patch("studio.rietveld_dialog.QFileDialog.getOpenFileName", return_value=(str(path), "")), \
                patch.object(SeriesPreview, "exec", preview):
            proceed = False
            dialog.epitaxy.open_series.click()
            wait()
            self.assertIs(dialog.scan, before)
            self.assertIn("Opening cancelled", dialog.status.text())
            proceed = True
            dialog.epitaxy.open_series.click()
            wait()
        self.assertIsNot(dialog.scan, before)
        self.assertIn("Loaded GIXRD 1 and XRR 1", dialog.status.text())
        restored = StructureFitDialog(dialog, dialog.profile_params())
        self.addCleanup(restored.close)
        variable, initial = next((v, start) for v, checked, start, *_ in restored.inputs if checked.isChecked())
        self.assertEqual(variable, series.variables[0])
        self.assertAlmostEqual(initial.value(), series.solution[0], places=6)
        self.assertEqual(len(restored.xrr), 1)
        self.assertFalse(restored.apply.isEnabled())

    def test_demo_ui_cif_graphs_export_and_reset(self):
        dialog, root, wait = self.simulator_dialog()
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

    def test_epitaxial_refinement_preview_apply_cancel_and_export(self):
        from studio.structure_fit_dialog import StructureFitDialog
        dialog, root, wait = self.simulator_dialog("en")
        controls = dialog.epitaxy
        self.assertFalse(controls.refine.isEnabled())
        controls.demo.click()
        wait()
        self.assertTrue(controls.refine.isEnabled())
        stack = dialog.film.stack
        self.assertEqual(controls.refine.text(), "Refine layers…")

        def finish(editor):
            until = monotonic() + 120
            while editor.timer.isActive() and monotonic() < until:
                QApplication.processEvents()
                sleep(0.01)
            self.assertFalse(editor.timer.isActive(), editor.status.text())

        def apply(editor):
            self.assertEqual(sum(not editor.grid.isRowHidden(i) for i in range(len(editor.inputs))), 7)
            self.assertFalse(editor.inputs[6][1].isChecked())
            self.assertFalse(editor.optical.isEnabled())
            editor.select(False)
            self.assertFalse(editor.run_button.isEnabled())
            editor.offset.click()
            self.assertTrue(editor.run_button.isEnabled())
            editor.inputs[0][3].setValue(5.5)
            editor.run_button.click()
            self.assertIn("bounds", editor.status.text())
            self.assertFalse(editor.apply.isEnabled())
            editor.inputs[0][3].setValue(4.25)
            editor.run_button.click()
            editor.stop.click()
            finish(editor)
            self.assertFalse(editor.apply.isEnabled())
            self.assertIn("stopped", editor.status.text())
            editor.run_button.click()
            finish(editor)
            self.assertTrue(editor.apply.isEnabled(), editor.status.text())
            self.assertIs(dialog.film.stack, stack)
            self.assertEqual(len(editor.curve.listDataItems()), 3)
            self.assertIn("Correlated", editor.grid.item(0, 7).text())
            self.assertIn("Weak", editor.grid.item(6, 7).text())
            self.assertIn("2 ·", editor.grid.item(0, 7).toolTip())
            editor.apply.click()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", apply):
            dialog.refine_structure()
        fit = dialog.refinement
        self.assertTrue(dialog.export.isEnabled())
        self.assertIs(dialog.film.stack, fit.geometry)
        self.assertLess(fit.rwp, 0.035)
        self.assertGreater(fit.refinement.initial_rwp, 0.3)
        self.assertAlmostEqual(fit.period_nm, 9, delta=0.005)
        self.assertAlmostEqual(fit.geometry.layers[1].strain_pct, 1.8, delta=0.02)
        self.assertAlmostEqual(fit.geometry.layers[1].roughness_nm, 0.35, delta=0.07)
        self.assertIn("warnings", dialog.status.text())

        def cancel(editor):
            self.assertIs(editor.fit, fit)
            editor.inputs[1][1].setChecked(False)
            self.assertIsNone(editor.fit)
            self.assertFalse(editor.apply.isEnabled())
            self.assertFalse(editor.inputs[1][2].isEnabled())
            editor.reject()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", cancel):
            dialog.refine_structure()
        self.assertIs(dialog.refinement, fit)
        self.assertIs(dialog.film.stack, fit.geometry)
        out = root / "refined_structure.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(out), "")):
            dialog.export.click()
        with out.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        self.assertIn("initial_Rwp", [r[0] for r in rows if r])
        self.assertIn("initial_calculated", rows[-len(fit.angle) - 1])
        self.assertTrue(any("weak" in row for row in rows))
        controls.repeats.setValue(5)
        self.assertFalse(dialog.export.isEnabled())
        self.assertIsNone(dialog.refinement)

    def test_joint_epitaxy_import_angle_preview_and_csv(self):
        from studio.epitaxy import simulated_superlattice
        from studio.structure_fit_dialog import StructureFitDialog
        dialog, root, wait = self.simulator_dialog("en")
        dialog.epitaxy.demo.click()
        wait()
        scan, *_ = simulated_superlattice(43, incidence_deg=0.24)
        path = root / "low-angle.xy"
        np.savetxt(path, np.column_stack((scan.angle[::2], scan.intensity[::2])))

        def finish(editor):
            until = monotonic() + 120
            while editor.timer.isActive() and monotonic() < until:
                QApplication.processEvents()
                sleep(0.01)
            self.assertFalse(editor.timer.isActive(), editor.status.text())

        def apply(editor):
            self.assertEqual(editor.scan_picker.count(), 1)
            with patch("studio.structure_fit_dialog.QFileDialog.getOpenFileNames", return_value=([str(path)], "")):
                editor.open_scans()
                finish(editor)
                editor.open_scans()
                finish(editor)
            self.assertEqual(editor.scan_picker.count(), 2)
            self.assertIn("already listed", editor.status.text())
            self.assertEqual(editor.incidence.value(), 0)
            editor.run_button.click()
            finish(editor)
            self.assertIn("low-angle.xy", editor.status.text())
            self.assertFalse(editor.apply.isEnabled())
            editor.incidence.setValue(.24)
            editor.select(False)
            _, enabled, start, *_ = editor.inputs[0]
            enabled.setChecked(True)
            start.setValue(4.9)
            editor.run_button.click()
            finish(editor)
            self.assertTrue(editor.apply.isEnabled(), editor.status.text())
            self.assertIn("Scans 2", editor.summary.text())
            self.assertIn("points 901", editor.scan_metrics.text())
            self.assertEqual(len(editor.curve.listDataItems()), 3)
            editor.scan_picker.setCurrentIndex(0)
            self.assertIn("points 1801", editor.scan_metrics.text())
            self.assertFalse(editor.incidence.isEnabled())
            editor.apply.click()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", apply):
            dialog.refine_structure()
        result = dialog.refinement
        self.assertEqual(len(result.scans), 2)
        self.assertEqual(dialog.film.incidence.value(), 2.5)
        self.assertTrue(dialog.export.isEnabled())
        self.assertIn("Joint refinement of 2 scans", dialog.status.text())
        target = root / "combined.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(target), "")):
            dialog.export.click()
        with target.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        self.assertIn(["scan", "low-angle.xy", "incidence_deg", "0.24"], rows)
        self.assertEqual(sum("initial_calculated" in row for row in rows), 2)

        def discard(editor):
            self.assertEqual(editor.fit.scans[1].fit.geometry.incidence_deg, .24)
            editor.scan_picker.setCurrentIndex(1)
            editor.remove_scan.click()
            self.assertEqual(editor.scan_picker.count(), 1)
            editor.reject()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", discard):
            dialog.refine_structure()
        self.assertIs(dialog.refinement, result)
        self.assertEqual(len(dialog.extra_gixrd_scans), 1)
        dialog.set_scan(dialog.scan, "replacement", dialog.wave.value())
        self.assertEqual(dialog.extra_gixrd_scans, ())

    def test_joint_xrr_import_fit_export_and_reopen(self):
        from studio.epitaxy import simulated_xrr
        from studio.structure_fit_dialog import StructureFitDialog
        dialog, root, wait = self.simulator_dialog("en")
        dialog.epitaxy.demo.click()
        wait()
        data = simulated_xrr()
        alpha = data.coordinates(CU_KA.alpha1)
        qz = 4 * np.pi * np.sin(np.deg2rad(alpha)) / CU_KA.alpha1
        path = root / "reflectivity.xrr"
        np.savetxt(path, np.column_stack((qz, data.scan.intensity, data.sigma())))
        stack = dialog.film.stack

        def finish(editor):
            until = monotonic() + 120
            while editor.timer.isActive() and monotonic() < until:
                QApplication.processEvents()
                sleep(0.01)
            self.assertFalse(editor.timer.isActive(), editor.status.text())

        def apply(editor):
            with patch("studio.structure_fit_dialog.QFileDialog.getOpenFileNames", return_value=([str(path)], "")):
                editor.open_scans(xrr=True)
            finish(editor)
            self.assertEqual(editor.scan_picker.count(), 2)
            self.assertIn("1σ from file", editor.scan_metrics.text())
            self.assertFalse(editor.xrr_normalized.isEnabled())
            self.assertTrue(editor.curve.getAxis("left").logMode)
            editor.xrr_axis.setCurrentIndex(2)
            editor.xrr_resolution.setValue(.012)
            editor.xrr_footprint.setValue(.15)
            editor.select(False)
            self.assertTrue(editor.optical.isEnabled())
            editor.optical.click()
            density, use_density, density_start, *_ = editor.inputs[7]
            use_density.setChecked(True)
            density_start.setValue(.67)
            absorption, use_absorption, absorption_start, *_ = editor.inputs[8]
            use_absorption.setChecked(True)
            absorption_start.setValue(170)
            _, enabled, start, *_ = editor.inputs[0]
            enabled.setChecked(True)
            start.setValue(4.93)
            editor.run_button.click()
            finish(editor)
            self.assertTrue(editor.apply.isEnabled(), editor.status.text())
            self.assertIs(dialog.film.stack, stack)
            self.assertIn("GIXRD 1 + XRR 1", editor.summary.text())
            self.assertIn("points 601", editor.scan_metrics.text())
            self.assertEqual(len(editor.curve.listDataItems()), 3)
            self.assertLess(editor.fit.xrr[0].fit.rwp, .007)
            self.assertEqual(density.field, "density_e_a3")
            self.assertEqual(absorption.field, "mu_cm")
            self.assertGreater(float(editor.grid.item(7, 6).text()), 0)
            self.assertGreater(float(editor.grid.item(8, 6).text()), 0)
            editor.scan_picker.setCurrentIndex(0)
            self.assertFalse(editor.curve.getAxis("left").logMode)
            editor.apply.click()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", apply):
            dialog.refine_structure()
        result = dialog.refinement
        self.assertIn("GIXRD 1 + XRR 1", dialog.status.text())
        self.assertAlmostEqual(result.geometry.layers[0].thickness_nm, 5, delta=.01)
        self.assertAlmostEqual(result.geometry.layers[0].critical_deg, .22, delta=.001)
        self.assertAlmostEqual(result.geometry.layers[0].mu_cm, 150, delta=12)
        self.assertEqual(dialog.xrr_scans[0].axis, "qz")
        target = root / "joint_xrr.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(target), "")):
            dialog.export.click()
        with target.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        self.assertIn(["xrr_count", "1"], rows)
        self.assertIn(["XRR", "reflectivity.xrr"], rows)
        self.assertEqual(rows[-602][0:2], ["alpha_deg", "qz_A-1"])
        self.assertEqual(rows[-602][-1], "instrument_reflectivity")

        def discard(editor):
            editor.scan_picker.setCurrentIndex(1)
            self.assertTrue(editor.fit.xrr)
            self.assertEqual(editor.xrr_axis.currentIndex(), 2)
            editor.remove_scan.click()
            self.assertEqual(editor.scan_picker.count(), 1)
            self.assertFalse(editor.optical.isChecked())
            self.assertTrue(editor.grid.isRowHidden(7))
            editor.reject()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", discard):
            dialog.refine_structure()
        self.assertIs(dialog.refinement, result)
        self.assertEqual(len(dialog.xrr_scans), 1)
        dialog.set_scan(dialog.scan, "replacement", dialog.wave.value())
        self.assertEqual(dialog.xrr_scans, ())

    def test_joint_clock_offset_and_correlated_timestamps_on_simulator(self):
        from studio.energy_calibration_dialog import CalibrationDialog, CorrelationDialog, UncertaintyDialog
        from studio.fit_diagnostics import FitDiagnosticsDialog
        from studio.structure_fit_dialog import StructureFitDialog
        dialog, root, wait = self.simulator_dialog("en")
        dialog.epitaxy.decay_demo.click()
        wait()
        original = dialog.extra_gixrd_scans[0].timeline
        self.assertGreater(np.diff(original.times).max(), 1.)

        def explore(window):
            self.assertEqual(window.tau.value(), 60.)
            self.assertGreater(window.pairs.rowCount(), 4)
            # Adjacent GIXRD and reverse-XRR scans are a minute apart.
            self.assertAlmostEqual(float(window.pairs.item(1, 5).text()), .8/np.e, places=4)
            window.scope.setCurrentIndex(1)
            self.assertEqual(float(window.pairs.item(1, 5).text()), 0.)
            window.tau.setValue(20.)
            window.reject()
            return window.result()

        def calibrate(window):
            controls = window.points
            self.assertTrue(controls.refine_clock.isChecked())
            self.assertEqual(controls.rho.value(), .8)
            with patch.object(CorrelationDialog, "exec", explore):
                controls.preview.click()
            self.assertEqual(controls.tau.value(), 60.)
            self.assertEqual(controls.scope.currentText(), "Across the series")
            controls.scope.setCurrentIndex(1)
            self.assertTrue(window.calibration.clock.per_scan)
            controls.scope.setCurrentIndex(0)
            controls.upper.setValue(60.)
            self.assertFalse(window.apply.isEnabled())
            self.assertIn("clock offset bounds", window.status.text())
            controls.refine_clock.click()
            self.assertFalse(controls.upper.isEnabled())
            self.assertTrue(window.apply.isEnabled(), window.status.text())
            controls.upper.setValue(45.)
            controls.refine_clock.click()
            self.assertTrue(window.apply.isEnabled(), window.status.text())
            window.apply.click()
            return window.result()

        def inspect(window):
            self.assertEqual(window.grid.item(2, 0).text(), "Whole series")
            self.assertEqual(window.grid.item(2, 1).text(), "Clock offset, s")
            self.assertGreater(float(window.grid.item(2, 5).text()), 0)
            window.accept()
            return window.result()

        def fit(editor):
            with patch.object(CalibrationDialog, "exec", calibrate):
                editor.edit_calibration()
            editor.run_button.click()
            until = monotonic() + 600
            while editor.timer.isActive() and monotonic() < until:
                QApplication.processEvents()
                sleep(.01)
            self.assertTrue(editor.apply.isEnabled(), editor.status.text())
            report = editor.fit.refinement
            self.assertIn("Δt", editor.summary.text())
            self.assertEqual(report.clock.status, "ok")
            self.assertAlmostEqual(report.clock.value, 24., delta=5.)
            self.assertGreater(report.clock.timing, 0.)
            self.assertLess(report.clock.stderr, 5.)
            self.assertLess(report.final_rwp, .001)
            self.assertGreater(report.clock_information.fraction, 0)
            self.assertLessEqual(report.clock_information.fraction, 1)
            np.testing.assert_allclose(report.correlations.diagonal(), np.ones(3))
            diagnostics = FitDiagnosticsDialog(editor, report)
            self.assertEqual(diagnostics.grid.rowCount(), 3)
            diagnostics.grid.setCurrentCell(0, 2)
            self.assertIn("Clock offset", diagnostics.detail.text())
            self.assertIn("Δt", diagnostics.score.text())
            diagnostics.reject()
            for item, actual in zip(report.estimates[:2], (-1.35, 1.75), strict=True):
                self.assertAlmostEqual(item.value, actual, delta=.01)
            for item in (*report.estimates, *report.differences):
                self.assertAlmostEqual(item.stderr**2, item.statistical**2 + item.calibration**2 + item.timing**2)
            self.assertEqual(editor.series_clock().offset_s, 0.)
            with patch.object(UncertaintyDialog, "exec", inspect):
                editor.show_uncertainty()
            editor.apply.click()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", fit):
            dialog.refine_structure()
        report = dialog.refinement.refinement
        self.assertIsNone(dialog.energy_calibration)
        self.assertEqual(original, dialog.extra_gixrd_scans[0].timeline)
        for s in (*dialog.extra_gixrd_scans, *dialog.xrr_scans):
            self.assertEqual(s.calibration.clock.offset_s, report.clock.value)
            self.assertEqual(s.calibration.clock.rho, .8)
            self.assertEqual(s.calibration.clock.correlation_time_s, 60.)
        saved = root / "clock.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(saved), "")):
            dialog.export.click()
        with saved.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        clock = next(row for row in rows if row[:1] == ["clock_offset_s"])
        self.assertEqual(float(clock[1]), report.clock.value)
        self.assertEqual(clock[clock.index("correlation_scope")+1], "series")
        self.assertEqual(float(clock[clock.index("timestamp_correlation")+1]), .8)
        self.assertEqual(float(clock[clock.index("correlation_time_s")+1]), 60.)
        self.assertEqual(clock[clock.index("correlation_model")+1], "exponential")
        self.assertTrue(any("signed_correlation" in row for row in rows))
        self.assertTrue(any("clock_information_fraction" in row for row in rows))
        headers = [i for i, row in enumerate(rows) if "corrected_time_min" in row and "observed" in row]
        self.assertEqual(len(headers), 4)
        for i in headers:
            point = dict(zip(rows[i], rows[i+1], strict=True))
            self.assertAlmostEqual(60*(float(point["corrected_time_min"]) - float(point["time_min"])),
                                   report.clock.value)
        reopen = StructureFitDialog(dialog, dialog.profile_params())
        self.assertEqual(reopen.series_clock().offset_s, report.clock.value)
        for variable, selected, initial, *_ in reopen.inputs:
            if variable.field == "edge_shift_ev":
                self.assertAlmostEqual(initial.value(), report.estimates[variable.layer].value, places=5)
        reopen.reject()

        # Redrawing just one calibrated scan must not re-estimate the shared offset.
        data = dialog.extra_gixrd_scans[0]
        geometry, model = dialog.refinement.geometry, dialog.refinement.model
        dialog.set_scan(data.scan, data.name, data.scan.wavelength)
        dialog.film.set_stack(replace(geometry, incidence_deg=data.incidence_deg))
        dialog.epitaxy.set_model(model)
        dialog.dispersion_formula = "Si"
        dialog.energy_calibration = data.calibration
        dialog.scan_timeline = data.timeline
        dialog.scan_time_min = data.time_min
        dialog.energy_fwhm_ev = data.energy_fwhm_ev
        dialog.calculate.click()
        wait()
        self.assertIsNotNone(dialog.refinement, dialog.status.text())
        self.assertIsNone(dialog.refinement.refinement)
        self.assertEqual(dialog.refinement.calibration.clock.offset_s, report.clock.value)
        self.assertTrue(dialog.energy_calibration.clock.refine)

    def test_exposure_timing_simulator_csv_and_uncertainty(self):
        from studio.energy_calibration_dialog import CalibrationDialog, ScanClockDialog, UncertaintyDialog
        from studio.structure_fit_dialog import StructureFitDialog
        dialog, root, wait = self.simulator_dialog("en")
        dialog.epitaxy.exposure_demo.click()
        wait()

        def clock(window):
            self.assertAlmostEqual(window.exposure.value(), 3.)
            self.assertAlmostEqual(window.time_sigma.value(), .4)
            self.assertIn("timing contribution", window.status.text())
            window.first.setValue(39.99)
            self.assertFalse(window.apply.isEnabled())
            self.assertIn("±3σ", window.status.text())
            window.first.setValue(19)
            path = root / "point-times.csv"
            times = np.linspace(19, 9, 121)
            path.write_text("time_min\n" + "".join(f"{t}\n" for t in times))
            with patch("studio.energy_calibration_dialog.QFileDialog.getOpenFileName", return_value=(str(path), "")):
                window.load.click()
            self.assertTrue(window.exposure.isEnabled())
            self.assertEqual(window.timeline.exposure_s, 3.)
            self.assertEqual(window.timeline.time_sigma_s, .4)
            path = CIF.with_name("Ge-exposure.csv")
            with patch("studio.energy_calibration_dialog.QFileDialog.getOpenFileName", return_value=(str(path), "")):
                window.load.click()
            self.assertFalse(window.exposure.isEnabled())
            self.assertFalse(window.time_sigma.isEnabled())
            self.assertEqual(window.timeline.time_sigma_s[0], .2)
            self.assertEqual(window.timeline.exposure_s[-1], 3.)
            self.assertTrue(window.apply.isEnabled(), window.status.text())
            window.apply.click()
            return window.result()

        def calibrate(window):
            with patch.object(ScanClockDialog, "exec", clock):
                window.edit_clock(3)
            self.assertEqual(window.clocks[3].exposure_s[0], 2.)
            self.assertTrue(window.apply.isEnabled(), window.status.text())
            window.apply.click()
            return window.result()

        def inspect(window):
            self.assertEqual(window.grid.horizontalHeaderItem(5).text(), "Timing 1σ")
            self.assertGreater(float(window.grid.item(0, 5).text()), 0)
            self.assertGreater(float(window.pairs.item(0, 4).text()), 0)
            window.accept()
            return window.result()

        def fit(editor):
            with patch.object(CalibrationDialog, "exec", calibrate):
                editor.edit_calibration()
            editor.run_button.click()
            until = monotonic() + 600
            while editor.timer.isActive() and monotonic() < until:
                QApplication.processEvents()
                sleep(.01)
            self.assertTrue(editor.apply.isEnabled(), editor.status.text())
            report = editor.fit.refinement
            self.assertLess(report.final_rwp, .007)
            for estimate, actual in zip(report.estimates, (-1.35, 1.75), strict=True):
                self.assertAlmostEqual(estimate.value, actual, delta=.04)
            for item in (*report.estimates, *report.differences):
                self.assertGreater(item.timing, 0)
                self.assertAlmostEqual(item.stderr**2, item.statistical**2+item.calibration**2+item.timing**2, places=12)
            for result in (*editor.fit.scans[1:], *editor.fit.xrr):
                self.assertGreater(result.fit.timing_sigma.max(), 0)
                self.assertTrue(np.all(result.fit.effective_sigma > 0))
            self.assertIsNone(editor.fit.scans[0].fit.timing_sigma)
            with patch.object(UncertaintyDialog, "exec", inspect):
                editor.show_uncertainty()
            editor.apply.click()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", fit):
            dialog.refine_structure()
        saved = root / "exposure.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(saved), "")):
            dialog.export.click()
        with saved.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        for field in ("energy_1_timing_1sigma_eV", "timing_1sigma", "timing_1sigma_eV", "signal_timing_1sigma"):
            self.assertTrue(any(field in row for row in rows), field)
        i = next(i for i, row in enumerate(rows) if "energy_timing_1sigma_eV" in row)
        point = dict(zip(rows[i], rows[i+1], strict=True))
        self.assertEqual(float(point["time_1sigma_s"]), .2)
        self.assertEqual(float(point["exposure_s"]), 2.)
        self.assertGreater(float(point["effective_1sigma"]), float(point["sigma"]))
        self.assertEqual(dialog.xrr_scans[0].timeline.exposure_s[0], 2.)

    def test_within_scan_clock_edit_and_joint_fit(self):
        from studio.edge_dialog import EdgeDialog
        from studio.energy_calibration_dialog import CalibrationDialog, ScanClockDialog
        from studio.structure_fit_dialog import StructureFitDialog
        dialog, root, wait = self.simulator_dialog("en")
        dialog.epitaxy.timed_demo.click()
        wait()

        def clock(window):
            self.assertEqual(window.first.value(), 19)
            self.assertEqual(window.last.value(), 9)
            self.assertTrue(window.apply.isEnabled())
            self.assertIn("321 points", window.status.text())
            low, high = window.graph.viewRange()[1]
            self.assertLess(high-low, .1)
            self.assertTrue(low < 11101.8 < 11101.825 < high)
            window.first.setValue(41)
            self.assertFalse(window.apply.isEnabled())
            window.first.setValue(19)
            path = root / "times.csv"
            with patch("studio.energy_calibration_dialog.QFileDialog.getOpenFileName", return_value=(str(path), "")):
                path.write_text("time_min\n1\n2\n", encoding="utf-8")
                window.load.click()
                self.assertFalse(window.apply.isEnabled())
                path.write_text("time_min\n" + "\n".join(map(str, np.linspace(19, 9, 321))), encoding="utf-8")
                window.load.click()
            self.assertEqual(len(window.timeline.times), 321)
            self.assertFalse(window.first.isEnabled())
            self.assertTrue(window.apply.isEnabled())
            window.apply.click()
            return window.result()

        def calibrate(window):
            self.assertEqual(window.points.grid.rowCount(), 15)
            self.assertEqual(len(window.calibration.terms), 5)
            self.assertAlmostEqual(window.calibration.time_curvature, .001)
            window.points.time_squared.click()
            self.assertEqual(window.calibration.time_curvature, 0)
            window.points.time_squared.click()
            self.assertFalse(window.clock_buttons[0].isEnabled())
            self.assertTrue(window.clock_buttons[3].isEnabled())
            with patch.object(ScanClockDialog, "exec", clock):
                window.edit_clock(3)
            self.assertEqual(window.scan_minutes(3), 14.)
            self.assertFalse(window.times[3].isEnabled())
            self.assertTrue(window.apply.isEnabled(), window.status.text())
            window.apply.click()
            return window.result()

        def spectra(viewer):
            viewer.grid.setCurrentCell(4, 0)
            np.testing.assert_allclose(viewer.lines[4].drift_band, (11101.8, 11101.825), atol=1e-7, rtol=0)
            self.assertIn("E(t)", viewer.note.text())
            self.assertEqual(viewer.grid.item(4, 9).text(), "11101.80000 … 11101.82500")
            self.assertIn("11101.82500", viewer.grid.item(4, 1).toolTip())
            self.assertIsNone(viewer.lines[0].drift_band)
            viewer.reject()
            return viewer.result()

        def fit(editor):
            with patch.object(CalibrationDialog, "exec", calibrate):
                editor.edit_calibration()
            self.assertEqual(len(editor.xrr[0].timeline.times), 321)
            with patch.object(EdgeDialog, "exec", spectra):
                editor.open_spectra()
            editor.run_button.click()
            until = monotonic() + 480
            while editor.timer.isActive() and monotonic() < until:
                QApplication.processEvents()
                sleep(.01)
            self.assertTrue(editor.apply.isEnabled(), editor.status.text())
            report = editor.fit.refinement
            self.assertLess(report.final_rwp, .006)
            for estimate, actual in zip(report.estimates, (-1.35, 1.75), strict=True):
                self.assertAlmostEqual(estimate.value, actual, delta=.025)
                self.assertEqual(len(estimate.sensitivities), 5)
                self.assertGreater(estimate.calibration, 0)
            self.assertAlmostEqual(report.differences[0].value, 3.1, delta=.03)
            editor.apply.click()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", fit):
            dialog.refine_structure()
        saved = root / "timed.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(saved), "")):
            dialog.export.click()
        with saved.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        for field in ("energy_1_1sigma_eV", "drift_quadratic_eV_per_min2", "sensitivity_t2_per_eV"):
            self.assertTrue(any(field in row for row in rows), field)
        i = next(i for i, row in enumerate(rows) if "energy_1sigma_eV" in row)
        self.assertEqual(float(rows[i+1][-3]), 19)
        self.assertEqual(float(rows[i+321][-3]), 9)
        self.assertAlmostEqual(float(rows[i+1][-2]), float(rows[i+321][-2]), places=7)
        self.assertAlmostEqual(float(rows[i+1][-2])-float(rows[i+161][-2]), .025)
        editor = StructureFitDialog(dialog, dialog.profile_params())
        self.addCleanup(editor.close)
        window = CalibrationDialog(editor)
        self.addCleanup(window.close)
        self.assertEqual(window.clocks[3], dialog.xrr_scans[0].timeline)
        local = ScanClockDialog(window, 3)
        self.addCleanup(local.close)
        local.manual.click()
        self.assertEqual(local.timeline.times, (19, 9))
        local.last.setValue(7)
        local.reject()
        self.assertEqual(len(window.clocks[3].times), 321)
        self.assertEqual(dialog.xrr_scans[0].timeline.times[-1], 9)

    def test_multipoint_drift_simulator_editor_and_export(self):
        from studio.energy_calibration_dialog import CalibrationDialog, UncertaintyDialog
        from studio.structure_fit_dialog import StructureFitDialog
        dialog, root, wait = self.simulator_dialog("en")
        dialog.epitaxy.drift_demo.click()
        wait()
        path = Path(__file__).resolve().parents[1] / "examples/diffraction/Ge-drift.csv"

        def calibrate(window):
            self.assertEqual(window.tabs.currentIndex(), 1)
            self.assertEqual(window.points.grid.rowCount(), 9)
            self.assertAlmostEqual(window.calibration.rate, .012)
            self.assertIn("6 of 7", window.summary.text())
            window.selected[0].setChecked(True)
            self.assertFalse(window.apply.isEnabled())
            window.selected[0].setChecked(False)
            window.times[1].setValue(41)
            self.assertFalse(window.apply.isEnabled())
            window.times[1].setValue(4)
            window.points.grid.item(0, 0).setText("bad")
            self.assertFalse(window.apply.isEnabled())
            window.points.remove_row()
            window.points.append_row()
            window.name.clear()
            with patch("studio.energy_calibration_dialog.QFileDialog.getOpenFileName", return_value=(str(path), "")):
                window.points.load.click()
            self.assertEqual(window.name.text(), "Ge-drift")
            self.assertEqual(window.points.metrics.text().count("±"), 2)
            window.points.drift.click()
            self.assertEqual(window.calibration.rate, 0)
            window.points.drift.click()
            window.points.quadratic.click()
            self.assertEqual(len(window.calibration.terms), 3)
            window.points.quadratic.click()
            self.assertEqual(len(window.calibration.terms), 4)
            self.assertAlmostEqual(float(window.grid.item(1, 2).text()), 11101.8)
            self.assertAlmostEqual(float(window.grid.item(4, 2).text()), 11101.8)
            self.assertNotEqual(window.grid.item(1, 1).text(), window.grid.item(4, 1).text())
            self.assertTrue(window.apply.isEnabled(), window.status.text())
            window.apply.click()
            return window.result()

        def inspect(window):
            self.assertEqual(window.grid.columnCount(), 10)
            self.assertEqual(window.pairs.rowCount(), 1)
            window.accept()
            return window.result()

        def fit(editor):
            with patch.object(CalibrationDialog, "exec", calibrate):
                editor.edit_calibration()
            self.assertIsNone(editor.scans[0].calibration)
            self.assertEqual(editor.xrr[0].time_min, 10)
            editor.run_button.click()
            until = monotonic() + 420
            while editor.timer.isActive() and monotonic() < until:
                QApplication.processEvents()
                sleep(.01)
            self.assertTrue(editor.apply.isEnabled(), editor.status.text())
            report = editor.fit.refinement
            self.assertLess(report.final_rwp, .006)
            for estimate, actual in zip(report.estimates, (-1.35, 1.75), strict=True):
                self.assertAlmostEqual(estimate.value, actual, delta=.025)
                self.assertEqual(len(estimate.sensitivities), 4)
                self.assertGreater(estimate.calibration, 0)
            a, b = report.estimates
            direction = np.subtract(b.sensitivities, a.sensitivities)
            pair, = report.differences
            self.assertAlmostEqual(pair.calibration**2, direction @ editor.xrr[0].calibration.covariance @ direction)
            self.assertAlmostEqual(pair.value, 3.1, delta=.03)
            with patch.object(UncertaintyDialog, "exec", inspect):
                editor.show_uncertainty()
            editor.apply.click()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", fit):
            dialog.refine_structure()
        saved = root / "drift.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(saved), "")):
            dialog.export.click()
        with saved.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        for field in ("drift_eV_per_min", "sensitivity_t_per_eV", "coefficient_covariance_eV2", "residual_eV"):
            self.assertTrue(any(field in row for row in rows), field)
        i = next(i for i, row in enumerate(rows) if "raw_energy_eV" in row)
        self.assertEqual([float(r[6]) for r in rows[i+3:i+9]], [4, 16, 28, 10, 22, 36])
        for row in rows[i+1:i+9]:
            self.assertAlmostEqual(float(row[4]) - float(row[3]), float(row[7]))
        editor = StructureFitDialog(dialog, dialog.profile_params())
        self.addCleanup(editor.close)
        window = CalibrationDialog(editor)
        self.addCleanup(window.close)
        self.assertAlmostEqual(window.calibration.curvature, .008)
        self.assertEqual(window.scan_minutes(6), 36)
        window.times[6].setValue(38)
        window.reject()
        self.assertEqual(dialog.xrr_scans[2].time_min, 36)

    def test_reference_calibration_joint_shifts_and_uncertainty_export(self):
        from studio.energy_calibration_dialog import CalibrationDialog, UncertaintyDialog
        from studio.structure_fit_dialog import StructureFitDialog
        from studio.xray_dispersion import line_energy
        dialog, root, wait = self.simulator_dialog("en")
        dialog.epitaxy.calibration_demo.click()
        wait()
        path = root / "Ge.csv"
        x = np.linspace(11098.3, 11106.3, 81)
        np.savetxt(path, np.c_[x, np.tanh(x - 11102.3)], header="energy_eV,mu", comments="", delimiter=",")
        self.assertAlmostEqual(line_energy(dialog.extra_gixrd_scans[0].scan.wavelength), 11101.)

        def calibrate(window):
            self.assertFalse(window.selected[0].isChecked())
            window.select(False)
            self.assertFalse(window.apply.isEnabled())
            window.select(True)
            window.selected[0].setChecked(False)
            with patch("studio.energy_calibration_dialog.QFileDialog.getOpenFileName", return_value=(str(path), "")):
                window.load.click()
            self.assertAlmostEqual(window.measured.value(), 11102.3, places=4)
            self.assertAlmostEqual(window.calibration.sigma, .05)
            self.assertAlmostEqual(float(window.grid.item(1, 2).text()), 11101.8)
            self.assertAlmostEqual(float(window.grid.item(4, 2).text()), 11101.8)
            self.assertIn("6 of 7", window.summary.text())
            window.apply.click()
            return window.result()

        def inspect(window):
            self.assertEqual(window.grid.rowCount(), 2)
            self.assertEqual(window.pairs.rowCount(), 1)
            self.assertLess(float(window.pairs.item(0, 4).text()), .007)
            window.accept()
            return window.result()

        def fit(editor):
            with patch.object(CalibrationDialog, "exec", calibrate):
                editor.edit_calibration()
            self.assertIsNone(editor.scans[0].calibration)
            self.assertEqual(editor.scans[1].calibration, editor.xrr[0].calibration)
            editor.run_button.click()
            until = monotonic() + 240
            while editor.timer.isActive() and monotonic() < until:
                QApplication.processEvents()
                sleep(.01)
            self.assertTrue(editor.apply.isEnabled(), editor.status.text())
            self.assertFalse(editor.uncertainty.isHidden())
            self.assertLess(editor.fit.refinement.final_rwp, .006)
            for estimate, actual in zip(editor.fit.refinement.estimates, (-1.35, 1.75), strict=True):
                self.assertAlmostEqual(estimate.value, actual, delta=.025)
                self.assertLess(estimate.statistical, .006)
                self.assertAlmostEqual(estimate.calibration, .05, delta=.003)
                self.assertAlmostEqual(estimate.stderr, np.hypot(estimate.statistical, estimate.calibration))
            self.assertAlmostEqual(editor.fit.refinement.differences[0].value, 3.1, delta=.03)
            self.assertLess(editor.fit.refinement.differences[0].calibration, .001)
            with patch.object(UncertaintyDialog, "exec", inspect):
                editor.show_uncertainty()
            editor.apply.click()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", fit):
            dialog.refine_structure()
        saved = root / "calibrated.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(saved), "")):
            dialog.export.click()
        with saved.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        self.assertTrue(any("sensitivity_per_eV" in r for r in rows))
        self.assertTrue(any("shift_B_minus_A_eV" in r for r in rows))
        self.assertTrue(any(r and "Ge.csv" in r[-1] for r in rows))
        index = next(i for i, r in enumerate(rows) if "raw_energy_eV" in r)
        for i, r in enumerate(rows[index+1:index+9]):
            self.assertAlmostEqual(float(r[4]) - float(r[3]), 0. if i < 2 else .8)

        def reopen(editor):
            result = editor.fit
            with patch.object(CalibrationDialog, "exec", lambda d: d.reject()):
                editor.edit_calibration()
            self.assertIs(editor.fit, result)
            self.assertAlmostEqual(editor.input_energy.value(), 11101.)
            self.assertAlmostEqual(line_energy(result.scans[1].fit.waves[0].wavelength), 11101.8)
            with patch.object(CalibrationDialog, "exec", lambda d: (d.remove(), d.result())[1]):
                editor.edit_calibration()
            self.assertIsNone(editor.fit)
            self.assertFalse(any(s.calibration for s in (*editor.scans, *editor.xrr)))
            editor.reject()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", reopen):
            dialog.refine_structure()
        self.assertAlmostEqual(dialog.extra_gixrd_scans[0].calibration.offset, .8)
        self.assertAlmostEqual(line_energy(dialog.extra_gixrd_scans[0].scan.wavelength), 11101.)

    def test_joint_chemical_shifts_bandwidth_and_saved_result(self):
        from studio.edge_dialog import EdgeDialog
        from studio.structure_fit_dialog import StructureFitDialog
        dialog, root, wait = self.simulator_dialog("en")
        dialog.epitaxy.shift_demo.click()
        wait()
        self.assertEqual(len(dialog.extra_gixrd_scans), 3)
        self.assertEqual(len(dialog.xrr_scans), 3)

        def spectra(viewer):
            self.assertEqual(viewer.grid.rowCount(), 8)
            self.assertEqual(viewer.grid.item(2, 8).text(), "1.6")
            self.assertEqual(viewer.grid.item(5, 8).text(), "1.2")
            self.assertEqual(viewer.grid.currentRow(), 2)
            self.assertAlmostEqual(viewer.center.value(), 11103.1 + viewer.shift, places=3)
            viewer.layer.setCurrentIndex(1)
            viewer.focus.click()
            self.assertAlmostEqual(viewer.center.value(), 11104.85, delta=.04)
            self.assertIn("FWHM", viewer.note.text())
            viewer.reject()
            return viewer.result()

        def fit(editor):
            self.assertTrue(editor.shifts.isChecked())
            self.assertEqual(editor.bandwidth.value(), 1.6)
            editor.scan_picker.setCurrentIndex(4)
            self.assertEqual(editor.bandwidth.value(), 1.2)
            editor.bandwidth.setValue(2.)
            self.assertEqual(editor.xrr[0].energy_fwhm_ev, 2.)
            self.assertEqual(editor.xrr[1].energy_fwhm_ev, 1.2)
            editor.bandwidth.setValue(1.2)
            editor.scan_picker.setCurrentIndex(0)
            editor.bandwidth.setValue(.15)
            self.assertEqual(editor.scans[0].energy_fwhm_ev, .15)
            editor.bandwidth.setValue(0)
            editor.scan_picker.setCurrentIndex(1)
            editor.edge_elements[0].setCurrentIndex(editor.edge_elements[0].findData("Si"))
            _, check, start, low, high = editor.inputs[-2]
            check.setChecked(False)
            start.setValue(-.75)
            fixed, active = editor.starting_point()
            self.assertEqual(fixed.layers[0].edge_symbol, "Si")
            self.assertAlmostEqual(fixed.layers[0].edge_shift_ev, -.75)
            self.assertEqual(len(active), 1)
            self.assertFalse(low.isEnabled() or high.isEnabled())
            editor.edge_elements[0].setCurrentIndex(editor.edge_elements[0].findData("Ge"))
            editor.offset.click()
            self.assertEqual(start.value(), 0.)
            self.assertEqual(len(editor.starting_point()[1]), 2)
            editor.run_button.click()
            until = monotonic() + 240
            while editor.timer.isActive() and monotonic() < until:
                QApplication.processEvents()
                sleep(.01)
            self.assertTrue(editor.apply.isEnabled(), editor.status.text())
            result = editor.fit
            self.assertLess(result.refinement.final_rwp, .006)
            self.assertGreater(result.refinement.initial_rwp, .03)
            self.assertTrue(all(s.fit.rwp < s.initial_rwp for s in (*result.scans[1:], *result.xrr)))
            for i, (estimate, truth) in enumerate(zip(result.refinement.estimates, (-1.35, 1.75), strict=True)):
                self.assertEqual(estimate.variable.field, "edge_shift_ev")
                self.assertEqual(estimate.initial, 0)
                self.assertAlmostEqual(estimate.value, truth, delta=.035)
                self.assertGreater(estimate.stderr, 0)
                self.assertEqual(result.dispersion.shift("Ge", i), estimate.value)
            with patch.object(EdgeDialog, "exec", spectra):
                editor.open_spectra()
            editor.apply.click()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", fit):
            dialog.refine_structure()
        original = dialog.refinement
        path = root / "chemical.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")):
            dialog.export.click()
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        self.assertEqual(sum(r[-1:] == ["f(E-dE)"] for r in rows), 2)
        self.assertEqual(sum(r[-2:] == ["1.6", "Gaussian"] for r in rows), 3)
        self.assertEqual(sum(r[-2:] == ["1.2", "Gaussian"] for r in rows), 3)

        def discard(editor):
            self.assertIs(editor.fit, original)
            self.assertAlmostEqual(editor.geometry.layers[0].edge_shift_ev, -1.35, delta=.035)
            editor.bandwidth.setValue(.9)
            self.assertIsNone(editor.fit)
            editor.reject()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", discard):
            dialog.refine_structure()
        self.assertEqual(dialog.extra_gixrd_scans[0].energy_fwhm_ev, 1.6)
        self.assertIs(original, dialog.refinement)
        dialog.calculate.click()
        wait()
        self.assertEqual(dialog.refinement.dispersion.shifts, original.dispersion.shifts)

    def test_anomalous_preview_import_cancel_apply_and_export(self):
        from studio.edge_dialog import EdgeDialog
        from studio.structure_fit_dialog import StructureFitDialog
        dialog, root, wait = self.simulator_dialog("en")
        dialog.epitaxy.edge_demo.click()
        wait()
        self.assertEqual(len(dialog.extra_gixrd_scans), 2)
        self.assertEqual(len(dialog.xrr_scans), 2)
        saved = root / "Ge-hkl.csv"
        measured = root / "Ge-scan.csv"
        header = "energy_eV,f_prime,f_double_prime\n"
        measured.write_text(header + "11096,-9,.5\n11101,-10.606,.513\n11105,-11.616,3.896\n11109,-11,3.89\n")

        def inspect(viewer):
            self.assertEqual(viewer.symbol, "Ge")
            self.assertEqual(viewer.layer.currentIndex(), 1)
            self.assertEqual(viewer.grid.rowCount(), 6)
            self.assertEqual(viewer.grid.item(4, 5).text(), "—")
            self.assertEqual(viewer.center.value(), 11103.1)
            viewer.grid.setCurrentCell(3, 0)
            self.assertAlmostEqual(viewer.center.value(), 11105.)
            viewer.mode.setCurrentIndex(1)
            viewer.mode.setCurrentIndex(2)
            for mode in (3, 4, 5):
                viewer.mode.setCurrentIndex(mode)
                self.assertIn("cm⁻¹", viewer.readout.text())
            viewer.local.click()
            viewer.focus.click()
            self.assertAlmostEqual(viewer.center.value(), 11103.1)
            with patch("studio.edge_dialog.QFileDialog.getOpenFileName", return_value=(str(measured), "")):
                viewer.load.click()
            self.assertEqual(viewer.grid.item(3, 7).text(), measured.name)
            self.assertEqual(viewer.dispersion.curves[0].layer, 1)
            self.assertEqual(viewer.grid.item(0, 7).text(), "Henke")
            self.assertIn("4 of 6", viewer.note.text())
            viewer.reset.click()
            self.assertFalse(viewer.dispersion.curves)
            with patch("studio.edge_dialog.QFileDialog.getOpenFileName", return_value=(str(measured), "")):
                viewer.load.click()
            viewer.overview.click()
            with patch("studio.edge_dialog.QFileDialog.getSaveFileName", return_value=(str(saved), "")):
                viewer.export.click()
            viewer.reject()
            return viewer.result()

        def apply_curve(viewer):
            with patch("studio.edge_dialog.QFileDialog.getOpenFileName", return_value=(str(measured), "")):
                viewer.load.click()
            viewer.apply.click()
            return viewer.result()

        def apply_fit(editor):
            editor.scan_picker.setCurrentIndex(1)
            self.assertAlmostEqual(editor.input_energy.value(), 11101)
            editor.input_energy.setValue(11101.23)
            self.assertAlmostEqual(editor.input_energy.value(), 11101.23)
            editor.input_energy.setValue(0)
            self.assertIsNone(editor.scans[1].wavelength)
            with patch.object(EdgeDialog, "exec", inspect):
                editor.open_spectra()
            self.assertEqual(editor.correction_curves, ())
            with saved.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream, delimiter=";"))
            point = next(row for row in rows if row["scan_lines"] == "GIXRD 3, XRR 2")
            self.assertAlmostEqual(float(point["f_double_prime"]), 3.896)
            with patch.object(EdgeDialog, "exec", apply_curve):
                editor.open_spectra()
            self.assertEqual(len(editor.correction_curves), 1)
            editor.select(False)
            editor.optical.click()
            _, selected, start, *_ = editor.inputs[10]
            selected.setChecked(True)
            start.setValue(247)
            editor.run_button.click()
            until = monotonic() + 120
            while editor.timer.isActive() and monotonic() < until:
                QApplication.processEvents()
                sleep(.01)
            self.assertTrue(editor.apply.isEnabled(), editor.status.text())
            editor.compare.click()
            self.assertIn("Rwp (f₀)", editor.scan_metrics.text())
            self.assertEqual(len(editor.curve.listDataItems()), 4)
            editor.scan_picker.setCurrentIndex(4)
            self.assertFalse(editor.compare.isEnabled())
            editor.apply.click()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", apply_fit):
            dialog.refine_structure()
        self.assertTrue(dialog.refinement.dispersion.anomalous)
        self.assertAlmostEqual(dialog.refinement.geometry.layers[1].mu_cm, 300, delta=6)
        self.assertEqual(dialog.correction_curves[0].name, measured.name)
        dialog.calculate.click()
        wait()
        self.assertEqual(dialog.refinement.dispersion.curves, dialog.correction_curves)
        dialog.set_scan(dialog.scan, "replacement", dialog.wave.value())
        self.assertEqual(dialog.correction_curves, ())
        dialog.energy.setValue(11103.2)
        self.assertAlmostEqual(dialog.energy.value(), 11103.2)
        self.assertAlmostEqual(dialog.wave.value(), 1.11665284, places=6)

    def test_multi_wavelength_example_configures_and_applies_joint_fit(self):
        from studio.structure_fit_dialog import StructureFitDialog
        dialog, root, wait = self.simulator_dialog("en")
        dialog.epitaxy.energy_demo.click()
        wait()
        self.assertEqual(len(dialog.extra_gixrd_scans), 1)
        self.assertEqual(len(dialog.xrr_scans), 2)

        def finish(editor):
            until = monotonic() + 120
            while editor.timer.isActive() and monotonic() < until:
                QApplication.processEvents()
                sleep(0.01)
            self.assertFalse(editor.timer.isActive(), editor.status.text())

        def apply(editor):
            self.assertTrue(editor.energy_model.isChecked())
            self.assertEqual(editor.scan_picker.count(), 4)
            self.assertEqual(editor.substrate_formula.text(), "Si")
            editor.select(False)
            editor.optical.click()
            variable, use, start, *_ = editor.inputs[10]
            self.assertEqual(variable.field, "mu_cm")
            use.setChecked(True)
            start.setValue(245)
            editor.substrate_formula.clear()
            editor.run_button.click()
            self.assertIn("substrate formula", editor.status.text())
            editor.substrate_formula.setText("Si")
            editor.scan_picker.setCurrentIndex(1)
            self.assertIn("1.1 Å", editor.scan_energy.text())
            self.assertLess(editor.high_angle.value(), 51)
            editor.low_angle.setValue(34)
            editor.high_angle.setValue(41)
            editor.run_button.click()
            finish(editor)
            self.assertTrue(editor.apply.isEnabled(), editor.status.text())
            self.assertLess(editor.fit.refinement.final_rwp, .017)
            self.assertAlmostEqual(editor.fit.geometry.layers[1].mu_cm, 300, delta=8)
            self.assertGreater(float(editor.grid.item(10, 6).text()), 0)
            editor.apply.click()
            return editor.result()

        with patch.object(StructureFitDialog, "exec", apply):
            dialog.refine_structure()
        result = dialog.refinement
        self.assertIsNotNone(result.dispersion)
        self.assertEqual(dialog.dispersion_formula, "Si")
        self.assertEqual(dialog.extra_gixrd_scans[0].limits, (34, 41))
        target = root / "energies.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(target), "")):
            dialog.export.click()
        with target.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        self.assertIn(["optical_medium", "wavelength_A", "energy_keV", "delta", "beta", "mu_cm-1"], rows)
        self.assertIn(["dispersion", "Henke", "reference_wavelength_A", "1.5406", "substrate_formula", "Si"], rows)
        dialog.set_scan(dialog.scan, "replacement", dialog.wave.value())
        self.assertIsNone(dialog.dispersion_formula)

    def test_epitaxial_demo_controls_positions_export_and_mode_switch(self):
        from studio.stack_editor import StackEditor
        dialog, root, wait = self.simulator_dialog("en")
        controls = dialog.epitaxy
        controls.demo.click()
        wait()
        self.assertIs(dialog.settings.currentWidget(), controls, dialog.status.text())
        self.assertTrue(controls.active.isChecked())
        self.assertTrue(dialog.summary.isColumnHidden(7))
        self.assertFalse(dialog.film.open.isEnabled())
        self.assertEqual(controls.repeats.value(), 8)
        dialog.calculate.click()
        wait()
        self.assertTrue(dialog.export.isEnabled(), dialog.status.text())
        self.assertIn("Rwp", dialog.metrics.text())
        self.assertGreaterEqual(dialog.satellites.rowCount(), 6)
        self.assertEqual(dialog.satellites.item(0, 1).text(), "0")
        self.assertAlmostEqual(float(dialog.satellites.item(0, 2).text()), 55.717, delta=0.005)
        dialog.satellites.cellDoubleClicked.emit(0, 2)
        left, right = dialog.curve.viewRange()[0]
        self.assertLess(right - left, 1)
        self.assertEqual(len(dialog.curve.listDataItems()), 4)
        dialog.show_emission.click()
        controls.markers.click()
        controls.logarithmic.click()
        QApplication.processEvents()
        self.assertTrue(dialog.curve.getAxis("left").logMode)
        dialog.show_layers.click()
        self.assertEqual(len(dialog.curve.listDataItems()), 5)
        self.assertTrue(dialog.export.isEnabled())
        out = root / "superlattice.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(out), "")):
            dialog.export.click()
        with out.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        settings = dict(zip(rows[0][::2], rows[0][1::2]))
        self.assertEqual(settings["geometry"], "GIXRD_epitaxy_001")
        self.assertEqual(settings["repeats"], "8")
        self.assertAlmostEqual(float(settings["substrate_roughness_nm"]), 0.2)
        self.assertEqual(float(rows[4][-1]), 1.8)
        self.assertEqual(float(rows[4][-2]), 0.35)
        self.assertIn("cross_term", rows[-len(dialog.scan.angle) - 1])

        def edit(editor):
            self.assertEqual(editor.repeats, 8)
            self.assertEqual(len(editor.preview.listDataItems()), 3)
            editor.rough.setValue(3)
            self.assertFalse(editor.apply.isEnabled())
            editor.rough.setValue(0.16)
            editor.rough_sub.setValue(0.1)
            editor.grid.setCurrentCell(1, 0)
            editor.strain.setValue(1.1)
            self.assertTrue(editor.apply.isEnabled(), editor.status.text())
            editor.apply.click()
            return editor.result()

        with patch.object(StackEditor, "exec", edit):
            dialog.film.edit_stack()
        self.assertFalse(dialog.export.isEnabled())
        self.assertEqual(dialog.satellites.rowCount(), 0)
        self.assertEqual(dialog.film.stack.layers[0].roughness_nm, 0.16)
        self.assertEqual(dialog.film.stack.layers[1].strain_pct, 1.1)
        self.assertEqual(dialog.film.stack.substrate_roughness_nm, 0.1)
        controls.repeats.setValue(129)
        dialog.calculate.click()
        wait()
        self.assertIn("256", dialog.status.text())
        dialog.film.mode.setCurrentIndex(2)
        self.assertFalse(controls.active.isChecked())
        self.assertFalse(dialog.curve.getAxis("left").logMode)
        self.assertFalse(dialog.summary.isColumnHidden(7))
        self.assertTrue(dialog.film.open.isEnabled())
        self.assertTrue(dialog.satellites.isHidden())
        controls.active.click()
        dialog.demo()
        wait()
        self.assertFalse(controls.active.isChecked())
        self.assertEqual(dialog.film.mode.currentIndex(), 0)

    def test_wave_gixrd_editor_preview_fit_export_and_reset(self):
        from studio.stack_editor import StackEditor
        dialog, root, wait = self.simulator_dialog("en")
        controls = dialog.film
        controls.stack_demo.click()
        wait()
        self.assertEqual(controls.mode.currentText(), "Wave GIXRD", dialog.status.text())
        self.assertTrue(controls.edit.isVisible())
        self.assertFalse(controls.thickness.isVisible())
        self.assertEqual(controls.incidence.value(), 0.255)
        stack = controls.stack
        dialog.calculate.click()
        wait()
        self.assertTrue(dialog.export.isEnabled(), dialog.status.text())
        self.assertIn("R₁", dialog.metrics.text())
        self.assertEqual([item.name() for item in dialog.curve.listDataItems()][-2:], ["Layer 1", "Layer 3"])
        dialog.show_layers.click()
        self.assertEqual(len(dialog.curve.listDataItems()), 3)
        out = root / "layers.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(out), "")):
            dialog.export.click()
        with out.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        settings = dict(zip(rows[0][::2], rows[0][1::2]))
        self.assertEqual(settings["geometry"], "GIXRD_wave")
        self.assertEqual(settings["layer_count"], "3")
        self.assertEqual(settings["interference"], "True")
        self.assertAlmostEqual(float(settings["reflectivity_1"]), 0.69653, places=4)
        self.assertEqual([row[-1] for row in rows[8:11]], ["1", "spacer", "2"])
        point = dict(zip(rows[-len(dialog.scan.angle) - 1], map(float, rows[-1])))
        self.assertAlmostEqual(point["layer_1"] + point["layer_3"], point["film"])
        self.assertEqual(point["layer_2"], 0)
        self.assertGreater(point["layer_1_shift_1_deg"], 0.1)
        self.assertGreater(point["layer_3_path_2_um"], 0)

        def cancel(editor):
            self.assertEqual(len(editor.preview.listDataItems()), 2)
            self.assertEqual(editor.grid.rowCount(), 3)
            editor.depth.setValue(95)
            editor.add.click()
            self.assertEqual(editor.grid.rowCount(), 4)
            editor.down.click()
            self.assertEqual(editor.layers[1].phase, -1)
            editor.up.click()
            editor.remove.click()
            editor.reject()
            return editor.result()

        with patch.object(StackEditor, "exec", cancel):
            controls.edit_stack()
        self.assertIs(controls.stack, stack)
        self.assertTrue(dialog.export.isEnabled())

        def apply(editor):
            editor.phase.setCurrentIndex(1)
            self.assertFalse(editor.apply.isEnabled())
            self.assertIn("CIF", editor.status.text())
            editor.phase.setCurrentIndex(2)
            editor.angle.setValue(0.20)
            editor.interference.click()
            self.assertEqual(len(editor.preview.listDataItems()), 1)
            editor.critical_sub.setValue(0.28)
            editor.apply.click()
            return editor.result()

        with patch.object(StackEditor, "exec", apply):
            controls.edit_stack()
        self.assertFalse(dialog.export.isEnabled())
        self.assertFalse(controls.stack.interference)
        self.assertEqual(controls.stack.substrate_critical_deg, 0.28)
        self.assertEqual(controls.inputs()[0].incidence_deg, 0.20)
        dialog.summary.setCurrentCell(0, 0)
        dialog.remove_phase()
        self.assertEqual([layer.phase for layer in controls.stack.layers], [-1, -1, 0])
        dialog.set_scan(dialog.scan, "scan", CU_KA.alpha1)
        self.assertIsNone(controls.stack)
        controls.mode.setCurrentIndex(3)
        dialog.calculate.click()
        self.assertIn("Layers", dialog.status.text())

        def accept_defaults(editor):
            editor.apply.click()
            return editor.result()

        with patch.object(StackEditor, "exec", accept_defaults):
            controls.edit_stack()
        self.assertEqual(len(controls.stack.layers), 1)
        self.assertIsNone(controls.stack.layers[0].phase)

    def test_gixrd_dialog_and_export(self):
        dialog, root, wait = self.simulator_dialog("en")
        layer = dialog.film
        dialog.gi_demo.click()
        wait()
        self.assertIs(dialog.settings.currentWidget(), layer)
        self.assertEqual(layer.incidence.value(), 1.5)
        self.assertTrue(layer.open.isEnabled())
        self.assertFalse(layer.width.isEnabled())
        self.assertEqual(layer.scale.specialValueText(), "Auto")
        dialog.calculate.click()
        wait()
        self.assertTrue(dialog.export.isEnabled(), dialog.status.text())
        self.assertIn("Substrate scale", dialog.metrics.text())
        self.assertEqual(dialog.summary.rowCount(), 2)
        self.assertEqual([item.name() for item in dialog.curve.listDataItems()],
                         ["Measurement", "Calculated", "Background", "Film", "Substrate"])
        dialog.show_emission.click()
        self.assertEqual(len(dialog.curve.listDataItems()), 7)
        dialog.show_layers.click()
        self.assertEqual(len(dialog.curve.listDataItems()), 5)
        out = root / "gi.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(out), "")):
            dialog.export.click()
        with out.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        settings = dict(zip(rows[0][::2], rows[0][1::2]))
        self.assertEqual(settings["geometry"], "GIXRD")
        self.assertEqual(settings["mass_basis"], "crystalline_film")
        self.assertAlmostEqual(float(settings["substrate_scale"]), 1.25, delta=0.005)
        self.assertEqual(settings["substrate_type"], "scan")
        self.assertEqual(settings["substrate_refined"], "True")
        point = dict(zip(rows[7], map(float, rows[8])))
        self.assertAlmostEqual(point["film"] + point["substrate"] + point["background"], point["calculated"])
        self.assertAlmostEqual(point["film"], point["Kalpha1"] + point["Kalpha2"])
        self.assertAlmostEqual(point["transmission"], 0.452, delta=0.001)
        self.assertAlmostEqual(point["beta_deg"], 20 - dialog.refinement.zero - 1.5)

        layer.mu.setValue(245)
        self.assertFalse(dialog.export.isEnabled())
        self.assertIsNone(dialog.refinement)
        layer.remove.click()
        self.assertIsNone(layer.substrate)
        self.assertFalse(layer.scale.isEnabled())
        bare = root / "bare.xy"
        bare.write_text("20 1\n30 5\n40 1\n")
        with patch("studio.film_controls.QFileDialog.getOpenFileName", return_value=(str(bare), "")):
            layer.open.click()
            wait()
        self.assertEqual(layer.substrate.label, "bare.xy")
        dialog.calculate.click()
        wait()
        self.assertIn("cover", dialog.status.text())
        with (patch("studio.film_controls.QFileDialog.getOpenFileName", return_value=(str(CIF), "")),
              patch("studio.film_controls.QInputDialog.getItem", side_effect=lambda *a: (a[3][1], True))):
            layer.open.click()
            wait()
        self.assertTrue(layer.width.isEnabled())
        self.assertTrue(layer.substrate.label.endswith("3C-SiC"))
        layer.width.setValue(0.07)
        layer.scale.setValue(0.0123)
        layer.mode.setCurrentIndex(1)
        self.assertFalse(layer.incidence.isEnabled())
        geometry, substrate = layer.inputs()
        self.assertIsNone(geometry.incidence_deg)
        self.assertEqual(substrate.fwhm, 0.07)
        self.assertEqual(substrate.scale, 0.0123)
        layer.mode.setCurrentIndex(0)
        self.assertEqual(layer.inputs(), (None, None))
        dialog.set_scan(dialog.scan, "fixed omega", 1.5406)
        self.assertEqual(layer.mode.currentIndex(), 2)
        self.assertIsNone(layer.substrate)
        dialog.calculate.click()
        self.assertIn("thickness", dialog.status.text())
        dialog.demo()
        wait()
        self.assertEqual(layer.mode.currentIndex(), 0)
        self.assertFalse(layer.open.isEnabled())

    def test_film_ui_texture_selection_source_plots_and_csv(self):
        dialog, root, wait = self.simulator_dialog("en")
        self.assertFalse(dialog.texture_mode.isEnabled())
        dialog.film_demo.click()
        wait()
        self.assertTrue(dialog.doublet.isChecked(), dialog.status.text())
        self.assertEqual(dialog.texture_mode.currentIndex(), 2)
        self.assertEqual([s.value() for s in dialog.axis], [1, 1, 1])
        dialog.summary.setCurrentCell(1, 0)
        self.assertEqual([s.value() for s in dialog.axis], [0, 0, 1])
        dialog.texture_mode.setCurrentIndex(1)
        dialog.texture_r.setValue(0.78)
        dialog.summary.setCurrentCell(0, 0)
        self.assertEqual(dialog.texture_mode.currentIndex(), 2)
        self.assertAlmostEqual(dialog.texture_r.value(), 0.85)
        dialog.calculate.click()
        wait()
        self.assertTrue(dialog.export.isEnabled(), dialog.status.text())
        self.assertAlmostEqual(float(dialog.summary.item(0, 5).text()), 0.68, delta=0.005)
        self.assertAlmostEqual(float(dialog.summary.item(0, 8).text()), 0.05, delta=0.01)
        dialog.show_emission.click()
        self.assertEqual([item.name() for item in dialog.curve.listDataItems()],
                         ["Measurement", "Calculated", "Background", "Kα1", "Kα2"])
        self.assertEqual(dialog.export.text(), "Export CSV…")
        dialog.show_emission.click()
        self.assertEqual(len(dialog.curve.listDataItems()), 3)
        dialog.summary.setCurrentCell(1, 0)
        self.assertTrue(dialog.export.isEnabled())
        out = root / "film.csv"
        with patch("studio.rietveld_dialog.QFileDialog.getSaveFileName", return_value=(str(out), "")):
            dialog.export.click()
        with out.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        self.assertEqual(rows[0][-4:], ["wavelength2_A", "1.5444", "I2/I1", "0.5"])
        self.assertEqual(rows[3][-2:], ["wt_sigma_pp", "crystalline_wt_pct"])
        self.assertEqual(rows[4][5:8], ["1", "1", "1"])
        self.assertEqual(rows[5][5:10], ["0", "0", "1", "0.78", "False"])
        self.assertAlmostEqual(float(rows[4][-2]), 100 * dialog.refinement.fraction_sigma[0])
        self.assertEqual(rows[7][-2:], ["Kalpha1", "Kalpha2"])
        last = list(map(float, rows[-1]))
        self.assertAlmostEqual(last[2], last[4] + last[-2] + last[-1])

        dialog.axis[-1].setValue(0)
        self.assertFalse(dialog.export.isEnabled())
        dialog.calculate.click()
        wait()
        self.assertIn("(0 0 0)", dialog.status.text())
        dialog.axis[-1].setValue(-1)
        dialog.remove_phase()
        self.assertEqual([s.value() for s in dialog.axis], [1, 1, 1])
        dialog.set_scan(dialog.scan, "import", 1.5418)
        self.assertFalse(dialog.doublet.isChecked())
        self.assertFalse(dialog.wave2.isEnabled())
        dialog.from_file.click()
        self.assertTrue(dialog.doublet.isChecked())
        self.assertAlmostEqual(dialog.wave.value(), 1.5406)
        dialog.ratio.setValue(0.43)
        dialog.copper.click()
        self.assertAlmostEqual(dialog.ratio.value(), 0.5)
        dialog.demo()
        wait()
        self.assertFalse(dialog.doublet.isChecked())
        self.assertFalse(dialog.from_file.isEnabled())
        self.assertEqual(dialog.texture_mode.currentIndex(), 0)
        dialog.set_scan(dialog.scan, "Mo", 0.7093)
        dialog.doublet.click()
        self.assertEqual(dialog.wave2.value(), 0)
        dialog.calculate.click()
        wait()
        self.assertIn("λ1 < λ2", dialog.status.text())
