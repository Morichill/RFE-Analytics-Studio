from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

import numpy as np
from periodictable import Ge, Si

from studio.crystal import read_cif
from studio.diffraction_io import CU_KA, Scan
from studio.epitaxy import (ScanInput, Superlattice, coherent_wave, epitaxy_rows, fit_epitaxy,
                            fit_epitaxy_series, satellite_positions, simulate_profile, simulated_superlattice,
                            simulated_xrr, simulated_energy_series)
from studio.gixrd_optics import Layer, Stack, _index_offsets, critical_from_density, electron_density, reflectivity
from studio.epitaxy_refinement import LayerVariable, ParameterSpace, optical_variables, suggested_variables, update_stack
from studio.xrr import XrrInput, XrrProfile, load_xrr
from studio.xray_dispersion import Dispersion


WAVE = CU_KA.alpha1


class EpitaxyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.phases = read_cif(Path(__file__).resolve().parents[1] / "examples/diffraction/Si-SiGe.cif")
        cls.stack = Stack(2.5, (Layer(5, 0, 0, 0), Layer(4, 0, 0, 1)), 0, 0)

    def external_angles(self, order):
        # Independent Bragg construction for an unstrained optically matched 9 nm motif.
        gz = 2 * np.pi * 3 / 5.431
        q_normal = gz + np.asarray(order) * 2 * np.pi / 90
        exit_sin = q_normal * WAVE / (2 * np.pi) - np.sin(np.deg2rad(2.5))
        return 2.5 + np.rad2deg(np.arcsin(exit_sin))

    def test_orders_lattice_sum_and_destructive_interference(self):
        m = np.array([-1, 0, 1, 1/8, 2/8, 3/8, 1.23])
        x = self.external_angles(m)
        single = coherent_wave(self.stack, self.phases, Superlattice(repeats=1), x, WAVE)
        wave = coherent_wave(self.stack, self.phases, Superlattice(repeats=8), x, WAVE)
        np.testing.assert_allclose(wave.order, m, atol=1e-12)
        np.testing.assert_allclose(np.diff(wave.q_normal[:3]), 2 * np.pi / 90)
        self.assertTrue(np.all(single.coherent[:3] > 1e-6))
        np.testing.assert_allclose(wave.coherent[:3], single.coherent[:3] * 64, rtol=1e-10)
        np.testing.assert_allclose(wave.independent, single.independent * 8, rtol=1e-10)
        self.assertLess(wave.coherent[3:6].max(), 1e-20)
        grating = (np.sin(8 * np.pi * m[-1]) / np.sin(np.pi * m[-1]))**2
        self.assertAlmostEqual(wave.coherent[-1] / single.coherent[-1], grating, places=10)

    def test_orders_at_turning_point_and_scan_end(self):
        actual = list(satellite_positions(np.arange(4.), np.array([100., 102., 102., 100.])))
        self.assertEqual(actual, [(100, 0), (101, 0.5), (102, 2), (101, 2.5), (100, 3)])

    def test_roughness_suppresses_satellites_and_preserves_central_order(self):
        x = self.external_angles([-1, 0, 1, 2])
        sigma = 0.6
        rough = replace(self.stack, layers=tuple(replace(layer, roughness_nm=sigma) for layer in self.stack.layers),
                        substrate_roughness_nm=sigma)
        a, b = [coherent_wave(s, self.phases, Superlattice(), x, WAVE) for s in (self.stack, rough)]
        expected = np.exp(-(np.array([-1, 0, 1, 2]) * 2 * np.pi * sigma / 9)**2)
        np.testing.assert_allclose(b.coherent / a.coherent, expected, rtol=1e-10)

    def test_homogeneous_split_is_invariant_and_strain_moves_peak(self):
        x = self.external_angles(np.linspace(-1.5, 1.5, 201))
        whole = Stack(2.5, (Layer(9, 0.22, 160, 0),), 0.3, 320)
        split = replace(whole, layers=(Layer(3, 0.22, 160, 0), Layer(6, 0.22, 160, 0)))
        strained = replace(whole, layers=(replace(whole.layers[0], strain_pct=1.5),))
        a, b, c = [coherent_wave(s, self.phases[:1], Superlattice(), x, WAVE) for s in (whole, split, strained)]
        np.testing.assert_allclose(a.coherent, b.coherent, rtol=1e-9, atol=1e-10)
        self.assertLess(x[c.coherent.argmax()], x[a.coherent.argmax()] - 0.5)
        self.assertLess(a.coherent[np.argmin(abs(a.order - 1))], 0.001 * a.coherent.max())

    def test_real_optical_fields_and_reciprocal_path(self):
        stack = Stack(0.25, (Layer(5, 0.22, 150, 0, 0.2), Layer(4, 0.24, 180, 1, 0.32, 1.2)),
                      0.31, 400, substrate_roughness_nm=0.25)
        x = np.linspace(49, 61, 321)
        waves = [coherent_wave(s, self.phases, Superlattice(), x, WAVE)
                 for s in (stack, replace(stack, interference=False))]
        self.assertGreater(abs(waves[0].reflectivity - waves[1].reflectivity), 0.01)
        self.assertTrue(np.isfinite(waves[0].coherent).all())
        self.assertFalse(np.allclose(waves[0].coherent, waves[1].coherent))
        with self.assertRaises(ValueError):
            coherent_wave(stack, self.phases, Superlattice(), [0.2], WAVE)

    def test_simulator_fit_and_doublet_export(self):
        scan, phases, stack, model = simulated_superlattice()
        fit = fit_epitaxy(scan, phases, stack, model, WAVE, fwhm=0.045, eta=0.15,
                          wavelength2=CU_KA.alpha2)
        self.assertLess(fit.rwp, 0.04)
        self.assertAlmostEqual(fit.period_nm, 9)
        np.testing.assert_allclose(fit.emission.sum(axis=0) + fit.background, fit.calculated)
        self.assertGreater(fit.calculated.max(), fit.independent.max() * 5)
        orders = [dict(satellite_positions(fit.angle, w.order)) for w in fit.waves]
        self.assertGreater(orders[1][0], orders[0][0])
        for order in (-1, 0, 1):
            center = orders[0][order]
            window = abs(fit.angle - center) < 0.08
            peak = fit.angle[window][fit.emission[0, window].argmax()]
            self.assertAlmostEqual(center, peak, delta=0.01)
        rows = list(epitaxy_rows(fit, phases, True))
        header = rows[-len(scan.angle) - 1]
        point = dict(zip(header, rows[-1000]))
        self.assertAlmostEqual(point["coherent"], point["independent_layers"] + point["cross_term"])
        self.assertAlmostEqual(point["coherent"], point["signal_1"] + point["signal_2"])
        self.assertNotIn("crystalline_wt_pct", str(rows[:10]))

    def test_nonuniform_scan_zero_and_affine_background(self):
        x = np.linspace(53, 58, 510)
        x[::2] += 0.002
        wave, = simulate_profile(x, self.stack, self.phases, Superlattice(), WAVE, zero=0.03, fwhm=0.05, eta=0)
        y = 16 * wave.coherent + 5 + 2 * x
        fit = fit_epitaxy(Scan(x, y), self.phases, self.stack, Superlattice(), WAVE,
                          zero=0.03, fwhm=0.05, eta=0, poisson=False)
        self.assertAlmostEqual(fit.scale, 16, places=9)
        self.assertLess(fit.rwp, 1e-12)
        self.assertIsNone(fit.emission)
        self.assertAlmostEqual(dict(satellite_positions(x, wave.order))[0], self.external_angles(0) + 0.03, places=5)

    def test_incompatible_inputs_are_rejected(self):
        x = self.external_angles([0, 1, 2])
        bad = replace(self.phases[1], cell=self.phases[1].cell * 1.01)
        with self.assertRaises(ValueError):
            coherent_wave(self.stack, [self.phases[0], bad], Superlattice(), x, WAVE)
        for phase in (None, -1, 5):
            wrong = replace(self.stack, layers=(Layer(5, 0, 0, phase),))
            with self.assertRaises(ValueError):
                coherent_wave(wrong, self.phases, Superlattice(), x, WAVE)
        for kws in (dict(repeats=0), dict(sigma_parallel=0), dict(hkl=(0, 0, 0))):
            with self.assertRaises(ValueError):
                Superlattice(**kws)
        with self.assertRaises(ValueError):
            coherent_wave(self.stack, self.phases, Superlattice(hkl=(0, 0, 2)), x, WAVE)
        with self.assertRaises(ValueError):
            simulate_profile(x, self.stack, self.phases, Superlattice(repeats=200), WAVE, fwhm=0.05, eta=0)


class StructureRefinementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scan, cls.phases, cls.truth, cls.model = simulated_superlattice()
        cls.kwargs = dict(wavelength=WAVE, fwhm=0.045, eta=0.15, wavelength2=CU_KA.alpha2)
        x = scan.angle[::2]
        waves = simulate_profile(x, cls.truth, cls.phases, cls.model, **cls.kwargs)
        cls.clean = Scan(x, 100 * sum(w.coherent for w in waves) + 35 + x, WAVE, CU_KA, cls.truth.incidence_deg)
        cls.variables = suggested_variables(cls.truth, cls.model.repeats)

    def test_joint_fit_recovers_period_interfaces_and_strain(self):
        values = [5.16, 0.33, -0.12, 3.89, 0.44, 1.90, 0.13]
        start = update_stack(self.truth, self.variables, values)
        history = []
        fit = fit_epitaxy(self.clean, self.phases, start, self.model, **self.kwargs,
                          variables=self.variables, progress=lambda count, score: history.append((count, score)))
        report = fit.refinement
        self.assertGreater(report.initial_rwp, .1)
        self.assertLess(report.final_rwp, 1e-7)
        self.assertAlmostEqual(fit.period_nm, 9, places=6)
        self.assertAlmostEqual(fit.scale, 100, places=5)
        self.assertEqual(len(history), report.evaluations)
        self.assertTrue(np.all(np.diff([rwp for n, rwp in history]) <= 0))
        for i, e in enumerate(report.estimates):
            self.assertAlmostEqual(e.initial, values[i])
            self.assertAlmostEqual(e.variable.value(start), values[i])
            self.assertAlmostEqual(e.value, e.variable.value(self.truth), places=5)
            self.assertIsNotNone(e.stderr)
        self.assertEqual(report.estimates[0].status, "correlated")
        self.assertEqual(report.estimates[0].partner, self.variables[3])
        initial = fit_epitaxy(self.clean, self.phases, start, self.model, **self.kwargs)
        np.testing.assert_allclose(report.initial_curve, initial.calculated, rtol=1e-8)
        self.assertIsNone(initial.refinement)
        rows = list(epitaxy_rows(fit, self.phases, True))
        header = next(i for i, row in enumerate(rows) if "variable" in row)
        self.assertEqual(rows[header + 7][:2], ("substrate", "roughness_nm"))
        point = dict(zip(rows[-len(fit.angle) - 1], rows[-1]))
        self.assertAlmostEqual(point["initial_calculated"], report.initial_curve[-1])

    def test_zero_roughness_start_nonuniform_grid_and_fixed_layers(self):
        start = update_stack(self.truth, (self.variables[1],), (0,))
        select = np.arange(len(self.clean.angle)) % 5 != 0
        x = self.clean.angle[select]
        options = dict(wavelength=WAVE, eta=0, fwhm=0.06, zero=0.02)
        wave, = simulate_profile(x, self.truth, self.phases, self.model, **options)
        clean = Scan(x, wave.coherent * 300 + 50, WAVE)
        fit = fit_epitaxy(clean, self.phases, start, self.model, **options, variables=(self.variables[1],),
                          poisson=False, limits=(52, 59))
        self.assertAlmostEqual(fit.geometry.layers[0].roughness_nm, 0.25, delta=0.001)
        self.assertEqual(fit.geometry.layers[1], self.truth.layers[1])
        self.assertEqual(fit.geometry.layers[0].thickness_nm, 5)
        self.assertEqual(fit.geometry.substrate_roughness_nm, 0.2)
        self.assertEqual(fit.refinement.estimates[0].status, "ok")
        self.assertIsNone(fit.emission)

    def test_boundary_and_cancellation(self):
        variable = LayerVariable(1, "strain_pct", 1.65, 1.795)
        start = update_stack(self.truth, (variable,), (1.72,))
        fit = fit_epitaxy(self.clean, self.phases, start, self.model, **self.kwargs, variables=(variable,))
        e, = fit.refinement.estimates
        self.assertEqual(e.status, "upper_bound")
        self.assertIsNone(e.stderr)
        self.assertAlmostEqual(e.value, variable.upper, places=5)
        stop = Event()
        with self.assertRaises(ValueError):
            fit_epitaxy(self.clean, self.phases, start, self.model, **self.kwargs, variables=(variable,),
                        progress=lambda n, score: stop.set(), cancel=stop)
        self.assertEqual(variable.value(start), 1.72)

    def test_invalid_bounds_and_period_seam(self):
        v = self.variables[0]
        for variables in [(), (v, v), (replace(v, lower=5.1),), (replace(v, upper=np.nan),),
                          (replace(v, field="mass"),), (replace(v, layer=None),), (replace(v, layer=2),),
                          (replace(v, lower=0),), (replace(self.variables[-1], upper=2.1),),
                          (replace(self.variables[1], upper=2.1),)]:
            with self.subTest(variables=variables), self.assertRaises(ValueError):
                ParameterSpace(self.truth, variables, self.model.repeats)
        ParameterSpace(self.truth, (replace(self.variables[1], upper=2.1),), 1)

    def test_multi_incidence_improves_noisy_estimates_on_native_grids(self):
        primary, *_ = simulated_superlattice()
        second, *_ = simulated_superlattice(43, incidence_deg=0.24)
        third, *_ = simulated_superlattice(44, incidence_deg=0.38)
        scans = tuple(ScanInput(name, Scan(s.angle[::step], s.intensity[::step], WAVE), s.incidence_deg)
                      for name, s, step in (("primary", primary, 1), ("near", second, 3), ("above", third, 2)))
        start = update_stack(self.truth, self.variables, [5.16, 0.33, -0.12, 3.89, 0.44, 1.90, 0.13])
        single = fit_epitaxy(scans[0].scan, self.phases, start, self.model, **self.kwargs, variables=self.variables)
        result = fit_epitaxy_series(scans, self.phases, start, self.model, **self.kwargs, variables=self.variables)
        self.assertEqual(len(result.scans), 3)
        report = result.refinement
        self.assertLess(report.final_rwp, .035)
        self.assertGreater(report.initial_rwp, .2)
        self.assertAlmostEqual(result.period_nm, 9, delta=.005)
        np.testing.assert_allclose([e.value for e in report.estimates],
                                   [5, .25, 0, 4, .35, 1.8, .2], atol=.05)
        self.assertLess(report.estimates[-1].stderr, single.refinement.estimates[-1].stderr * .4)
        self.assertLess(report.estimates[0].stderr, single.refinement.estimates[0].stderr * .4)
        numerator = denominator = 0.
        for scan, detail in zip(scans, result.scans):
            fit = detail.fit
            np.testing.assert_array_equal(fit.angle, scan.scan.angle)
            self.assertEqual(fit.geometry.layers, result.geometry.layers)
            self.assertEqual(fit.geometry.incidence_deg, scan.incidence_deg)
            weight = 1 / np.maximum(fit.observed, 1)
            numerator += np.sum(fit.difference**2 * weight)
            denominator += np.sum(fit.observed**2 * weight)
        self.assertAlmostEqual(report.final_rwp, np.sqrt(numerator / denominator))
        self.assertGreater(result.scans[1].fit.scale / result.scans[0].fit.scale, 2)
        rows = list(epitaxy_rows(result, self.phases, True))
        self.assertIn(("scan_count", 3), rows)
        self.assertIn(("scan", "near", "incidence_deg", .24), rows)
        self.assertEqual(sum("initial_calculated" in row for row in rows), 3)

    def test_invalid_multi_scan_reports_affected_file(self):
        base = ScanInput("base", self.clean, 2.5)
        duplicate_angle = replace(base, name="same")
        with self.assertRaisesRegex(ValueError, "разные углы|different incidence"):
            fit_epitaxy_series((base, duplicate_angle), self.phases, self.truth, self.model, **self.kwargs)
        malformed = (
            replace(base, name="missing-angle.xy", incidence_deg=0),
            replace(base, name="different-source.xy", incidence_deg=0.24,
                    scan=replace(self.clean, wavelength=1.2)),
            replace(base, name="too-few-points.xy", incidence_deg=0.24,
                    scan=Scan(self.clean.angle[:39], self.clean.intensity[:39], WAVE)),
        )
        for scan in malformed:
            with self.subTest(scan=scan.name), self.assertRaisesRegex(ValueError, scan.name):
                fit_epitaxy_series((base, scan), self.phases, self.truth, self.model, **self.kwargs)

    def test_xrr_reduces_joint_parameter_uncertainties(self):
        scan, *_ = simulated_superlattice()
        start = update_stack(self.truth, self.variables, [5.16, 0.33, -0.12, 3.89, 0.44, 1.90, 0.13])
        single = fit_epitaxy(scan, self.phases, start, self.model, **self.kwargs, variables=self.variables)
        data = simulated_xrr()
        result = fit_epitaxy_series((ScanInput("GIXRD", scan, 2.5),), self.phases, start, self.model,
                                    **self.kwargs, variables=self.variables, xrr=(data,))
        self.assertEqual(len(result.scans), 1)
        xrr, = result.xrr
        report = result.refinement
        self.assertLess(report.final_rwp, .013)
        self.assertLess(xrr.fit.rwp, .008)
        self.assertAlmostEqual(result.period_nm, 9, delta=.005)
        self.assertAlmostEqual(result.geometry.substrate_roughness_nm, .2, delta=.035)
        self.assertAlmostEqual(result.geometry.layers[1].strain_pct, 1.8, delta=.02)
        self.assertLess(report.estimates[-1].stderr, single.refinement.estimates[-1].stderr / 3)
        self.assertLess(report.estimates[0].stderr, single.refinement.estimates[0].stderr / 3)
        self.assertAlmostEqual(xrr.fit.scale, 1.2e6, delta=15000)
        weighted_error = np.sum(result.difference**2 / np.maximum(scan.intensity, 1))
        weighted_error += np.sum((xrr.fit.difference / xrr.sigma)**2)
        weighted_data = np.sum(scan.intensity**2 / np.maximum(scan.intensity, 1))
        weighted_data += np.sum((xrr.fit.observed / xrr.sigma)**2)
        self.assertAlmostEqual(report.final_rwp, np.sqrt(weighted_error / weighted_data))
        rows = list(epitaxy_rows(result, self.phases, True))
        self.assertIn(("xrr_count", 1), rows)
        self.assertIn(("XRR", data.name), rows)
        self.assertAlmostEqual(rows[-1][-2], xrr.fit.difference[-1])

    def test_xrr_axes_footprint_and_uncertainty_import(self):
        alpha = np.linspace(.11, 2.4, 201)
        qz = 4 * np.pi * np.sin(np.deg2rad(alpha)) / WAVE
        signal = reflectivity(self.truth, alpha, WAVE, self.model.repeats)
        footprint = np.minimum(1, np.sin(np.deg2rad(alpha)) / np.sin(np.deg2rad(.17)))
        y = 0.9 * signal * footprint + 3e-7
        sigma = np.hypot(.04 * y, 1e-7)
        with TemporaryDirectory() as work:
            path = Path(work) / "sample.xrr"
            np.savetxt(path, np.column_stack((qz, y, sigma)), header="Qz R sigma")
            data = replace(load_xrr(path), axis="qz", footprint_deg=.17)
            path.write_text("0.1 1 0.1\n0.2 0.9\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_xrr(path)
        np.testing.assert_allclose(data.uncertainty, sigma)
        for horizontal, axis in ((qz, "qz"), (alpha, "theta"), (2 * alpha, "two_theta")):
            profile = XrrProfile(replace(data, scan=Scan(horizontal, y), axis=axis), WAVE)
            np.testing.assert_allclose(profile.alpha, alpha)
            fit = profile.fit(self.truth, self.model.repeats)
            self.assertAlmostEqual(fit.scale, .9, places=10)
            self.assertAlmostEqual(fit.background, 3e-7, places=12)
        blurred = XrrProfile(replace(data, resolution_deg=.025), WAVE)
        self.assertGreater(np.max(abs(blurred.reflectivity(self.truth, self.model.repeats) - signal * footprint)), .01)
        normalized = replace(data, uncertainty=None, normalized=True)
        np.testing.assert_allclose(normalized.sigma(), np.hypot(.03 * y, 1e-6))
        with self.assertRaises(ValueError):
            replace(data, uncertainty=np.zeros_like(sigma)).sigma()
        with self.assertRaises(ValueError):
            blurred.fit(replace(self.truth, interference=False), self.model.repeats)

    def test_density_conversion_and_optical_bounds(self):
        for angle in (0., .22, .265, 5.):
            density = electron_density(angle, WAVE)
            self.assertAlmostEqual(critical_from_density(density, WAVE), angle, places=12)
        optical = optical_variables(self.truth, WAVE)
        modified = update_stack(self.truth, optical, (.65, 180, 1.03, 270), WAVE)
        for wave in (WAVE, CU_KA.alpha2):
            n = _index_offsets(modified, wave, WAVE)
            expected_delta = 2.8179403262e-5 * wave**2 * np.array([.65, 1.03]) / (2 * np.pi)
            np.testing.assert_allclose(-n[:2].real, expected_delta)
            np.testing.assert_allclose(n[:2].imag, np.array([180, 270]) * wave * 1e-8 / (4 * np.pi))
        for invalid in (replace(optical[0], lower=-.2), replace(optical[0], upper=1e5),
                        replace(optical[1], lower=-10)):
            with self.assertRaises(ValueError):
                ParameterSpace(self.truth, (invalid,), self.model.repeats, WAVE)
        entry = ScanInput("GIXRD", self.clean, self.truth.incidence_deg)
        with self.assertRaisesRegex(ValueError, "XRR"):
            fit_epitaxy_series((entry,), self.phases, self.truth, self.model, **self.kwargs, variables=optical)
        xrr = simulated_xrr()
        xrr = replace(xrr, scan=replace(xrr.scan, wavelength=1.2))
        with self.assertRaisesRegex(ValueError, "1 ?%"):
            fit_epitaxy_series((entry,), self.phases, self.truth, self.model, **self.kwargs, variables=optical, xrr=(xrr,))

    def test_joint_optical_fit_recovers_density_absorption_and_local_errors(self):
        scan, *_ = simulated_superlattice()
        near, *_ = simulated_superlattice(43, incidence_deg=.24)
        scans = (ScanInput("high", scan, 2.5), ScanInput("near", near, .24))
        optical = optical_variables(self.truth, WAVE)
        truth = np.array([v.value(self.truth, WAVE) for v in optical])
        initial = truth * [.96, 1.27, 1.04, .8]
        start = update_stack(self.truth, optical, initial, WAVE)
        fit = fit_epitaxy_series(scans, self.phases, start, self.model, **self.kwargs,
                                 variables=optical, xrr=(simulated_xrr(),))
        estimates = fit.refinement.estimates
        self.assertLess(fit.refinement.final_rwp, .017)
        self.assertLess(fit.refinement.final_rwp, fit.refinement.initial_rwp / 3)
        np.testing.assert_allclose([e.initial for e in estimates], initial)
        error = np.array([e.stderr for e in estimates])
        self.assertTrue(np.all(error > 0))
        self.assertTrue(np.all(error < [.001, 12, .001, 12]))
        self.assertTrue(np.all(abs(np.array([e.value for e in estimates]) - truth) < 4 * error))
        self.assertEqual(fit.geometry.layers[0].thickness_nm, self.truth.layers[0].thickness_nm)
        self.assertEqual(fit.geometry.substrate_mu_cm, self.truth.substrate_mu_cm)
        rows = list(epitaxy_rows(fit, self.phases, True))
        self.assertIn("density_e_A-3", rows[2])
        rows = [r for r in rows if len(r) > 6 and r[1] in ("density_e_a3", "mu_cm")]
        self.assertEqual(len(rows), 4)
        np.testing.assert_allclose([r[6] for r in rows], error)

    def test_absorption_at_bound_has_no_symmetric_error(self):
        variable = LayerVariable(0, "mu_cm", 70, 120)
        start = update_stack(self.truth, (variable,), (100,), WAVE)
        entry = ScanInput("GIXRD", self.clean, self.truth.incidence_deg)
        fit = fit_epitaxy_series((entry,), self.phases, start, self.model, **self.kwargs,
                                 variables=(variable,), xrr=(simulated_xrr(),))
        estimate, = fit.refinement.estimates
        self.assertEqual(estimate.status, "upper_bound")
        self.assertIsNone(estimate.stderr)
        self.assertAlmostEqual(fit.geometry.layers[0].mu_cm, 120, places=3)

    def test_tabulated_dispersion_preserves_reference_and_scales_both_terms(self):
        optics = Dispersion.from_stack(self.truth, self.phases, "Si")
        base = _index_offsets(self.truth, WAVE, WAVE, optics)
        np.testing.assert_array_equal(base, _index_offsets(self.truth, WAVE, WAVE))
        for wave in (1.16, 1.10):
            reference = .65 * np.array(Si.xray.scattering_factors(wavelength=WAVE))
            reference += .35 * np.array(Ge.xray.scattering_factors(wavelength=WAVE))
            target = .65 * np.array(Si.xray.scattering_factors(wavelength=wave))
            target += .35 * np.array(Ge.xray.scattering_factors(wavelength=wave))
            index = _index_offsets(self.truth, wave, WAVE, optics)[1]
            self.assertAlmostEqual(index.real / base[1].real, (wave / WAVE)**2 * target[0] / reference[0])
            self.assertAlmostEqual(index.imag / base[1].imag, (wave / WAVE)**2 * target[1] / reference[1])
        a = _index_offsets(self.truth, 1.16, WAVE, optics)[1].imag / 1.16
        b = _index_offsets(self.truth, 1.10, WAVE, optics)[1].imag / 1.10
        self.assertGreater(b / a, 4)
        for bad in ("", "Si(", "Xx2"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Dispersion.from_stack(self.truth, self.phases, bad)
        with self.assertRaises(ValueError):
            optics.ratios(.1, WAVE)

    def test_multi_energy_refines_optics_on_disjoint_detector_windows(self):
        primary, phases, stack, model, detector, xrr = simulated_energy_series()
        dispersion = Dispersion.from_stack(stack, phases, "Si")
        xrr = (xrr[0], replace(xrr[1], scan=replace(xrr[1].scan, wavelength=1.16), wavelength=1.10))
        coarse = np.arange(len(detector.scan.angle)) % 2 == 0
        smaller = replace(detector.scan, angle=detector.scan.angle[coarse], intensity=detector.scan.intensity[coarse])
        detector = replace(detector, scan=smaller, limits=(34, 41))
        variables = optical_variables(stack, WAVE)
        initial = [v.value(stack, WAVE) * factor for v, factor in zip(variables, (.96, 1.27, 1.04, .8))]
        start = update_stack(stack, variables, initial, WAVE)
        fit = fit_epitaxy_series((ScanInput("Cu", primary, 2.5), detector), phases, start, model,
                                 **self.kwargs, limits=(51, 60), xrr=xrr, variables=variables, dispersion=dispersion)
        self.assertLess(fit.refinement.final_rwp, .017)
        self.assertEqual(len(fit.scans[1].fit.waves), 1)
        self.assertEqual(fit.scans[1].fit.waves[0].wavelength, 1.1)
        self.assertTrue(np.all(fit.scans[1].fit.angle >= 34))
        self.assertTrue(np.all(fit.scans[1].fit.angle <= 41))
        self.assertEqual([x.wavelength for x in fit.xrr], [1.16, 1.1])
        for e in fit.refinement.estimates:
            self.assertGreater(e.stderr, 0)
            self.assertAlmostEqual(e.value, e.variable.value(stack, WAVE), delta=4 * e.stderr)
        rows = list(epitaxy_rows(fit, phases, True))
        self.assertIn(("dispersion", "Henke", "reference_wavelength_A", WAVE, "substrate_formula", "Si"), rows)
        constants = {r[1]: r[-1] for r in rows if len(r) == 6 and r[0] == 2 and r[1] in (1.10, 1.16)}
        self.assertGreater(constants[1.10] / constants[1.16], 4)
