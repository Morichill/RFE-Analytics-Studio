"""Explore how the reference scale changes when each observation is omitted."""
from functools import partial
from pathlib import Path
from queue import SimpleQueue
from threading import Event

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QProgressBar, QVBoxLayout, QWidget

from .diffraction_dialog import CalculationDialog, action, fill, table
from .file_io import atomic_csv
from .localization import tr
from .localized_widgets import PlotWidget, QComboBox, QFileDialog
from .reference_audit import audit_reference, audit_rows
from .widgets import label


_STATUS = {"inside": "В диапазоне", "extrapolation": "Экстраполяция", "critical": "Нет оценки"}
_METRICS = (
    ("score", "Δ / 1σ", "Δ — энергия эталона минус прогноз по остальным точкам. 1σ учитывает общую ошибку повторов линии."),
    ("error_ev", "Δ, эВ", "Отрезки показывают ±1σ разности. Прогноз за границами оставшихся точек требует осторожности."),
    ("leverage", "Рычаг", "Чем ближе рычаг к 1, тем сильнее шкала зависит от этой точки при фиксированных весах."),
    ("max_change_ev", "Макс. сдвиг, эВ", "Наибольшее изменение поправки на оставшихся точках после исключения одной строки."),
)


def _number(value):
    return "—" if value is None else f"{value:.5g}"


class ReferenceAuditDialog(CalculationDialog):
    def __init__(self, parent, calibration):
        super().__init__(parent)
        self.setWindowTitle("Проверка эталона по одной исключённой точке")
        self.resize(1040, min(740, self.screen().availableGeometry().height() - 52))
        self.calibration = calibration
        self.checks = ()
        self.selected_index = None
        root = QVBoxLayout(self)
        self.panel = QWidget()
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.panel, 1)

        top = QHBoxLayout()
        self.summary = label("")
        self.summary.setWordWrap(True)
        top.addWidget(self.summary, 1)
        self.quantity = QComboBox()
        self.quantity.setAccessibleName("Величина на графике")
        self.quantity.addItems([title for _, title, _ in _METRICS])
        top.addWidget(self.quantity)
        self.order = QComboBox()
        self.order.setAccessibleName("Порядок строк проверки")
        self.order.addItems(("Исходный порядок", "По убыванию |Δ / 1σ|", "Сначала без оценки", "По убыванию сдвига"))
        top.addWidget(self.order)
        layout.addLayout(top)
        self.hint = label("", "secondary")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)

        self.graph = PlotWidget(background="#101d2b")
        self.graph.setAccessibleName(tr("Влияние отдельных точек эталона"))
        self.graph.setLabel("bottom", "Исходная строка эталона")
        # Keep fractions (in particular leverage) and eV in the same units as the table.
        self.graph.getAxis("left").enableAutoSIPrefix(False)
        self.graph.setMinimumHeight(155)
        self.graph.showGrid(x=True, y=True, alpha=.2)
        self.graph.addLine(y=0, pen=pg.mkPen("#708599", width=1))
        self.bars = pg.ErrorBarItem(pen=pg.mkPen("#91aabf", width=1.5))
        self.graph.addItem(self.bars)
        self.dots = pg.ScatterPlotItem(size=11, pen=pg.mkPen("#102331", width=1))
        self.dots.sigClicked.connect(self.pick)
        self.graph.addItem(self.dots)
        self.marker = self.graph.plot(pen=None, symbol="o", symbolSize=19, symbolBrush=None,
                                      symbolPen=pg.mkPen("#ffffff", width=2))
        layout.addWidget(self.graph, 4)

        self.grid = table(("№", "Результат", "Измерено, эВ", "По эталону, эВ", "Время, мин", "Δ, эВ", "1σ, эВ", "Δ / 1σ",
                           "Рычаг", "Макс. сдвиг, эВ"))
        self.grid.setAccessibleName("Проверка точек эталона")
        self.grid.setMinimumHeight(125)
        layout.addWidget(self.grid, 4)
        self.detail = label("")
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        self.progress = QProgressBar()
        self.progress.setRange(0, len(calibration.points))
        self.progress.setTextVisible(False)
        root.addWidget(self.progress)
        footer = QHBoxLayout()
        self.status = label("", "secondary")
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.export = action(footer, "Экспорт CSV…", self.export_csv)
        self.export.setEnabled(False)
        self.dismiss = action(footer, "Остановить", self.reject)
        self.go = action(footer, "К исходной строке", self.accept, "primary")
        self.go.setEnabled(False)
        root.addLayout(footer)
        self.quantity.currentIndexChanged.connect(self.draw)
        self.order.currentIndexChanged.connect(self.populate)
        self.grid.currentCellChanged.connect(self.highlight)
        self.grid.cellActivated.connect(self.accept)

        # A full 256-row table needs 256 separate GLS fits. Never pass Qt
        # objects to the worker or leave it waiting for a closed dialog.
        self.stop_event = Event()
        self.counts = SimpleQueue()
        work = partial(audit_reference, calibration, cancel=self.stop_event, progress=self.counts.put)
        self.start("Проверяем точки эталона…", work, self.present)

    def done(self, result):
        self.timer.stop()
        self.stop_event.set()
        if self.future is not None:
            self.future.cancel()
        super().done(result)

    def complete(self):
        while not self.counts.empty():
            self.progress.setValue(self.counts.get())
        super().complete()
        if not self.timer.isActive():
            self.progress.hide()
            self.dismiss.setText("Закрыть")

    def present(self, checks):
        self.checks = checks
        counts = [sum(c.status == key for c in checks) for key in _STATUS]
        self.summary.setText(tr("● В диапазоне {0}   ▲ Экстраполяция {1}   Без оценки {2}").format(*counts))
        self.status.setText("Проверка не меняет исходные данные.")
        self.export.setEnabled(True)
        self.selected_index = next((c.index for c in checks if c.status == "critical"), None)
        if self.selected_index is None:
            self.selected_index = max(checks, key=lambda c: abs(c.score)).index
        self.populate()
        self.draw()

    def populate(self):
        if not self.checks:
            return
        ordered = list(self.checks)
        mode = self.order.currentIndex()
        if mode == 2:
            ordered.sort(key=lambda c: c.status != "critical")
        elif mode:
            field = "score" if mode == 1 else "max_change_ev"
            ordered.sort(key=lambda c: -abs(getattr(c, field)) if c.score is not None else 1)
        self.positions = {c.index: i for i, c in enumerate(ordered)}
        rows = []
        for c in ordered:
            p = self.calibration.points[c.index]
            rows.append((c.index+1, tr(_STATUS[c.status]), f"{p.measured_ev:.10g}", f"{p.reference_ev:.9g}", f"{p.minutes:.7g}",
                         *map(_number, (c.error_ev, c.sigma_ev, c.score, c.leverage, c.max_change_ev))))
        with QSignalBlocker(self.grid):
            # Size the last column to its contents before stretching. Otherwise
            # Qt retains the extra width even after resizing the dialog down.
            self.grid.horizontalHeader().setStretchLastSection(False)
            fill(self.grid, rows)
            self.grid.horizontalHeader().setStretchLastSection(True)
            for i, c in enumerate(ordered):
                if c.status != "inside":
                    self.grid.item(i, 1).setForeground(QColor("#ffbc67"))
                if c.reason:
                    self.grid.item(i, 1).setToolTip(tr(c.reason))
                for j in range(2, self.grid.columnCount()):
                    self.grid.item(i, j).setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.grid.setCurrentCell(self.positions[self.selected_index], 0)
        self.highlight()

    def draw(self):
        if not self.checks:
            return
        field, title, hint = _METRICS[self.quantity.currentIndex()]
        self.hint.setText(hint)
        self.graph.setLabel("left", title)
        valid = [c for c in self.checks if c.score is not None]
        self.graph.setVisible(bool(valid))
        if not valid:
            self.hint.setText("Для каждой строки указана причина, по которой проверка без неё невозможна.")
            return
        symbols = []
        for c in valid:
            inside = c.status == "inside"
            symbols.append(dict(pos=(c.index+1, getattr(c, field)), data=c.index,
                                symbol="o" if inside else "t1", brush="#56e0c3" if inside else "#ffbc67"))
        self.dots.setData(symbols)
        self.bars.hide()
        if field == "error_ev":
            self.bars.setData(x=np.array([c.index+1 for c in valid]), y=np.array([c.error_ev for c in valid]),
                              height=np.array([2*c.sigma_ev for c in valid]), beam=.18)
            self.bars.show()
        self.highlight()
        self.graph.enableAutoRange()
        self.graph.setXRange(.5, len(self.checks)+.5, padding=.02)

    def pick(self, plot, points):
        if points:
            self.grid.setCurrentCell(self.positions[points[0].data()], 0)

    def highlight(self):
        row = self.grid.currentRow()
        if row < 0:
            return
        self.selected_index = int(self.grid.item(row, 0).text()) - 1
        c = self.checks[self.selected_index]
        self.go.setEnabled(True)
        p = self.calibration.points[c.index]
        text = tr("Строка {0} · измерено {1} эВ").format(c.index+1, f"{p.measured_ev:.10g}")
        if c.error_ev is None:
            self.marker.clear()
            text += "   ·   " + tr(c.reason)
        else:
            field = _METRICS[self.quantity.currentIndex()][0]
            self.marker.setData([c.index+1], [getattr(c, field)])
            text += "   ·   " + tr("прогноз {0} эВ   ·   наибольшее изменение поправки в строке {1}").format(
                f"{p.reference_ev - c.error_ev:.10g}", c.affected_index+1)
        self.detail.setText(text)

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт проверки эталона", "reference-check.csv", "CSV (*.csv)")
        if path:
            try:
                atomic_csv(Path(path), audit_rows(self.calibration, self.checks))
                self.status.setText(tr("Сохранено · {0}").format(Path(path).name))
            except OSError as exc:
                self.status.setText(str(exc))
