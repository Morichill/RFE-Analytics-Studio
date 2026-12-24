from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .datasets import atomic_json
from .localization import tr
from .localized_widgets import QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QPushButton, PlotWidget
from .results import match_series
from .simulation_comparison import ComparisonRequest, FIT_MODES


class SimulationOptionsDialog(QDialog):
    def __init__(self, parent, run, series, cycle, other, index, region):
        super().__init__(parent)
        self.setWindowTitle("Сравнение симуляции")
        self.selected = run, series, cycle
        self.other = other
        self.index = index
        self.region = region
        layout = QVBoxLayout(self)
        form = QFormLayout()
        model, reference = (run, other) if run.demo else (other, run)
        for key, name in (("Модель", model.title), ("Эталон", reference.title)):
            text = QLabel("")
            text.setTextFormat(Qt.TextFormat.PlainText)
            text.setWordWrap(True)
            text.setText(name)
            form.addRow(key, text)
        self.series = QComboBox()
        for candidate in index:
            if candidate.axes_key == series.axes_key and index[candidate]:
                self.series.addItem(f"{candidate.caption} · {candidate.address}", candidate)
        preferred = match_series(series, index)
        selected = self.series.findData(preferred)
        if selected >= 0:
            self.series.setCurrentIndex(selected)
        form.addRow("Совместимый ряд второго прогона", self.series)
        self.cycle = QComboBox()
        form.addRow("Цикл второго прогона", self.cycle)
        self.mode = QComboBox()
        for key, label in FIT_MODES.items():
            self.mode.addItem(label, key)
        form.addRow("Параметры калибровки", self.mode)
        self.restrict_region = QCheckBox("Использовать текущее окно X")
        self.restrict_region.setVisible(region is not None)
        self.restrict_region.setChecked(region is not None)
        if region:
            self.restrict_region.setToolTip(f"{region[0]:.6g} … {region[1]:.6g} · {series.axis_x}")
        form.addRow(self.restrict_region)
        self.virtual_reference = QCheckBox("Использовать виртуальный эталон для упражнения")
        self.virtual_reference.setVisible(reference.demo)
        form.addRow(self.virtual_reference)
        layout.addLayout(form)
        if not self.series.count():
            layout.addWidget(QLabel("В другом прогоне нет трассы с совпадающими осями и единицами."))
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        self.build = QPushButton("Построить сравнение")
        self.build.clicked.connect(self.accept)
        row.addWidget(self.build)
        layout.addLayout(row)
        self.series.currentIndexChanged.connect(self.update_cycles)
        self.virtual_reference.toggled.connect(self.update_button)
        self.update_cycles()
        self.resize(600, self.sizeHint().height())

    def update_cycles(self):
        self.cycle.clear()
        for cycle in self.index.get(self.series.currentData(), ()):
            self.cycle.addItem(str(cycle), cycle)
        self.cycle.setCurrentIndex(max(0, self.cycle.findData(self.selected[2])))
        self.update_button()

    def update_button(self):
        virtual = self.selected[0].demo and self.other.demo
        self.build.setEnabled(bool(self.cycle.count()) and (not virtual or self.virtual_reference.isChecked()))

    def request(self):
        other_tuple = self.other, self.series.currentData(), self.cycle.currentData()
        model, reference = (self.selected, other_tuple) if self.selected[0].demo else (other_tuple, self.selected)
        return ComparisonRequest(*model, *reference, self.mode.currentData(),
                                 self.region if self.restrict_region.isChecked() else None,
                                 self.virtual_reference.isChecked())


class SimulationFitDialog(QDialog):
    saved = Signal(object)

    def __init__(self, parent, fit):
        super().__init__(parent)
        self.setWindowTitle("Сравнение симуляции")
        self.fit = fit
        report = fit.report
        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.addRow("Тип эталона", QLabel("Виртуальный" if report["reference_kind"] == "virtual" else "Измеренный"))
        form.addRow("Калибровка", QLabel(f"y′ = {report['gain']:.6g}y {report['offset']:+.6g}"))
        for title, key in (("RMSE", "rmse"), ("Средняя абсолютная ошибка", "mae"),
                           ("Смещение ошибки", "bias"), ("Максимальная абсолютная ошибка", "max_abs")):
            form.addRow(title, QLabel(f"{report['before'][key]:.6g} → {report['after'][key]:.6g} · {report['unit']}"))
        lo, hi = report["valid_input_range"]
        form.addRow("Область калибровки", QLabel(f"{lo:.6g} … {hi:.6g} · {report['axis']}"))
        counts = tr("Сопоставлено {0} · вне диапазона {1} · непригодных точек эталона {2}").format(
            report["points"], report["outside"], report["invalid_reference"])
        text = QLabel(counts)
        text.setWordWrap(True)
        form.addRow(text)
        form.addRow(QLabel("Калибровка применяется внутри общей области X. Метрики рассчитаны по точкам подгонки."))
        layout.addLayout(form)
        plot = PlotWidget(background="#101721")
        plot.setLabel("bottom", report["axis"])
        plot.setLabel("left", report["unit"])
        plot.addLegend()
        plot.plot(fit.x, fit.reference, name=tr("Эталон"), pen=pg.mkPen("#65dec0", width=2))
        plot.plot(fit.x, fit.original, name=tr("Исходная модель"),
                  pen=pg.mkPen("#ffbc78", width=2, style=Qt.PenStyle.DashLine))
        plot.plot(fit.x, fit.corrected, name=tr("Калиброванная модель"),
                  pen=pg.mkPen("#d99bff", width=2, style=Qt.PenStyle.DotLine))
        if fit.outside_x:
            stride = (len(fit.outside_x) + 3999) // 4000
            plot.plot(fit.outside_x[::stride], fit.outside_y[::stride], name=tr("Эталон вне диапазона"),
                      pen=None, symbol="x", symbolPen="#ffbc78", symbolSize=6)
        plot.setDownsampling(auto=True, mode="peak")
        layout.addWidget(plot, 1)
        row = QHBoxLayout()
        row.addStretch()
        save = QPushButton("Сохранить отчёт…")
        save.clicked.connect(self.save)
        row.addWidget(save)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        row.addWidget(close)
        layout.addLayout(row)
        self.resize(850, 680)

    def save(self):
        filename, _ = QFileDialog.getSaveFileName(self, "Сохранить калибровку виртуального сигнала",
                                                  "simulation-fit.json", "JSON (*.json)")
        if filename:
            try:
                path = Path(filename)
                atomic_json(path, self.fit.report)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, "Сравнение симуляции", str(error))
                return
            self.saved.emit(path)
