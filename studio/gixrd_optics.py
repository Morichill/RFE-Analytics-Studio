"""Scalar Fresnel fields and refraction in a coplanar GIXRD scan.

The films are optically coherent. Powder crystallites scatter independently.
Lengths in the field solver are nm. Normal wave numbers have Im(kz) >= 0.
"""
from dataclasses import dataclass

import numpy as np

from .film_geometry import BeamPaths, FilmGeometry


MAX_LAYERS = 24
MAX_STACK_LAYERS = 256
ELECTRON_RADIUS_A = 2.8179403262e-5
_NODES, _WEIGHTS = np.polynomial.legendre.leggauss(12)
_DEPTHS = (_NODES[:, None] + 1) / 2


def _check_medium(critical_deg, mu_cm):
    if not (0 <= critical_deg <= 5 and 0 <= mu_cm <= 1e7):
        raise ValueError("Для каждого материала задайте αкр от 0 до 5° и μ от 0 до 10⁷ см⁻¹.")


def electron_density(critical_deg, wavelength):
    """Effective density in e/Å³ from δ = rₑ λ² ρₑ / (2π)."""
    if wavelength is None or not 0 < wavelength <= 10:
        raise ValueError("Проверьте длину волны в ангстремах.")
    delta = 2 * np.sin(np.deg2rad(critical_deg) / 2)**2
    return float(2 * np.pi * delta / (ELECTRON_RADIUS_A * wavelength**2))


def critical_from_density(density, wavelength):
    limit = electron_density(5, wavelength)
    if not 0 <= density <= limit:
        raise ValueError("Границы электронной плотности должны соответствовать αкр от 0 до 5° при λ₁.")
    delta = ELECTRON_RADIUS_A * wavelength**2 * density / (2 * np.pi)
    return min(5., float(np.rad2deg(2 * np.arcsin(np.sqrt(delta / 2)))))


@dataclass(frozen=True)
class Layer:
    thickness_nm: float
    critical_deg: float
    mu_cm: float
    phase: int | None = None  # None: all phases, -1: optical spacer, otherwise zero-based CIF index
    roughness_nm: float = 0.0  # RMS height of the interface ABOVE this layer
    strain_pct: float = 0.0    # normal strain relative to the CIF, epitaxy only
    edge_symbol: str = ""
    edge_shift_ev: float = 0.0

    def __post_init__(self):
        _check_medium(self.critical_deg, self.mu_cm)
        if not 0 < self.thickness_nm <= 1e7:
            raise ValueError("Толщина каждого слоя должна быть больше 0 и не более 10⁷ нм.")
        if self.phase is not None and (not isinstance(self.phase, int) or self.phase < -1):
            raise ValueError("Проверьте назначение фаз по слоям.")
        if not 0 <= self.roughness_nm < np.inf:
            raise ValueError("Задайте σ от нуля до половины толщины прилегающего слоя.")
        if not -20 <= self.strain_pct <= 20:
            raise ValueError("Задайте нормальную деформацию от −20 до 20 %.")
        if not -100 <= self.edge_shift_ev <= 100 or (self.edge_shift_ev and not self.edge_symbol):
            raise ValueError("Выберите элемент и задайте химический сдвиг от −100 до 100 эВ.")


@dataclass(frozen=True)
class Stack:
    incidence_deg: float
    layers: tuple[Layer, ...]  # ordered from air towards the substrate
    substrate_critical_deg: float
    substrate_mu_cm: float
    interference: bool = True
    substrate_roughness_nm: float = 0.0

    def __post_init__(self):
        if not 0 < self.incidence_deg < 90:
            raise ValueError("Для волнового расчёта задайте угол падения между 0 и 90°.")
        if not 1 <= len(self.layers) <= MAX_LAYERS:
            raise ValueError("Задайте от 1 до 24 слоёв от поверхности к подложке.")
        _check_medium(self.substrate_critical_deg, self.substrate_mu_cm)
        lower = [layer.roughness_nm for layer in self.layers[1:]] + [self.substrate_roughness_nm]
        if any(not 0 <= sigma <= layer.thickness_nm / 2 or layer.roughness_nm > layer.thickness_nm / 2
               for layer, sigma in zip(self.layers, lower)):
            raise ValueError("Задайте σ от нуля до половины толщины прилегающего слоя.")

    def repeated(self, repeats):
        if not isinstance(repeats, int) or not 1 <= repeats <= MAX_STACK_LAYERS // len(self.layers):
            raise ValueError("С учётом повторов нужно от 1 до 256 слоёв.")
        if repeats > 1 and self.layers[0].roughness_nm > self.layers[-1].thickness_nm / 2:
            raise ValueError("Задайте σ от нуля до половины толщины прилегающего слоя.")
        return self.layers * repeats

    def shift_bounds(self, angles, initial):
        # Only the external incidence and exit must be positive. Evanescent waves are allowed.
        return FilmGeometry(1, 0, self.incidence_deg).shift_bounds(angles, initial)

    def hosts(self, phase_count):
        """One unit of each phase is uniformly distributed over its assigned thickness."""
        if any(layer.phase is not None and layer.phase >= phase_count for layer in self.layers):
            raise ValueError("Проверьте назначение фаз по слоям.")
        result = []
        for phase in range(phase_count):
            indices = [j for j, layer in enumerate(self.layers) if layer.phase in (None, phase)]
            if not indices:
                raise ValueError("Назначьте каждой фазе CIF хотя бы один слой.")
            result.append((indices, sum(self.layers[j].thickness_nm for j in indices) / 1000))
        return result


@dataclass(frozen=True)
class Field:
    normal: np.ndarray       # kz/k0 in each layer and in the substrate
    forward: np.ndarray      # downward field at the top
    backward: np.ndarray     # upward field at the bottom, excluding substrate
    reflection: np.ndarray  # amplitude in air
    bare: np.ndarray        # amplitude transmitted into the uncovered substrate


@dataclass(frozen=True)
class WaveResponse:
    wavelength: float
    paths: BeamPaths
    reflectivity: float
    layer_path_um: np.ndarray
    internal_angle: np.ndarray   # equivalent 2θ from |Q|, includes half-space as last row
    tilt: np.ndarray             # angle of Q from surface normal, radians


def _index_offsets(stack, wavelength, primary, dispersion=None):
    if not (0 < wavelength <= 10 and 0 < primary <= 10):
        raise ValueError("Проверьте длину волны в ангстремах.")
    ratios = dispersion.ratios(wavelength, primary).T if dispersion is not None else None
    return _material_offsets(stack, wavelength, primary, ratios)


def _material_offsets(stack, wavelength, primary, ratios):
    critical = [layer.critical_deg for layer in stack.layers] + [stack.substrate_critical_deg]
    mu = [layer.mu_cm for layer in stack.layers] + [stack.substrate_mu_cm]
    if np.ndim(wavelength):
        critical = np.asarray(critical)[:, None]
        mu = np.asarray(mu)[:, None]
    return index_offset(critical, mu, wavelength, primary, ratios)


def _photon_optics(stack, wavelengths, primary, dispersion):
    """Optical offsets and the same atomic corrections for the structure factors."""
    if len(wavelengths) == 1:
        # A fixed line is usually cached across all refinement steps.
        single = wavelengths[0]
        tables = None
        if dispersion is not None and dispersion.anomalous:
            tables = [dispersion.corrections(single, i) for i in range(len(stack.layers))]
        return _index_offsets(stack, single, primary, dispersion)[:, None], tables
    tables, ratios = dispersion.band(wavelengths, primary)
    return _material_offsets(stack, wavelengths, primary, ratios), tables


def index_offset(critical, mu, wavelength, primary, ratios):
    """n − 1 for a vector of media at one λ, or for one medium over a spectrum."""
    delta = 2 * np.sin(np.deg2rad(critical) / 2)**2 * (wavelength / primary)**2
    beta = np.asarray(mu) * wavelength * 1e-8 / (4 * np.pi)
    if ratios is not None:
        f1, f2 = ratios
        delta *= f1
        # μ(E) ∝ λ(E) Σf₂(E). β is μλ/(4π) in consistent units.
        beta *= f2 * (wavelength / primary)
    if np.any(delta >= 1):
        raise ValueError("Проверьте длины волн и критические углы слоёв.")
    return -delta + 1j * beta


def _fields(stack, angles_deg, offsets, k0, repeats=1):
    """Parratt recursion over a layer × [photon ×] angle grid."""
    stack.repeated(repeats)
    motif = stack.layers
    if repeats > 1:
        # Only one extra interface is needed for the last-to-first seam.
        # The expensive complex phases and Fresnel coefficients repeat.
        offsets = np.concatenate((offsets[:-1], offsets[:1], offsets[-1:]))
        motif = motif + motif[:1]
    sine = np.sin(np.deg2rad(np.atleast_1d(angles_deg)))
    chi = offsets * (2 + offsets)
    square = sine**2 + chi[..., None]
    # Limiting absorption at exact lossless critical incidence avoids a 0/0 interface.
    normal = np.sqrt(np.where(abs(square) < 1e-14, 1e-14j, square))
    upper = np.empty_like(normal)
    upper[0] = sine
    upper[1:] = normal[:-1]
    if repeats > 1:
        upper[-1] = normal[-3]  # The substrate follows the last physical layer.
    fresnel = (upper - normal) / (upper + normal)
    axis = (-1,) + (1,) * offsets.ndim
    sigma = np.array([layer.roughness_nm for layer in motif] + [stack.substrate_roughness_nm]).reshape(axis)
    if sigma.any():
        # Névot–Croce acts on the complex reflection amplitude, not its square.
        exponent = -2 * (k0 * sigma)**2 * upper * normal
        # Two evanescent waves can give exponential growth outside the small-roughness regime.
        if np.any((exponent.real > 1) & (fresnel != 0)):
            raise ValueError("Слишком большая σ для волновой модели. Проверьте шероховатость и αкр.")
        fresnel *= np.exp(np.where(fresnel != 0, exponent, 0))
    size = len(stack.layers)
    thickness = np.array([layer.thickness_nm for layer in stack.layers]).reshape(axis)
    phase = np.exp(1j * k0 * normal[:size] * thickness)
    if repeats > 1:
        normal = np.concatenate([normal[:size]] * repeats + [normal[-1:]])
        phase = np.concatenate([phase] * repeats)
        fresnel = np.concatenate([fresnel[:1]] + [fresnel[1:-1]] * (repeats-1)
                                 + [fresnel[1:size], fresnel[-1:]])
    reflection = fresnel.copy()
    transmission = 1 + fresnel
    if stack.interference:
        for j in reversed(range(len(phase))):
            returned = phase[j]**2 * reflection[j + 1]
            denominator = 1 + fresnel[j] * returned
            reflection[j] = (fresnel[j] + returned) / denominator
            transmission[j] /= denominator
    forward = transmission.copy()
    for j in range(len(phase)):
        forward[j + 1] *= forward[j] * phase[j]
    backward = forward[:-1] * phase * reflection[1:] if stack.interference else np.zeros_like(phase)
    bare = 2 * sine / (sine + normal[-1])
    return Field(normal, forward, backward, reflection[0], bare)


def reflectivity(stack, angles_deg, wavelength, repeats=1):
    """Specular reflectivity versus incidence for preview, separate from the powder scan."""
    angles = np.asarray(angles_deg, dtype=float)
    if angles.ndim != 1 or not np.all((angles > 0) & (angles < 90)):
        raise ValueError("Для отражения нужны углы между 0 и 90°.")
    offsets = _index_offsets(stack, wavelength, wavelength)
    return abs(_fields(stack, angles, offsets, 20 * np.pi / wavelength, repeats).reflection)**2


def _mean_exp(a, b):
    """Integral of exp(a*u + b*(1-u)) on [0,1], anchored at the less attenuated end."""
    left = a.real >= b.real
    top = np.where(left, a, b)
    diff = np.where(left, b - a, a - b)
    return np.exp(top) * np.divide(np.expm1(diff), diff, out=np.ones_like(diff), where=diff != 0)


def _intensity_terms(field, j, kd):
    # Three independent terms of |A exp(i kz z) + B exp(i kz (d-z))|².
    # The fourth term is the conjugate of the cross term.
    a, b = field.forward[j], field.backward[j]
    v = 1j * kd * field.normal[j]
    return ((abs(a)**2, 2 * v.real, 0.), (abs(b)**2, 0., 2 * v.real),
            (a * b.conj(), v, v.conj()))


def _average_product(incident, outgoing, j, kd):
    """Depth average of |E_in E_exit|² with all standing-wave cross terms."""
    inc = _intensity_terms(incident, j, kd)
    out = _intensity_terms(outgoing, j, kd)
    total = np.zeros_like(out[0][0])
    for i, (f, a, b) in enumerate(inc):
        for k, (g, c, d) in enumerate(out):
            cross = (i == 2 or k == 2)
            total += (2 if cross else 1) * (f * g * _mean_exp(a + c, b + d)).real
            if i == k == 2:
                total += 2 * (f * g.conj() * _mean_exp(a + c.conj(), b + d.conj())).real
    # At a lossless critical angle the forward/backward amplitudes separately diverge.
    # Combine the fields before squaring when both vary slowly across the layer.
    if abs(kd * incident.normal[j, 0]) < 2:
        slow = np.flatnonzero(abs(kd * outgoing.normal[j]) < 2)

        def intensity(field, indices):
            v = 1j * kd * field.normal[j, indices]
            e = (field.forward[j, indices] * np.exp(v * _DEPTHS)
                 + field.backward[j, indices] * np.exp(v * (1 - _DEPTHS)))
            return abs(e)**2

        if slow.size:
            entrance = intensity(incident, 0)
            for start in range(0, len(slow), 4096):
                part = slow[start:start + 4096]
                total[part] = (_WEIGHTS / 2) @ (entrance * intensity(outgoing, part))
    return np.maximum(total, 0)


def wave_response(stack, two_theta, wavelength, primary=None):
    """Direct Bragg branch with reciprocal entrance/exit standing-wave weighting."""
    angles = np.asarray(two_theta, dtype=float)
    alpha = stack.incidence_deg
    beta = angles - alpha
    if angles.ndim != 1 or not np.all((beta > 0) & (angles <= 180)):
        raise ValueError("Для GIXRD нужен положительный угол выхода во всём интервале.")
    offsets = _index_offsets(stack, wavelength, wavelength if primary is None else primary)
    k0 = 20 * np.pi / wavelength
    inc = _fields(stack, alpha, offsets, k0)
    out = _fields(stack, beta, offsets, k0)
    sin_in = np.sin(np.deg2rad(alpha))
    weights = np.array([_average_product(inc, out, j, k0 * layer.thickness_nm)
                        * layer.thickness_nm / (1000 * sin_in) for j, layer in enumerate(stack.layers)])

    # The tangential wavevector is continuous across the interfaces.
    parallel = np.cos(np.deg2rad(alpha)) - np.cos(np.deg2rad(beta))
    perpendicular = inc.normal.real + out.normal.real
    internal = np.rad2deg(2 * np.arcsin(np.minimum(np.hypot(parallel, perpendicular) / 2, 1)))
    tilt = np.arctan2(parallel, perpendicular)
    # A measured bare reference already includes the two air/substrate transmissions.
    relative = abs((inc.forward[-1] / inc.bare) * (out.forward[-1] / out.bare))**2
    zi, zo = inc.normal[-1].real, out.normal[-1].real
    # Relative semi-infinite depth integral; stable even for vanishing absorption.
    bulk = np.divide(2 * zi * zo, (zi + zo) * sin_in * (1 + offsets[-1].real),
                     out=np.zeros_like(zo), where=(zi + zo) > 0)
    bulk *= abs(inc.bare * out.bare)**2
    paths = BeamPaths(np.full_like(beta, alpha), beta, weights.sum(axis=0), relative, bulk)
    return WaveResponse(wavelength, paths, float(abs(inc.reflection[0])**2), weights, internal, tilt)
