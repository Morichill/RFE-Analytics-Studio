from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QAbstractTableModel, QDate, QModelIndex, Qt
from PySide6.QtWidgets import QDateEdit, QHBoxLayout, QLabel, QTableView, QVBoxLayout

from .lab_history import CHECK_LABELS, export_check_history
from .localization import tr
from .localized_widgets import QCheckBox, QComboBox, QDialog, QFileDialog, QInputDialog, QMessageBox, PlotWidget
from .widgets import button


class CheckHistoryModel(QAbstractTableModel):
    headers = ("Начало прогона", "Прогон", "Образец", "Шаблон анализа", "Статус", "RMSE", "Макс. |Δ|",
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
        cells = (row.started.isoformat(sep=" ", timespec="seconds"), title, row.run.sample, row.template_caption,
                 tr(CHECK_LABELS[row.status]), *("" if number is None else f"{number:.8g}" for number in numbers),
                 row.detail)
        return cells[column]


class CheckHistoryDialog(QDialog):
    def __init__(self, rows, parent):
        super().__init__(parent)
        self.setWindowTitle("Сводка проверок по шаблонам")
        self.resize(1060, 680)
        self.rows = rows
        self.target_run = None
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
        self.samples = QComboBox()
        self.samples.setAccessibleName(tr("Образец"))
        self.samples.addItem("Все образцы", None)
        for sample in sorted({row.run.sample.strip() for row in rows}, key=str.casefold):
            self.samples.addItem(sample or "Без образца", sample)
        filters.addWidget(self.samples, 1)
        self.only_outside = QCheckBox("Только вне допуска")
        filters.addWidget(self.only_outside)
        dates = QHBoxLayout()
        layout.addLayout(dates)
        self.period = QCheckBox("За период")
        dates.addWidget(self.period)
        first = rows[0].started.date() if rows else QDate.currentDate().toPython()
        last = rows[-1].started.date() if rows else first
        self.since = QDateEdit(QDate(first.year, first.month, first.day))
        self.until = QDateEdit(QDate(last.year, last.month, last.day))
        for caption, accessible, field in (("С даты", "Дата начала периода", self.since),
                                            ("По дату", "Дата окончания периода", self.until)):
            field.setAccessibleName(tr(accessible))
            field.setCalendarPopup(True)
            field.setDisplayFormat("yyyy-MM-dd")
            field.setEnabled(False)
            dates.addWidget(QLabel(tr(caption)))
            dates.addWidget(field)
        dates.addStretch()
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
        self.table.setColumnWidth(2, 125)
        self.table.setColumnWidth(3, 195)
        self.table.setColumnWidth(4, 150)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table, 2)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.addStretch()
        self.open_button = button("Открыть прогон")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(lambda: self.open_row(self.table.currentIndex()))
        actions.addWidget(self.open_button)
        self.export_button = button("Экспорт сводки в CSV…")
        self.export_button.clicked.connect(self.export)
        actions.addWidget(self.export_button)
        close = button("Закрыть")
        close.clicked.connect(self.accept)
        actions.addWidget(close)
        self.templates.currentIndexChanged.connect(self.refresh)
        self.samples.currentIndexChanged.connect(self.refresh)
        self.only_outside.toggled.connect(self.refresh)
        self.period.toggled.connect(self.toggle_period)
        self.since.dateChanged.connect(self.refresh)
        self.until.dateChanged.connect(self.refresh)
        self.table.activated.connect(self.open_row)
        self.table.selectionModel().currentChanged.connect(lambda index, _: self.open_button.setEnabled(index.isValid()))
        self.rmse_curve.sigPointsClicked.connect(self.open_point)
        self.max_curve.sigPointsClicked.connect(self.open_point)
        self.refresh()

    def toggle_period(self, enabled):
        self.since.setEnabled(enabled)
        self.until.setEnabled(enabled)
        self.refresh()

    def refresh(self):
        digest = self.templates.currentData()
        sample = self.samples.currentData()
        since, until = self.since.date().toPython(), self.until.date().toPython()
        use_period = self.period.isChecked()
        invalid_period = use_period and since > until
        filtered = tuple(row for row in self.rows
                         if (digest is None or row.digest == digest)
                         and (sample is None or row.run.sample.strip() == sample)
                         and (not use_period or since <= row.started.date() <= until))
        outside = sum(row.status == "out_of_tolerance" for row in filtered)
        if self.only_outside.isChecked():
            filtered = tuple(row for row in filtered if row.status == "out_of_tolerance")
        self.model.replace(filtered)
        self.open_button.setEnabled(False)
        self.export_button.setEnabled(bool(filtered))
        message = (tr("Дата начала позже даты окончания") if invalid_period else
                   tr("Показано проверок: {0} · вне допуска: {1}").format(len(filtered), outside))
        self.summary.setText(message)
        revisions = {row.digest for row in filtered if row.digest}
        show_trends = len(revisions) == 1 and any(row.rmse is not None for row in filtered)
        self.plot.setVisible(show_trends)
        if not show_trends:
            self.rmse_curve.clear()
            self.max_curve.clear()
            message = ("Выберите шаблон для графика динамики" if len(revisions) > 1
                       else "В выбранных проверках нет данных для графика")
            self.chart_note.setText(tr(message))
            self.chart_note.show()
            return
        self.chart_note.hide()
        samples = [row for row in filtered if row.digest in revisions]
        x = [row.started.timestamp() for row in samples]
        paths = [row.run.directory for row in samples]
        for curve, field in ((self.rmse_curve, "rmse"), (self.max_curve, "max_abs")):
            y = [getattr(row, field) for row in samples]
            curve.setData(x, [value if value is not None else float("nan") for value in y],
                          data=paths, symbol="o", symbolSize=6 if len(samples) <= 150 else 4)
        self.plot.enableAutoRange()

    def open_row(self, index):
        if index.isValid():
            self.target_run = self.model.rows[index.row()].run.directory
            self.accept()

    def open_point(self, _curve, points, _event):
        paths = tuple(dict.fromkeys(point.data() for point in points))
        if not paths:
            return
        if len(paths) == 1:
            self.target_run = paths[0]
        else:
            labels = {f"{index} · {path.name}": path for index, path in enumerate(paths, 1)}
            choice, accepted = QInputDialog.getItem(self, "Открыть прогон", "Прогоны в выбранной точке",
                                                   list(labels), editable=False)
            if not accepted:
                return
            self.target_run = labels[choice]
        self.accept()

    def export(self):
        target, _ = QFileDialog.getSaveFileName(self, "Экспорт сводки в CSV", "analysis-check-history.csv", "CSV (*.csv)")
        if target:
            try:
                export_check_history(Path(target), self.model.rows, self.rows)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, self.windowTitle(), tr(str(error)))
