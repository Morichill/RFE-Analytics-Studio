"""Independent atomic checks, then a multi-energy Si/SiGe simulator fit."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from periodictable import Ge, Si
from periodictable.cromermann import fxrayatq
from periodictable.xsf import xray_energy, xray_wavelength

from studio.crystal import Crystal, strained_reflection, structure_amplitudes
from studio.diffraction_io import CU_KA
from studio.edge_scan import edge_spectrum, nearest_jump, series_lines
from studio.energy_calibration import (ClockSettings, EnergyCalibration, EnergyTrace, MultiPointCalibration, ReferencePoint,
                                       Timeline, calibrated_wave,
                                       locate_edge, read_points, read_reference)
from studio.epitaxy import (ScanInput, Superlattice, coherent_wave, epitaxy_rows, fit_epitaxy_series,
                            simulate_profile, simulated_edge_series)
from studio.epitaxy_refinement import LayerVariable, ParameterSpace, optical_variables, optimize_stack, update_stack
from studio.gixrd_optics import Layer, Stack, _index_offsets
from studio.xray_dispersion import CorrectionCurve, Dispersion, atomic_correction, energy_nodes, line_energy
from studio.xrr import XrrProfile


class AnomalousTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.primary, cls.phases, cls.stack, cls.model, cls.detectors, cls.xrr = simulated_edge_series()
        cls.dispersion = Dispersion.from_stack(cls.stack, cls.phases, "Si")

    def time_scale(self):
        path = Path(__file__).resolve().parents[1] / "examples/diffraction/Ge-time-drift.csv"
        return MultiPointCalibration("Ge", read_points(path), quadratic_drift=True)

    def test_clock_offset_preserves_raw_times_and_reference_covariance(self):
        scale = self.time_scale()
        clock = ClockSettings(-24., True, -45., 45., .7)
        cal = replace(scale, clock=clock)
        np.testing.assert_array_equal(scale.coefficients, cal.coefficients)
        np.testing.assert_array_equal(scale.covariance, cal.covariance)
        wave = xray_wavelength(11.103)
        raw = Timeline((32., 25., 11.), (0., 4., 3.), (0., 1., 2.))
        shifted = replace(raw, times=tuple(t-.4 for t in raw.times))
        trace = EnergyTrace.for_line(wave, cal, raw.acquisition(3))
        other = EnergyTrace.for_line(wave, scale, shifted.acquisition(3))
        np.testing.assert_array_equal(trace.minutes, raw.times)
        for field in ("energy", "sigma", "clock_sigma", "samples"):
            np.testing.assert_allclose(getattr(trace, field), getattr(other, field), atol=1e-10)
        for settings in (dict(rho=-.1), dict(rho=1.1), dict(offset_s=np.inf),
                         dict(refine=True, lower_s=1.), dict(refine=True, upper_s=-1.)):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                ClockSettings(**settings)
        with self.assertRaises(ValueError):
            clock.check_uncertainties([None, Timeline((1., 2.))])
        for times in ((.8, 2.), (39.2, 20.)):
            with self.assertRaises(ValueError):
                EnergyTrace.for_line(wave, cal, Timeline(times, 4., 1.).acquisition(4))

    def test_correlated_timing_against_dense_gls(self):
        from scipy.linalg import block_diag
        from studio.clock_noise import TimingCovariance
        # A mixed signed linear and quadratic response, including a stationary point.
        n = 18
        a = np.linspace(-2., 2., n)
        a[4] = 0.
        b = np.cos(np.arange(n))
        z, w = np.polynomial.hermite_e.hermegauss(5)
        response = np.sqrt(w[:, None]/sum(w)) * (np.outer(z, a) + np.outer(z*z-1, b))
        sigma = np.linspace(.25, 1.5, n)
        designs = [np.column_stack((np.linspace(-1, 1, 9), np.ones(9))) for _ in range(2)]
        design = block_diag(*designs)
        observed = design @ [4., 2., 5., 3.] + .1 * np.sin(np.arange(n))
        for rho in (0., .6, 1.):
            for per_scan in (True, False):
                noise = TimingCovariance(sigma, np.split(response, 2, axis=1), rho, per_scan)
                correlation = np.full((n, n), rho)
                np.fill_diagonal(correlation, 1.)
                if per_scan:
                    correlation[:9, 9:] = correlation[9:, :9] = 0.
                timing = correlation * np.outer(a, a) + 2 * correlation**2 * np.outer(b, b)
                v = np.diag(sigma**2) + timing
                inv = np.linalg.inv(v)
                transform = np.column_stack([noise.whiten(col) for col in np.eye(n)])
                np.testing.assert_allclose(transform.T @ transform, inv, atol=1e-11)
                expected = np.linalg.solve(design.T @ inv @ design, design.T @ inv @ observed)
                actual = noise.project(designs, observed, [[0., -np.inf], [0., 0.]])
                np.testing.assert_allclose(actual, expected, atol=1e-10)
                influence = np.linalg.pinv(transform @ design)
                independent, shared = noise.split_noise(influence)
                raw = influence @ transform
                np.testing.assert_allclose(shared @ shared.T, raw @ timing @ raw.T, atol=1e-11)
                np.testing.assert_allclose(independent, raw * sigma, atol=1e-11)

    def test_clock_only_fit_and_limits(self):
        from types import SimpleNamespace
        clock = ClockSettings(0., True, -10., 10.)
        space = ParameterSpace(self.stack, (), self.model.repeats, clock=clock)
        def solve(target):
            def evaluate(stack, perturbation, *, offset_s):
                diff = np.full(8, target-offset_s)
                return SimpleNamespace(difference=diff, calculated=target-diff, rwp=np.linalg.norm(diff),
                                       has_signal=True)
            return optimize_stack(space, evaluate, np.ones(8), None, None)[2].clock
        self.assertAlmostEqual(solve(-6.).value, -6.)
        stuck = solve(20.)
        self.assertAlmostEqual(stuck.value, 10.)
        self.assertEqual(stuck.status, "upper_bound")
        self.assertIsNone(stuck.stderr)

        # A two-point unit-coordinate perturbation disappears when added to
        # 11 keV on a 100 ms clock interval. Guard against false convergence.
        narrow = ClockSettings(0., True, -.05, .05)
        space = ParameterSpace(self.stack, (), self.model.repeats, clock=narrow)
        def detector(stack, perturbation, *, offset_s):
            signal = 11103. + .012 * offset_s / 60
            delta = np.full(8, 1e6 * ((11103. + .012 * .025 / 60) - signal))
            return SimpleNamespace(difference=delta, calculated=signal-delta, rwp=np.linalg.norm(delta),
                                   has_signal=True)
        fitted = optimize_stack(space, detector, np.ones(8), None, None)[2]
        self.assertAlmostEqual(fitted.clock.value, .025, delta=1e-6)
        self.assertAlmostEqual(fitted.clock_information.fraction, 1.)

        # A perfectly constant reference curve has no information about a time shift.
        points = tuple(replace(p, reference_ev=p.measured_ev) for p in self.time_scale().points)
        cal = MultiPointCalibration("flat", points, clock=clock)
        data = replace(self.detectors[0], calibration=cal, time_min=2.)
        with self.assertRaisesRegex(ValueError, "сдвиг часов"):
            fit_epitaxy_series((data,), self.phases, self.stack, self.model, data.scan.wavelength,
                               fwhm=.045, eta=.15, dispersion=self.dispersion)

    def test_reverse_xrr_and_gixrd_recover_negative_clock_with_fixed_layers(self):
        scale = replace(self.time_scale(), clock=ClockSettings(-16., False, -40., 40., .8, True))
        gi = replace(self.detectors[0], calibration=scale, timeline=Timeline((34., 35.), 1., .5))
        xr = replace(self.xrr[0], calibration=scale, timeline=Timeline((25., 24.), 1., 1.))

        def evaluate(detector, specular):
            return fit_epitaxy_series((ScanInput("Cu", self.primary, 2.5), detector), self.phases,
                                      self.stack, self.model, CU_KA.alpha1, fwhm=.045, eta=.15,
                                      wavelength2=CU_KA.alpha2, xrr=(specular,), dispersion=self.dispersion)

        expected = evaluate(gi, xr)
        start = replace(scale, clock=replace(scale.clock, offset_s=0., refine=True))

        def measured(entry, fit):
            return replace(entry, scan=replace(entry.scan, intensity=fit.calculated), calibration=start)

        result = evaluate(measured(gi, expected.scans[1].fit), measured(xr, expected.xrr[0].fit))
        self.assertAlmostEqual(result.refinement.clock.value, -16., delta=.02)
        self.assertEqual(len(result.refinement.estimates), 1)
        self.assertTrue(result.xrr[0].data.calibration.clock.per_scan)
        self.assertAlmostEqual(result.xrr[0].data.calibration.clock.offset_s, result.refinement.clock.value)
        self.assertEqual(start.clock.offset_s, 0.)
        self.assertEqual(xr.timeline.times, (25., 24.))

    def test_exposure_csv_and_full_interval_validation(self):
        cal = self.time_scale()
        wave = xray_wavelength(11.103)
        with TemporaryDirectory() as work:
            path = Path(work) / "clock.csv"
            path.write_text("time_min;exposure_s;time_1sigma_s\n19;2;0,2\n14;4,5;0\n9;1;0,1\n")
            clock = Timeline.from_csv(path, 3)
            gate = clock.acquisition(3)
            np.testing.assert_array_equal(gate.exposure_s, [2, 4.5, 1])
            np.testing.assert_array_equal(gate[1:].time_sigma_s, [0, .1])
            for bad in ("1,-1,0", "1,3,nan", "1,3", "1,inf,0"):
                path.write_text(f"time_min,exposure_s,time_1sigma_s\n{bad}\n2,1,1\n3,2,3\n")
                with self.assertRaises(ValueError):
                    Timeline.from_csv(path, 3)
        for clock in (Timeline((.1, 5), 13), Timeline((6, 39.9), 1, 2)):
            with self.assertRaises(ValueError):
                EnergyTrace.for_line(wave, cal, clock.acquisition(8))
        instants = Timeline((1, 39)).acquisition(11)
        old = EnergyTrace.for_line(wave, cal, instants.minutes)
        new = EnergyTrace.for_line(wave, cal, instants)
        np.testing.assert_array_equal(new.energy, old.energy)
        np.testing.assert_array_equal(new.sigma, old.sigma)
        self.assertFalse(new.resolved)

    def test_exposure_exact_moments_and_stationary_clock(self):
        cal = self.time_scale()
        wave = xray_wavelength(11.103)
        gate = Timeline((8., 14., 24.), (0., 120., 60.), (3., 12., 6.)).acquisition(3)
        trace = EnergyTrace.for_line(wave, cal, gate)
        z = gate.minutes - 20
        u = gate.time_sigma_s / 60
        v = (gate.exposure_s / 60)**2 / 12 + u**2
        expected = 11103.6 + .012*z + .001*(z**2 + v)
        np.testing.assert_allclose(trace.energy, expected, rtol=0, atol=1e-8)
        np.testing.assert_allclose(trace.clock_sigma, np.hypot((.012+.002*z)*u, np.sqrt(2)*.001*u**2), rtol=1e-7)
        self.assertGreater(trace.clock_sigma[1], 0)
        np.testing.assert_allclose(trace.sigma, np.hypot(trace.scale_sigma, trace.clock_sigma))
        perturb = EnergyTrace.for_line(wave, cal, gate, (4, .001))
        np.testing.assert_allclose(perturb.energy-trace.energy, .001*(z**2+v)/400, atol=3e-12)
        # Reconstruct first and second moments of the law of the uncertain exposure mean.
        energies = np.zeros(3)
        clock = np.zeros((5, 3))
        for photon, weight, delta in trace.photon_weights(0, self.dispersion):
            energies += line_energy(photon)*weight
            clock += line_energy(photon)*delta
        np.testing.assert_allclose(energies, expected, rtol=0, atol=1e-8)
        np.testing.assert_allclose(np.linalg.norm(clock, axis=0), trace.clock_sigma, atol=1e-10)

    def test_exposure_profiles_average_intensity_before_projection(self):
        cal = self.time_scale()
        wave = xray_wavelength(11.1026)
        clock = Timeline((28., 37.), 100.)
        gate = clock.acquisition(43)
        trace = EnergyTrace.for_line(wave, cal, gate)
        angles = np.linspace(37.4, 38.6, len(gate.minutes))
        model = replace(self.model, repeats=2)
        stack = replace(self.stack, incidence_deg=.24)
        xrr = self.xrr[0]
        scan = replace(xrr.scan, angle=np.linspace(.18, 2.8, len(angles)),
                       intensity=np.arange(len(angles), dtype=float), wavelength=wave)
        data = replace(xrr, scan=scan, resolution_deg=.02)
        def detector(photon, curve=None):
            return simulate_profile(angles, stack, self.phases, model, photon, primary=CU_KA.alpha1,
                                    fwhm=.08, eta=.12, energy_fwhm_ev=.9, dispersion=self.dispersion,
                                    traces=(curve,))[0].coherent
        def reflection(entry):
            return XrrProfile(entry, CU_KA.alpha1, dispersion=self.dispersion).reflectivity(stack, model.repeats)
        actual = reflection(replace(data, calibration=cal, timeline=clock))
        gi = detector(calibrated_wave(wave, cal, minutes=clock.midpoint), trace)
        i = 27
        # Independently integrate stationary profiles over the open shutter.
        times = gate.minutes[i] + np.linspace(-.5, .5, 31) * 100 / 60
        photons = [calibrated_wave(wave, cal, minutes=t) for t in times]
        weights = np.ones(len(times))
        weights[[0, -1]] = .5
        direct = np.average([reflection(replace(data, wavelength=w))[i] for w in photons], weights=weights)
        self.assertAlmostEqual(actual[i]/direct, 1., delta=2e-5)
        direct = np.average([detector(w)[i] for w in photons], weights=weights)
        self.assertAlmostEqual(gi[i]/direct, 1., delta=2e-5)
        self.assertGreater(abs(gi[i]-detector(photons[15])[i]), abs(gi[i])*1e-6)

    def test_quadratic_time_drift_and_timestamps(self):
        cal = self.time_scale()
        self.assertAlmostEqual(cal.rate, .012)
        self.assertAlmostEqual(cal.time_curvature, .001)
        self.assertAlmostEqual(cal.curvature, .008)
        with self.assertRaises(ValueError):
            replace(cal, points=cal.points[:6])
        with self.assertRaises(ValueError):
            replace(cal, drift=False)
        with TemporaryDirectory() as work:
            path = Path(work) / "clock.csv"
            path.write_text("time_min\n19\n17,8\n14\n9\n", encoding="utf-8-sig")
            clock = Timeline.from_csv(path, 4)
            self.assertEqual(clock.midpoint, 14.)
            self.assertEqual(clock.times[1], 17.8)
            with self.assertRaises(ValueError):
                Timeline.from_csv(path, 3)
            with self.assertRaises(ValueError):
                clock.sample(3)
        for invalid in [(0, 0), (0, 8, 3), (0, np.inf), (-1, 5)]:
            with self.assertRaises(ValueError):
                Timeline(invalid)
        t = clock.sample(4)
        trace = EnergyTrace.for_line(xray_wavelength(11.103), cal, t)
        np.testing.assert_allclose(trace.energy, 11103.6 + .012*(t-20) + .001*(t-20)**2, rtol=0, atol=1e-8)
        self.assertLess(trace.energy[2], min(trace.energy[0], trace.energy[-1]))
        for i, minute in enumerate(t):
            self.assertAlmostEqual(trace.sigma[i], cal.correction(11103, minute)[1])
        moved = EnergyTrace.for_line(xray_wavelength(11.103), cal, t, (4, .001))
        np.testing.assert_allclose(moved.energy-trace.energy, .001*((t-20)/20)**2, atol=1e-10)
        with self.assertRaises(ValueError):
            EnergyTrace.for_line(xray_wavelength(11.103), cal, Timeline((15, 41)).sample(10))

    def test_within_scan_profiles_match_independent_stationary_exposures(self):
        cal = self.time_scale()
        raw = xray_wavelength(11.1025)
        times = Timeline((39., 30.)).sample(43)
        trace = EnergyTrace.for_line(raw, cal, times)
        alpha = np.linspace(.10, 1.5, len(times))
        q = 4*np.pi / raw * np.sin(np.deg2rad(alpha))
        scan = replace(self.xrr[0].scan, wavelength=raw, angle=q, intensity=np.arange(len(q), dtype=float))
        xrr = replace(self.xrr[0], scan=scan, axis="qz", resolution_deg=.02, calibration=cal)
        stack = replace(self.stack, incidence_deg=.24)
        model = replace(self.model, repeats=2)
        grid = np.linspace(37.3, 38.6, len(times))
        for width in (0., 1.2):
            def reflect(clock, minute=None):
                entry = replace(xrr, timeline=clock, time_min=minute, energy_fwhm_ev=width)
                profile = XrrProfile(entry, CU_KA.alpha1, dispersion=self.dispersion)
                np.testing.assert_allclose(profile.alpha, alpha)
                return profile.reflectivity(stack, model.repeats)

            def diffract(minute, curve=None):
                wave = calibrated_wave(raw, cal, minutes=minute)
                return simulate_profile(grid, stack, self.phases, model, wave, primary=CU_KA.alpha1,
                                        fwhm=.08, eta=.12, energy_fwhm_ev=width, dispersion=self.dispersion,
                                        traces=(curve,))[0].coherent

            x = reflect(Timeline(tuple(times)))
            g = diffract(34.5, trace)
            for i in (0, 12, 24, 42):
                np.testing.assert_allclose(x[i], reflect(None, times[i])[i], rtol=2e-4, atol=1e-10)
                np.testing.assert_allclose(g[i], diffract(times[i])[i], rtol=2e-4, atol=1e-11)
            self.assertGreater(np.max(abs(g - diffract(34.5))), g.max() * 1e-5)
            self.assertGreater(np.max(abs(x - reflect(None, 34.5))), x.max() * 1e-5)

    def test_time_window_retains_original_acquisition_clock(self):
        source = self.detectors[0]
        clock = Timeline((30., 39.))
        angle = source.scan.angle
        data = replace(source, calibration=self.time_scale(), timeline=clock, limits=(angle[100], angle[-111]))
        fit = fit_epitaxy_series((ScanInput("Cu", self.primary, 2.5), data), self.phases, self.stack,
                                 self.model, CU_KA.alpha1, fwhm=.045, eta=.15, wavelength2=CU_KA.alpha2,
                                 dispersion=self.dispersion)
        trace = fit.scans[1].fit.waves[0].trace
        np.testing.assert_allclose(trace.minutes, np.linspace(30., 39., len(angle))[100:-110])
        self.assertIsNone(fit.waves[0].trace)
        np.testing.assert_allclose(trace.sigma[0], data.calibration.correction(11101., trace.minutes[0])[1])

    def test_exposure_window_preserves_per_point_parameters(self):
        source = self.detectors[0]
        angle = source.scan.angle
        gate = Timeline(tuple(np.linspace(38., 30., len(angle))), np.linspace(1., 3., len(angle)),
                        np.linspace(.1, .6, len(angle)))
        window = slice(100, -110)
        data = replace(source, calibration=self.time_scale(), timeline=gate, limits=(angle[100], angle[-111]))
        fit = fit_epitaxy_series((ScanInput("Cu", self.primary, 2.5), data), self.phases, self.stack,
                                 self.model, CU_KA.alpha1, fwhm=.045, eta=.15, wavelength2=CU_KA.alpha2,
                                 dispersion=self.dispersion)
        fitted = fit.scans[1].fit
        cropped = fitted.waves[0].trace.acquisition
        np.testing.assert_array_equal(cropped.minutes, gate.times[window])
        np.testing.assert_array_equal(cropped.exposure_s, gate.exposure_s[window])
        np.testing.assert_array_equal(cropped.time_sigma_s, gate.time_sigma_s[window])
        self.assertGreater(fitted.timing_sigma.max(), 0.)
        self.assertIsNone(fit.scans[0].fit.timing_sigma)

    def test_cropped_out_clock_errors_do_not_enable_correlation(self):
        source = self.detectors[0]
        x = source.scan.angle
        times = tuple(np.linspace(5., 35., len(x)))
        clock = Timeline(times, time_sigma_s=(1.,) + (0.,)*(len(x)-1))
        scale = replace(self.time_scale(), clock=ClockSettings(rho=.6, correlation_time_s=20.))
        scan = replace(source, calibration=scale, timeline=clock, limits=(x[100], x[-111]))
        with self.assertRaisesRegex(ValueError, "1σ"):
            fit_epitaxy_series((ScanInput("Cu", self.primary, 2.5), scan), self.phases, self.stack,
                               self.model, CU_KA.alpha1, fwhm=.045, eta=.15, dispersion=self.dispersion)

    def test_multipoint_drift_nonlinearity_and_limits(self):
        points = read_points(Path(__file__).resolve().parents[1] / "examples/diffraction/Ge-drift.csv")
        cal = MultiPointCalibration("Ge", points)
        self.assertAlmostEqual(cal.rate, .012)
        self.assertAlmostEqual(cal.curvature, .008)
        self.assertLess(np.max(np.abs(cal.residuals)), 1e-7)
        for energy in (11098., 11101., 11105.):
            for minutes in (0., 7., 40.):
                offset, sigma = cal.correction(energy, minutes)
                de = energy - 11103
                self.assertAlmostEqual(offset, .6 + .015*de + .008*de**2 + .012*(minutes-20))
                self.assertGreater(sigma, 0)
                with_step = cal.correction(energy, minutes, (3, .001))[0]
                self.assertAlmostEqual(with_step - offset, .001*(minutes-20)/20)
        for e, t in [(11105., None), (11104., -1), (11103., 41), (11085., 0), (11108., 0)]:
            with self.assertRaises(ValueError):
                cal.correction(e, t)
        with self.assertRaises(ValueError):
            MultiPointCalibration("invalid", points[:3])
        with self.assertRaises(ValueError):
            MultiPointCalibration("invalid", tuple(replace(p, minutes=p.measured_ev) for p in points))
        with self.assertRaises(ValueError):
            MultiPointCalibration("invalid", tuple(replace(p, reference_ev=22206-p.reference_ev) for p in points))
        with self.assertRaises(ValueError):
            replace(points[0], measured_sigma_ev=0.)

    def test_multipoint_reference_covariance_and_doublet(self):
        energies = (8000., 8100.)
        pair = tuple(ReferencePoint(e, e + .1 + .01*(e - 8050), .02, .05, 0.) for e in energies)
        cal = MultiPointCalibration("linear", pair*4, quadratic=False, drift=False)
        self.assertAlmostEqual(cal.correction(8000)[1]**2, .05**2 + (1.01*.02)**2 / 4)
        self.assertAlmostEqual(cal.correction(8050)[1]**2, cal.correction(8000)[1]**2 / 2)
        primary = ScanInput("Cu", self.primary, 2.5, calibration=cal)
        lines = list(series_lines((primary,), (), CU_KA.alpha1, CU_KA.alpha2))
        for line, wave in zip(lines, (CU_KA.alpha1, CU_KA.alpha2), strict=True):
            raw = line_energy(wave)
            self.assertAlmostEqual(line.energy, raw + .1 + .01*(raw-8050))
        self.assertNotEqual(lines[0].offset_ev, lines[1].offset_ev)
        with TemporaryDirectory() as work:
            path = Path(work) / "standards.csv"
            path.write_text("measured_eV;reference_eV;measured_1sigma_eV;reference_1sigma_eV;time_min\n"
                            "8000;7999,6;0,02;0,05;0\n8100;8100,6;0,02;0,05;0\n")
            self.assertEqual(read_points(path), pair)
            path.write_text("energy_keV,mu\n8,1\n")
            with self.assertRaises(ValueError):
                read_points(path)

    def test_energy_reference_csv_and_windowed_inflection(self):
        x = np.linspace(11090., 11120., 301)
        y = np.tanh((x - 11102.3) / .7) + 2 * np.tanh((x - 11113.) / .5)
        with TemporaryDirectory() as work:
            path = Path(work) / "foil.csv"
            rows = [f"{e / 1000:.7f};{v:.9f}".replace(".", ",") for e, v in zip(x, y)]
            path.write_text("energy_keV;mu\n" + "\n".join(rows), encoding="utf-8-sig")
            energy, mu = read_reference(path)
            self.assertAlmostEqual(locate_edge(energy, mu, 11096, 11107), 11102.3, places=4)
            self.assertAlmostEqual(locate_edge(energy, mu, 11090, 11120), 11113, places=4)
            for bad in ("Energy,mu\n", "energy_eV,mu\n1,2\n",
                        "energy_eV,mu\n" + "11103,1\n" * 10, "energy_eV,mu\n" + "NaN,2\n" * 10):
                path.write_text(bad)
                with self.assertRaises(ValueError):
                    read_reference(path)
        for signal in (x, -x, np.ones_like(x)):
            with self.assertRaises(ValueError):
                locate_edge(x, signal, x[0], x[-1])

    def test_reference_calibrates_both_lines_and_preserves_input_qz_angles(self):
        cal = EnergyCalibration("Ge", 11104, 11103.2, .03, .04)
        self.assertAlmostEqual(cal.offset, -.8)
        self.assertAlmostEqual(cal.sigma, .05)
        raw = CU_KA.alpha1
        primary = ScanInput("tube", self.primary, 2.5, calibration=cal)
        xrr = replace(self.xrr[0], axis="qz", calibration=cal)
        lines = list(series_lines((primary, self.detectors[0]), (xrr,), raw, CU_KA.alpha2))
        for i, wave in enumerate((raw, CU_KA.alpha2)):
            self.assertAlmostEqual(lines[i].energy, line_energy(wave) - .8)
        self.assertAlmostEqual(lines[2].energy, 11101)
        self.assertAlmostEqual(lines[3].energy, 11100.2)
        profile = XrrProfile(xrr, calibrated_wave(raw, cal), nominal_primary=raw, dispersion=self.dispersion)
        np.testing.assert_array_equal(profile.alpha, xrr.coordinates(xrr.effective_wavelength(raw)))
        self.assertAlmostEqual(profile.wavelength, lines[3].wavelength)
        fit = fit_epitaxy_series((primary, self.detectors[0]), self.phases, self.stack, self.model, raw,
                                 fwhm=.045, eta=.15, wavelength2=CU_KA.alpha2, dispersion=self.dispersion)
        self.assertEqual([w.wavelength for w in fit.waves], [v.wavelength for v in lines[:2]])
        self.assertAlmostEqual(fit.scans[1].fit.waves[0].wavelength, lines[2].wavelength)
        for invalid in (dict(name=""), dict(reference_ev=np.nan), dict(measured_sigma_ev=-1),
                        dict(reference_sigma_ev=np.inf)):
            with self.assertRaises(ValueError):
                replace(cal, **invalid)
        with self.assertRaises(ValueError):
            calibrated_wave(10., cal)
        with self.assertRaises(ValueError):
            fit_epitaxy_series((primary,), self.phases, self.stack, self.model, raw, fwhm=.045, eta=.15,
                               xrr=(replace(xrr, calibration=replace(cal, name="other")),),
                               dispersion=self.dispersion)

    def test_common_reference_covariance_cancels_in_equal_sensitivity_contrast(self):
        from types import SimpleNamespace
        stack = replace(self.stack, layers=tuple(replace(s, edge_symbol="Si") for s in self.stack.layers))
        variables = [LayerVariable(i, "edge_shift_ev", -5., 5.) for i in range(2)]
        space = ParameterSpace(stack, variables, self.model.repeats)
        cal = EnergyCalibration("foil", 11102, 11103, .3, .4)
        observed = np.repeat([-.5, 1.5], 4) + np.tile([-.03, .03], 4)

        def evaluate(s, delta=0.):
            calc = np.repeat([layer.edge_shift_ev - delta for layer in s.layers], 4)
            return SimpleNamespace(calculated=calc, difference=observed-calc, rwp=np.linalg.norm(observed-calc),
                                   has_signal=True)

        _, _, report = optimize_stack(space, evaluate, np.ones(8), None, None, 0, cal)
        for estimate in report.estimates:
            self.assertAlmostEqual(estimate.sensitivity, 1.)
            self.assertAlmostEqual(estimate.calibration, .5)
            self.assertAlmostEqual(estimate.stderr**2, estimate.statistical**2 + .25)
        contrast, = report.differences
        self.assertAlmostEqual(contrast.value, 2.)
        self.assertAlmostEqual(contrast.calibration, 0.)
        self.assertAlmostEqual(contrast.stderr, np.sqrt(2) * report.estimates[0].statistical)

    def test_timing_contribution_matches_independent_weighted_means(self):
        from types import SimpleNamespace
        stack = replace(self.stack, layers=tuple(replace(s, edge_symbol="Si") for s in self.stack.layers))
        variables = [LayerVariable(i, "edge_shift_ev", -5., 5.) for i in range(2)]
        space = ParameterSpace(stack, variables, self.model.repeats)
        cal = EnergyCalibration("foil", 11102, 11103, .3, .4)
        observed = np.repeat([-.5, 1.5], 4) + np.tile([-.03, -.03, .03, .03], 2)
        weight = np.ones(8)
        timing = np.tile([0., 0., np.sqrt(3), np.sqrt(3)], 2)

        def reweight(result):
            weight[:] = 1 / np.hypot(1., timing)
            return timing * weight

        def evaluate(s, delta=0.):
            calc = np.repeat([layer.edge_shift_ev - delta for layer in s.layers], 4)
            return SimpleNamespace(calculated=calc, difference=observed-calc, rwp=np.linalg.norm(weight*(observed-calc)),
                                   has_signal=True)

        _, _, report = optimize_stack(space, evaluate, weight, None, None, 0, cal, reweight)
        # Per-layer normalized weights are 0.4, 0.4, 0.1, 0.1. Only the last two have clock noise.
        for item, mean in zip(report.estimates, (-.518, 1.482), strict=True):
            self.assertAlmostEqual(item.value, mean)
            self.assertAlmostEqual(item.timing, np.sqrt(.06))
            self.assertAlmostEqual(item.stderr**2, item.statistical**2 + .25 + .06)
        contrast, = report.differences
        self.assertAlmostEqual(contrast.calibration, 0.)
        self.assertAlmostEqual(contrast.timing, np.sqrt(.12))
        self.assertAlmostEqual(contrast.stderr**2, contrast.statistical**2 + .12)

    def test_ge_k_edge_matches_published_forward_factors(self):
        # https://henke.lbl.gov/optical_constants/sf/ge.nff, in eV.
        energy = np.array([11103., 11103.2])
        fp = atomic_correction("Ge", energy)
        np.testing.assert_allclose(fp.real, [20.2986 - 32, 20.2990 - 32], atol=1e-8)
        np.testing.assert_allclose(fp.imag, [.512790, 3.89712], atol=1e-8)
        for e, value in zip(energy, fp):
            line = xray_wavelength(e / 1000)
            self.assertAlmostEqual(self.dispersion.corrections(line)["Ge"], value, places=8)
        with self.assertRaises(ValueError):
            atomic_correction("Ge", [10000, 31000])
        endpoint = round(xray_wavelength(30), 9)
        self.assertEqual(line_energy(endpoint), 30000.)
        self.assertTrue(np.isfinite(self.dispersion.corrections(endpoint)["Si"]))
        with self.assertRaises(ValueError):
            line_energy(endpoint - 1e-6)

    def test_signed_layer_shift_preserves_photon_energy_and_reference(self):
        wave = xray_wavelength(11.105)
        variable = LayerVariable(1, "edge_shift_ev", -5, 5)
        layers = (self.stack.layers[0], replace(self.stack.layers[1], edge_symbol="Ge"))
        start = replace(self.stack, layers=layers)
        curve = CorrectionCurve("Ge", "local.csv", [11101, 11103], [-8+1j, -10+3j], layer=1)
        for delta in (-3., 3.):
            stack = update_stack(start, [variable], [delta])
            d = replace(self.dispersion, curves=(curve,)).for_stack(stack)
            self.assertEqual(d.corrections(wave, 0), self.dispersion.corrections(wave, 0))
            self.assertEqual(d.corrections(wave, 1)["Si"], self.dispersion.corrections(wave, 1)["Si"])
            expected = -9+2j if delta > 0 else atomic_correction("Ge", 11108.)
            self.assertAlmostEqual(d.corrections(wave, 1)["Ge"], expected)
            self.assertEqual(d.source("Ge", 11105, 1), "local.csv" if delta > 0 else "Henke")
            np.testing.assert_array_equal(_index_offsets(stack, wave, wave, d), _index_offsets(stack, wave, wave))
            target = replace(stack, incidence_deg=.24)
            response = coherent_wave(target, self.phases, self.model, [38.], wave, CU_KA.alpha1, d)
            self.assertAlmostEqual(response.q_normal[0], 2*np.pi / wave *
                                   (np.sin(np.deg2rad(.24)) + np.sin(np.deg2rad(37.76))))
        with self.assertRaises(ValueError):
            Dispersion.from_stack(replace(start, layers=(layers[0], replace(layers[1], edge_symbol="Co"))),
                                  self.phases, "Si")
        with self.assertRaises(ValueError):
            replace(layers[1], edge_shift_ev=np.nan)
        with self.assertRaises(ValueError):
            replace(layers[0], edge_shift_ev=1)

    def test_gaussian_quadrature_resolves_shifted_step_against_dense_integral(self):
        # A deliberately off-centre, narrow absorption step within a wide band.
        center = 11103.43
        wave = xray_wavelength(center / 1000)
        sigma = 3.2 / np.sqrt(8 * np.log(2))
        stack = replace(self.stack, layers=(self.stack.layers[0],
                        replace(self.stack.layers[1], edge_symbol="Ge", edge_shift_ev=.57)))
        d = self.dispersion.for_stack(stack)
        nodes = energy_nodes(wave, 3.2, d)
        energies = np.array([line_energy(w) for w, _ in nodes])
        weights = np.array([p for _, p in nodes])
        self.assertAlmostEqual(weights.sum(), 1.)
        self.assertAlmostEqual(energies @ weights, center)
        self.assertAlmostEqual(((energies - center)**2) @ weights, sigma**2, delta=4e-5)
        self.assertTrue(np.all(weights > 0))
        dense = center + np.linspace(-5, 5, 60001) * sigma
        observed = d.spectrum("Ge", energies, 1)
        expected = atomic_correction("Ge", dense - .57)
        gauss = np.exp(-.5 * ((dense - center) / sigma)**2)
        for function in (lambda f: f.imag, lambda f: np.abs(20 + f)**2):
            self.assertAlmostEqual(function(observed) @ weights, np.average(function(expected), weights=gauss),
                                   delta=2e-5)
        self.assertEqual(energy_nodes(wave, 0, None), ((wave, 1.),))
        self.assertEqual(energy_nodes(wave, 1e-14, d), ((wave, 1.),))
        for bad in (np.nan, np.inf, -.5, 101):
            with self.assertRaises(ValueError):
                energy_nodes(wave, bad, d)
        with self.assertRaises(ValueError):
            energy_nodes(xray_wavelength(29.999), 2., d)

    def test_gaussian_xrr_averages_reflectivities_at_fixed_nominal_angles(self):
        source = self.xrr[0]
        wave = xray_wavelength(11.103)
        x = np.linspace(.10, 1.5, 41)
        q = 4*np.pi / wave * np.sin(np.deg2rad(x))
        scan = replace(source.scan, wavelength=wave, angle=q, intensity=np.arange(len(x), dtype=float))
        data = replace(source, scan=scan, axis="qz", energy_fwhm_ev=2., resolution_deg=0)
        def profile(entry):
            return XrrProfile(entry, CU_KA.alpha1, dispersion=self.dispersion).reflectivity(self.stack, 2)
        actual = profile(data)
        mono = replace(data, axis="theta", scan=replace(scan, angle=x), energy_fwhm_ev=0.)
        self.assertGreater(np.max(abs(actual - profile(mono))), 1e-5)
        # Independent midpoint integration. Qz must not move when changing wavelength.
        sigma = 2. / np.sqrt(8 * np.log(2))
        z = np.linspace(-5, 5, 321)
        signals = [profile(replace(mono, wavelength=xray_wavelength((11103 + t * sigma) / 1000))) for t in z]
        np.testing.assert_allclose(actual, np.average(signals, weights=np.exp(-z*z/2), axis=0),
                                   rtol=3e-4, atol=1e-7)

    def test_broadened_doublet_preserves_component_weights_and_angular_kernel(self):
        alpha1, alpha2 = xray_wavelength(11.104), xray_wavelength(11.102)
        grid = np.linspace(37.3, 38.6, 90)
        model = replace(self.model, repeats=2)
        stack = replace(self.stack, incidence_deg=.24)
        def simulate(wave, **kw):
            return simulate_profile(grid, stack, self.phases, model, wave, primary=CU_KA.alpha1,
                                    fwhm=.08, eta=.12, dispersion=self.dispersion, **kw)
        zero, = simulate(alpha1, energy_fwhm_ev=0)
        np.testing.assert_array_equal(zero.coherent, simulate(alpha1)[0].coherent)
        pair = simulate(alpha1, energy_fwhm_ev=2.2, wavelength2=alpha2, ratio=.4)
        for component, fraction in zip(pair, [1/1.4, .4/1.4]):
            wave = component.wavelength
            mono, = simulate(wave)
            np.testing.assert_array_equal(component.order, mono.order)
            self.assertGreater(np.max(abs(component.coherent / fraction - mono.coherent)), 1e-8)
            # Compare to incoherent intensity integration on an independent energy mesh.
            z = np.linspace(-5, 5, 161)
            energy = xray_energy(wave) + z * .0022 / np.sqrt(8*np.log(2))
            signals = [simulate(xray_wavelength(e))[0].coherent for e in energy]
            avg = np.average(signals, weights=np.exp(-z*z/2), axis=0)
            np.testing.assert_allclose(component.coherent / fraction, avg, atol=2e-4 * avg.max())

    def test_spectral_preview_retains_edge_knots_and_exact_scan_lines(self):
        scans = (ScanInput("Cu", self.primary, 2.5), *self.detectors)
        lines = tuple(series_lines(scans, self.xrr, CU_KA.alpha1, CU_KA.alpha2))
        self.assertEqual(len(lines), 6)
        distance, element, center = nearest_jump(self.dispersion.symbols, lines)
        self.assertEqual(element, "Ge")
        self.assertAlmostEqual(center, 11103.1)
        self.assertLess(distance, 2)
        hkl = self.model.hkl
        cell = strained_reflection(self.phases[1], hkl, 1.8)
        scan = edge_spectrum(cell, self.dispersion, element, lines, 10000., 4000., self.stack, 1)
        for energy in (11103., 11103.2, 10000.):
            self.assertLess(np.min(abs(scan.energy - energy)), 1e-8)
        for line in lines:
            i = np.searchsorted(scan.energy, line.energy)
            self.assertEqual(scan.energy[i], line.energy)
            self.assertAlmostEqual(scan.amplitude[i], cell.amplitude(self.dispersion.corrections(line.wavelength)))
            index = _index_offsets(self.stack, line.wavelength, CU_KA.alpha1, self.dispersion)[1]
            self.assertAlmostEqual(scan.index[i], index, places=14)
            self.assertAlmostEqual(scan.mu[i], 4*np.pi*index.imag / (line.wavelength * 1e-8))
        np.testing.assert_allclose(scan.intensity, np.abs(scan.opposite)**2, rtol=1e-10)
        rows = list(scan.rows(self.dispersion, element, 2, hkl, cell, lines))
        self.assertIn("GIXRD 2, XRR 1", [row[-1] for row in rows])
        self.assertEqual(rows[1][2], "Ge")
        self.assertEqual(rows[1][6:10], (2, *hkl))
        header_scan = replace(scans[0], use_file_doublet=True)
        extra = tuple(series_lines((scans[0], header_scan), (), CU_KA.alpha1, None))
        self.assertEqual([x.wavelength for x in extra], [CU_KA.alpha1, CU_KA.alpha1, CU_KA.alpha2])

    def test_nearby_gixrd_energies_cannot_collapse_to_primary_wavelength(self):
        a, b = self.detectors
        with self.assertRaisesRegex(ValueError, "λ₁"):
            fit_epitaxy_series((a, replace(b, incidence_deg=.33)), self.phases, self.stack, self.model,
                               a.scan.wavelength, fwhm=.045, eta=.15)

    def test_friedel_pair_sign_occupancy_and_thermal_weights(self):
        # A non-centrosymmetric two-site P1 cell distinguishes +i f″ from -i f″.
        crystal = Crystal("P1", 5 * np.eye(3), np.array([[0, 0, 0], [.25, 0, 0]]),
                          ("Si", "Ge"), np.array([1., .4]), np.array([0., .7]), 57.)
        hkl = np.array([[1, 0, 1], [-1, 0, -1]])
        g = np.sqrt(2) / 5
        f = self.dispersion.corrections(xray_wavelength(11.105))
        si = fxrayatq("Si", 2 * np.pi * g) + f["Si"]
        ge = (fxrayatq("Ge", 2 * np.pi * g) + f["Ge"]) * .4 * np.exp(-.7 * (g/2)**2)
        actual = structure_amplitudes(crystal, hkl, np.array([g]), np.array([0, 0]), f)
        np.testing.assert_allclose(actual, [si + 1j * ge, si - 1j * ge], atol=1e-10)
        self.assertLess(abs(actual[0]), abs(actual[1]))
        self.assertAlmostEqual(strained_reflection(crystal, hkl[0], 0).amplitude(f), actual[0])
        normal = structure_amplitudes(crystal, hkl, np.array([g]), np.array([0, 0]))
        self.assertAlmostEqual(normal[0], normal[1].conjugate())

    def test_single_layer_intensity_and_doublet_use_each_energy(self):
        # In a single homogeneous layer the correction multiplies the signal
        # by a known |F/F0|². No fitted scale or background can hide an error.
        phase = self.phases[1]
        stack = Stack(.24, (Layer(4, .265, 300, 0, .35, 1.8),), .22, 150)
        model = Superlattice(repeats=1)
        dispersion = Dispersion.from_stack(stack, (phase,), "Si")
        a, b = [s.scan.wavelength for s in reversed(self.detectors)]
        x = np.linspace(35, 40, 251)
        options = dict(fwhm=.045, eta=.15, wavelength2=b, primary=CU_KA.alpha1)
        pair, ordinary = [simulate_profile(x, stack, (phase,), model, a, dispersion=d, **options)
                          for d in (dispersion, replace(dispersion, anomalous=False))]
        q = 2*np.pi / 5.431 * np.sqrt(2 + (3 / 1.018)**2)
        f0 = .65 * fxrayatq("Si", q) + .35 * fxrayatq("Ge", q)
        for component, reference in zip(pair, ordinary):
            f = f0
            for fraction, atom in ((.65, Si), (.35, Ge)):
                f1, f2 = atom.xray.scattering_factors(wavelength=component.wavelength)
                f += fraction * (f1 - atom.number + 1j * f2)
            self.assertEqual(component.reflectivity, reference.reflectivity)
            np.testing.assert_allclose(component.coherent, reference.coherent * abs(f / f0)**2,
                                       rtol=1e-9, atol=1e-15)
            np.testing.assert_allclose(component.coherent, component.independent)
        # Disabling the correction leaves the original f0 calculation at λref.
        legacy = coherent_wave(stack, (phase,), model, x, a)
        control = coherent_wave(stack, (phase,), model, x, a, dispersion=replace(dispersion, anomalous=False))
        np.testing.assert_array_equal(legacy.coherent, control.coherent)

    def test_ge_edge_joint_fit_and_control_profiles(self):
        scans = (ScanInput("Cu", self.primary, 2.5), *self.detectors)
        wave = CU_KA.alpha1
        variables = optical_variables(self.stack, wave)[2:]
        start = update_stack(self.stack, variables, [.96, 235], wave)
        fit = fit_epitaxy_series(scans, self.phases, start, self.model, wave, wavelength2=CU_KA.alpha2,
                                 fwhm=.045, eta=.15, variables=variables, xrr=self.xrr, dispersion=self.dispersion)
        self.assertLess(fit.refinement.final_rwp, .017)
        self.assertAlmostEqual(fit.geometry.layers[1].mu_cm, 300, delta=5)
        self.assertAlmostEqual(fit.geometry.layers[1].critical_deg, .265, delta=.0003)
        for entry in fit.scans[1:]:
            self.assertGreater(entry.fit.ordinary_rwp, .3)
            self.assertLess(entry.fit.rwp, .04)
            self.assertEqual(entry.fit.ordinary_curve.shape, entry.fit.observed.shape)
        rows = list(epitaxy_rows(fit, self.phases, True))
        self.assertIn(("GIXRD_atomic_factor", "f0+f_prime+i*f_double_prime"), rows)
        self.assertEqual(sum(r[:1] == ("Ge",) for r in rows), 4)
        self.assertEqual(sum("f0_same_geometry" in r for r in rows), 3)
        header = next(i for i, row in enumerate(rows) if "Re_F_hkl" in row)
        for r in rows[header+1:header+9]:
            self.assertAlmostEqual(r[3]**2 + r[4]**2, r[5])
            self.assertGreater(abs(r[5] - r[7]), 1.)

    def test_experimental_factors_drive_diffraction_and_xrr_without_extrapolation(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "Ge.csv"
            path.write_text("# measured\nenergy_keV;f_prime;f_double_prime\n11,100;-8;1\n11,102;-12;3\n",
                            encoding="utf-8-sig")
            curve = CorrectionCurve.from_csv(path, "Ge")
        d = replace(self.dispersion, curves=(curve,))
        values = d.spectrum("Ge", [11100., 11101., 11102., 11105.])
        np.testing.assert_allclose(values[:3], [-8+1j, -10+2j, -12+3j])
        self.assertEqual(values[3], atomic_correction("Ge", 11105))
        self.assertEqual(d.source("Ge", 11105), "Henke")
        self.assertEqual(d.source("Ge", 11100), "Ge.csv")
        before, after = self.xrr
        for item, changed in ((before, True), (after, False)):
            wave = item.scan.wavelength
            a, b = [XrrProfile(item, CU_KA.alpha1, dispersion=optics).reflectivity(self.stack, 8)
                    for optics in (self.dispersion, d)]
            self.assertEqual(not np.allclose(a, b), changed)
            if changed:
                self.assertAlmostEqual(d.corrections(wave)["Ge"], -10+2j)
                si = Si.xray.scattering_factors(wavelength=wave)
                np.testing.assert_allclose(d.factors(wave)[1], .65 * np.array(si) + .35 * np.array([22, 2]))
        np.testing.assert_array_equal(_index_offsets(self.stack, CU_KA.alpha1, CU_KA.alpha1, d),
                                      _index_offsets(self.stack, CU_KA.alpha1, CU_KA.alpha1))

    def test_layer_specific_csv_overrides_shared_element_only_in_its_window(self):
        shared = CorrectionCurve("Si", "shared.csv", [11000, 11200], [1j, 1j])
        local = CorrectionCurve("Si", "alloy.csv", [11100, 11102], [-2+3j, -2+3j], layer=1)
        default = replace(self.dispersion, curves=(shared,))
        custom = replace(default, curves=(shared, local))
        wave = self.detectors[0].scan.wavelength
        self.assertEqual(custom.source("Si", 11101, 1), "alloy.csv")
        self.assertEqual(custom.source("Si", 11105, 1), "shared.csv")
        self.assertEqual(custom.corrections(wave, 0)["Si"], 1j)
        self.assertEqual(custom.corrections(wave, 1)["Si"], -2+3j)
        a, b = [_index_offsets(self.stack, wave, CU_KA.alpha1, d) for d in (default, custom)]
        np.testing.assert_array_equal(a[[0, 2]], b[[0, 2]])
        self.assertGreater(b[1].imag, a[1].imag)
        angles = np.linspace(36, 40, 100)
        signals = [coherent_wave(self.stack, self.phases, self.model, angles, wave, CU_KA.alpha1, d)
                   for d in (default, custom)]
        self.assertFalse(np.allclose(signals[0].coherent, signals[1].coherent))
        with self.assertRaises(ValueError):
            replace(default, curves=(replace(local, symbol="Ge", layer=0),))

    def test_reject_ambiguous_units_unphysical_or_duplicate_corrections(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "bad.csv"
            for value in ("11101,-1,1\n11102,-1,2", "energy_eV,f1,f2\n11101,-1,1\n11102,-1,2",
                          "energy_eV,f_prime,f_double_prime\n11101,-1,1\n11102,-1,NaN",
                          "energy_eV,f_prime,f_double_prime\n11101,-1,1\n11101,-1,2",
                          "energy_eV,f_prime,f_double_prime\n11101,-1,1\n11102,-1,-1",
                          "energy_eV,f_prime,f_double_prime\n11,-1,1\n12,-1,2"):
                path.write_text(value, encoding="utf-8")
                with self.subTest(value=value), self.assertRaises(ValueError):
                    CorrectionCurve.from_csv(path, "Ge")
        curve = CorrectionCurve("Ge", "test", [11100, 11102], [1j, 2j])
        for curves in ((curve, curve), (replace(curve, symbol="Co"),)):
            with self.assertRaises(ValueError):
                replace(self.dispersion, curves=curves)
