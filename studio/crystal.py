"""Small-molecule CIF input and kinematic powder X-ray intensities."""
from dataclasses import dataclass
from math import prod
from pathlib import Path

import numpy as np
from ase.io.cif import parse_cif
from ase.spacegroup.spacegroup import parse_sitesym
from periodictable.cromermann import fxrayatq


@dataclass(frozen=True)
class Crystal:
    label: str
    cell: np.ndarray
    positions: np.ndarray
    symbols: tuple[str, ...]
    occupancy: np.ndarray
    b_iso: np.ndarray
    mass: float  # sum over occupied sites = Z times formula mass, u

    @property
    def volume(self):
        return abs(np.linalg.det(self.cell))


def _operations(block):
    for key in ("_space_group_symop_operation_xyz", "_space_group_symop.operation_xyz",
                "_symmetry_equiv_pos_as_xyz"):
        if key in block:
            values = block[key]
            return parse_sitesym([values] if isinstance(values, str) else values)
    if not any(key in block for key in ("_space_group_it_number", "_symmetry_int_tables_number",
                                        "_space_group.it_number", "_space_group_name_h-m_alt",
                                        "_symmetry_space_group_name_h-m")):
        raise ValueError("Укажите в CIF группу симметрии или её операции.")
    pairs = block.get_spacegroup(subtrans_included=True).get_symop()
    rotations, translations = zip(*pairs)
    return np.array(rotations), np.array(translations)


def _crystal(block, name):
    atoms = block.get_unsymmetrized_structure()
    cell = np.asarray(atoms.cell)
    if (not len(atoms) or not np.isfinite(cell).all() or abs(np.linalg.det(cell)) < 1e-6
            or not np.isfinite(atoms.positions).all()):
        raise ValueError("Некорректная ячейка или координаты в CIF.")
    rotations, translations = _operations(block)
    metric = cell @ cell.T
    if (not len(rotations) or len(rotations) > 384 or not np.isfinite(translations).all()
            or not np.allclose(rotations.transpose(0, 2, 1) @ metric @ rotations, metric, atol=1e-3, rtol=1e-4)):
        raise ValueError("Симметрия CIF не согласуется с метрикой ячейки.")

    def values(key, default):
        return np.asarray(block.get(key, np.full(len(atoms), default)), dtype=float)

    occ = values("_atom_site_occupancy", 1.0)
    b = (values("_atom_site_b_iso_or_equiv", 0) if "_atom_site_b_iso_or_equiv" in block
         else 8 * np.pi**2 * values("_atom_site_u_iso_or_equiv", 0))
    if (not np.isfinite(occ).all() or np.any((occ < 0) | (occ > 1))
            or not np.isfinite(b).all() or np.any(b < 0)):
        raise ValueError("Проверьте заселённости и температурные факторы CIF.")
    multiplicity = block.get("_atom_site_symmetry_multiplicity")
    sites, symbols, weights, factors = [], [], [], []
    totals = {}
    mass = 0.0
    for i, (atom, pos, occupancy, factor) in enumerate(zip(atoms, atoms.get_scaled_positions(), occ, b, strict=True)):
        if not occupancy:
            continue
        # Merge symmetry copies of special positions, but keep species sharing a site.
        images = np.round((rotations @ pos + translations) % 1, 6) % 1
        unique = np.unique(images, axis=0)
        if multiplicity is not None and int(multiplicity[i]) != len(unique):
            raise ValueError("Проверьте кратность позиции и выбор начала координат CIF.")
        for point in unique:
            key = tuple(point)
            totals[key] = totals.get(key, 0) + occupancy
            if totals[key] > 1.00001:
                raise ValueError("Суммарная заселённость позиции больше единицы.")
            sites.append(point)
            symbols.append(atom.symbol)
            weights.append(occupancy)
            factors.append(factor)
            mass += occupancy * atom.mass
    if not 0 < mass or len(sites) > 4096:
        raise ValueError("Нужна ячейка с числом занятых позиций от 1 до 4096.")
    return Crystal(f"{name} · {block.name}", cell, np.array(sites), tuple(symbols),
                   np.array(weights), np.array(factors), mass)


def read_cif(path):
    path = Path(path)
    if path.stat().st_size > 8 * 1024**2:
        raise ValueError("Размер CIF превышает 8 МиБ.")
    try:
        with path.open("rb") as stream:
            phases = [_crystal(block, path.stem) for block in parse_cif(stream) if block.has_structure()]
    except (AssertionError, KeyError, TypeError, IndexError, AttributeError, RuntimeError,
            ArithmeticError, np.linalg.LinAlgError) as error:
        raise ValueError("Не удалось разобрать структуру CIF.") from error
    if not phases:
        raise ValueError("В CIF нет структуры с координатами атомов.")
    return phases


@dataclass(frozen=True)
class Texture:
    """Uniaxial March–Dollase texture about the normal to a lattice plane."""
    hkl: tuple[int, int, int]
    r: float
    refine: bool = False

    def __post_init__(self):
        if (len(self.hkl) != 3 or not any(self.hkl)
                or not all(isinstance(n, (int, np.integer)) for n in self.hkl)):
            raise ValueError("Задайте целые индексы плоскости текстуры, отличные от (0 0 0).")
        if not 0.2 <= self.r <= 5:
            raise ValueError("Параметр текстуры r должен быть от 0,2 до 5.")


_AZIMUTH_COS = np.cos((np.arange(128) + 0.5) * np.pi / 128)


@dataclass(frozen=True)
class Reflections:
    g: np.ndarray
    strength: np.ndarray
    group: np.ndarray | None = None
    cos2: np.ndarray | None = None

    def lines(self, r=1.0, tilt=None):
        """Average about the scattering vector tilted from the sample normal (radians)."""
        if self.group is None:
            return self.g, self.strength
        # Apply the orientation factor to each hkl *before* grouping degenerate lines.
        if tilt is None or r == 1:
            correction = (r**2 * self.cos2 + (1 - self.cos2) / r)**-1.5
        else:
            # At fixed incidence each reflection samples a different pole angle.
            # The axial distribution is even, so quadrature over half a turn suffices.
            correction = np.empty_like(self.cos2)
            for start in range(0, len(correction), 2048):
                part = slice(start, start + 2048)
                psi = tilt[self.group[part]]
                axial = np.sqrt(self.cos2[part]) * np.cos(psi)
                radial = np.sqrt(1 - self.cos2[part]) * np.sin(psi)
                cos2 = np.minimum((axial[:, None] + radial[:, None] * _AZIMUTH_COS)**2, 1)
                correction[part] = ((r**2 * cos2 + (1 - cos2) / r)**-1.5).mean(axis=1)
        return self.g, np.bincount(self.group, weights=self.strength * correction)


def _structure_terms(crystal, hkl, g, group):
    """Keep the complex site sum separate from the element's scattering factor."""
    species = np.array(crystal.symbols)
    for symbol in np.unique(species):
        mask = species == symbol
        f0 = fxrayatq(str(symbol), 2 * np.pi * g)
        positions = crystal.positions[mask].T
        for start_row in range(0, len(hkl), 1024):
            part = slice(start_row, start_row + 1024)
            indices = group[part]
            phase = 2j * np.pi * (hkl[part] @ positions)
            phase -= (g[indices, None] / 2)**2 * crystal.b_iso[mask]
            sites = np.sum(np.exp(phase) * crystal.occupancy[mask], axis=1)
            yield str(symbol), part, f0[indices], sites


def structure_amplitudes(crystal, hkl, g, group, corrections=None):
    """Complex unit-cell amplitudes at spacings g (Å⁻¹), before powder averaging."""
    f = np.zeros(len(hkl), dtype=complex)
    for symbol, part, f0, sites in _structure_terms(crystal, hkl, g, group):
        factor = f0 if corrections is None else f0 + corrections[symbol]
        f[part] += factor * sites
    return f


@dataclass(frozen=True)
class Reflection:
    """One strained unit cell. Only the atomic corrections vary during an energy scan."""
    parallel: float
    normal: float
    volume: float
    ordinary: complex
    sites: tuple[tuple[str, complex], ...]

    def amplitude(self, corrections=None):
        if corrections is None:
            return self.ordinary
        return self.ordinary + sum(sites * corrections[symbol] for symbol, sites in self.sites)


def strained_reflection(crystal, hkl, strain_pct):
    """Stretch normal to (001), retaining the in-plane metric and fractional sites."""
    reciprocal = 2 * np.pi * np.linalg.inv(crystal.cell).T
    axis = reciprocal[2] / np.linalg.norm(reciprocal[2])
    vector = np.array(hkl) @ reciprocal
    normal = vector @ axis
    parallel = np.linalg.norm(vector - normal * axis)
    stretch = 1 + strain_pct / 100
    gz = normal / stretch
    g = np.hypot(parallel, gz) / (2 * np.pi)
    terms = _structure_terms(crystal, np.array([hkl]), np.array([g]), np.array([0]))
    ordinary, weights = 0j, []
    for symbol, _, f0, sites in terms:
        ordinary += f0[0] * sites[0]
        weights.append((symbol, sites[0]))
    if gz <= 0 or not np.isfinite(ordinary):
        raise ValueError("Проверьте ориентацию (001), индексы и параметры ячейки CIF.")
    return Reflection(parallel, gz, crystal.volume * stretch, ordinary, tuple(weights))


def reflections(crystal, wavelength, start, stop, texture=None, wavelength2=None):
    """Cache reciprocal-sphere intensities and angles for repeated profile evaluation."""
    qmax = 2 * np.sin(np.deg2rad(stop / 2)) / wavelength
    qmin = 2 * np.sin(np.deg2rad(start / 2)) / (wavelength2 or wavelength)
    bounds = np.ceil(np.linalg.norm(crystal.cell, axis=1) * qmax)
    if prod(2 * float(b) + 1 for b in bounds) > 2_000_000:
        raise ValueError("Слишком много отражений. Уменьшите диапазон 2θ.")
    ranges = [np.arange(-int(n), int(n) + 1) for n in bounds]
    hkl = np.stack(np.meshgrid(*ranges, indexing="ij"), axis=-1).reshape(-1, 3)
    reciprocal = np.linalg.inv(crystal.cell).T
    length = np.linalg.norm(hkl @ reciprocal, axis=1)
    keep = (length > 0) & (length >= qmin) & (length <= qmax)
    hkl = hkl[keep]
    g, group = np.unique(length[keep].round(10), return_inverse=True)
    if len(hkl) * len(crystal.positions) > 100_000_000:
        raise ValueError("Слишком много отражений. Уменьшите диапазон 2θ.")
    # Evaluate f0 once per species and spacing. Isotropic exp(-B sin²θ/λ²).
    f = structure_amplitudes(crystal, hkl, g, group)
    intensity = np.abs(f)**2
    strength = np.bincount(group, weights=intensity, minlength=len(g))
    visible = strength > strength.max(initial=0) * 1e-12
    if not np.any(visible) or not np.isfinite(strength).all():
        raise ValueError("У фазы нет доступных отражений в диапазоне скана.")
    if texture is None:
        return Reflections(g[visible], strength[visible])
    normal = texture.hkl @ reciprocal
    selected = visible[group]
    vectors = hkl[selected] @ reciprocal
    cos = (vectors @ (normal / np.linalg.norm(normal))) / np.linalg.norm(vectors, axis=1)
    indices = (visible.cumsum() - 1)[group[selected]]
    return Reflections(g[visible], intensity[selected], indices, np.minimum(cos**2, 1))


def powder_lines(crystal, wavelength, start, stop, texture=None, wavelength2=None):
    """Return |g| in Å⁻¹ and summed |F|², with full reciprocal-sphere multiplicity."""
    peaks = reflections(crystal, wavelength, start, stop, texture, wavelength2)
    return peaks.lines(texture.r if texture else 1.0)
