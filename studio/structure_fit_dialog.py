"""Preview bounded superlattice fits without mutating the open sample."""
from dataclasses import replace
from threading import Event

import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractSpinBox, QHBoxLayout, QHeaderView, QTableWidgetItem, QVBoxLayout, QWidget

from .diffraction_dialog import CalculationDialog, action, table
from .epitaxy import fit_epitaxy
from .epitaxy_refinement import ParameterSpace, suggested_variables, update_stack
from .localization import tr
from .localized_widgets import PlotWidget, QCheckBox, QDoubleSpinBox
from .widgets import label


_NAMES = {"thickness_nm": "t, нм", "roughness_nm": "σ, нм", "strain_pct": "ε⊥, %"}
_STATUS = {
    "ok": "Уточнено",
    "weak": "Слабая чувствительность",
    "lower_bound": "Нижняя граница",
    "upper_bound": "Верхняя граница",
    "singular": "Не разделяются",
    "constrained": "1σ недоступна",
    "correlated": "Сильная связь",
}


def _entry(value, field, title):
    box = QDoubleSpinBox()
    box.setDecimals(6)
    box.setRange(-20 if field == "strain_pct" else 0, 20 if field == "strain_pct" else 1e7)
    box.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
    box.setSingleStep(0.01)
    box.setKeyboardTracking(False)
    box.setValue(value)
    box.setAccessibleName(title)
    return box


class StructureFitDialog(CalculationDialog):
    def __init__(self, parent, params):
        super().__init__(parent)
        self.setWindowTitle("Уточнение сверхрешётки")
        self.resize(1040, 742)
        self.scan, self.phases = parent.scan, tuple(parent.phases)
        self.model, self.geometry = params["model"], params["geometry"]
        self.params = params
        self.stop_event = Event()
        self.progress = None
        self.fit = None
        self.inputs = []
        self.pending_close = False
        previous = parent.refinement
        report = previous.refinement if previous is not None else None
        saved = {(e.variable.layer, e.variable.field): e for e in report.estimates} if report else {}
        root = QVBoxLayout(self)
        self.panel = QWidget()
        root.addWidget(self.panel, 1)
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(0, 0, 0, 0)
        tools = QHBoxLayout()
        tools.addWidget(label("Параметры одного периода"))
        tools.addStretch()
        self.offset = action(tools, "Сместить старт", self.offset_example)
        self.offset.setVisible(parent.epitaxy.example and len(self.geometry.layers) == 2)
        self.offset.setToolTip("Учебный пример. Меняются только начальные значения подбора.")
        action(tools, "Выбрать все", lambda: self.select(True))
        action(tools, "Снять выбор", lambda: self.select(False))
        layout.addLayout(tools)
        self.grid = table(("Слой", "Параметр", "Старт", "Мин.", "Макс.", "Результат", "1σ", "Оценка"))
        self.grid.setMinimumHeight(202)
        self.grid.setAccessibleName(tr("Параметры одного периода"))
        self.grid.setSelectionMode(self.grid.SelectionMode.NoSelection)
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for col, width in enumerate((154, 96, 114, 114, 114, 100, 84)):
            self.grid.setColumnWidth(col, width)
        variables = suggested_variables(self.geometry, self.model.repeats)
        self.grid.setRowCount(len(variables))
        for i, v in enumerate(variables):
            estimate = saved.get((v.layer, v.field))
            if estimate is not None:
                v = estimate.variable
            name = self.identify(v)
            selected = QCheckBox(name)
            selected.setChecked(estimate is not None if report else v.layer is not None)
            selected.setAccessibleName(name + " · " + tr(_NAMES[v.field]))
            selected.setToolTip(name)
            self.grid.setCellWidget(i, 0, selected)
            self.grid.setItem(i, 1, QTableWidgetItem(tr(_NAMES[v.field])))
            start = estimate.initial if estimate is not None else v.value(self.geometry)
            boxes = tuple(_entry(value, v.field, name + " · " + tr(_NAMES[v.field]) + " · " + tr(title))
                          for title, value in (("Старт", start), ("Мин.", v.lower), ("Макс.", v.upper)))
            for col, box in enumerate(boxes, 2):
                self.grid.setCellWidget(i, col, box)
                box.valueChanged.connect(self.invalidate)
            self.grid.setRowHeight(i, max(37, boxes[0].sizeHint().height() + 2))
            self.inputs.append((v, selected, *boxes))
            selected.toggled.connect(self.invalidate)
        layout.addWidget(self.grid, 4)
        self.summary = label("")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.curve = PlotWidget(background="#101d2b")
        self.curve.setMinimumHeight(145)
        self.curve.setLabel("left", "Интенсивность")
        self.curve.setLabel("bottom", "2θ, °")
        self.curve.addLegend(offset=(-12, 8))
        layout.addWidget(self.curve, 3)
        self.status = label("", "secondary")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        footer = QHBoxLayout()
        self.close_button = action(footer, "Отмена", self.reject)
        self.stop = action(footer, "Остановить", self.request_stop)
        self.stop.hide()
        footer.addStretch()
        self.run_button = action(footer, "Уточнить", self.run, "primary")
        self.apply = action(footer, "Применить результат", self.accept)
        root.addLayout(footer)
        self.timer.timeout.connect(self.show_progress)
        self.invalidate()
        if report:
            self.present(previous)

    def identify(self, variable):
        if variable.layer is None:
            return tr("Подложка")
        phase = self.geometry.layers[variable.layer].phase
        name = self.phases[phase].label.rsplit(" · ", 1)[-1] if phase is not None and phase >= 0 else "—"
        return f"{variable.layer + 1} · {name}"

    def select(self, checked):
        for _, selected, *_ in self.inputs:
            with QSignalBlocker(selected):
                selected.setChecked(checked)
        self.invalidate()

    def offset_example(self):
        for (_, selected, box, *_), value in zip(self.inputs, (5.16, 0.33, -0.12, 3.89, 0.44, 1.90, 0.13)):
            with QSignalBlocker(box):
                box.setValue(value)
            with QSignalBlocker(selected):
                selected.setChecked(True)
        self.invalidate()

    def invalidate(self):
        self.fit = None
        self.apply.setEnabled(False)
        count = 0
        for i, (variable, selected, *boxes) in enumerate(self.inputs):
            active = selected.isChecked()
            count += int(active)
            for box in boxes:
                box.setEnabled(active)
            for col in (5, 6):
                self.grid.setItem(i, col, QTableWidgetItem("—"))
            self.grid.setItem(i, 7, QTableWidgetItem("—" if active else tr("Фиксировано")))
            if not active:
                with QSignalBlocker(boxes[0]):
                    boxes[0].setValue(variable.value(self.geometry))
        self.run_button.setEnabled(count > 0)
        self.summary.setText(tr("Выбрано {0} из {1} · остальные параметры фиксированы.").format(count, len(self.inputs)))
        self.status.setText("Укажите старт и границы. Изменения попадут в структуру после применения результата.")
        self.curve.clear()
        x = self.scan.angle
        lo, hi = self.params["limits"]
        keep = (x >= lo) & (x <= hi)
        self.curve.plot(x[keep], self.scan.intensity[keep], pen="#56e0c3", name=tr("Измерение"))
        self.curve.enableAutoRange()

    def run(self):
        self.invalidate()
        variables, start = [], []
        for v, selected, initial, low, high in self.inputs:
            if selected.isChecked():
                variables.append(replace(v, lower=low.value(), upper=high.value()))
                start.append(initial.value())
        try:
            geometry = update_stack(self.geometry, variables, start)
            ParameterSpace(geometry, variables, self.model.repeats)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.stop_event.clear()
        self.progress = None
        self.stop.setEnabled(True)
        self.stop.show()
        self.run_button.setEnabled(False)
        params = dict(self.params, geometry=geometry, variables=tuple(variables),
                      cancel=self.stop_event, progress=self.record_progress)
        self.start("Уточнение структуры…", lambda: fit_epitaxy(self.scan, self.phases, **params), self.present)

    def record_progress(self, calls, rwp):
        self.progress = (calls, rwp)

    def show_progress(self):
        if self.timer.isActive() and self.progress and not self.stop_event.is_set():
            calls, rwp = self.progress
            self.status.setText(tr("Расчётов профиля {0} · лучший Rwp {1}").format(calls, f"{rwp:.3%}"))

    def request_stop(self):
        self.stop_event.set()
        self.stop.setEnabled(False)
        self.status.setText("Остановка уточнения…")

    def reject(self):
        if self.timer.isActive():
            self.pending_close = True
            self.request_stop()
        else:
            super().reject()

    def complete(self):
        super().complete()
        if not self.timer.isActive():
            self.stop.hide()
            self.run_button.setEnabled(True)
            if self.pending_close:
                super().reject()

    def present(self, fit):
        if self.stop_event.is_set():
            self.status.setText("Уточнение остановлено. Исходная структура сохранена.")
            return
        self.fit = fit
        report = fit.refinement
        rows = [i for i, (_, selected, *_) in enumerate(self.inputs) if selected.isChecked()]
        for i, e in zip(rows, report.estimates, strict=True):
            self.grid.setItem(i, 5, QTableWidgetItem(f"{e.value:.6g}"))
            self.grid.setItem(i, 6, QTableWidgetItem("—" if e.stderr is None else f"{e.stderr:.3g}"))
            title = tr(_STATUS[e.status])
            if e.status == "correlated":
                title += f" · {e.max_correlation:.3f}"
            status = QTableWidgetItem(title)
            if e.status != "ok":
                status.setForeground(QColor("#ffbc67"))
            tooltip = status.text()
            if e.partner:
                tooltip += f" · |ρ| = {e.max_correlation:.4f} · {self.identify(e.partner)} · " + tr(_NAMES[e.partner.field])
            status.setToolTip(tooltip)
            self.grid.setItem(i, 7, status)
        self.summary.setText(tr("Rwp {0} → {1} · период {2} нм · расчётов профиля {3}").format(
            f"{report.initial_rwp:.3%}", f"{report.final_rwp:.3%}", f"{fit.period_nm:.5f}", report.evaluations))
        self.curve.clear()
        self.curve.plot(fit.angle, fit.observed, symbol="o", symbolSize=3, pen=None,
                        symbolPen=None, symbolBrush="#56e0c3", name=tr("Измерение"))
        self.curve.plot(fit.angle, report.initial_curve, pen=pg.mkPen("#ada3ff", style=Qt.PenStyle.DashLine),
                        name=tr("До уточнения"))
        self.curve.plot(fit.angle, fit.calculated, pen=pg.mkPen("#ffb960", width=2), name=tr("После уточнения"))
        self.status.setText("Проверьте выделенные оценки. Наведите указатель на оценку, чтобы увидеть связь параметров."
                            if report.warning else "1σ — локальная оценка. Проверьте устойчивость при другом старте.")
        self.apply.setEnabled(True)
