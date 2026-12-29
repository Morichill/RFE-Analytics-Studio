"""Radial SAED and powder diffraction in common d-spacing coordinates (Å)."""
from dataclasses import dataclass
from itertools import combinations

import numpy as np


@dataclass(frozen=True)
class Peaks:
    position: np.ndarray
    d: np.ndarray
    height: np.ndarray
    low: float
    high: float
    electron: bool


@dataclass(frozen=True)
class Match:
    index: int
    hits: int
    score: float
    residual: bool = False


@dataclass(frozen=True)
class Mixture:
    signal: np.ndarray
    mass: np.ndarray | None
    residual: float


def two_theta(d, wavelength):
    ratio = wavelength / (2 * np.asarray(d, dtype=float))
    return np.degrees(2 * np.arcsin(np.where(ratio <= 1, ratio, np.nan)))


def lattice_fft(image):
    """Centred square crop with a Hann window. Reciprocal step is 1/(N × pixel pitch)."""
    height, width = image.shape
    size = min(height, width, 4096)
    if size < 32:
        raise ValueError("Для БПФ нужен снимок не меньше 32 × 32 px.")
    x, y = (width - size) // 2, (height - size) // 2
    crop = image[y:y + size, x:x + size].astype(np.float32)
    crop -= crop.mean()
    window = np.hanning(size).astype(np.float32)
    crop *= window[:, None]
    crop *= window
    amplitude = np.abs(np.fft.fft2(crop))
    return np.fft.fftshift(amplitude).astype(np.float32, copy=False)


def radial_profile(image, center, mask):
    """Average full circles in one-pixel bins. Limit temporary storage for large TIFFs."""
    h, w = image.shape
    x, y = center
    end = int(min(x, y, w - 1 - x, h - 1 - y))
    if mask < 1 or end - mask < 5:
        raise ValueError("Центр слишком близко к краю или маска слишком велика.")
    sums = np.zeros(end + 1)
    n = np.zeros(end + 1)
    columns = np.arange(w) - x
    for start in range(0, h, 128):
        pixels = image[start:start + 128]
        rows = np.arange(start, start + len(pixels)) - y
        radii = np.rint(np.hypot(rows[:, None], columns)).astype(np.int32)
        sums += np.bincount(radii.ravel(), weights=pixels.ravel(), minlength=end + 1)[:end + 1]
        n += np.bincount(radii.ravel(), minlength=end + 1)[:end + 1]
    return np.arange(mask, end + 1, dtype=float), sums[mask:] / n[mask:]


def _rolling(values, width, operation):
    # Prefix/suffix blocks give the centred min or max in linear time.
    size = 2 * width + 1
    padded = np.pad(values, (width, width + (-len(values) - 2 * width) % size), mode="edge")
    blocks = padded.reshape(-1, size)
    left = operation.accumulate(blocks, axis=1).ravel()
    right = operation.accumulate(blocks[:, ::-1], axis=1)[:, ::-1].ravel()
    return operation(right[:len(values)], left[size - 1:size - 1 + len(values)])


def detect_peaks(x, y, scale, threshold, *, electron=False):
    """scale = wavelength (XRD) or camera constant in Å·pixel (SAED)."""
    if not np.isfinite(scale) or scale <= 0 or not 0 < threshold <= 1:
        raise ValueError("Укажите положительную калибровку и порог пиков.")
    if len(x) < 3 or len(x) != len(y) or np.any(np.diff(x) <= 0):
        raise ValueError("Недостаточно данных для поиска пиков.")
    step = np.median(np.diff(x))
    width = round(min(len(x) // 2, max(2, (12 if electron else 0.8) / step)))
    sigma = 0.6 if electron else min(5, max(0.6, 0.035 / step))
    radius = round(3 * sigma)
    kernel = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma)**2)
    smooth = np.convolve(np.pad(y, radius, mode="edge"), kernel / kernel.sum(), mode="valid")
    background = _rolling(_rolling(smooth, width, np.minimum), width, np.maximum)
    net = smooth - background
    cutoff = max(threshold * net.max(), 3.5 * np.median(np.abs(np.diff(y))) if len(x) > 100 else 0)
    candidates = np.flatnonzero((net[1:-1] > net[:-2]) & (net[1:-1] >= net[2:])
                                & (net[1:-1] >= cutoff)) + 1
    chosen = []
    separation = 3 if electron else 0.15
    for i in candidates[np.argsort(-net[candidates])]:
        if all(abs(x[i] - x[j]) >= separation for j in chosen):
            chosen.append(i)
            if len(chosen) == 100:
                break
    if not chosen:
        raise ValueError("Пики не найдены. Проверьте порог и область анализа.")
    idx = np.array(sorted(chosen))
    a, b, c = net[idx - 1], net[idx], net[idx + 1]
    shift = (a - c) / (2 * (a - 2 * b + c))
    pos = np.interp(idx + shift, np.arange(len(x)), x)

    def spacing(value):
        if electron:
            return scale / value
        return scale / (2 * np.sin(np.radians(value / 2)))

    return Peaks(pos, spacing(pos), b / b.max(), spacing(x[-1]), spacing(x[0]) if x[0] else np.inf, electron)


def _nearest(peak_d, d):
    # d decreases as 2θ or radius increases.
    middle = (peak_d[1:] + peak_d[:-1]) / 2
    nearest = np.searchsorted(-middle, -d)
    error = np.abs(peak_d[nearest] - d) / d
    return nearest, error


def rank_cards(catalog, peaks, tolerance, *, limit=100):
    """Weighted peak similarity, penalizing absent strong lines and duplicate matches."""
    if len(peaks.d) < 2:
        raise ValueError("Для поиска фаз нужны как минимум два пика.")
    if not 0 < tolerance < 1:
        raise ValueError("Укажите относительный допуск по d.")
    owners, spacing, heights = catalog.reflection_index()
    size = len(catalog.starts)
    hits = np.zeros(size, dtype=int)
    score = np.zeros(size)
    observed = np.ones_like(peaks.height) if peaks.electron else peaks.height
    observed = observed / np.linalg.norm(observed)
    # Never split a card across two scoring blocks.
    bounds = np.searchsorted(owners, np.arange(0, size + 5000, 5000, dtype=owners.dtype))
    for block, start in enumerate(range(0, size, 5000)):
        stop = min(size, start + 5000)
        first, last = bounds[block:block + 2]
        d = spacing[first:last]
        visible = (d >= peaks.low) & (d <= peaks.high)
        d = d[visible]
        group = owners[first:last][visible] - start
        amplitude = heights[first:last][visible]
        if peaks.electron:
            # Powder XRD heights are not electron intensities.
            amplitude = (amplitude > 0).astype(float)
        power = np.bincount(group, weights=amplitude**2, minlength=stop - start)
        point, error = _nearest(peaks.d, d)
        found = (error <= tolerance) & (amplitude > 0)
        matched = np.zeros((stop - start, len(peaks.d)))
        weight = amplitude[found] * (1 - 0.5 * (error[found] / tolerance)**2)
        np.maximum.at(matched, (group[found], point[found]), weight)
        hits[start:stop] = np.count_nonzero(matched, axis=1)
        score[start:stop] = np.sum(matched * observed, axis=1) / np.sqrt(np.maximum(power, 1e-12))
    order = np.argsort(-score, kind="stable")
    return [Match(int(i), int(hits[i]), float(score[i])) for i in order[hits[order] >= 2][:limit]]


def identify(catalog, peaks, tolerance):
    """Include alternatives for the peaks left unexplained by the strongest XRD match."""
    ranked = rank_cards(catalog, peaks, tolerance)
    if not ranked or peaks.electron:
        return ranked
    first = catalog.card(ranked[0].index)
    keep = np.ones(len(peaks.d), dtype=bool)
    keep[list(assignments(first, peaks, tolerance))] = False
    if keep.sum() < 2:
        return ranked
    rest = Peaks(peaks.position[keep], peaks.d[keep], peaks.height[keep], peaks.low, peaks.high, False)
    others = rank_cards(catalog, rest, tolerance, limit=5)
    extra = [Match(m.index, m.hits, m.score, True) for m in others if m.index != ranked[0].index]
    additional = {m.index for m in extra}
    return ranked[:1] + extra + [m for m in ranked[1:] if m.index not in additional]


def assignments(card, peaks, tolerance):
    """Strongest reference per measured peak, with proximity breaking ties."""
    found = {}
    if card.lines:
        indices, errors = _nearest(peaks.d, np.array([line.d for line in card.lines]))
        for line, i, error in zip(card.lines, indices, errors):
            if error > tolerance or not peaks.low <= line.d <= peaks.high:
                continue
            if i not in found or (line.intensity, -error) > (found[i].intensity, -abs(peaks.d[i] / found[i].d - 1)):
                found[int(i)] = line
    return found


def fit_mixture(cards, peaks, tolerance):
    """Nonnegative fit of normalized line heights for a small operator-selected mixture."""
    if peaks.electron or not 2 <= len(cards) <= 6:
        raise ValueError("Для оценки смеси выберите от двух до шести фаз XRD.")
    matrix = np.zeros((len(peaks.d), len(cards)))
    for column, card in enumerate(cards):
        found = assignments(card, peaks, tolerance)
        if len(found) < 2:
            raise ValueError("Для каждой фазы нужны хотя бы два совпадения.")
        for row, line in found.items():
            matrix[row, column] = line.intensity
    if len(matrix) < len(cards) or np.linalg.cond(matrix) > 100:
        raise ValueError("Выбранные фазы плохо различимы. Уточните набор карточек.")
    # At most 63 active sets. Test the least-squares optimum on every face.
    best, error = np.zeros(len(cards)), np.inf
    for count in range(1, len(cards) + 1):
        for columns in combinations(range(len(cards)), count):
            subset = matrix[:, columns]
            coeff = np.linalg.lstsq(subset, peaks.height, rcond=None)[0]
            if np.any(coeff < 0):
                continue
            residual = np.linalg.norm(peaks.height - subset @ coeff)
            if residual < error:
                best[:] = 0
                best[list(columns)] = coeff
                error = residual
    if not best.sum():
        raise ValueError("Не удалось оценить соотношение фаз.")
    mass = None
    if all(card.rir and card.rir > 0 for card in cards):
        corrected = best / np.array([card.rir for card in cards])
        mass = corrected / corrected.sum()
    return Mixture(best / best.sum(), mass, float(error / np.linalg.norm(peaks.height)))
