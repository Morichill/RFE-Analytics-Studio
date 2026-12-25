from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QTableView, QVBoxLayout

from .lab_history import CHECK_LABELS, export_check_history
from .localization import tr
from .localized_widgets import QCheckBox, QComboBox, QDialog, QFileDialog, QMessageBox, PlotWidget
from .widgets import button


class CheckHistoryModel(QAbstractTableModel):
    headers = ("Начало прогона", "Прогон", "Шаблон анализа", "Статус", "RMSE", "Макс. |Δ|",
               "Допуск RMSE", "Допуск макс. |Δ|", "Описание")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = ()

    def replace(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return tr(self.headers[section])
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return None
        row = self.rows[index.row()]
        column = index.column()
        if role == Qt.ItemDataRole.ToolTipRole and column == 1:
            return str(row.run.directory)
        numbers = (row.rmse, row.max_abs, row.rmse_limit, row.max_abs_limit)
        title = f"{tr('Демо')} · {row.run.title}" if row.run.demo else row.run.title
        cells = (row.started.isoformat(sep=" ", timespec="seconds"), title, row.template_caption,
                 tr(CHECK_LABELS[row.status]), *("" if number is None else f"{number:.8g}" for number in numbers),
                 row.detail)
        return cells[column]


class CheckHistoryDialog(QDialog):
    def __init__(self, rows, parent):
        super().__init__(parent)
        self.setWindowTitle("Сводка проверок по шаблонам")
        self.resize(1060, 680)
        self.rows = rows
        layout = QVBoxLayout(self)
        filters = QHBoxLayout()
        layout.addLayout(filters)
        self.templates = QComboBox()
        self.templates.setAccessibleName(tr("Шаблон анализа"))
        self.templates.addItem("Все шаблоны", None)
        revisions = {row.digest: row.template_caption for row in rows if row.digest}
        for digest, caption in sorted(revisions.items(), key=lambda item: item[1].casefold()):
            self.templates.addItem(caption, digest)
        filters.addWidget(self.templates, 1)
        self.only_outside = QCheckBox("Только вне допуска")
        filters.addWidget(self.only_outside)
        self.summary = QLabel()
        layout.addWidget(self.summary)
        self.chart_note = QLabel()
        self.chart_note.setWordWrap(True)
        layout.addWidget(self.chart_note)
        self.plot = PlotWidget(background="#101721", axisItems={"bottom": pg.DateAxisItem(orientation="bottom")})
        self.plot.setLabel("left", tr("Отклонение"))
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.plot.addLegend(offset=(12, 12))
        self.rmse_curve = self.plot.plot(name="RMSE", pen="#6ce2c0", symbolBrush="#6ce2c0", connect="finite")
        self.max_curve = self.plot.plot(name=tr("Макс. |Δ|"), pen="#ffbd73", symbolBrush="#ffbd73", connect="finite")
        layout.addWidget(self.plot, 3)
        self.model = CheckHistoryModel(self)
        self.table = QTableView()
        self.table.setAccessibleName(tr("Сводка проверок по шаблонам"))
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setColumnWidth(0, 195)
        self.table.setColumnWidth(1, 200)
        self.table.setColumnWidth(2, 195)
        self.table.setColumnWidth(3, 150)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table, 2)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.addStretch()
        self.export_button = button("Экспорт сводки в CSV…")
        self.export_button.clicked.connect(self.export)
        actions.addWidget(self.export_button)
        close = button("Закрыть")
        close.clicked.connect(self.accept)
        actions.addWidget(close)
        self.templates.currentIndexChanged.connect(self.refresh)
        self.only_outside.toggled.connect(self.refresh)
        self.refresh()

    def refresh(self):
        digest = self.templates.currentData()
        filtered = tuple(row for row in self.rows if digest is None or row.digest == digest)
        outside = sum(row.status == "out_of_tolerance" for row in filtered)
        if self.only_outside.isChecked():
            filtered = tuple(row for row in filtered if row.status == "out_of_tolerance")
        self.model.replace(filtered)
        self.export_button.setEnabled(bool(filtered))
        self.summary.setText(tr("Показано проверок: {0} · вне допуска: {1}").format(len(filtered), outside))
        revisions = {row.digest for row in filtered if row.digest}
        show_trends = len(revisions) == 1 and any(row.rmse is not None for row in filtered)
        self.plot.setVisible(show_trends)
        if not show_trends:
            message = ("Выберите шаблон для графика динамики" if len(revisions) > 1
                       else "В выбранных проверках нет данных для графика")
            self.chart_note.setText(tr(message))
            self.chart_note.show()
            return
        self.chart_note.hide()
        samples = [row for row in filtered if row.digest in revisions]
        x = [row.started.timestamp() for row in samples]
        for curve, field in ((self.rmse_curve, "rmse"), (self.max_curve, "max_abs")):
            y = [getattr(row, field) for row in samples]
            curve.setData(x, [value if value is not None else float("nan") for value in y],
                          symbol="o" if len(samples) <= 150 else None, symbolSize=6)
        self.plot.enableAutoRange()

    def export(self):
        target, _ = QFileDialog.getSaveFileName(self, "Экспорт сводки в CSV", "analysis-check-history.csv", "CSV (*.csv)")
        if target:
            try:
                export_check_history(Path(target), self.model.rows, self.rows)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, self.windowTitle(), tr(str(error)))
