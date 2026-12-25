from dataclasses import replace
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QListWidget, QTableWidgetItem, QVBoxLayout

from .lab_analysis import MAX_BATCH_RUNS, Analysis, export_batch
from .localization import tr
from .localized_widgets import QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QMessageBox, PlotWidget, QTableWidget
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
        self.table.setColumnWidth(len(headers) - 1, min(380, self.table.columnWidth(len(headers) - 1)))
        layout.addWidget(self.table, 2)
        self.table.itemChanged.connect(self.toggle_curve)
        self.axes.currentIndexChanged.connect(self.draw_curves)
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

    def draw_curves(self):
        labels = self.axes.currentData()
        self.plot.clear()
        if labels is None:
            return
        self.plot.setLabel("bottom", labels[0])
        self.plot.setLabel("left", labels[1])
        for index, row in enumerate(self.result.rows):
            if (row.curve is not None and row.curve[2:] == labels
                    and self.table.item(index, 0).checkState() == Qt.CheckState.Checked):
                x, y = row.curve[:2]
                self.plot.plot(x, y, name=str(index + 1), pen=pg.intColor(index, hues=len(self.result.rows)),
                               symbol="o" if len(x) < 32 else None, symbolSize=5)
        self.plot.enableAutoRange()

    def export_metrics(self):
        target, _ = QFileDialog.getSaveFileName(self, "Экспорт таблицы метрик", "lab-metrics.csv", "CSV (*.csv)")
        if target:
            try:
                export_batch(Path(target), self.result)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, self.windowTitle(), tr(str(error)))
