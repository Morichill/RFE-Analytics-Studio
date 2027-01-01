"""Interactive profile of the frozen weighted objective in a structure fit."""
from collections import deque
from pathlib import Path
from threading import Event

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from .diffraction_dialog import CalculationDialog, action, field, fill, table
from .file_io import atomic_csv
from .fit_profile import ProfileCache, profile_rows
from .localization import tr
from .localized_widgets import PlotWidget, QCheckBox, QComboBox, QFileDialog
from .widgets import label


def _number(x, digits=12):
    return "—" if x is None else f"{x:.{digits}g}"


def _interval_text(region):
    def endpoint(value, source, arrow):
        if source == "crossing":
            return _number(value)
        return ("? " if source == "gap" else arrow) + _number(value)
    return endpoint(region.low, region.left, "≤ ") + " … " + endpoint(region.high, region.right, "≥ ")


class ProfileDialog(CalculationDialog):
    def __init__(self, parent, report, cache=None):
        super().__init__(parent)
        self.setWindowTitle("Устойчивость уточнения · профиль Δχ²")
        self.resize(965, 760)
        self.problem = report.profile_problem
        self.names = [f"{parent.identify(e.variable)} · {parent.parameter_name(e.variable)}"
                      for e in report.estimates]
        self.cache = cache if cache and cache.owner is self.problem else None
        self.view = None
        self.start_values = ()
        self.pending_close = False
        self.stop = Event()
        self.updates = deque(maxlen=1)
        self.drawn = None

        root = QVBoxLayout(self)
        self.panel = QWidget()
        controls = QVBoxLayout(self.panel)
        controls.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.panel)
        top = QHBoxLayout()
        top.addWidget(label("Параметр"))
        self.variable = QComboBox()
        self.variable.setAccessibleName("Параметр профиля")
        self.variable.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.variable.setMinimumContentsLength(20)
        self.variable.addItems(self.names)
        top.addWidget(self.variable, 1)
        self.center = label("")
        top.addWidget(self.center)
        self.refit = QCheckBox("Подбирать остальные параметры")
        self.refit.setToolTip("На каждом шаге заново уточнять остальные выбранные параметры. Это займёт больше времени.")
        self.refit.setEnabled(len(self.names) > 1)
        self.refit.setChecked(len(self.names) > 1)
        top.addWidget(self.refit)
        controls.addLayout(top)
        row = QHBoxLayout()
        self.low = field(row, "От", -1e9, 1e9, 0, 9)
        self.high = field(row, "До", -1e9, 1e9, 0, 9)
        self.count = field(row, "Точек", 3, 101, 9, 0)
        self.count.setSingleStep(2)
        self.optimal = action(row, "Около минимума", self.suggest)
        self.full = action(row, "Весь диапазон", self.full_range)
        self.run_button = action(row, "Рассчитать", self.run, "primary")
        controls.addLayout(row)
        self.note = label("Веса, калибровка и ковариация времени сохранены. Фон и масштаб подбираются всегда. "
                          "Порог показывает изменение взвешенной суммы квадратов и не заменяет общую 1σ.", "secondary")
        self.note.setWordWrap(True)
        root.addWidget(self.note)

        tools = QHBoxLayout()
        self.level = field(tools, "Порог Δχ²", .000001, 1e9, 1., 6)
        self.level.setSingleStep(.25)
        for value in (1., 3.841459, 6.634897):
            action(tools, f"{value:g}" if value == 1 else f"{value:.2f}", lambda checked=False, v=value: self.level.setValue(v))
        tools.addStretch()
        self.show_fixed = QCheckBox("Сравнить с фиксацией")
        self.show_fixed.setChecked(True)
        tools.addWidget(self.show_fixed)
        self.zoom = QCheckBox("Область порога")
        self.zoom.setToolTip("Ограничить вертикальную шкалу вблизи порога. Таблица сохраняет все значения.")
        tools.addWidget(self.zoom)
        root.addLayout(tools)
        self.graph = PlotWidget(background="#101d2b")
        self.graph.setMinimumHeight(155)
        self.graph.setAccessibleName(tr("Изменение χ² по значениям параметра"))
        self.graph.setLabel("left", "Δχ²")
        self.graph.showGrid(x=True, y=True, alpha=.2)
        self.graph.addLegend(offset=(-8, 8), brush=pg.mkBrush(16, 29, 43, 210))
        self.curve = self.graph.plot(pen=pg.mkPen("#4bdccb", width=2), symbol="o", symbolSize=8,
                                     symbolBrush="#4bdccb", symbolPen="#162536", antialias=True, name=tr("По сетке"))
        self.fixed = self.graph.plot(pen=pg.mkPen("#ffb85e", width=1.6, style=Qt.PenStyle.DashLine),
                                     antialias=True, name=tr("Остальные фиксированы"))
        self.cut = pg.InfiniteLine(angle=0, pen=pg.mkPen("#c4a4ff", width=1.5, style=Qt.PenStyle.DashLine))
        self.graph.addItem(self.cut)
        self.marker = self.graph.plot(pen=None, symbol="o", symbolBrush=None, symbolSize=14,
                                      symbolPen=pg.mkPen("#ffffff", width=2))
        self.curve.sigPointsClicked.connect(self.pick)
        root.addWidget(self.graph, 4)
        self.summary = label("")
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)
        self.grid = table(("Значение", "Δχ²", "Δχ² с фиксацией", "Порог", "Комментарий"))
        self.grid.setAccessibleName("Результаты по точкам профиля")
        self.grid.setMinimumHeight(118)
        self.grid.currentCellChanged.connect(self.highlight)
        root.addWidget(self.grid, 3)
        self.details = label("", "secondary")
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.details)
        footer = QHBoxLayout()
        self.status = label("")
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.halt = action(footer, "Остановить", self.request_stop)
        self.halt.hide()
        self.save = action(footer, "Экспорт CSV…", self.export)
        self.use = action(footer, "Взять за старт", self.use_start)
        self.use.setToolTip("Перенести значения выбранной строки в редактор. Для изменения структуры потребуется новое уточнение.")
        action(footer, "Закрыть", self.reject)
        root.addLayout(footer)
        self.variable.setCurrentIndex(self.cache.index if self.cache else len(self.names) - 1 if report.clock else 0)
        self.variable.currentIndexChanged.connect(self.suggest)
        self.level.valueChanged.connect(self.redraw)
        self.show_fixed.toggled.connect(self.redraw)
        self.zoom.toggled.connect(self.redraw)
        self.timer.timeout.connect(self.poll)
        self.suggest()
        if self.cache:
            result = self.cache.result
            self.set_range(result.points[0].value, result.points[-1].value)
            self.count.setValue(len(result.points))
            self.refit.setChecked(result.refit)
            self.present(result)
        for box in (self.low, self.high, self.count):
            box.valueChanged.connect(self.invalidate)
        self.refit.toggled.connect(self.invalidate)

    def set_range(self, low, high):
        for box, value in ((self.low, low), (self.high, high)):
            with QSignalBlocker(box):
                box.setSingleStep(max((high-low)/20, 1e-9))
                box.setValue(value)

    def suggest(self):
        i = self.variable.currentIndex()
        self.center.setText(tr("Результат {0}").format(_number(self.problem.values[i])))
        self.graph.setLabel("bottom", self.names[i])
        self.set_range(*self.problem.suggested_range(i, refit=self.refit.isChecked()))
        self.invalidate()

    def full_range(self):
        v = self.problem.space.variables[self.variable.currentIndex()]
        self.set_range(v.lower, v.upper)
        self.invalidate()

    def invalidate(self):
        self.view = None
        self.drawn = None
        self.grid.setRowCount(0)
        for line in (self.marker, self.curve, self.fixed):
            line.clear()
        self.show_fixed.setEnabled(self.refit.isChecked())
        self.cut.hide()
        self.save.setEnabled(False)
        self.use.setEnabled(False)
        self.details.clear()
        self.details.setToolTip("")
        self.summary.setText("В сетку входит точное значение из подгонки. Измените диапазон или нажмите «Рассчитать».")
        self.status.setText("Подбор в каждой точке может занять несколько минут." if self.refit.isChecked()
                            else "Меняется только выбранный параметр. Фон и масштаб пересчитываются.")
        self.run_button.setText("Рассчитать")

    def run(self):
        index = self.variable.currentIndex()
        var = self.problem.space.variables[index]
        # Keep the exact bounds when the displayed value was rounded.
        center = self.problem.values[index]
        low, high = self.low.value(), self.high.value()
        if abs(low-center) <= 5.1e-10:
            low = center
        if abs(high-center) <= 5.1e-10:
            high = center
        if abs(low-var.lower) <= 5.1e-10:
            low = var.lower
        if abs(high-var.upper) <= 5.1e-10:
            high = var.upper
        count, refit = self.count.value(), self.refit.isChecked()
        try:
            self.problem.grid(index, low, high, count)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.invalidate()
        self.updates.clear()
        self.stop.clear()
        self.halt.show()
        self.halt.setEnabled(True)
        self.start("Расчёт профиля…",
                   lambda: self.problem.calculate(index, low, high, count, refit=refit, cancel=self.stop,
                                                  previous=self.cache, progress=self.updates.append),
                   self.present)

    def poll(self):
        if not self.timer.isActive() or not self.updates or self.stop.is_set():
            return
        result = self.updates.pop()
        n = sum(p.objective is not None or bool(p.error) for p in result.points)
        self.status.setText(tr("Точек {0} из {1} · расчётов {2}").format(n, len(result.points), result.calls))
        if self.drawn != n:
            self.drawn = n
            self.view = result
            self.redraw()

    def request_stop(self):
        self.stop.set()
        self.halt.setEnabled(False)
        self.status.setText("Остановка расчёта профиля…")

    def reject(self):
        if self.timer.isActive():
            self.pending_close = True
            self.request_stop()
        else:
            super().reject()

    def complete(self):
        super().complete()
        if not self.timer.isActive():
            self.halt.hide()
            if self.pending_close:
                super().reject()

    def present(self, result):
        self.view = result
        self.cache = ProfileCache(self.problem, result)
        self.save.setEnabled(True)
        self.redraw()
        if result.stopped:
            self.run_button.setText("Продолжить")
            self.status.setText("Остановлено. Завершённые точки сохранены.")
        elif result.improved:
            self.status.setText("Найдено меньшее χ². Выберите строку и повторите подгонку из неё.")
        elif any(p.error for p in result.points):
            self.status.setText("Не все точки рассчитаны. Проверьте причины в таблице.")
        else:
            self.status.setText(tr("Расчётов модели {0}. Порог можно менять без пересчёта.").format(result.calls))

    def redraw(self):
        result = self.view
        if result is None:
            return
        current = self.grid.currentRow()
        threshold = self.level.value()
        curve = []
        fixed = []
        rows = []
        center = self.problem.values[result.index]
        for p in result.points:
            delta = p.objective - result.base if p.objective is not None else None
            section = p.fixed - result.base if p.fixed is not None else None
            curve.append(np.nan if delta is None else delta)
            fixed.append(np.nan if section is None else section)
            message = tr(p.error) if p.error else tr(p.fixed_error) if p.fixed_error else ""
            if p.value == center:
                message = tr("Исходный результат")
            elif delta is None and not message:
                message = tr("Нет расчёта")
            elif result.improved and p is result.best:
                message = tr("Меньшее χ²")
            within = "—" if delta is None else tr("В пределах" if delta <= threshold else "Выше")
            rows.append((_number(p.value, 15), _number(delta, 7), _number(section, 7), within, message))
        x = np.array([p.value for p in result.points])
        self.curve.setData(x, np.array(curve), connect="finite", data=np.arange(len(x)))
        compare = result.refit and self.show_fixed.isChecked()
        self.fixed.setData(x, np.array(fixed), connect="finite")
        self.fixed.setVisible(compare)
        self.cut.setValue(threshold)
        self.cut.show()
        y = np.array(curve + (fixed if compare else []))
        top = threshold * 1.4 if self.zoom.isChecked() else max(threshold, np.nanmax(y))
        self.graph.setRange(xRange=(x[0], x[-1]), yRange=(min(0., np.nanmin(y)), top), padding=.08)
        regions = result.intervals(threshold)
        detail = "   |   ".join(map(_interval_text, regions))
        title = tr("При Δχ² ≤ {0}").format(_number(threshold))
        if result.improved:
            title = tr("Относительно исходного результата при Δχ² ≤ {0}").format(_number(threshold))
        self.summary.setText(f"{title}     {detail}")
        self.summary.setToolTip("Линейная интерполяция. Знаки ≤ и ≥ означают достижение края сетки, ? означает пропуск.")
        with QSignalBlocker(self.grid):
            fill(self.grid, rows)
            self.grid.setColumnHidden(2, not result.refit)
            for i, p in enumerate(result.points):
                self.grid.item(i, 0).setToolTip(repr(p.value))
                if p.fixed_error:
                    self.grid.item(i, 2).setToolTip(tr(p.fixed_error))
                if p.error:
                    self.grid.item(i, 4).setForeground(QColor("#ffba70"))
                if p.objective is not None and p.objective - result.base <= threshold:
                    self.grid.item(i, 3).setForeground(QColor("#56e0c3"))
            if current < 0:
                current = int(np.argmin(np.abs(x - center)))
            self.grid.setCurrentCell(current, 0)
        self.highlight()

    def pick(self, item, points, *_):
        if points:
            self.grid.setCurrentCell(int(points[0].data()), 0)

    def highlight(self, *_):
        i = self.grid.currentRow()
        result = self.view
        if result is None or i < 0:
            return
        point = result.points[i]
        self.marker.clear()
        self.use.setEnabled(bool(point.parameters) and not self.timer.isActive())
        if point.objective is None:
            self.details.setToolTip("")
            self.details.setText(tr(point.error) if point.error else "—")
            return
        self.marker.setData([point.value], [point.objective-result.base])
        detail = "   /   ".join(f"{n} = {_number(v)}" for n, v in zip(self.names, point.parameters))
        self.details.setText(detail if len(detail) < 280 else detail[:277] + "…")
        self.details.setToolTip(detail)

    def use_start(self):
        row = self.grid.currentRow()
        if self.view and row >= 0 and not self.timer.isActive():
            self.start_values = self.view.points[row].parameters
            if self.start_values:
                self.accept()

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, tr("Сохранить профиль Δχ²"), "profile.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            atomic_csv(Path(path), profile_rows(self.problem, self.view, self.level.value()))
            self.status.setText(tr("Профиль сохранён в {0}").format(path))
        except OSError as exc:
            self.status.setText(str(exc))
