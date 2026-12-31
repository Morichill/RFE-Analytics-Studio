"""Explore the actual weighted residuals of the fitted GIXRD and XRR profiles."""
from dataclasses import dataclass

import numpy as np
from scipy.special import ndtri

from .file_io import csv_text


@dataclass(frozen=True)
class ResidualSummary:
    rms: float
    bias: float
    median: float
    robust_scale: float
    lag_one: float | None
    longest_run: int
    run_start: int | None
    distance: np.ndarray

    def flagged(self, threshold):
        if not np.isfinite(threshold) or threshold <= 0:
            raise ValueError("Порог отклонения должен быть положительным.")
        return self.distance > threshold * self.robust_scale


def summarize(weighted):
    """Adjacent points refer to the angular grid. Zero ends a same-sign run."""
    y = np.asarray(weighted, dtype=float)
    if y.ndim != 1 or not len(y) or not np.isfinite(y).all():
        raise ValueError("Для анализа нужны конечные значения невязок.")
    bias = y.mean()
    centered = y - bias
    power = centered @ centered
    lag = float(centered[1:] @ centered[:-1] / power) if np.ptp(y) and power else None
    sign = np.sign(y)
    starts = np.r_[0, np.flatnonzero(np.diff(sign)) + 1]
    lengths = np.diff(np.r_[starts, len(y)])
    lengths[sign[starts] == 0] = 0
    best = lengths.argmax()
    length = int(lengths[best])
    median = np.median(y)
    distance = np.abs(y - median)
    # Median of |N(0,1)|. A zero MAD has no finite standardised score.
    scale = np.median(distance) / ndtri(.75)
    return ResidualSummary(float(np.sqrt(np.mean(y*y))), float(bias), float(median), float(scale),
                           lag, length, int(starts[best]) if length else None, distance)


@dataclass(frozen=True)
class ResidualScan:
    technique: str
    number: int
    name: str
    angle: np.ndarray
    observed: np.ndarray
    calculated: np.ndarray
    weighted: np.ndarray
    summary: ResidualSummary
    times: np.ndarray | None
    corrected: np.ndarray | None
    time_source: str
    scan_time_min: float | None
    clock_offset_s: float | None

    @property
    def title(self):
        return f"{self.technique} {self.number}" + (f" · {self.name}" if self.name else "")

    @property
    def angle_name(self):
        return "2θ, °" if self.technique == "GIXRD" else "α, °"


def residual_scans(fit):
    """Keep the original fit order even when timestamps run backwards."""
    entries = [(s.name, s.fit, s.fit) for s in fit.scans] or [("", fit, fit)]
    count = len(entries)
    entries.extend((x.data.name, x.fit, x.data) for x in fit.xrr)
    scans = []
    for i, ((name, profile, source), weighted) in enumerate(zip(entries, fit.refinement.residuals, strict=True)):
        gi = i < count
        trace = profile.waves[0].trace if gi else profile.trace
        clock = getattr(source.calibration, "clock", None)
        offset = clock.offset_s if clock else None
        times = trace.minutes if trace is not None else getattr(profile, "point_times_min", None)
        if times is None and not gi and source.timeline is not None:
            times = source.timeline.acquisition(len(profile.angle)).minutes
        time_source = "point" if times is not None else ""
        if times is None and source.time_min is not None:
            times = np.broadcast_to(float(source.time_min), profile.angle.shape)
            time_source = "scan"
        corrected = times + offset / 60 if times is not None and clock else None
        weighted = np.asarray(weighted, dtype=float)
        if any(a is not None and a.shape != weighted.shape for a in
               (profile.angle, profile.observed, profile.calculated, times)):
            raise ValueError("Число невязок не совпадает с числом точек скана.")
        scans.append(ResidualScan("GIXRD" if gi else "XRR", i + 1 if gi else i + 1 - count,
                                  name, profile.angle, profile.observed, profile.calculated, weighted,
                                  summarize(weighted), times, corrected, time_source, source.time_min, offset))
    return tuple(scans)


def residual_rows(scans, threshold):
    """One rectangular table, preserving scan order independently of UI sorting and filtering."""
    yield ("technique", "scan_number", "scan_name", "point_in_fit", "two_theta_deg", "alpha_deg",
           "observed", "calculated", "obs_minus_calc", "weighted_residual", "abs_robust_score",
           "threshold", "flagged", "time_min", "corrected_time_min", "time_source", "scan_time_min",
           "corrected_scan_time_min", "clock_offset_s", "weighted_rms", "weighted_bias",
           "weighted_median", "mad_scale", "lag_one", "longest_run", "run_start")
    for scan in scans:
        summary = scan.summary
        flags = summary.flagged(threshold)
        scan_time = scan.scan_time_min
        offset = scan.clock_offset_s
        corrected = scan_time + offset / 60 if scan_time is not None and offset is not None else None
        prefix = scan.technique, scan.number, csv_text(scan.name)
        cutoff = threshold if summary.robust_scale else None
        suffix = (scan.time_source, scan_time, corrected, offset, summary.rms, summary.bias, summary.median,
                  summary.robust_scale, summary.lag_one, summary.longest_run,
                  summary.run_start + 1 if summary.run_start is not None else None)
        for i, angle in enumerate(scan.angle):
            angles = (angle, None) if scan.technique == "GIXRD" else (None, angle)
            score = summary.distance[i] / summary.robust_scale if summary.robust_scale else None
            yield (*prefix, i + 1, *angles, scan.observed[i], scan.calculated[i],
                   scan.observed[i] - scan.calculated[i], scan.weighted[i], score, cutoff, int(flags[i]),
                   scan.times[i] if scan.times is not None else None,
                   scan.corrected[i] if scan.corrected is not None else None, *suffix)
