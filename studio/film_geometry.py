"""Coplanar diffraction from one flat homogeneous layer above a substrate."""

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class BeamPaths:
    incident_deg: np.ndarray
    exit_deg: np.ndarray
    film_path_um: np.ndarray
    transmission: np.ndarray
    bulk_factor: np.ndarray


@dataclass(frozen=True)
class FilmGeometry:
    """Fixed incidence for GIXRD, or symmetric θ/2θ if incidence_deg is None."""
    thickness_nm: float
    mu_cm: float  # linear attenuation coefficient in cm⁻¹
    incidence_deg: float | None = None
    critical_deg: float = 0.0

    def __post_init__(self):
        if not (np.isfinite(self.thickness_nm) and self.thickness_nm > 0
                and np.isfinite(self.mu_cm) and self.mu_cm >= 0):
            raise ValueError("Укажите толщину плёнки больше нуля в нм и неотрицательное μ в см⁻¹.")
        if not 0 <= self.critical_deg < 90:
            raise ValueError("Критический угол должен быть от 0 до 90° без верхней границы.")
        if self.incidence_deg is not None and not self.critical_deg < self.incidence_deg < 90:
            raise ValueError("Задайте угол падения выше критического и меньше 90°.")

    def shift_bounds(self, angles, initial):
        """Keep trial detector offsets inside the physically accessible range."""
        self.paths(angles[[0, -1]] - initial)
        floor = (self.incidence_deg if self.incidence_deg is not None else self.critical_deg) + self.critical_deg
        return max(-1, angles[-1] - 180), min(1, angles[0] - floor - 1e-9)

    def paths(self, two_theta):
        """Integrate Beer–Lambert attenuation over depth for a fully intercepted beam.

        International Tables for Crystallography H, §5.4.3.1, eq. 5.4.21.
        The film scale uses a path in µm, continuous even for a transparent layer.
        A bare substrate scan already contains the bulk geometry factor.
        """
        angles = np.asarray(two_theta, dtype=float)
        alpha = angles / 2 if self.incidence_deg is None else np.full_like(angles, self.incidence_deg)
        beta = angles - alpha
        if not np.all((alpha > self.critical_deg) & (beta > self.critical_deg)
                      & (beta < 180 - self.critical_deg) & (angles <= 180)):
            raise ValueError("Проверьте диапазон 2θ и сдвиг. Оба луча должны проходить выше критического угла.")
        sin_in = np.sin(np.deg2rad(alpha))
        sin_out = np.sin(np.deg2rad(beta))
        k = 1 / sin_in + 1 / sin_out
        tau = self.mu_cm * self.thickness_nm * 1e-7 * k
        mean = np.divide(-np.expm1(-tau), tau, out=np.ones_like(tau), where=tau > 0)
        effective_um = self.thickness_nm * 1e-3 * mean / sin_in
        return BeamPaths(alpha, beta, effective_um, np.exp(-tau), 2 / (k * sin_in))
