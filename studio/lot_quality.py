from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import pairwise
from math import isclose
from pathlib import Path
from statistics import mean
from sys import float_info

from .lab_analysis import TOLERANCE_LABELS
from .lab_history import CheckHistoryRow, journal_header, load_check_history, quality_context
from .lab_run import ANALYSIS_CHECK_FILE
from .results import describe_run


BASELINE = 10
SHIFT = 8
METRICS = {"rmse": "RMSE", "max_abs": "Макс. |Δ|"}
SIGNALS = {"outside": "За контрольной границей", "shift": "8 точек по одну сторону среднего"}


@dataclass(frozen=True)
class ControlPoint:
    row: CheckHistoryRow
    value: float | None
    baseline: bool
    signals: tuple[str, ...] = ()


@dataclass(frozen=True)
class ControlChart:
    points: tuple[ControlPoint, ...]
    limits: tuple[float, float, float] | None = None


@dataclass(frozen=True)
class LotQuality:
    lot: str
    demo: bool
    stand: str
    template: str
    digest: str
    counts: Counter
    charts: dict[str, ControlChart]

    @property
    def pass_rate(self):
        total = self.counts["within_tolerance"] + self.counts["out_of_tolerance"]
        return self.counts["within_tolerance"] / total if total else None

    @property
    def alerts(self):
        return tuple(sorted(((metric, point) for metric, chart in self.charts.items()
                             for point in chart.points if point.signals),
                            key=lambda alert: alert[1].row.started, reverse=True))


def cohort(row):
    return row.lot.casefold(), row.run.demo, row.stand_id, row.digest


def control_chart(rows, metric):
    values = tuple(getattr(row, metric) if row.status in TOLERANCE_LABELS else None for row in rows)
    baseline = [value for value in values if value is not None][:BASELINE]
    limits = None
    if len(baseline) == BASELINE:
        center = mean(baseline)
        width = 3 / 1.128 * mean(abs(a - b) for a, b in pairwise(baseline))
        limits = (max(-float_info.max, center - width), center, min(float_info.max, center + width))
    points = []
    seen = side = count = 0
    for row, value in zip(rows, values, strict=True):
        signals = []
        is_baseline = value is not None and seen < BASELINE
        if value is not None:
            seen += 1
        if limits is not None and value is not None and not is_baseline:
            lower, center, upper = limits
            new_side = 0 if isclose(value, center, rel_tol=1e-12) else (1 if value > center else -1)
            count = count + 1 if new_side == side and new_side else int(bool(new_side))
            side = new_side
            if (value < lower and not isclose(value, lower, rel_tol=1e-12)
                    or value > upper and not isclose(value, upper, rel_tol=1e-12)):
                signals.append("outside")
            if count == SHIFT:
                signals.append("shift")
        else:
            side = count = 0
        points.append(ControlPoint(row, value, is_baseline, tuple(signals)))
    return ControlChart(tuple(points), limits)


def lot_quality(rows):
    groups = defaultdict(list)
    for row in sorted(rows, key=lambda item: (item.started, str(item.run.directory))):
        groups[cohort(row)].append(row)
    summary = []
    for key in sorted(groups, key=lambda key: (not key[0], *key)):
        members = groups[key]
        latest = members[-1]
        charts = {metric: control_chart(members, metric) for metric in METRICS} if latest.lot and latest.digest else {}
        summary.append(LotQuality(latest.lot, latest.run.demo, latest.stand_name, latest.template_caption,
                                  latest.digest, Counter(row.status for row in members), charts))
    return tuple(summary)


def alerts_for_run(directory, check_cancel=lambda: None):
    directory = Path(directory).resolve()
    current = load_check_history((describe_run(directory),), check_cancel)
    if not current or not current[0].lot or current[0].status not in TOLERANCE_LABELS:
        return ()
    key = cohort(current[0])
    candidates = []
    for folder in directory.parent.iterdir():
        check_cancel()
        if folder != directory and (folder / ANALYSIS_CHECK_FILE).is_file():
            context = quality_context(journal_header(folder))
            if context["lot"].casefold() != key[0] or context["stand_id"] != key[2]:
                continue
            try:
                candidates.append(describe_run(folder))
            except (OSError, ValueError, KeyError, TypeError):
                continue
    if len(candidates) < BASELINE:
        return ()
    matching = [row for row in load_check_history(candidates, check_cancel) if cohort(row) == key]
    [result] = lot_quality((*matching, current[0]))
    return tuple((metric, point.signals) for metric, point in result.alerts if point.row.run.directory == directory)
