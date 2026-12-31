"""Linked scan, residual plot and sortable point table for joint refinement."""
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QHeaderView, QTableView, QVBoxLayout

from .diffraction_dialog import action, field
from .file_io import atomic_csv
from .localization import tr
from .localized_widgets import PlotWidget, QCheckBox, QComboBox, QDialog, QFileDialog, QMessageBox
from .residual_diagnostics import residual_rows, residual_scans
from .widgets import label


_AMBER = "#ffbd73"
_WEIGHTED = "Взвешенная невязка"
_RAW = "Измерено − расчёт"
_TIME = "Время, мин"
_CORRECTED = "С поправкой, мин"


class ResidualModel(QAbstractTableModel):
    """Sort numeric values without creating a Qt object for each measured point."""
    headers = ("№", "2θ, °", "I измер.", "I расч.", "ΔI", "Взвеш.", "|z|", "t, мин", "t + Δt, мин")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = np.array([], dtype=int)
        self.sort_column = 6
        self.descending = True

    def refresh(self, scan, threshold, only_flagged):
        self.beginResetModel()
        self.flagged = scan.summary.flagged(threshold)
        self.headers = ("№", scan.angle_name, *self.headers[2:])
        points = np.arange(1, len(scan.angle) + 1)
        self.columns = (points, scan.angle, scan.observed, scan.calculated, scan.observed - scan.calculated,
                        scan.weighted, scan.summary.distance, scan.times, scan.corrected)
        self.scale = scan.summary.robust_scale
        self.rows = np.flatnonzero(self.flagged) if only_flagged else points - 1
        self.rows = self.rows[self._permutation()]
        self.endResetModel()

    def _permutation(self):
        values = self.columns[self.sort_column]
        if values is None:
            return np.arange(len(self.rows))
        values = values[self.rows]
        return np.argsort(-values if self.descending else values, kind="stable")

    def sort(self, column, order):
        if column < 0:
            return
        self.sort_column = column
        self.descending = order == Qt.SortOrder.DescendingOrder
        if not len(self.rows):
            return
        self.layoutAboutToBeChanged.emit()
        before = self.persistentIndexList()
        permutation = self._permutation()
        self.rows = self.rows[permutation]
        inverse = np.empty_like(permutation)
        inverse[permutation] = np.arange(len(permutation))
        self.changePersistentIndexList(before, [self.index(int(inverse[i.row()]), i.column()) for i in before])
        self.layoutChanged.emit()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return tr(self.headers[section])
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        point, column = self.rows[index.row()], index.column()
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.ForegroundRole and self.flagged[point] and column in (0, 6):
            return QColor(_AMBER)
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return None
        if column == 0:
            return ("!  " if self.flagged[point] else "") + str(point + 1)
        if self.columns[column] is None or (column == 6 and not self.scale):
            return "—"
        value = self.columns[column][point]
        if column == 6:
            value /= self.scale
        return f"{value:.8g}" if role == Qt.ItemDataRole.DisplayRole else str(value)


class ResidualDialog(QDialog):
    def __init__(self, parent, fit):
        super().__init__(parent)
        self.scans = residual_scans(fit)
        self.setWindowTitle("Невязки по сканам")
        self.resize(1040, 695)
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        self.selector = QComboBox()
        self.selector.setAccessibleName("Скан для анализа невязок")
        self.selector.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.selector.setMinimumContentsLength(12)
        self.selector.addItems([s.title for s in self.scans])
        self.quantity = QComboBox()
        self.quantity.setAccessibleName("Невязка на графике")
        self.quantity.addItems((_WEIGHTED, _RAW))
        self.axis = QComboBox()
        self.axis.setAccessibleName("Координата по горизонтали")
        self.axis.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        top.addWidget(self.selector, 1)
        top.addWidget(self.quantity)
        top.addWidget(self.axis)
        root.addLayout(top)
        self.metrics = label("", "sectionTitle")
        self.metrics.setWordWrap(True)
        self.metrics.setToolTip("Среднее, RMS, автокорреляция с шагом в одну точку и самая длинная серия одного "
                                "знака рассчитаны по всем взвешенным невязкам скана в порядке углов.")
        root.addWidget(self.metrics)
        self.graph = PlotWidget(background="#101d2b")
        self.graph.setMinimumHeight(155)
        self.graph.setAccessibleName(tr("Невязки выбранного скана"))
        self.graph.showGrid(x=True, y=True, alpha=.16)
        self.graph.addLine(y=0, pen=pg.mkPen("#8fabc2"))
        self.bands = [self.graph.addLine(y=0, pen=pg.mkPen(_AMBER, style=Qt.PenStyle.DashLine))
                      for _ in range(2)]
        self.run_region = pg.LinearRegionItem(movable=False, brush=pg.mkBrush(102, 160, 254, 44),
                                              pen=pg.mkPen("#86aff1"))
        self.run_region.setZValue(-5)
        self.graph.addItem(self.run_region, ignoreBounds=True)
        self.run_region.hide()
        self.angular = self.graph.plot(pen=pg.mkPen("#65dec0", width=1.3))
        self.samples = self.graph.plot(pen=None, symbol="o", symbolSize=5,
                                       symbolPen=None, symbolBrush="#65dec0")
        self.alerts = self.graph.plot(pen=None, symbol="t", symbolSize=10,
                                      symbolPen="#101d2b", symbolBrush=_AMBER)
        self.marker = self.graph.plot(pen=None, symbol="o", symbolSize=15,
                                      symbolPen=pg.mkPen("#ffffff", width=2), symbolBrush=None)
        root.addWidget(self.graph, 4)
        self.detail = label("")
        self.detail.setWordWrap(True)
        root.addWidget(self.detail)
        filters = QHBoxLayout()
        self.threshold = field(filters, "Порог |z|", .1, 100., 3.5, 1)
        self.threshold.setSingleStep(.1)
        self.only = QCheckBox("Только отмеченные")
        filters.addWidget(self.only)
        self.count = label("", "mode")
        filters.addWidget(self.count)
        filters.addStretch()
        self.jump = action(filters, "Перейти к серии", self.jump_to_run)
        self.jump.setToolTip("Перейти к первой точке самой длинной серии невязок одного знака.")
        root.addLayout(filters)
        self.grid = QTableView()
        self.grid.setAccessibleName(tr("Точки уточнения и отклонения"))
        self.grid.setStyleSheet("QTableView {background:#101721; alternate-background-color:#172230;"
                                " gridline-color:#2a3a50; selection-background-color:#264852; border:0;}")
        self.model = ResidualModel(self.grid)
        self.grid.setModel(self.model)
        self.grid.verticalHeader().hide()
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.grid.horizontalHeader().setMinimumSectionSize(96)
        self.grid.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.grid.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.grid.setAlternatingRowColors(True)
        self.grid.sortByColumn(6, Qt.SortOrder.DescendingOrder)
        self.grid.setSortingEnabled(True)
        self.grid.setMinimumHeight(130)
        root.addWidget(self.grid, 3)
        self.hint = label("", "secondary")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)
        footer = QHBoxLayout()
        self.status = label("", "secondary")
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.export = action(footer, "CSV всех сканов…", self.export_csv)
        action(footer, "Закрыть", self.accept)
        root.addLayout(footer)
        self.selector.currentIndexChanged.connect(self.change_scan)
        self.threshold.valueChanged.connect(self.refresh)
        self.only.toggled.connect(self.refresh)
        self.quantity.currentIndexChanged.connect(self.plot)
        self.axis.currentIndexChanged.connect(self.plot)
        self.grid.selectionModel().currentRowChanged.connect(self.highlight)
        self.graph.scene().sigMouseClicked.connect(self.pick)
        self.change_scan()

    def change_scan(self):
        self.scan = scan = self.scans[self.selector.currentIndex()]
        self.selector.setToolTip(scan.title)
        with QSignalBlocker(self.axis):
            previous = self.axis.currentIndex()
            self.axis.clear()
            self.axis.addItem(scan.angle_name)
            if scan.time_source == "point":
                self.axis.addItem(_TIME)
                if scan.corrected is not None:
                    self.axis.addItem(_CORRECTED)
            if 0 <= previous < self.axis.count():
                self.axis.setCurrentIndex(previous)
        s = scan.summary
        lag = f"{s.lag_one:+.3g}" if s.lag_one is not None else "—"
        self.metrics.setText(tr("С весами    RMS  {0}    ·    Среднее  {1}    ·    r₁  {2}    ·    "
                                "Серия одного знака  {3}").format(f"{s.rms:.4g}", f"{s.bias:+.4g}", lag, s.longest_run))
        self.jump.setEnabled(s.run_start is not None)
        self.threshold.setEnabled(bool(s.robust_scale))
        self.hint.setText("Метки показывают отклонения взвешенной невязки от медианы в единицах 1,483 × MAD. "
                          "Проверьте их на исходной кривой. Точки остаются в уточнении."
                          if s.robust_scale else
                          "MAD равна нулю. Значения |z| недоступны. Отмечены все отличия от медианы без порога.")
        self.refresh(new_scan=True)

    def current_point(self):
        index = self.grid.currentIndex()
        return self.model.rows[index.row()] if index.isValid() else None

    def refresh(self, *_, new_scan=False):
        point = None if new_scan else self.current_point()
        self.status.setText("Выберите точку на графике или в таблице.")
        self.model.refresh(self.scan, self.threshold.value(), self.only.isChecked())
        self.grid.setColumnHidden(7, self.scan.times is None)
        self.grid.setColumnHidden(8, self.scan.corrected is None)
        if self.grid.isColumnHidden(self.model.sort_column):
            self.grid.sortByColumn(6, Qt.SortOrder.DescendingOrder)
        self.count.setText(tr("Отмечено {0} из {1}").format(self.model.flagged.sum(), len(self.scan.angle)))
        if new_scan:
            self.plot()
        else:
            self.update_flags()
        if self.model.rowCount():
            self.select_point(point)

    def plot(self):
        scan = self.scan
        self.x = (scan.angle, scan.times, scan.corrected)[self.axis.currentIndex()]
        weighted = self.quantity.currentIndex() == 0
        self.y = scan.weighted if weighted else self.model.columns[4]
        self.graph.setLabel("bottom", self.axis.currentText())
        self.graph.setLabel("left", self.quantity.currentText())
        # Do not draw a line through pauses or imply measurements in those intervals.
        self.curve = self.samples if self.axis.currentIndex() else self.angular
        self.angular.setVisible(self.curve is self.angular)
        self.samples.setVisible(self.curve is self.samples)
        self.curve.setData(self.x, self.y)
        self.update_flags()
        self.graph.autoRange(items=[self.curve], padding=.08)

    def update_flags(self):
        # Changing a threshold should keep the user's zoom and the underlying point cloud.
        summary = self.scan.summary
        self.alerts.setData(self.x[self.model.flagged], self.y[self.model.flagged])
        for line, sign in zip(self.bands, (-1, 1)):
            line.setValue(summary.median + sign * self.threshold.value() * summary.robust_scale)
            line.setVisible(self.quantity.currentIndex() == 0 and bool(summary.robust_scale))
        self.highlight()

    def highlight(self):
        i = self.current_point()
        self.run_region.hide()
        if i is None:
            self.marker.setData([], [])
            self.detail.setText("Нет отмеченных точек. Снимите фильтр, чтобы увидеть всю таблицу.")
            return
        self.marker.setData([self.x[i]], [self.y[i]])
        (left, right), (low, high) = self.graph.viewRange()
        dx = 0 if left <= self.x[i] <= right else self.x[i] - (left + right) / 2
        dy = 0 if low <= self.y[i] <= high else self.y[i] - (low + high) / 2
        if dx or dy:
            self.graph.plotItem.vb.translateBy(x=dx, y=dy)
        s = self.scan
        start, length = s.summary.run_start, s.summary.longest_run
        if length > 1 and start <= i < start + length:
            self.run_region.setRegion(sorted((self.x[start], self.x[start + length - 1])))
            self.run_region.show()
        text = f"#{i+1}     {s.angle_name}  {s.angle[i]:.8g}     ΔI  {s.observed[i]-s.calculated[i]:+.6g}"
        text += "     " + tr("С весами") + f"  {s.weighted[i]:+.6g}"
        if s.times is not None:
            text += "     " + (tr("Время скана") if s.time_source == "scan" else "t") + f"  {s.times[i]:.8g}"
            if s.corrected is not None:
                text += f" → {s.corrected[i]:.8g}"
            text += " " + tr("мин")
        self.detail.setText(text)

    def select_point(self, point):
        rows = np.flatnonzero(self.model.rows == point) if point is not None else ()
        row = int(rows[0]) if len(rows) else 0
        self.grid.setCurrentIndex(self.model.index(row, 0))

    def jump_to_run(self):
        self.only.setChecked(False)
        self.grid.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.select_point(self.scan.summary.run_start)
        self.grid.scrollTo(self.grid.currentIndex(), QTableView.ScrollHint.PositionAtTop)

    def pick(self, event):
        view = self.graph.plotItem.vb
        if event.button() != Qt.MouseButton.LeftButton or not view.sceneBoundingRect().contains(event.scenePos()):
            return
        pos = view.mapSceneToView(event.scenePos())
        dx, dy = view.viewPixelSize()
        if not dx or not dy:
            return
        i = int(np.argmin(np.hypot((self.x - pos.x()) / dx, (self.y - pos.y()) / dy)))
        if not self.model.flagged[i]:
            self.only.setChecked(False)
        self.select_point(i)

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт невязок", "residuals.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            atomic_csv(Path(path), residual_rows(self.scans, self.threshold.value()))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
            return
        self.status.setText(tr("Все точки сохранены в {0}").format(Path(path).name))
