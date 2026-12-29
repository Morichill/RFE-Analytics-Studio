from dataclasses import replace
import unittest

import numpy as np

from studio.diffraction_io import CU_KA, Scan
from studio.gixrd_optics import Layer, Stack, reflectivity, wave_response
from studio.rietveld import Substrate, profile, refine, simulated_stack
from studio.crystal import powder_lines


WAVE = CU_KA.alpha1


class OpticsTests(unittest.TestCase):
    def test_rough_surface_and_buried_interface_match_nevot_croce(self):
        angles = np.array([0.32, 0.53, 0.7, 1.2])
        sine = np.sin(np.deg2rad(angles))
        normal = np.sqrt(sine**2 - np.sin(np.deg2rad(0.22))**2)
        sigma = 0.65
        k = 20 * np.pi / WAVE
        smooth = ((sine - normal) / (sine + normal))**2
        expected = smooth * np.exp(-4 * k**2 * sine * normal * sigma**2)
        top = Stack(0.32, (Layer(20, 0.22, 0, roughness_nm=sigma),), 0.22, 0)
        buried = Stack(0.32, (Layer(10, 0, 0),), 0.22, 0, substrate_roughness_nm=sigma)
        for model in (top, buried):
            np.testing.assert_allclose(reflectivity(model, angles, WAVE), expected, rtol=1e-10)
        flat = replace(buried, substrate_roughness_nm=0)
        np.testing.assert_allclose(reflectivity(flat, angles, WAVE), smooth, rtol=1e-10)
        self.assertFalse(np.allclose(wave_response(flat, [30, 45], WAVE).layer_path_um,
                                     wave_response(buried, [30, 45], WAVE).layer_path_um))
        for bad in (-1, 5.2, np.nan, np.inf):
            with self.assertRaises(ValueError):
                replace(flat, substrate_roughness_nm=bad)
        with self.assertRaises(ValueError):
            replace(flat, layers=(Layer(1, 0, 0), Layer(2, 0.2, 0, roughness_nm=0.6)))

    def test_repeated_rough_stack_is_explicit_stack(self):
        cell = (Layer(3, 0.19, 50, 0, 0.2), Layer(6, 0.24, 150, 1, 0.4))
        stack = Stack(0.24, cell, 0.26, 180, substrate_roughness_nm=0.3)
        alpha = np.linspace(0.1, 1.5, 600)
        np.testing.assert_allclose(reflectivity(stack, alpha, WAVE, 8),
                                   reflectivity(replace(stack, layers=cell * 8), alpha, WAVE))
        with self.assertRaises(ValueError):
            reflectivity(stack, alpha, WAVE, 129)

    def test_uniform_medium_fresnel_and_subcritical_decay(self):
        # A fictitious boundary inside a half-space cannot change its reflectivity.
        stack = Stack(0.15, (Layer(20, 0.22, 0),), 0.22, 0)
        angles = np.array([0.15, 0.18, 0.25, 0.30, 0.90])
        sine = np.sin(np.deg2rad(angles))
        normal = np.sqrt(sine**2 - np.sin(np.deg2rad(0.22))**2 + 0j)
        expected = abs((sine - normal) / (sine + normal))**2
        np.testing.assert_allclose(reflectivity(stack, angles, WAVE), expected, atol=1e-12)
        response = wave_response(stack, [30., 50.], WAVE)
        self.assertAlmostEqual(response.reflectivity, 1)
        # Beer attenuation vanishes but the evanescent amplitude still decays with depth.
        attenuation = np.exp(-2 * normal[0].imag * (20 * np.pi / WAVE) * 20)
        np.testing.assert_allclose(response.paths.transmission, attenuation, rtol=1e-10)
        self.assertTrue(np.all(response.layer_path_um > 0))

    def test_critical_limit_and_refraction_shift(self):
        stack = Stack(0.22, (Layer(15, 0.22, 0),), 0.30, 0)
        values = []
        for alpha in (0.21999999, 0.22, 0.22000001):
            r = wave_response(replace(stack, incidence_deg=alpha), [2 * alpha, 40], WAVE)
            values.append(r.layer_path_um[0])
            self.assertTrue(0.218 < 40 - r.internal_angle[0, 1] < 0.224)
        np.testing.assert_allclose(values[1], np.mean(values[::2], axis=0), rtol=2e-6)
        vacuum = Stack(0.22, (Layer(15, 0, 0),), 0, 0)
        r = wave_response(vacuum, [30, 40, 90], WAVE)
        np.testing.assert_allclose(r.internal_angle[0], [30, 40, 90], atol=1e-11)
        np.testing.assert_allclose(r.tilt[0], np.deg2rad([14.78, 19.78, 44.78]))
        np.testing.assert_allclose(r.layer_path_um, 0.015 / np.sin(np.deg2rad(0.22)))
        np.testing.assert_allclose(r.paths.transmission, 1)

    def test_interference_nodes_and_layer_subdivision(self):
        # Free-standing slab: cancellation for 2 kz d = 2πm, reinforcement midway.
        stack = Stack(0.26, (Layer(50, 0.22, 0),), 0, 0)
        n = np.arange(1., 4.5, 0.5)
        angles = np.rad2deg(np.arcsin(np.hypot(n * WAVE / 1000, np.sin(np.deg2rad(0.22)))))
        actual = reflectivity(stack, angles, WAVE)
        self.assertLess(actual[::2].max(), 1e-22)
        self.assertGreater(actual[1::2].min(), 0.01)
        single = reflectivity(replace(stack, interference=False), angles, WAVE)
        self.assertTrue(np.all(np.diff(single) < 0))
        stack = Stack(0.26, (Layer(50, 0.22, 140),), 0.30, 230)
        split = replace(stack, layers=(Layer(17, 0.22, 140), Layer(33, 0.22, 140)))
        x = [0.41, 0.58, 15, 45, 98]
        a, b = [wave_response(s, x, WAVE) for s in (stack, split)]
        np.testing.assert_allclose(a.paths.film_path_um, b.paths.film_path_um, rtol=1e-11)
        np.testing.assert_allclose(a.paths.transmission, b.paths.transmission, rtol=1e-11)
        self.assertAlmostEqual(a.reflectivity, b.reflectivity)

    def test_independent_slab_field_depth_integral(self):
        # Single-slab Airy solution sampled directly, including both incident and exit waves.
        layer = Layer(42, 0.23, 350)
        stack = Stack(0.24, (layer,), 0.31, 250)
        d = layer.thickness_nm
        z = np.linspace(0, d, 20001)
        k = 20 * np.pi / WAVE

        def field(alpha):
            a = np.deg2rad(alpha)
            n = np.cos(np.deg2rad([0.23, 0.31])) + 1j * np.array([350, 250]) * 1e-7 / (2 * k)
            q, s = np.sqrt(n**2 - np.cos(a)**2)
            r = (q - s) / (q + s)
            top = (np.sin(a) - q) / (np.sin(a) + q)
            forward = (1 + top) / (1 + top * r * np.exp(2j * k * q * d))
            return forward * (np.exp(1j * k * q * z) + r * np.exp(1j * k * q * (2 * d - z)))

        response = wave_response(stack, [0.51], WAVE)
        density = abs(field(0.24) * field(0.27))**2
        mean = (density[:-1] + density[1:]).mean() / 2
        expected = mean * d / (1000 * np.sin(np.deg2rad(0.24)))
        self.assertAlmostEqual(response.layer_path_um[0, 0] / expected, 1., places=7)

    def test_validation_and_opaque_spacer(self):
        for args in ((0, 0, 0), (12, -0.5, 0), (30, 0.2, np.inf), (12, 0.2, 0, -2)):
            with self.assertRaises(ValueError):
                Layer(*args)
        with self.assertRaises(ValueError):
            Stack(0.3, (), 0.2, 0)
        stack = Stack(0.2, (Layer(1e7, 0.3, 1e7, -1), Layer(20, 0.12, 0, 0)), 0.22, 50)
        with self.assertRaises(ValueError):
            stack.hosts(2)
        with self.assertRaises(ValueError):
            wave_response(stack, [0.2], WAVE)
        with np.errstate(over='raise', invalid='raise'):
            r = wave_response(stack, [10, 30], WAVE)
        np.testing.assert_array_equal(r.layer_path_um[1], 0)
        np.testing.assert_array_equal(r.paths.transmission, 0)

    def test_stack_doublet_and_single_pass_comparison(self):
        scan, phases, stack = simulated_stack()
        result = refine(scan, phases, WAVE, cells=True, geometry=stack, wavelength2=CU_KA.alpha2)
        np.testing.assert_allclose(result.fractions, [0.62, 0.38], atol=0.003)
        np.testing.assert_allclose(result.cell_scale, [1.0003, 0.9996], atol=0.00005)
        self.assertAlmostEqual(result.zero, 0.03, delta=0.002)
        self.assertLess(result.rwp, 0.06)
        self.assertTrue(np.all(result.fraction_sigma > 0))
        self.assertNotAlmostEqual(result.waves[0].reflectivity, result.waves[1].reflectivity)
        np.testing.assert_array_equal(result.layer_curves[1], 0)
        np.testing.assert_allclose(result.layer_curves[[0, 2]], result.contributions.T)
        np.testing.assert_allclose(result.emission.sum(axis=0), result.layer_curves.sum(axis=0))
        simple = refine(scan, phases, WAVE, cells=True, geometry=replace(stack, interference=False),
                        wavelength2=CU_KA.alpha2)
        self.assertGreater(abs(simple.fractions[0] - 0.62), 0.01)

    def test_substrate_blank_and_cif_in_wave_geometry(self):
        _, (film, substrate), _ = simulated_stack()
        stack = Stack(0.28, (Layer(25, 0.21, 200),), 0.25, 350)
        x = np.arange(20., 80., 0.04)
        response = wave_response(stack, x, WAVE)
        y = 50 + profile(response.internal_angle[0], powder_lines(film, WAVE, 16, 84),
                         WAVE, 0, 0.15, 0.5) * response.layer_path_um[0]
        bulk = profile(response.internal_angle[-1], powder_lines(substrate, WAVE, 16, 84),
                       WAVE, 0, 0.12, 0.5) * response.paths.bulk_factor
        expected = 0.42 * bulk * response.paths.transmission
        scan = Scan(x, y + expected, WAVE)
        for ref in (Substrate(Scan(x, bulk, WAVE), "blank"), Substrate(substrate, "CIF", fwhm=0.12)):
            fit = refine(scan, [film], WAVE, geometry=stack, substrate=ref)
            self.assertAlmostEqual(fit.substrate_scale, 0.42, places=6)
            np.testing.assert_allclose(fit.substrate_curve, expected, rtol=1e-6)
            self.assertIsNone(fit.emission)
            self.assertEqual(fit.fractions[0], 1)
