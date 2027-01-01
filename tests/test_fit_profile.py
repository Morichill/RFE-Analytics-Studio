"""Analytic reference problems and the real bounded GIXRD/XRR simulator."""
import unittest
from threading import Event

import numpy as np

from studio.diffraction_io import CU_KA
from studio.energy_calibration import ClockSettings
from studio.epitaxy import ScanInput, fit_epitaxy_series, simulated_superlattice, simulated_xrr
from studio.epitaxy_refinement import LayerVariable, ParameterSpace
from studio.fit_profile import ProfileCache, ProfileProblem, profile_rows
from studio.gixrd_optics import Layer, Stack


class ProfileTests(unittest.TestCase):
    def setUp(self):
        stack = Stack(.3, (Layer(5, .2, 150, 0),), .25, 300)
        variables = (LayerVariable(0, "thickness_nm", 1., 9.),)
        self.space = ParameterSpace(stack, variables, 1, clock=ClockSettings(0., True, -3., 3.))

    def problem(self, response=None):
        def residual(unit, stop):
            thickness, dt = self.space.decode(unit)
            if response is not None:
                return response(thickness - 5, dt)
            return np.array([thickness - 5 + dt, thickness - 5, 2.])
        jac = np.array([[8., 6.], [8., 0.], [0., 0.]])
        return ProfileProblem(self.space, self.space.initial, residual(self.space.initial, None), jac, residual)

    def test_linear_clock_contrast_and_cache(self):
        problem = self.problem()
        problem.jacobian *= 2
        self.assertLess(problem.suggested_range(1, refit=False)[1], problem.suggested_range(1)[1])
        fixed = problem.calculate(1, -3, 3, 13, refit=False)
        self.assertEqual(fixed.calls, 12)
        for p in fixed.points:
            self.assertAlmostEqual(p.fixed - fixed.base, p.value**2)
        sweep = problem.calculate(1, -3, 3, 13, previous=ProfileCache(problem, fixed))
        self.assertTrue(sweep.refit)
        for p in sweep.points:
            self.assertAlmostEqual(p.objective - sweep.base, p.value**2 / 2)
            self.assertAlmostEqual(p.parameters[0], 5 - p.value/2)
        # Intersections exactly on two samples and between two samples.
        region, = sweep.intervals(2.)
        np.testing.assert_allclose((region.low, region.high), (-2., 2.))
        self.assertEqual((region.left, region.right), ("crossing", "crossing"))
        region, = sweep.intervals(1.)
        np.testing.assert_allclose((region.low, region.high), (-1.4, 1.4))
        region, = sweep.intervals(10.)
        self.assertEqual((region.left, region.right), ("limit", "limit"))
        cached = problem.calculate(1, -3, 3, 13, previous=ProfileCache(problem, sweep))
        self.assertEqual(cached.calls, 0)
        self.assertEqual(cached.points, sweep.points)
        other = self.problem().calculate(1, -3, 3, 13, previous=ProfileCache(problem, sweep))
        self.assertGreater(other.calls, 0)
        np.testing.assert_array_equal(problem.values, [5, 0])

    def test_disconnected_sets_and_gap(self):
        def periodic(dx, dt):
            if dt == 1:
                raise ValueError("=gap")
            return np.array([dx, dt*(dt+2)])
        problem = self.problem(periodic)
        result = problem.calculate(1, -3, 3, 13, refit=False)
        first, second = result.intervals(.6)
        self.assertLess(first.low, -2.)
        self.assertLess(first.high, second.low)
        self.assertEqual(second.right, "crossing")
        first, second = result.intervals(30.)
        self.assertEqual(first.right, "gap")
        self.assertEqual(first.high, .5)
        self.assertEqual(second.left, "gap")
        rows = list(profile_rows(problem, result, .6))
        self.assertIn("1_thickness_nm", rows[-14])
        self.assertIn("series_clock_offset_s", rows[-14])
        self.assertTrue(all(len(row) == len(rows[-14]) for row in rows[-13:]))
        self.assertEqual(rows[-5][4:6], ("failed", "'=gap"))

    def test_cancel_resume_and_inferior_minimum(self):
        problem = self.problem(lambda dx, dt: np.array([dx, dt + 1]))
        stop = Event()

        def watch(state):
            if state.calls >= 3:
                stop.set()

        partial = problem.calculate(1, -3, 3, 7, refit=False, cancel=stop, progress=watch)
        self.assertTrue(partial.stopped)
        self.assertEqual(sum(p.objective is not None for p in partial.points), 3)
        self.assertEqual(partial.intervals(4)[0].right, "gap")
        done = problem.calculate(1, -3, 3, 7, refit=False, previous=ProfileCache(problem, partial))
        self.assertEqual(done.calls, 4)
        self.assertTrue(done.improved)
        self.assertEqual(done.best.value, -1.)
        self.assertEqual(done.best.objective, 0.)
        self.assertEqual(done.base, 1.)

    def test_grid_at_bounds_and_roughness_squared(self):
        problem = self.problem()
        for low, high in ((0., 3.), (-3., 0.), (-.05, 2.), (-3., .05)):
            x = problem.grid(1, low, high, 6)
            self.assertEqual(len(x), 6)
            self.assertEqual((x[0], x[-1]), (low, high))
            self.assertEqual(sum(x == 0.), 1)
            self.assertTrue(np.all(np.diff(x) > 0))
        for low, high, count in ((-4., 1., 5), (1., 2., 5), (-1., 2., 1), (-2., np.nan, 21)):
            with self.assertRaises(ValueError):
                problem.grid(1, low, high, count)
        var = LayerVariable(0, "roughness_nm", 0., 1.)
        space = ParameterSpace(self.space.stack, (var,), 1)
        p = ProfileProblem(space, np.zeros(1), np.zeros(1), np.array([[16.]]), lambda x, _: 16*x)
        self.assertEqual(p.suggested_range(0), (0., .5))
        sweep = p.calculate(0, 0., 1., 5)
        self.assertFalse(sweep.refit)
        np.testing.assert_allclose([r.objective for r in sweep.points], 256*np.linspace(0, 1, 5)**4)

    def test_invalid_predictor_or_fixed_slice_does_not_hide_feasible_profile(self):
        def relation(x, y):
            if abs(y) > 2.4:
                raise ValueError("invalid predictor")
            return np.array([x, y - 2*x/(1+x*x)])
        problem = self.problem(relation)
        problem.jacobian = np.array([[8., 0.], [-16., 6.]])
        curve = problem.calculate(0, 3., 7., 3)
        np.testing.assert_allclose([p.objective for p in curve.points], [4., 0., 4.])

        def coupled(x, y):
            if abs(x-y) > .5:
                raise ValueError("no scale")
            return np.array([x, y-x])
        problem = self.problem(coupled)
        problem.jacobian = np.array([[8., 0.], [-8., 6.]])
        curve = problem.calculate(0, 3., 7., 3)
        self.assertIsNone(curve.points[0].fixed)
        self.assertEqual(curve.points[0].fixed_error, "no scale")
        np.testing.assert_allclose([p.objective for p in curve.points], [4., 0., 4.])
        fixed = problem.calculate(0, 3., 7., 3, refit=False, previous=ProfileCache(problem, curve))
        self.assertIsNone(fixed.points[-1].objective)
        self.assertEqual(fixed.points[-1].error, "no scale")

    def test_simulator_observed_minus_calculated_and_profile_center(self):
        scan, phases, stack, model = simulated_superlattice()
        xrr = simulated_xrr()
        v = (LayerVariable(0, "thickness_nm", 4.7, 5.3),)
        fit = fit_epitaxy_series((ScanInput("GI", scan, stack.incidence_deg),), phases, stack, model,
                                 CU_KA.alpha1, fwhm=.045, eta=.15, wavelength2=CU_KA.alpha2,
                                 xrr=(xrr,), variables=v, capture_profile=True)
        report = fit.refinement
        problem = report.profile_problem
        gi, xr = report.residuals
        np.testing.assert_allclose(gi, fit.difference / np.sqrt(np.maximum(1, fit.observed)))
        np.testing.assert_allclose(xr, fit.xrr[0].fit.difference / fit.xrr[0].sigma)
        np.testing.assert_allclose(problem.evaluate(problem.optimum, None), -np.r_[gi, xr], atol=1e-8)
        self.assertAlmostEqual(problem.base, gi@gi + xr@xr, places=6)
        result = problem.calculate(0, *problem.suggested_range(0), 5)
        self.assertEqual(result.best.value, report.estimates[0].value)
        self.assertTrue(all(p.objective is not None for p in result.points))
