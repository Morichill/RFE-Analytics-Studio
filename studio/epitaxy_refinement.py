"""Bounded structure refinement for the coherent GIXRD model."""
from dataclasses import dataclass, field, replace
from itertools import combinations

import numpy as np
from scipy.optimize import least_squares

from .fit_profile import ProfileProblem
from .gixrd_optics import critical_from_density, electron_density

FIELDS = ("thickness_nm", "roughness_nm", "strain_pct")
OPTICAL_FIELDS = ("density_e_a3", "mu_cm")


@dataclass(frozen=True)
class LayerVariable:
    layer: int | None  # motif index, None for the substrate interface
    field: str
    lower: float
    upper: float

    @property
    def target(self):
        if self.field == "clock_offset_s":
            return "series"
        return "substrate" if self.layer is None else self.layer + 1

    def value(self, stack, wavelength=None):
        if self.layer is None:
            return stack.substrate_roughness_nm
        layer = stack.layers[self.layer]
        if self.field == "density_e_a3":
            return electron_density(layer.critical_deg, wavelength)
        return getattr(layer, self.field)


@dataclass(frozen=True)
class Estimate:
    variable: LayerVariable
    initial: float
    value: float
    stderr: float | None
    status: str
    max_correlation: float | None
    partner: LayerVariable | None
    statistical: float | None = None
    calibration: float | None = None
    sensitivity: float | None = None
    sensitivities: tuple[float, ...] = ()
    timing: float | None = None


@dataclass(frozen=True)
class ShiftDifference:
    first: int
    second: int
    value: float
    statistical: float
    calibration: float
    stderr: float
    timing: float | None = None


@dataclass(frozen=True)
class ClockInformation:
    """Local time information in the weighted data, before calibration error propagation."""
    fraction: float
    conditional_sigma_s: float | None
    profiled_sigma_s: float | None

    @classmethod
    def from_jacobian(cls, jacobian, span_s):
        # The clock is the last coordinate. Remove changes that can also be
        # explained by a combination of layer parameters, not just one partner.
        clock = jacobian[:, -1] / span_s
        norm = np.linalg.norm(clock)
        if norm <= 1e-14:
            return cls(0., None, None)
        layers = jacobian[:, :-1]
        lengths = np.linalg.norm(layers, axis=0)
        columns = layers[:, lengths > 0] / lengths[lengths > 0]
        independent = clock
        if columns.shape[1]:
            independent = clock - columns @ np.linalg.lstsq(columns, clock, rcond=1e-7)[0]
        remaining = np.linalg.norm(independent)
        fraction = min(1., (remaining / norm)**2)
        return cls(float(fraction), float(1 / norm), float(1 / remaining) if fraction > 1e-14 else None)


@dataclass(frozen=True)
class StructureReport:
    estimates: tuple[Estimate, ...]
    initial_rwp: float
    final_rwp: float
    initial_curve: np.ndarray
    evaluations: int
    differences: tuple[ShiftDifference, ...] = ()
    correlations: np.ndarray | None = None
    clock_information: ClockInformation | None = None
    residuals: tuple[np.ndarray, ...] = field(default=(), repr=False, compare=False)
    profile_problem: ProfileProblem | None = field(default=None, repr=False, compare=False)

    @property
    def clock(self):
        return next((e for e in self.estimates if e.variable.field == "clock_offset_s"), None)

    @property
    def warning(self):
        return any(e.status != "ok" for e in self.estimates)


def suggested_variables(stack, repeats):
    """Build a joint box that respects both sides of each rough interface."""
    layers = stack.layers
    lows = []
    for i, layer in enumerate(layers):
        below = layers[i + 1].roughness_nm if i + 1 < len(layers) else stack.substrate_roughness_nm
        if repeats > 1 and i == len(layers) - 1:
            below = max(below, layers[0].roughness_nm)
        lows.append(max(0.001, 0.85 * layer.thickness_nm, 2 * max(layer.roughness_nm, below)))
    variables = []
    for i, layer in enumerate(layers):
        adjacent = min(lows[i], lows[i - 1]) if i or repeats > 1 else lows[i]
        variables.extend((
            LayerVariable(i, "thickness_nm", lows[i], min(1e7, 1.15 * layer.thickness_nm)),
            LayerVariable(i, "roughness_nm", 0, min(adjacent / 2, layer.roughness_nm + 0.4)),
            LayerVariable(i, "strain_pct", max(-20, layer.strain_pct - 0.6), min(20, layer.strain_pct + 0.6))))
    variables.append(LayerVariable(None, "roughness_nm", 0, min(lows[-1] / 2, stack.substrate_roughness_nm + 0.4)))
    return tuple(variables)


def optical_variables(stack, wavelength):
    """Opt-in starting bounds in physical units at the reference wavelength."""
    variables = []
    for i, layer in enumerate(stack.layers):
        density = electron_density(layer.critical_deg, wavelength)
        variables.extend((
            LayerVariable(i, "density_e_a3", 0.8 * density,
                          min(electron_density(5, wavelength), max(1.2 * density, 0.1))),
            LayerVariable(i, "mu_cm", 0, min(1e7, max(500., 2 * layer.mu_cm)))))
    return tuple(variables)


def update_stack(stack, variables, values, wavelength=None):
    layers = list(stack.layers)
    substrate = stack.substrate_roughness_nm
    for variable, value in zip(variables, values, strict=True):
        i = variable.layer
        if i is None:
            substrate = float(value)
        elif variable.field == "density_e_a3":
            layers[i] = replace(layers[i], critical_deg=critical_from_density(value, wavelength))
        else:
            layers[i] = replace(layers[i], **{variable.field: float(value)})
    return replace(stack, layers=tuple(layers), substrate_roughness_nm=substrate)


class ParameterSpace:
    """Independent unit intervals, with σ² coordinates for a smooth zero-roughness start."""

    def __init__(self, stack, variables, repeats, wavelength=None, clock=None):
        self.stack = stack
        self.variables = tuple(variables)
        self.wavelength = wavelength
        keys = set()
        for v in self.variables:
            index_ok = (v.layer is None and v.field == "roughness_nm" or
                        isinstance(v.layer, int) and 0 <= v.layer < len(stack.layers))
            key = (v.layer, v.field)
            if not index_ok or v.field not in (*FIELDS, *OPTICAL_FIELDS, "edge_shift_ev") or key in keys:
                raise ValueError("Проверьте номера слоёв и повторяющиеся параметры уточнения.")
            if v.field == "edge_shift_ev" and not stack.layers[v.layer].edge_symbol:
                raise ValueError("Для уточнения сдвига выберите элемент слоя.")
            keys.add(key)
            if not (np.isfinite(v.lower) and np.isfinite(v.upper) and v.lower < v.upper
                    and v.lower - 1e-12 <= v.value(stack, wavelength) <= v.upper + 1e-12):
                raise ValueError("Начальное значение должно быть внутри заданных границ. Минимум меньше максимума.")
        self.refine_clock = bool(clock and clock.refine)
        if not keys and not self.refine_clock:
            raise ValueError("Отметьте хотя бы один параметр для уточнения.")
        stack.repeated(repeats)
        self.lower = np.array([v.lower for v in self.variables], dtype=float)
        self.upper = np.array([v.upper for v in self.variables], dtype=float)
        self.start = np.clip([v.value(stack, wavelength) for v in self.variables], self.lower, self.upper)
        self.rough = np.array([v.field == "roughness_nm" for v in self.variables], dtype=bool)
        # Validate all extrema, including the last-to-first interface of repeated cells.
        update_stack(stack, self.variables, self.lower, wavelength)
        self.thickest = update_stack(stack, self.variables, self.upper, wavelength)
        try:
            worst = update_stack(stack, self.variables, np.where(self.rough, self.upper, self.lower), wavelength)
            worst.repeated(repeats)
        except ValueError as exc:
            raise ValueError("Уменьшите максимум σ или увеличьте минимум толщины. Проверьте и стык периодов.") from exc
        if self.refine_clock:
            self.variables += (LayerVariable(None, "clock_offset_s", *clock.limits),)
            self.lower = np.append(self.lower, clock.lower_s)
            self.upper = np.append(self.upper, clock.upper_s)
            self.start = np.append(self.start, clock.offset_s)
            self.rough = np.append(self.rough, False)
        self.origin = self.encode(self.lower)
        self.span = self.encode(self.upper) - self.origin
        self.initial = (self.encode(self.start) - self.origin) / self.span

    def encode(self, physical):
        return np.where(self.rough, physical**2, physical)

    def decode(self, unit):
        values = self.origin + unit * self.span
        values[self.rough] = np.sqrt(values[self.rough])
        return np.clip(values, self.lower, self.upper)

    def geometry(self, unit):
        end = -1 if self.refine_clock else None
        return update_stack(self.stack, self.variables[:end], self.decode(unit)[:end], self.wavelength)

    def evaluate(self, evaluate, unit, perturbation=0.):
        stack = self.geometry(unit)
        if self.refine_clock:
            return evaluate(stack, perturbation, offset_s=float(self.decode(unit)[-1]))
        return evaluate(stack, perturbation) if perturbation else evaluate(stack)


def _estimates(space, fit, linear_count, calibration_derivative=None, calibration_covariance=None, clock_fraction=None):
    """Local covariance with scale and two background terms per scan."""
    values = space.decode(fit.x)
    edge = (fit.active_mask != 0) | (fit.x <= 1e-5) | (fit.x >= 1 - 1e-5)
    norms = np.linalg.norm(fit.jac, axis=0)
    errors = correlations = signed = None
    statistical = systematic = sensitivity = timing = None
    differences = []
    if np.all(norms > 1e-10) and not edge.any():
        u, singular, vt = np.linalg.svd(fit.jac / norms, full_matrices=False)
        if singular[-1] > singular[0] * 1e-7:
            factors = (vt.T / singular) / norms[:, None]
            dof = fit.fun.size - len(values) - linear_count
            slope = space.span.copy()
            slope[space.rough] /= 2 * values[space.rough]
            factors *= slope[:, None]
            local = factors * np.sqrt(2 * fit.cost / dof)
            if hasattr(clock_fraction, "split_noise"):
                local, timing = clock_fraction.split_noise(factors @ u.T)
                local *= np.sqrt(2 * fit.cost / dof)
            elif clock_fraction is not None:
                # Independent point errors. Project the two parts of the whitened noise
                # separately, preserving their signs for contrasts between layers.
                influence = factors @ u.T
                timing = influence * clock_fraction
                local = influence * np.sqrt(np.maximum(0., 1 - clock_fraction**2) * (2 * fit.cost / dof))
            statistical = np.linalg.norm(local, axis=1)
            total = local if timing is None else np.column_stack((local, timing))
            if calibration_derivative is not None:
                # Project the common coefficient covariance into parameter space.
                # The signed columns must be retained for layer contrasts.
                sensitivity = -factors @ (u.T @ calibration_derivative())
                root = (np.sqrt(calibration_covariance) if len(calibration_covariance) == 1
                        else np.linalg.cholesky(calibration_covariance))
                common = sensitivity @ root
                systematic = np.linalg.norm(common, axis=1)
                total = np.column_stack((total, common))
                shifts = [i for i, v in enumerate(space.variables) if v.field == "edge_shift_ev"]
                for i, j in combinations(shifts, 2):
                    if (space.stack.layers[space.variables[i].layer].edge_symbol !=
                            space.stack.layers[space.variables[j].layer].edge_symbol):
                        continue
                    noise = float(np.linalg.norm(local[j] - local[i]))
                    scale = float(np.linalg.norm(common[j] - common[i]))
                    clock = float(np.linalg.norm(timing[j] - timing[i])) if timing is not None else None
                    differences.append(ShiftDifference(space.variables[i].layer, space.variables[j].layer,
                                                       float(values[j] - values[i]), noise, scale,
                                                       float(np.linalg.norm(total[j] - total[i])), clock))
            errors = np.linalg.norm(total, axis=1)
            normalized = total / np.where(errors > 0, errors, 1.)[:, None]
            signed = np.clip(normalized @ normalized.T, -1., 1.)
            correlations = np.abs(signed)
            np.fill_diagonal(correlations, 0)
    estimates = []
    for i, variable in enumerate(space.variables):
        partner = corr = None
        if correlations is not None and len(values) > 1:
            j = int(correlations[i].argmax())
            corr = min(1., float(correlations[i, j]))
            if corr > 0:
                partner = space.variables[j]
        stderr = float(errors[i]) if errors is not None else None
        if edge[i]:
            status = "lower_bound" if fit.x[i] < 0.5 else "upper_bound"
        elif stderr is None:
            status = "constrained" if edge.any() else "singular"
        elif (stderr >= (variable.upper - variable.lower) / 2
              or (space.rough[i] or variable.field in OPTICAL_FIELDS) and stderr >= values[i] / 3):
            status = "weak"
        elif corr is not None and corr >= 0.98:
            status = "correlated"
        else:
            status = "ok"
        estimates.append(Estimate(variable, float(space.start[i]), float(values[i]), stderr, status, corr, partner,
                                  float(statistical[i]) if statistical is not None else None,
                                  float(systematic[i]) if systematic is not None else None,
                                  float(sensitivity[i, 0]) if sensitivity is not None else None,
                                  tuple(map(float, sensitivity[i])) if sensitivity is not None else (),
                                  float(np.linalg.norm(timing[i])) if timing is not None else None))
    return tuple(estimates), tuple(differences), signed


def optimize_stack(space, evaluate, weight, progress, cancel, linear_count=3, calibration=None, timing_weights=None,
                   *, profile_residual=None):
    """Search common strain/period offsets, then minimize projected residuals with bounds."""
    if len(weight) <= len(space.variables) + linear_count:
        raise ValueError("Для выбранных параметров недостаточно точек. Расширьте диапазон 2θ.")
    calls = 0
    best_rwp = np.inf

    def trial(unit):
        nonlocal calls, best_rwp
        if cancel is not None and cancel.is_set():
            raise ValueError("Уточнение остановлено. Исходная структура сохранена.")
        result = space.evaluate(evaluate, unit)
        calls += 1
        best_rwp = min(best_rwp, result.rwp)
        if progress is not None:
            progress(calls, best_rwp)
        return result

    clock_fraction = None

    def whiten(values):
        if hasattr(clock_fraction, "whiten"):
            return clock_fraction.whiten(values)
        return values * weight

    def residual(centered):
        item = trial(centered + 0.5)
        if hasattr(item, "weighted"):
            return -item.weighted
        return whiten(-item.difference)

    seed = space.initial.copy()
    initial = trial(seed)
    # A shift by several fringes can put the local solver on a neighbouring satellite.
    for field in ("strain_pct", "thickness_nm"):
        selected = np.array([v.field == field for v in space.variables])
        if not selected.any() or best_rwp < 0.08:
            continue
        base = seed.copy()
        for shift in (-0.45, -0.3, -0.15, -0.075, 0.075, 0.15, 0.3, 0.45):
            candidate = base.copy()
            candidate[selected] = np.clip(base[selected] + shift, 0, 1)
            previous = best_rwp
            if trial(candidate).rwp < previous:
                seed = candidate
    if not initial.has_signal and best_rwp >= initial.rwp:
        raise ValueError("Нет положительного вклада сверхрешётки. Проверьте период, hkl и положение пика.")

    # Centre the box so a smooth interface at σ=0 does not start with a vanishing trust radius.
    def solve(start):
        # A two-point perturbation in a narrow time interval can round to
        # exactly zero when added to a 10 keV photon energy.
        fit = least_squares(residual, start - 0.5, bounds=(-0.5, 0.5), max_nfev=60,
                            jac="3-point" if space.refine_clock else "2-point", xtol=1e-7, ftol=1e-8)
        fit.x += 0.5
        if not fit.success:
            raise ValueError("Нет сходимости. Сузьте границы или зафиксируйте часть параметров.")
        return fit, trial(fit.x)

    fit, final = solve(seed)
    clock_fraction = timing_weights(final) if timing_weights is not None else None
    if clock_fraction is not None:
        # Compare both Rwp values using exactly the same new weights.
        best_rwp = np.inf
        initial = trial(space.initial)
        fit, final = solve(fit.x)
    if final.rwp > initial.rwp + 1e-9:
        raise ValueError("Уточнение ухудшило Rwp. Проверьте границы и исходные параметры.")
    def calibration_derivative():
        nonlocal calls
        # Differentiate the projected residual, including the re-fitted scale
        # and background. The increment is in eV, independent of reference σ.
        step = .001
        columns = []
        count = len(calibration.covariance)
        for i in range(count):
            below = space.evaluate(evaluate, fit.x, -step if count == 1 else (i, -step))
            above = space.evaluate(evaluate, fit.x, step if count == 1 else (i, step))
            calls += 2
            columns.append(whiten(below.difference - above.difference) / (2 * step))
            if progress is not None:
                progress(calls, best_rwp)
        return np.column_stack(columns)

    estimates, differences, correlations = _estimates(
        space, fit, linear_count, calibration_derivative if calibration else None,
        calibration.covariance if calibration else None, clock_fraction)
    info = ClockInformation.from_jacobian(fit.jac, space.span[-1]) if space.refine_clock else None
    problem = None
    if profile_residual is not None:
        problem = ProfileProblem(space, fit.x, fit.fun, fit.jac, profile_residual)
    report = StructureReport(estimates, initial.rwp, final.rwp, initial.calculated, calls, differences,
                             correlations, info, profile_problem=problem)
    return final, initial, report


def refinement_rows(report):
    yield ("initial_Rwp", report.initial_rwp, "refined_Rwp", report.final_rwp,
           "profile_evaluations", report.evaluations)
    if report.residuals:
        yield ("weighted_sum_squares", sum(r @ r for r in report.residuals),
               "observations", sum(len(r) for r in report.residuals))
    if report.clock_information:
        info = report.clock_information
        yield ("clock_information_fraction", info.fraction, "clock_fixed_layers_scale_s", info.conditional_sigma_s,
               "clock_profiled_scale_s", info.profiled_sigma_s)
    if report.correlations is not None and len(report.estimates) > 1:
        yield ("target_a", "parameter_a", "target_b", "parameter_b", "signed_correlation")
        for i, j in combinations(range(len(report.estimates)), 2):
            a, b = report.estimates[i].variable, report.estimates[j].variable
            yield (a.target, a.field, b.target, b.field, report.correlations[i, j])
    calibrated = any(e.calibration is not None for e in report.estimates)
    yield ("layer_top_down", "variable", "initial", "lower", "upper", "refined",
           "combined_1sigma" if calibrated else "local_1sigma",
           "max_abs_correlation", "correlated_layer", "correlated_variable", "status")
    for e in report.estimates:
        v = e.variable
        yield (v.target, v.field, e.initial, v.lower, v.upper, e.value,
               e.stderr if e.stderr is not None else "", e.max_correlation if e.max_correlation is not None else "",
               e.partner.target if e.partner else "",
               e.partner.field if e.partner else "",
               e.status)
    if calibrated:
        timed = any(e.timing is not None for e in report.estimates)
        yield ("layer_top_down", "variable", "statistical_1sigma", "calibration_1sigma",
               "combined_1sigma", "sensitivity_per_eV", *(("timing_1sigma",) if timed else ()))
        for e in report.estimates:
            yield (e.variable.target, e.variable.field, e.statistical, e.calibration,
                   e.stderr, e.sensitivity, *((e.timing,) if timed else ()))
    if report.differences:
        timed = any(d.timing is not None for d in report.differences)
        yield ("layer_A", "layer_B", "shift_B_minus_A_eV", "statistical_1sigma_eV", "calibration_1sigma_eV",
               "combined_1sigma_eV", *(("timing_1sigma_eV",) if timed else ()))
        for d in report.differences:
            yield (d.first + 1, d.second + 1, d.value, d.statistical, d.calibration, d.stderr,
                   *((d.timing,) if timed else ()))
