"""Explore correlation between two distinct timestamp errors in the selected scans."""
from dataclasses import dataclass
from math import log

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .diffraction_dialog import action, field, fill, table
from .energy_calibration import ClockSettings
from .localization import tr
from .localized_widgets import PlotWidget, QComboBox, QDialog
from .widgets import label


def correlation_fields(row, settings):
    """Keep edits in the preview separate until the user applies them."""
    rho = field(row, "Корреляция меток ρ", 0., 1., settings.rho, 4)
    rho.setSingleStep(.05)
    rho.setToolTip("Корреляция разных меток в один момент. При ρ = 0 ошибки независимы.")
    tau = field(row, "τ, с", 0., 6e8, settings.correlation_time_s, 4)
    tau.setSpecialValueText(tr("Постоянная"))
    tau.setToolTip("Время убывания корреляции в e раз. Введите 0 для постоянной корреляции.")
    tau.setAccessibleName("Время корреляции, с")
    row.setStretchFactor(rho, 1)
    row.setStretchFactor(tau, 1)
    scope = QComboBox()
    scope.addItems(["Общая для серии", "Внутри каждого скана"])
    scope.setAccessibleName("Область корреляции меток")
    scope.setToolTip("Во втором режиме у меток из разных сканов корреляция равна нулю.")
    scope.setCurrentIndex(int(settings.per_scan))
    row.addWidget(scope)

    def update(value):
        tau.setEnabled(value > 0)
        scope.setEnabled(value > 0)

    rho.valueChanged.connect(update)
    update(settings.rho)
    return rho, tau, scope


@dataclass(frozen=True)
class _Stamp:
    scan: str
    number: int
    seconds: float
    sigma: float

    @property
    def title(self):
        return f"{self.scan} · #{self.number}"


def _examples(parent):
    """Nearest uncertain points within each scan and between consecutive scans in time."""
    scans = []
    for box, clock, size, window in zip(parent.selected, parent.clocks, parent.sizes, parent.windows, strict=True):
        if not box.isChecked() or clock is None or not clock.has_uncertainty:
            continue
        gate = clock.acquisition(size)
        indices = np.flatnonzero(gate.time_sigma_s[window] > 0) + (window.start or 0)
        if not len(indices):
            continue
        if gate.minutes[0] > gate.minutes[-1]:
            indices = indices[::-1]
        scans.append((gate.minutes[indices] * 60, indices, gate.time_sigma_s, box.text()))

    def stamp(scan, position):
        times, indices, sigma, tag = scan
        i = indices[position]
        return _Stamp(tag, i + 1, times[position], sigma[i])

    scans.sort(key=lambda s: s[0][0])
    for k, scan in enumerate(scans):
        times = scan[0]
        if len(times) > 1:
            # Prefer the first pair on a uniform grid despite roundoff in linspace.
            gaps = np.diff(times)
            pos = np.argmax(gaps <= gaps.min() + 2 * np.spacing(times[-1]))
            yield stamp(scan, pos), stamp(scan, pos + 1)
        if k + 1 < len(scans):
            # Two neighbouring positions in the other timeline suffice even for
            # overlapping, reverse or irregular scans. No pairwise distance matrix.
            other = scans[k + 1]
            t = other[0]
            right = np.searchsorted(t, times)
            lo, hi = np.maximum(0, right - 1), np.minimum(len(t) - 1, right)
            nearest = np.where(np.abs(times - t[lo]) < np.abs(times - t[hi]), lo, hi)
            pos = np.argmin(np.abs(times - t[nearest]))
            yield stamp(scan, pos), stamp(other, nearest[pos])


class CorrelationDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Корреляция ошибок временных меток")
        self.resize(865, 605)
        root = QVBoxLayout(self)
        row = QHBoxLayout()
        self.rho, self.tau, self.scope = correlation_fields(row, parent.points.correlation())
        root.addLayout(row)
        self.formula = label("", "secondary")
        self.formula.setWordWrap(True)
        root.addWidget(self.formula)
        self.graph = PlotWidget(background="#101d2b")
        self.graph.setMinimumHeight(155)
        self.graph.setAccessibleName(tr("Корреляция по времени между точками"))
        self.graph.setLabel("left", "ρ")
        self.graph.setLabel("bottom", tr("Интервал между метками, с"))
        self.graph.showGrid(x=True, y=True, alpha=.2)
        self.curve = self.graph.plot(pen=pg.mkPen("#56e0c3", width=2), antialias=True)
        self.marker = self.graph.plot(pen=None, symbol="o", symbolSize=11, symbolBrush="#ffb960",
                                      symbolPen=pg.mkPen("#101d2b", width=2))
        root.addWidget(self.graph, 3)
        self.examples = list(_examples(parent))
        self.pairs = table(("Точка A", "Точка B", "Интервал, с", "1σ A, с", "1σ B, с", "ρ", "Ковариация, с²"))
        self.pairs.setAccessibleName("Примеры пар меток")
        self.pairs.setMinimumHeight(105)
        self.pairs.setVisible(bool(self.examples))
        self.caption = label("Ближайшие метки с 1σ > 0 в каждом скане и между соседними сканами. "
                             "Выберите строку, чтобы увидеть пару на графике.", "secondary")
        self.caption.setWordWrap(True)
        self.caption.setVisible(bool(self.examples))
        root.addWidget(self.caption)
        root.addWidget(self.pairs, 2)
        footer = QHBoxLayout()
        self.status = label("")
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        action(footer, "Отмена", self.reject)
        self.apply = action(footer, "Применить", self.accept, "primary")
        root.addLayout(footer)
        self.rho.valueChanged.connect(self.refresh)
        self.tau.valueChanged.connect(self.refresh)
        self.scope.currentIndexChanged.connect(self.refresh)
        self.pairs.currentCellChanged.connect(self.highlight)
        self.refresh()

    def refresh(self):
        self.clock = ClockSettings(rho=self.rho.value(), per_scan=self.scope.currentIndex() == 1,
                                   correlation_time_s=self.tau.value())
        rho, tau = self.clock.rho, self.clock.correlation_time_s
        if not rho:
            self.formula.setText("Ошибки меток независимы. Поправка часов остаётся общей.")
        elif tau:
            self.formula.setText(tr("ρ(t) = {0} × exp(−t / {1})   ·   Корреляция уменьшается вдвое за {2} с.").format(
                f"{rho:g}", f"{tau:g}", f"{tau * log(2):.5g}"))
        else:
            self.formula.setText(tr("Корреляция в пределах группы постоянна и равна {0}.").format(f"{rho:g}"))
        self.values = []
        rows = []
        for a, b in self.examples:
            gap = abs(b.seconds - a.seconds)
            separate = self.clock.per_scan and a.scan != b.scan
            value = 0. if separate else self.clock.correlation_at(gap)
            self.values.append((gap, value))
            rows.append((a.title, b.title, f"{gap:.6g}", f"{a.sigma:g}", f"{b.sigma:g}",
                         f"{value:.5g}", f"{value*a.sigma*b.sigma:.5g}"))
        selected = max(0, self.pairs.currentRow())
        with QSignalBlocker(self.pairs):
            fill(self.pairs, rows)
            for i, stamps in enumerate(self.examples):
                for j, stamp in enumerate(stamps):
                    self.pairs.item(i, j).setToolTip(f"{stamp.title} · {stamp.seconds / 60:.9g} min")
                for j in range(2, 7):
                    self.pairs.item(i, j).setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if rows:
                self.pairs.setCurrentCell(selected, 0)
        self.highlight()

    def highlight(self):
        row = self.pairs.currentRow()
        gap = 0.
        if row >= 0:
            a, b = self.examples[row]
            gap, value = self.values[row]
            self.marker.setData([gap], [value])
            if a.scan != b.scan and self.clock.per_scan:
                self.status.setText("Для разных сканов в этом режиме ρ = 0.")
            else:
                self.status.setText(f"{a.title} ↔ {b.title}   ·   {gap:.6g} s   ·   ρ = {value:.5g}")
        else:
            self.status.setText("Для примеров задайте положительную 1σ как минимум двум точкам в выбранных сканах.")
        # Always include the selected point. A second fine grid resolves a rapid
        # drop near zero when the pair is far apart relative to the decay time.
        tau = self.clock.correlation_time_s if self.clock.rho else 0.
        end = max(1.1 * gap, 5 * tau) or 60.
        x = np.linspace(0, end, 401)
        if tau and 10 * tau < end:
            x = np.union1d(x, np.linspace(0, 10 * tau, 401))
        self.curve.setData(x, self.clock.correlation_at(x))
        self.graph.setRange(xRange=(0., end), yRange=(0., 1.), padding=.04)
