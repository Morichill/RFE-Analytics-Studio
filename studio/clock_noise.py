"""Low-rank covariance of detector signals sharing Gaussian timestamp errors."""
import numpy as np
from scipy.linalg import block_diag
from scipy.optimize import lsq_linear

from .energy_calibration import _CLOCK_W, _CLOCK_X


# The rows of a response already contain sqrt(quadrature weight) times the
# centred intensity. Mehler's formula gives rho**k for Hermite mode k.
_MODES = np.polynomial.hermite_e.hermevander(_CLOCK_X, 4)[:, 1:]
_MODES *= np.sqrt(_CLOCK_W[:, None] / np.array([1., 2., 6., 24.]))


class _Group:
    def __init__(self, sigma, response, rho):
        self.shared = (response.T @ _MODES) * rho**(np.arange(1, 5)/2)
        variance = np.sum(response**2, axis=0) - np.sum(self.shared**2, axis=1)
        self.independent = np.sqrt(np.maximum(0., variance)) if rho < 1 else np.zeros_like(sigma)
        self.diagonal = np.hypot(sigma, self.independent)
        # V = D (I + B Bᵀ) D. Only four columns are needed, even for long scans.
        self.u, s, _ = np.linalg.svd(self.shared / self.diagonal[:, None], full_matrices=False)
        self.update = self.u * (1 / np.hypot(1., s) - 1)

    def rotate(self, x):
        return x + self.update @ (self.u.T @ x)

    def project(self, designs, observed, bounds):
        # Equivalent to minimizing the GLS objective. Profile out a common
        # four-component Gaussian variable with a unit penalty. QR compresses
        # each scan before assembling the joint linear problem.
        blocks, shared, targets = [], [], []
        start = 0
        for design in designs:
            end = start + len(design)
            raw = np.column_stack((design, self.shared[start:end], observed[start:end]))
            r = np.linalg.qr(raw / self.diagonal[start:end, None], mode="r")
            blocks.append(r[:, :-5])
            shared.append(r[:, -5:-1])
            targets.append(r[:, -1])
            start = end
        matrix = np.column_stack((block_diag(*blocks), np.vstack(shared)))
        penalty = np.zeros((4, matrix.shape[1]))
        penalty[:, -4:] = np.eye(4)
        matrix = np.vstack((matrix, penalty))
        target = np.concatenate([*targets, np.zeros(4)])
        lower = np.concatenate([*bounds, np.full(4, -np.inf)])
        result = lsq_linear(matrix, target, bounds=(lower, np.inf), method="bvls")
        if not result.success:
            raise ValueError("Не удалось согласовать масштабы и фон сканов при заданной корреляции.")
        return result.x[:-4]


class TimingCovariance:
    """Whiten jointly across a series or independently for each acquisition."""

    def __init__(self, sigma, responses, rho, per_scan):
        self.sigma = sigma
        self.groups = []
        spans = [[r] for r in responses] if per_scan else [responses]
        start = index = 0
        for span in spans:
            response = np.concatenate(span, axis=1)
            points = slice(start, start + response.shape[1])
            scans = slice(index, index + len(span))
            self.groups.append((points, scans, _Group(sigma[points], response, rho)))
            start, index = points.stop, scans.stop

    def whiten(self, residual):
        return np.concatenate([g.rotate(residual[i] / g.diagonal) for i, _, g in self.groups])

    def split_noise(self, influence):
        # Pull the signed parameter influence back into raw detector units.
        # Shared columns must be kept for differences between layer estimates.
        local, timing = [], []
        for i, _, g in self.groups:
            raw = g.rotate(influence[:, i].T).T / g.diagonal
            local.append(raw * self.sigma[i])
            timing.extend([raw * g.independent, raw @ g.shared])
        return np.column_stack(local), np.column_stack(timing)

    def project(self, designs, observed, bounds):
        return np.concatenate([g.project(designs[j], observed[i], bounds[j]) for i, j, g in self.groups])
