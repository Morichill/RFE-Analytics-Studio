from dataclasses import replace
from pathlib import Path
import unittest

import numpy as np

from studio.crystal import read_cif
from studio.diffraction_io import CU_KA, Scan
from studio.epitaxy import (Superlattice, coherent_wave, epitaxy_rows, fit_epitaxy, satellite_positions,
                            simulate_profile, simulated_superlattice)
from studio.gixrd_optics import Layer, Stack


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
