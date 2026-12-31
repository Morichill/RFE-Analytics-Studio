"""Short, irregular GIXRD/XRR scans checked against a dense Gaussian model."""
import unittest

import numpy as np
from scipy.linalg import block_diag
from scipy.special import roots_hermitenorm

from studio.clock_noise import TimingCovariance
from studio.energy_calibration import ClockSettings
from studio.epitaxy_refinement import ClockInformation


class ClockInformationTests(unittest.TestCase):
    def test_information_kept_after_fitting_all_layers(self):
        x, y, z = np.eye(3)
        # A sum of two layer responses is redundant even though neither
        # parameter alone is perfectly correlated with the clock.
        info = ClockInformation.from_jacobian(np.column_stack((x, y, x+y)), 2.)
        self.assertAlmostEqual(info.fraction, 0.)
        self.assertIsNone(info.profiled_sigma_s)
        info = ClockInformation.from_jacobian(np.column_stack((x, y, x+y+z)), 2.)
        self.assertAlmostEqual(info.fraction, 1/3)
        self.assertAlmostEqual(info.conditional_sigma_s, 2/np.sqrt(3))
        self.assertAlmostEqual(info.profiled_sigma_s, 2.)
        self.assertAlmostEqual(ClockInformation.from_jacobian(z[:, None], 1.).fraction, 1.)
        flat = ClockInformation.from_jacobian(np.zeros((8, 1)), 4.)
        self.assertEqual(flat.fraction, 0.)
        self.assertIsNone(flat.conditional_sigma_s)


class ClockNoiseTests(unittest.TestCase):
    def setUp(self):
        # The second scan runs backwards. Two of its times coincide with the
        # first scan. Include a third, independent detector with zero response.
        times = ([0., .5, 2., 4.5, 5., 8., 21., 90.],
                 [95., 90., 12., 6., 4.5, 2.5, .25],
                 [0., 1., 2., 3., 4.])
        self.times = np.concatenate(times)
        self.scan = np.repeat(np.arange(len(times)), list(map(len, times)))
        n = len(self.times)
        self.sigma = np.linspace(.2, 1.1, n)
        self.designs = []
        for i, t in enumerate(times):
            x = np.linspace(-1., 1., len(t))
            profile = np.exp(-5*x**2)
            columns = [profile, np.ones_like(x)]  # Reflectivity with flat background.
            if i != 1:
                columns.append(x)  # Diffraction with linear background.
            self.designs.append(np.column_stack(columns))
        self.design = block_diag(*self.designs)
        self.bounds = [[0., -np.inf, -np.inf], [0., 0.], [0., -np.inf, -np.inf]]
        self.coefficients = np.random.default_rng(216).normal(size=(4, n))
        self.coefficients *= np.array([.8, .25, .08, .04])[:, None]
        self.coefficients[:, self.scan == 2] = 0.
        z, w = roots_hermitenorm(5)
        response = self.signal(z[:, None]) * np.sqrt(w[:, None] / w.sum())
        self.responses = [response[:, self.scan == i] for i in range(len(times))]

    def signal(self, z):
        a, b, c, d = self.coefficients
        return a*z + b*(z**2 - 1) + c*z**3 + d*(z**4 - 3)

    def dense_timing(self, rho, tau, per_scan):
        # Directly integrate each pair of detector signals over two independent
        # normals X, Y, using X and r X + sqrt(1-r²) Y as timestamp errors.
        r = np.full((len(self.times), len(self.times)), rho)
        if tau:
            r *= np.exp(-np.abs(np.subtract.outer(self.times, self.times)) / tau)
        if per_scan:
            r[self.scan[:, None] != self.scan] = 0.
        np.fill_diagonal(r, 1.)
        z, w = roots_hermitenorm(6)
        w /= w.sum()
        second = r*z[:, None, None, None] + np.sqrt(1 - r*r)*z[None, :, None, None]
        first_signal = self.signal(z[:, None])[:, None, :, None]
        return np.einsum("abij,a,b->ij", first_signal * self.signal(second), w, w)

    def test_decaying_correlation_in_seconds(self):
        clock = ClockSettings(rho=.8, correlation_time_s=60.)
        self.assertAlmostEqual(clock.correlation_at(-60.), .8 / np.e)
        lags = np.array([0., 30., -120., 600.])
        np.testing.assert_allclose(clock.correlation_at(lags), .8 * np.exp([0., -.5, -2., -10.]))
        np.testing.assert_allclose(ClockSettings(rho=.8).correlation_at(lags), np.full(4, .8))
        self.assertAlmostEqual(ClockSettings(rho=1., correlation_time_s=6e8).correlation_at(6e8), np.exp(-1))
        for tau in (-.01, 6e8 + 1., np.inf, np.nan):
            with self.subTest(tau=tau), self.assertRaises(ValueError):
                ClockSettings(rho=.8, correlation_time_s=tau)

    def test_decay_requires_valid_timestamps(self):
        for times in (None, self.times[:-1], np.where(self.times == 0., np.inf, self.times),
                      np.where(self.times == 0., np.nan, self.times)):
            with self.subTest(times=times), self.assertRaises(ValueError):
                TimingCovariance(self.sigma, self.responses, .8, False, times_s=times, correlation_time_s=60.)

    def test_whitening_and_uncertainty_against_joint_gaussian_integral(self):
        for rho, tau in ((.8, 0.), (.8, 4.), (0., 60.), (1., 60.), (1., .001), (1., 1e6)):
            for per_scan in (False, True):
                with self.subTest(rho=rho, tau=tau, per_scan=per_scan):
                    noise = TimingCovariance(self.sigma, self.responses, rho, per_scan,
                                             times_s=self.times, correlation_time_s=tau)
                    timing = self.dense_timing(rho, tau, per_scan)
                    v = np.diag(self.sigma**2) + timing
                    transform = np.column_stack([noise.whiten(col) for col in np.eye(len(v))])
                    np.testing.assert_allclose(transform.T @ transform, np.linalg.inv(v), atol=2e-10)
                    influence = np.linalg.pinv(transform @ self.design)
                    local, clock = noise.split_noise(influence)
                    raw = influence @ transform
                    np.testing.assert_allclose(local @ local.T, (raw*self.sigma**2) @ raw.T, atol=2e-10)
                    np.testing.assert_allclose(clock @ clock.T, raw @ timing @ raw.T, atol=2e-10)

    def test_projection_with_active_scale_and_background_bounds(self):
        x = self.design
        for per_scan in (False, True):
            timing = self.dense_timing(.9, 8., per_scan)
            v = np.diag(self.sigma**2) + timing
            for active in (False, True):
                with self.subTest(per_scan=per_scan, active=active):
                    beta = np.array([3., 4., -.5, 2., 1., 3., 1., .5])
                    gradient = np.zeros_like(beta)
                    if active:
                        beta[[0, 4]] = 0.
                        gradient[[0, 4]] = [.8, 1.1]
                    # Construct the exact constrained GLS solution. The gradient
                    # vanishes at free coefficients and is positive at the bounds.
                    y = x @ beta - v @ x @ np.linalg.solve(x.T @ x, gradient)
                    noise = TimingCovariance(self.sigma, self.responses, .9, per_scan,
                                             times_s=self.times + 500., correlation_time_s=8.)
                    fitted = noise.project(self.designs, y, self.bounds)
                    np.testing.assert_allclose(fitted, beta, atol=2e-9)
                    np.testing.assert_allclose(x.T @ np.linalg.solve(v, x @ fitted - y), gradient, atol=2e-9)
