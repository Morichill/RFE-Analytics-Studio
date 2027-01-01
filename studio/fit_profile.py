"""Bounded one-dimensional slices and profiles of the joint weighted objective.

The fitted weights, clock covariance, angular grids and calibration stay fixed.
Every call to the prepared forward model re-projects scales and backgrounds.
"""
from dataclasses import dataclass
from typing import Callable

import numpy as np
from scipy.optimize import least_squares

from .file_io import csv_text


@dataclass(frozen=True)
class ProfilePoint:
    value: float
    fixed: float | None
    objective: float | None
    parameters: tuple[float, ...] = ()
    error: str = ""
    fixed_error: str = ""


@dataclass(frozen=True)
class ProfileInterval:
    low: float
    high: float
    left: str
    right: str


@dataclass(frozen=True)
class ProfileResult:
    index: int
    refit: bool
    base: float
    points: tuple[ProfilePoint, ...]
    calls: int
    stopped: bool = False

    @property
    def best(self):
        return min((p for p in self.points if p.objective is not None), key=lambda p: p.objective)

    @property
    def improved(self):
        return self.best.objective < self.base - max(1e-8, 1e-8 * self.base)

    def intervals(self, threshold):
        """Piecewise-linear sublevel sets. A gap never counts as a crossing."""
        if not np.isfinite(threshold) or threshold <= 0:
            raise ValueError("Задайте положительный порог Δχ².")
        cut = self.base + threshold

        def endpoint(i, step):
            p = self.points[i]
            if not 0 <= i + step < len(self.points):
                return p.value, "limit"
            q = self.points[i + step]
            if q.objective is None:
                return p.value, "gap"
            fraction = (cut - p.objective) / (q.objective - p.objective)
            return p.value + fraction * (q.value - p.value), "crossing"

        regions = []
        first = None
        for i, p in enumerate(self.points):
            if p.objective is not None and p.objective <= cut:
                if first is None:
                    first = i
            elif first is not None:
                a, left = endpoint(first, -1)
                b, right = endpoint(i - 1, 1)
                regions.append(ProfileInterval(a, b, left, right))
                first = None
        if first is not None:
            a, left = endpoint(first, -1)
            regions.append(ProfileInterval(a, self.points[-1].value, left, "limit"))
        return tuple(regions)


class ProfileProblem:
    """Reusable numerical state of a single successful fit, with no UI references."""

    def __init__(self, space, optimum, residual, jacobian, evaluate: Callable):
        self.space = space
        self.optimum = optimum.copy()
        self.values = space.decode(optimum)
        self.base = float(residual @ residual)
        self.jacobian = jacobian
        self.evaluate = evaluate

    def _direction(self, index):
        # Predict compensating movements using the normalized coordinates of
        # the original solver. Used for warm starts only, never for χ² itself.
        other = np.arange(len(self.values)) != index
        columns = self.jacobian[:, other]
        lengths = np.linalg.norm(columns, axis=0)
        scale = np.where(lengths > 0., lengths, 1.)
        delta = np.ones_like(self.optimum)
        if other.any():
            delta[other] = np.linalg.lstsq(columns / scale, -self.jacobian[:, index], rcond=1e-7)[0] / scale
        return delta

    def suggested_range(self, index, *, refit=True):
        low, high = self.space.lower[index], self.space.upper[index]
        slope = self.jacobian @ self._direction(index) if refit else self.jacobian[:, index]
        norm = np.linalg.norm(slope)
        if norm <= 1e-10:
            return float(low), float(high)
        # About four local profile widths either side. Use the actual σ²
        # coordinate for roughness, even at a smooth interface.
        bounds = []
        for sign in (-1, 1):
            unit = self.optimum.copy()
            unit[index] = np.clip(unit[index] + sign * max(4. / norm, 1e-6), 0., 1.)
            bounds.append(float(self.space.decode(unit)[index]))
        return tuple(bounds)

    def grid(self, index, low, high, count):
        """Use the exact fitted value once, also for a fit on a box boundary."""
        center = self.values[index]
        if not (self.space.lower[index] <= low <= center <= high <= self.space.upper[index]
                and low < high and np.isfinite(high - low)):
            raise ValueError("Диапазон должен включать результат и лежать внутри границ уточнения.")
        if not isinstance(count, int) or not 3 <= count <= 101:
            raise ValueError("Задайте от 3 до 101 точки.")
        steps = count - 1
        left = round(steps * (center - low) / (high - low))
        left = max(int(low < center), min(steps - int(high > center), left))
        grid = np.r_[np.linspace(low, center, left + 1)[:-1], np.linspace(center, high, steps - left + 1)]
        if np.any(np.diff(grid) <= 0):
            raise ValueError("Шаг сетки слишком мал. Расширьте диапазон или уменьшите число точек.")
        return grid

    def calculate(self, index, low, high, count, *, refit=True, cancel=None, progress=None, previous=None):
        """Visit the grid from the optimum outwards. Keep the two branches separate."""
        grid = self.grid(index, low, high, count)
        center = self.values[index]
        pivot = int(np.searchsorted(grid, center))
        anchor = ProfilePoint(float(center), self.base, self.base, tuple(map(float, self.values)))
        points = [ProfilePoint(float(x), None, None) for x in grid]
        points[pivot] = anchor
        free = np.arange(len(self.values)) != index
        refit = bool(refit and free.any())
        direction = self._direction(index)
        order = sorted((i for i in range(count) if i != pivot), key=lambda i: abs(grid[i] - center))
        calls = 0

        def stopped():
            return cancel is not None and cancel.is_set()

        def snapshot():
            return ProfileResult(index, refit, self.base, tuple(points), calls, stopped())

        def notify():
            if progress is not None:
                progress(snapshot())

        def evaluate(unit):
            nonlocal calls
            if stopped():
                raise InterruptedError
            calls += 1
            notify()
            residual = self.evaluate(unit, cancel)
            if not np.isfinite(residual).all():
                raise ValueError("Расчёт дал нечисловое значение.")
            return residual

        # Reuse completed grid positions only for this exact fit.
        cached = {}
        if previous is not None and previous.index == index and previous.owner is self:
            cached = {p.value: p for p in previous.result.points if p.objective is not None}

        def point(value, cached_point):
            physical = self.values.copy()
            physical[index] = value
            unit = self.optimum.copy()
            unit[index] = (self.space.encode(physical)[index] - self.space.origin[index]) / self.space.span[index]
            unit[index] = np.clip(unit[index], 0., 1.)
            if cached_point is not None and refit and previous.result.refit:
                return cached_point
            fixed = None
            fixed_error = ""
            if cached_point is not None:
                fixed = cached_point.fixed
                fixed_error = cached_point.fixed_error
            else:
                try:
                    r = evaluate(unit)
                    fixed = float(r @ r)
                except (ValueError, FloatingPointError, np.linalg.LinAlgError) as exc:
                    # The other parameters may compensate for extinction of a
                    # reflection even if the fixed slice has no positive scale.
                    fixed_error = str(exc)
            if not refit:
                if fixed is None:
                    return ProfilePoint(value, None, None, error=fixed_error)
                return ProfilePoint(value, fixed, fixed, tuple(map(float, physical)))

            def residual(z):
                unit[free] = z + 0.5
                return evaluate(unit)

            # Use the preceding converged point on this side when available.
            side = [p for p in points if p.parameters and (p.value - center) * (value - p.value) >= 0]
            neighbor = min(side, key=lambda p: abs(p.value - value))
            start = (self.space.encode(np.array(neighbor.parameters)) - self.space.origin) / self.space.span
            guess = np.clip(start + direction * (unit[index] - start[index]), 0., 1.)
            starts = [guess[free]]
            if fixed is not None and not np.array_equal(guess[free], self.optimum[free]):
                starts.append(self.optimum[free])
            # A local predictor may leave the physically valid region or find
            # a worse basin. In that case retry from the feasible fixed slice.
            for attempt, seed in enumerate(starts):
                precise = attempt or self.space.refine_clock and free[-1]
                try:
                    result = least_squares(residual, seed - .5, bounds=(-.5, .5),
                                           jac="3-point" if precise else "2-point",
                                           max_nfev=40, xtol=1e-7, ftol=1e-8)
                    if not result.success:
                        raise ValueError("Нет сходимости при повторном подборе.")
                    if fixed is not None and 2 * result.cost > fixed + max(1e-9, fixed * 1e-8):
                        raise ValueError("Повторный подбор не улучшил фиксированное решение.")
                except (ValueError, FloatingPointError, np.linalg.LinAlgError) as exc:
                    error = str(exc)
                    continue
                unit[free] = result.x + 0.5
                parameters = self.space.decode(unit)
                parameters[index] = value
                return ProfilePoint(value, fixed, float(2 * result.cost), tuple(map(float, parameters)),
                                    fixed_error=fixed_error)
            return ProfilePoint(value, fixed, None, error=error, fixed_error=fixed_error)

        notify()
        for i in order:
            if stopped():
                break
            value = float(grid[i])
            try:
                candidate = point(value, cached.get(value))
            except InterruptedError:
                break
            except (ValueError, FloatingPointError, np.linalg.LinAlgError) as exc:
                candidate = ProfilePoint(value, None, None, error=str(exc))
            if stopped():
                break
            points[i] = candidate
            notify()
        return snapshot()


@dataclass(frozen=True)
class ProfileCache:
    owner: ProfileProblem
    result: ProfileResult

    @property
    def index(self):
        return self.result.index


def profile_rows(problem, result, threshold):
    """Machine-readable identifiers and complete fitted vectors for each sampled value."""
    variables = problem.space.variables
    v = variables[result.index]
    yield ("target", v.target, "variable", v.field, "refit", int(result.refit),
           "stopped", int(result.stopped), "evaluations", result.calls)
    yield ("fit_value", problem.values[result.index], "chi2_at_fit", result.base,
           "delta_chi2_threshold", threshold, "frozen_weights", 1, "fixed_calibration", 1)
    yield ("low", "high", "left", "right")
    for interval in result.intervals(threshold):
        yield (interval.low, interval.high, interval.left, interval.right)
    yield ("value", "chi2", "delta_chi2", "delta_chi2_fixed", "status", "reason", "fixed_reason",
           *(f"{v.target}_{v.field}" for v in variables))
    for p in result.points:
        status = "ok" if p.objective is not None else "failed" if p.error else "not_run"
        yield (p.value, p.objective, p.objective - result.base if p.objective is not None else "",
               p.fixed - result.base if p.fixed is not None else "", status, csv_text(p.error),
               csv_text(p.fixed_error), *(p.parameters or ("",) * len(variables)))
