"""Verify the bounded photon batches against scalar spectral integration."""
from dataclasses import replace
from pathlib import Path
from threading import Event
import unittest

import numpy as np
from periodictable.xsf import xray_wavelength
from scipy.signal import fftconvolve

from studio.crystal import read_cif
from studio.diffraction_io import CU_KA, Scan
from studio.energy_calibration import EnergyTrace, MultiPointCalibration, Timeline, read_points
from studio.epitaxy import Superlattice, _resolution_grid, _slab_mean, coherent_wave, layer_reflections, simulate_profile
from studio.gixrd_optics import Layer, Stack, _fields, _index_offsets
from studio.xray_dispersion import CorrectionCurve, Dispersion
from studio.xrr import XrrInput, XrrProfile


class SpectralProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        examples = Path(__file__).resolve().parents[1] / "examples/diffraction"
        cls.phases = read_cif(examples / "Si-SiGe.cif")
        cls.stack = Stack(.24, (Layer(5, .22, 150, 0, .25),
                               Layer(4, .265, 300, 1, .35, 1.8, "Ge", .44)), .21, 100,
                          substrate_roughness_nm=.20)
        cls.model = Superlattice(repeats=3)
        cls.angles = np.linspace(37.25, 38.75, 43)
        cls.wave = float(xray_wavelength(11.103))
        scale = MultiPointCalibration("Ge", read_points(examples / "Ge-time-drift.csv"), quadratic_drift=True)
        gate = Timeline((30., 15.), 2.4, 1.5).acquisition(len(cls.angles))
        cls.trace = EnergyTrace.for_line(cls.wave, scale, gate)

    def test_reverse_scan_weighted_after_broadening(self):
        curve = CorrectionCurve("Ge", "local", [11101., 11103., 11104.], [-6+2j, -7+3j, -4+5j], 1)
        cases = ((self.stack, "Si", True, (curve,)),
                 (replace(self.stack, interference=False, substrate_mu_cm=0., substrate_critical_deg=0.),
                  "", False, ()))
        for stack, formula, anomalous, curves in cases:
            with self.subTest(anomalous=anomalous):
                dispersion = Dispersion.from_stack(stack, self.phases, formula, anomalous=anomalous, curves=curves)
                grid, kernel = _resolution_grid(self.angles, stack, self.model, .06, .15, self.wave)
                reflections = layer_reflections(stack, self.phases, self.model.hkl)
                expected, independent, orders = np.zeros((3, len(self.angles)))
                response = np.zeros((5, len(self.angles)))
                reflected = 0.
                for sample, weight, clock in self.trace.photon_weights(1.2, dispersion):
                    raw = coherent_wave(stack, self.phases, self.model, grid, sample, CU_KA.alpha1,
                                        dispersion, reflections=reflections)
                    for y, dest in ((raw.coherent, expected), (raw.independent, independent)):
                        blurred = fftconvolve(y, kernel, mode="same")
                        signal = np.maximum(0., np.interp(self.angles, grid, blurred))
                        dest += weight * signal
                        if dest is expected:
                            response += clock * signal
                    orders += weight * np.interp(self.angles, grid, raw.order)
                    reflected += weight.mean() * raw.reflectivity
                result, = simulate_profile(self.angles, stack, self.phases, self.model, self.wave,
                                           fwhm=.06, eta=.15, primary=CU_KA.alpha1, dispersion=dispersion,
                                           energy_fwhm_ev=1.2, traces=(self.trace, None))
                for actual, control in ((result.coherent, expected), (result.independent, independent),
                                        (result.order, orders), (result.reflectivity, reflected),
                                        (result.clock_response, response)):
                    np.testing.assert_allclose(actual, control, atol=1e-14, rtol=2e-11)

    def test_xrr_with_resolution_and_footprint(self):
        x = np.linspace(.22, 1.65, len(self.angles))
        dispersion = Dispersion.from_stack(self.stack, self.phases, "Si")
        scan = Scan(x, np.linspace(2., 1., len(x)), self.wave)
        entry = XrrInput("XRR", scan, resolution_deg=.025, footprint_deg=.18, energy_fwhm_ev=1.2)
        profile = XrrProfile(entry, CU_KA.alpha1, 27., dispersion)
        profile.trace = self.trace
        angles, kernel, norm = profile.resolution
        footprint = np.minimum(1, np.sin(np.deg2rad(angles)) / np.sin(np.deg2rad(entry.footprint_deg)))
        expected = np.zeros_like(x)
        response = np.zeros((5, len(x)))
        for sample, weight, clock in self.trace.photon_weights(entry.energy_fwhm_ev, dispersion):
            offsets = _index_offsets(self.stack, sample, CU_KA.alpha1, dispersion)
            fields = _fields(self.stack, angles, offsets, 20 * np.pi / sample, self.model.repeats)
            blurred = fftconvolve(footprint * abs(fields.reflection)**2, kernel, mode="same") / norm
            signal = np.interp(profile.alpha, angles, np.maximum(0., blurred))
            expected += weight * signal
            response += clock * signal
        fit = profile.fit(self.stack, self.model.repeats)
        np.testing.assert_allclose(fit.reflectivity, expected, atol=1e-14, rtol=2e-11)
        np.testing.assert_allclose(fit.clock_response, response, atol=1e-14, rtol=2e-11)

    def test_smoothing_matches_endpoint_integral_including_phase_match(self):
        # Unequal top and bottom widths, including a tuned and a near-tuned point.
        a = -.025 + 1j * np.array([0., 1e-14, -.25, 16., 40., -200.])
        b = -.025
        q2 = .5 * ((a - b).imag / 4)**2
        expected = np.full_like(a, np.exp(b))
        expected[2:] = ((np.exp(a - q2 * .35**2) - np.exp(b - q2 * .24**2))[2:] / (a - b)[2:])
        np.testing.assert_allclose(_slab_mean(a, b, 4., .24, .35), expected, atol=1e-14)

    def test_cancellation_before_first_photon_block(self):
        dispersion = Dispersion.from_stack(self.stack, self.phases, "Si")
        stop = Event()
        stop.set()
        with self.assertRaisesRegex(ValueError, "остановлено"):
            simulate_profile(self.angles, self.stack, self.phases, self.model, self.wave, fwhm=.06, eta=.15,
                             primary=CU_KA.alpha1, dispersion=dispersion, energy_fwhm_ev=1.2,
                             traces=(self.trace, None), cancel=stop)
