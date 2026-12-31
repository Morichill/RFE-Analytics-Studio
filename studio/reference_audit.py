"""Leave out one energy reference at a time, retaining the original calibration model."""
from concurrent.futures import CancelledError
from dataclasses import dataclass, replace

import numpy as np
from scipy.linalg import cho_factor, cho_solve

from .energy_calibration import MultiPointCalibration, POINT_COLUMNS, point_values
from .file_io import csv_text
from .localization import tr


@dataclass(frozen=True)
class ReferenceCheck:
    index: int
    status: str
    reason: str = ""
    error_ev: float | None = None
    sigma_ev: float | None = None
    leverage: float | None = None
    max_change_ev: float | None = None
    affected_index: int | None = None

    @property
    def score(self):
        return self.error_ev / self.sigma_ev if self.sigma_ev else None


def _check(full, i, data):
    # A clock offset applies to sample scans only. Reference times are absolute.
    # Refit with the original options, including the slope-dependent weights.
    reduced = replace(full, points=full.points[:i] + full.points[i+1:])
    raw, reference, measured_u, reference_u, minutes = data
    x = (raw - reduced.center) / reduced.span
    gradient = np.full_like(x, reduced.coefficients[1])
    columns = [np.ones_like(x), x]
    if reduced.quadratic:
        columns.append(x*x)
        gradient += 2 * x * reduced.coefficients[2]
    keep = np.arange(len(raw)) != i
    outside = not raw[keep].min() <= raw[i] <= raw[keep].max()
    if reduced.drift:
        t = (minutes - reduced.epoch) / reduced.duration
        columns.append(t)
        if reduced.quadratic_drift:
            columns.append(t*t)
        outside = outside or not minutes[keep].min() <= minutes[i] <= minutes[keep].max()
    slope = 1 + gradient / reduced.span
    if slope[i] <= 0:
        raise ValueError("Шкала без этой точки нарушает порядок энергий в месте проверки.")
    design = np.column_stack(columns)
    b = design[i]
    error = reference[i] - raw[i] - b @ reduced.coefficients
    # Sensitivity on the surviving references only, without extrapolating there.
    changes = np.abs(reduced.residuals - full.residuals[keep])
    peak = int(np.argmax(changes))

    # The held-out reference can share its certified-line error with other
    # readings. At the final weights, a maps the retained observations to the
    # prediction; g conditions the omitted observation on their shared errors.
    measured = measured_u * slope
    shared = np.equal.outer(reference, reference) * np.outer(reference_u, reference_u)
    v = shared[np.ix_(keep, keep)] + np.diag(measured[keep]**2)
    rhs = np.column_stack((design[keep] @ (reduced.covariance @ b), shared[keep, i]))
    a, g = cho_solve(cho_factor(v), rhs).T

    # Add squared contributions in independent coordinates. This avoids
    # subtracting two large variances for repeated, nearly exact lines.
    _, groups = np.unique(reference, return_inverse=True)

    def contrast_variance(weights):
        contrast = np.ones_like(raw)
        contrast[keep] = -weights
        common = np.bincount(groups, weights=contrast * reference_u)
        return np.sum((contrast * measured)**2) + common @ common

    sigma = np.sqrt(contrast_variance(a))
    conditional = b - g @ design[keep]
    gain = conditional @ reduced.covariance @ conditional
    leverage = gain / (gain + contrast_variance(g))
    if not np.isfinite([sigma, leverage, error]).all() or sigma <= 0 or not 0 <= leverage <= 1:
        raise ValueError("Не удалось оценить погрешность проверки. Проверьте значения 1σ.")
    return ReferenceCheck(i, "extrapolation" if outside else "inside", error_ev=float(error),
                          sigma_ev=float(sigma), leverage=float(leverage), max_change_ev=float(changes[peak]),
                          affected_index=int(np.flatnonzero(keep)[peak]))


def audit_reference(calibration: MultiPointCalibration, *, cancel=None, progress=None):
    """Re-estimate each fold. A deficient fold is a finding, not a missing or zero error."""
    data = np.array([point_values(p) for p in calibration.points], dtype=float).T
    checks = []
    for i in range(len(calibration.points)):
        if cancel is not None and cancel.is_set():
            raise CancelledError
        try:
            if len(calibration.points) <= len(calibration.terms):
                raise ValueError("Без этой точки число наблюдений меньше числа коэффициентов шкалы.")
            check = _check(calibration, i, data)
        except np.linalg.LinAlgError:
            check = ReferenceCheck(i, "critical", "Не удалось оценить погрешность проверки. Проверьте значения 1σ.")
        except ValueError as exc:
            check = ReferenceCheck(i, "critical", str(exc))
        checks.append(check)
        if progress is not None:
            progress(i + 1)
    return tuple(checks)


def audit_rows(calibration, checks):
    yield ("row", *POINT_COLUMNS, "full_residual_eV", "loo_predicted_eV", "loo_error_eV", "loo_1sigma_eV",
           "loo_z", "conditional_leverage", "max_change_retained_eV", "affected_row", "status", "reason",
           "calibration", "terms")
    for check in checks:
        p = calibration.points[check.index]
        predicted = p.reference_ev - check.error_ev if check.error_ev is not None else None
        affected = check.affected_index + 1 if check.affected_index is not None else None
        yield (check.index + 1, *point_values(p), calibration.residuals[check.index], predicted,
               check.error_ev, check.sigma_ev, check.score, check.leverage, check.max_change_ev, affected,
               check.status, csv_text(tr(check.reason)), csv_text(calibration.name), ",".join(calibration.terms))
