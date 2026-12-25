from dataclasses import replace
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QListWidget, QTableWidgetItem, QVBoxLayout

from .lab_analysis import COMPARISON_FIELDS, MAX_BATCH_RUNS, Analysis, CurveDeviation, compare_to_reference, export_batch
from .localization import tr
from .localized_widgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QMessageBox, PlotWidget, QTableWidget,
)
from .widgets import button


class BatchSelectionDialog(QDialog):
    def __init__(self, library, runs, reference, series, cycle, region, parent):
        super().__init__(parent)
        self.setWindowTitle("Пакетный анализ")
        self.resize(690, 480)
        self.library = library
        self.runs = runs
        self.analysis = None
        self.selected_runs = ()
        layout = QVBoxLayout(self)
        description = [series.instrument, tr(series.caption)]
        if cycle is not None:
            description.append(f"{tr('Цикл')} {cycle}")
        if region is not None:
            description.append(f"X: {region[0]:.8g} … {region[1]:.8g}")
        layout.addWidget(QLabel(" · ".join(description)))
        form = QFormLayout()
        self.function = QComboBox()
        for name in sorted(library):
            self.function.addItem(name, name)
        self.inputs = QLineEdit()
        self.inputs.setPlaceholderText("x, y, 15")
        form.addRow("Функции проекта", self.function)
        form.addRow("Источники аргументов", self.inputs)
        layout.addLayout(form)
        self.arguments = QLabel()
        layout.addWidget(self.arguments)
        self.function.currentIndexChanged.connect(self.load_inputs)
        self.load_inputs()
        layout.addWidget(QLabel(tr("Выберите от двух до {0} разных прогонов.").format(MAX_BATCH_RUNS)))
        self.listing = QListWidget()
        self.listing.setAccessibleName(tr("Архивные прогоны"))
        self.listing.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.listing.addItems([run.caption for run in runs])
        self.listing.setCurrentRow(runs.index(reference))
        layout.addWidget(self.listing, 1)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.addStretch()
        start = button("Выполнить анализ")
        start.clicked.connect(self.apply)
        actions.addWidget(start)
        cancel = button("Отмена")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)

    def load_inputs(self):
        preset = self.library[self.function.currentData()]
        self.inputs.setText(preset.inputs)
        self.arguments.setText(f"{preset.function.name}({', '.join(preset.function.arguments)})")

    def apply(self):
        selected = tuple(self.runs[item.row()] for item in sorted(self.listing.selectedIndexes(), key=lambda item: item.row()))
        try:
            if not 2 <= len(selected) <= MAX_BATCH_RUNS:
                raise ValueError(tr("Выберите от двух до {0} разных прогонов.").format(MAX_BATCH_RUNS))
            preset = replace(self.library[self.function.currentData()], inputs=self.inputs.text())
            self.analysis = Analysis.prepare(preset, self.library.values())
        except ValueError as error:
            QMessageBox.warning(self, self.windowTitle(), tr(str(error)))
            return
        self.selected_runs = selected
        self.accept()


class BatchResultsDialog(QDialog):
    def __init__(self, result, parent):
        super().__init__(parent)
        self.setWindowTitle("Пакетный анализ")
        self.resize(980, 670)
        self.result = result
        self.comparison = None
        layout = QVBoxLayout(self)
        passed = sum(not row.error for row in result.rows)
        layout.addWidget(QLabel(tr("{0} · обработано {1} из {2} прогонов").format(
            result.analysis.preset.function.name, passed, len(result.rows))))
        self.axes = QComboBox()
        self.axes.setAccessibleName(tr("Оси графиков"))
        groups = dict.fromkeys(row.curve[2:] for row in result.rows if row.curve is not None)
        for xlabel, ylabel in groups:
            self.axes.addItem(f"{xlabel} · {ylabel}", (xlabel, ylabel))
        self.axes.setVisible(len(groups) > 1)
        layout.addWidget(self.axes)
        if groups:
            comparison_form = QFormLayout()
            layout.addLayout(comparison_form)
            self.reference = QComboBox()
            self.reference.addItem("Без опорной кривой", None)
            for index, row in enumerate(result.rows):
                if row.curve is not None:
                    self.reference.addItem(f"{index + 1} · {row.run.caption}", index)
            comparison_form.addRow("Опорная кривая", self.reference)
            self.differences = QCheckBox("Показать отклонения")
            self.differences.setEnabled(False)
            comparison_form.addRow(self.differences)
            self.comparison_note = QLabel()
            self.comparison_note.setWordWrap(True)
            comparison_form.addRow(self.comparison_note)
        self.plot = PlotWidget(background="#101721")
        self.plot.setMinimumHeight(200)
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.plot.getPlotItem().setDownsampling(auto=True, mode="peak")
        self.plot.addLegend(offset=(12, 12))
        self.plot.setVisible(bool(groups))
        layout.addWidget(self.plot, 3)
        if not groups:
            layout.addWidget(QLabel("Результаты доступны в таблице метрик"))
        self.table = QTableWidget(len(result.rows), 0)
        self.table.setAccessibleName(tr("Таблица метрик"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        names = result.metric_names
        headers = ["График", "Прогон", "Статус", "Точек", "Результат",
                   *(f"metric_{name}" for name in names), "Описание"]
        self.comparison_column = len(headers)
        headers.extend(("Точек в общей области", "RMSE", "Среднее Δ", "Макс. |Δ|", "Сравнение"))
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        for index, row in enumerate(result.rows):
            checked = QTableWidgetItem(str(index + 1))
            if row.curve is not None:
                checked.setFlags(checked.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                checked.setCheckState(Qt.CheckState.Checked)
            self.table.setItem(index, 0, checked)
            metrics = row.metrics or {}
            numbers = (row.scalar, *(metrics.get(name) for name in names))
            cells = (row.run.caption, tr("Ошибка" if row.error else "Готово"), str(row.result_points),
                     *("" if value is None else f"{value:.8g}" for value in numbers), row.error)
            for column, value in enumerate(cells, 1):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                self.table.setItem(index, column, cell)
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(1, min(320, self.table.columnWidth(1)))
        description = self.comparison_column - 1
        self.table.setColumnWidth(description, min(380, self.table.columnWidth(description)))
        for column in range(self.comparison_column, self.table.columnCount()):
            self.table.hideColumn(column)
        layout.addWidget(self.table, 2)
        self.table.itemChanged.connect(self.toggle_curve)
        self.axes.currentIndexChanged.connect(self.draw_curves)
        if groups:
            self.reference.currentIndexChanged.connect(self.set_reference)
            self.differences.toggled.connect(self.draw_curves)
        self.draw_curves()
        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.addStretch()
        export = button("Экспорт таблицы метрик…")
        export.clicked.connect(self.export_metrics)
        actions.addWidget(export)
        close = button("Закрыть")
        close.clicked.connect(self.accept)
        actions.addWidget(close)

    def toggle_curve(self, item):
        if item.column() == 0:
            self.draw_curves()

    def set_reference(self):
        selected = self.reference.currentData()
        self.comparison = None
        if selected is not None:
            try:
                self.comparison = compare_to_reference(self.result, selected)
            except ValueError as error:
                self.comparison_note.setText(tr(str(error)))
        if self.comparison is not None:
            self.comparison_note.setText("Δ = кривая прогона − опорная кривая. Линейная интерполяция в общей области X.")
        elif selected is None:
            self.comparison_note.clear()
        self.differences.setEnabled(self.comparison is not None and
                                    any(isinstance(row, CurveDeviation) for row in self.comparison.rows))
        if not self.differences.isEnabled():
            self.differences.setChecked(False)
        for column in range(self.comparison_column, self.table.columnCount()):
            self.table.setColumnHidden(column, self.comparison is None)
        if self.comparison is not None:
            for index, deviation in enumerate(self.comparison.rows):
                if isinstance(deviation, CurveDeviation):
                    metrics = deviation.metrics()
                    cells = (*(f"{metrics[field]:.8g}" for field in COMPARISON_FIELDS), tr("Готово"))
                else:
                    cells = ("", "", "", "", tr("Опорная кривая" if deviation is None else deviation))
                for offset, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    item.setToolTip(text)
                    self.table.setItem(index, self.comparison_column + offset, item)
            self.table.resizeColumnToContents(self.comparison_column)
        self.draw_curves()

    def draw_curves(self):
        labels = self.axes.currentData()
        self.plot.clear()
        if labels is None:
            return
        show_differences = self.comparison is not None and self.differences.isChecked()
        self.axes.setVisible(self.axes.count() > 1 and not show_differences)
        if show_differences:
            reference = self.result.rows[self.comparison.reference_index].curve
            labels = reference[2], f"Δ {reference[3]}"
        self.plot.setLabel("bottom", labels[0])
        self.plot.setLabel("left", labels[1])
        for index, row in enumerate(self.result.rows):
            if self.table.item(index, 0).checkState() != Qt.CheckState.Checked:
                continue
            if show_differences:
                deviation = self.comparison.rows[index]
                if not isinstance(deviation, CurveDeviation):
                    continue
                x, y = deviation.x, deviation.delta
            else:
                if row.curve is None or row.curve[2:] != labels:
                    continue
                x, y = row.curve[:2]
            self.plot.plot(x, y, name=str(index + 1), pen=pg.intColor(index, hues=len(self.result.rows)),
                           symbol="o" if len(x) < 32 else None, symbolSize=5)
        self.plot.enableAutoRange()

    def export_metrics(self):
        target, _ = QFileDialog.getSaveFileName(self, "Экспорт таблицы метрик", "lab-metrics.csv", "CSV (*.csv)")
        if target:
            try:
                export_batch(Path(target), self.result, self.comparison)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, self.windowTitle(), tr(str(error)))
