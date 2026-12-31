"""Signal covariance for shared Gaussian timestamp errors, including time decay."""
import numpy as np
from scipy.linalg import block_diag
from scipy.optimize import lsq_linear

from .energy_calibration import _CLOCK_W, _CLOCK_X


# Responses contain sqrt(quadrature weight) times the centred intensity.
# For Hermite mode k, Mehler's formula gives rho**k * exp(-k*abs(dt)/tau).
_ORDER = np.arange(1, len(_CLOCK_W))
_MODES = np.polynomial.hermite_e.hermevander(_CLOCK_X, len(_ORDER))[:, 1:]
_MODES *= np.sqrt(_CLOCK_W[:, None] / np.array([1., 2., 6., 24.]))


def _solve(matrix, target, lower):
    result = lsq_linear(matrix, target, bounds=(lower, np.inf), method="bvls")
    if not result.success:
        raise ValueError("Не удалось согласовать масштабы и фон сканов при заданной корреляции.")
    return result.x


class _Noise:
    def __init__(self, sigma, response, rho):
        self.shared = (response.T @ _MODES) * rho**(_ORDER/2)
        variance = np.sum(response**2, axis=0) - np.sum(self.shared**2, axis=1)
        self.independent = np.sqrt(np.maximum(0., variance)) if rho < 1 else np.zeros_like(sigma)
        self.diagonal = np.hypot(sigma, self.independent)


class _Group(_Noise):
    """Time-independent shared noise. Only four columns are needed per group."""
    def __init__(self, sigma, response, rho):
        super().__init__(sigma, response, rho)
        # V = D (I + B Bᵀ) D.
        self.u, s, _ = np.linalg.svd(self.shared / self.diagonal[:, None], full_matrices=False)
        self.update = self.u * (1 / np.hypot(1., s) - 1)

    def rotate(self, x):
        return x + self.update @ (self.u.T @ x)

    def whiten(self, residual):
        return self.rotate(residual / self.diagonal)

    def pullback(self, influence):
        raw = self.rotate(influence.T).T / self.diagonal
        return raw, raw @ self.shared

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
        return _solve(matrix, target, lower)[:-4]


class _DecayGroup(_Noise):
    """Four stationary Markov modes. Factor once, then reuse the innovations filter."""

    def __init__(self, sigma, response, rho, times_s, tau):
        super().__init__(sigma, response, rho)
        # Reverse sweeps, interleaved scans and ties are valid. A zero response
        # (e.g. the uncalibrated control scan) does not update the filter.
        active = np.flatnonzero(self.shared.any(axis=1))
        self.order = active[np.argsort(times_s[active], kind="stable")]
        with np.errstate(over="ignore"):
            step = np.diff(times_s[self.order], prepend=-np.inf)[:, None] * _ORDER / tau
        self.decay = np.exp(-step)
        self.process = np.sqrt(-np.expm1(-2 * step))
        self.gain = np.empty_like(self.decay)
        self.std = self.diagonal.copy()
        p = np.eye(len(_ORDER))
        for j, i in enumerate(self.order):
            h, a = self.shared[i], self.decay[j]
            p *= np.outer(a, a)
            p.flat[::len(_ORDER)+1] += self.process[j]**2
            ph = p @ h
            variance = h @ ph + self.diagonal[i]**2
            self.std[i] = np.sqrt(variance)
            self.gain[j] = ph / variance
            p -= np.outer(ph, self.gain[j])

    def whiten(self, residual):
        # Work in time order but return rows in the original detector order.
        out = np.array(residual, dtype=float, copy=True)
        if out.ndim == 1:
            return self._filter(out[:, None])[:, 0]
        return self._filter(out)

    def _filter(self, out):
        state = np.zeros((len(_ORDER), out.shape[1]))
        for j, i in enumerate(self.order):
            state *= self.decay[j, :, None]
            out[i] -= self.shared[i] @ state
            state += self.gain[j, :, None] * out[i]
        out /= self.std[:, None]
        return out

    def pullback(self, influence):
        # Adjoint of the filter. Each state innovation has its own independent
        # column, shared across every fitted parameter and every layer contrast.
        raw = influence / self.std
        modes = np.empty((len(self.order), len(_ORDER), len(influence)))
        state = np.zeros((len(_ORDER), len(influence)))
        for j in range(len(self.order)-1, -1, -1):
            i = self.order[j]
            raw[:, i] += self.gain[j] @ state
            state -= self.shared[i, :, None] * raw[:, i]
            modes[j] = -self.process[j, :, None] * state
            state *= self.decay[j, :, None]
        return raw, modes.reshape(-1, len(influence)).T

    def project(self, designs, observed, bounds):
        # Whiten scales, background columns and target with the same operator.
        matrix = self._filter(np.column_stack((block_diag(*designs), observed)))
        return _solve(matrix[:, :-1], matrix[:, -1], np.concatenate(bounds))


class TimingCovariance:
    """Whiten jointly across a series or independently for each acquisition."""

    def __init__(self, sigma, responses, rho, per_scan, *, times_s=None, correlation_time_s=0.):
        self.sigma = np.asarray(sigma, dtype=float)
        if not 0 <= correlation_time_s <= 6e8:
            raise ValueError("Задайте время корреляции от 0 до 600 000 000 с.")
        if not 0 <= rho <= 1:
            raise ValueError("Корреляция меток должна быть от 0 до 1.")
        if correlation_time_s:
            times_s = np.asarray(times_s, dtype=float)
            if times_s.shape != self.sigma.shape or not np.isfinite(times_s).all():
                raise ValueError("Для затухающей корреляции нужны конечные времена всех точек в секундах.")
        self.groups = []
        spans = [[r] for r in responses] if per_scan else [responses]
        start = index = 0
        for span in spans:
            response = np.concatenate(span, axis=1)
            points = slice(start, start + response.shape[1])
            scans = slice(index, index + len(span))
            if correlation_time_s:
                group = _DecayGroup(self.sigma[points], response, rho, times_s[points], correlation_time_s)
            else:
                group = _Group(self.sigma[points], response, rho)
            self.groups.append((points, scans, group))
            start, index = points.stop, scans.stop

    def whiten(self, residual):
        return np.concatenate([g.whiten(residual[i]) for i, _, g in self.groups])

    def split_noise(self, influence):
        local, timing = [], []
        for i, _, g in self.groups:
            raw, shared = g.pullback(influence[:, i])
            local.append(raw * self.sigma[i])
            timing.extend([raw * g.independent, shared])
        return np.column_stack(local), np.column_stack(timing)

    def project(self, designs, observed, bounds):
        return np.concatenate([g.project(designs[j], observed[i], bounds[j]) for i, j, g in self.groups])
