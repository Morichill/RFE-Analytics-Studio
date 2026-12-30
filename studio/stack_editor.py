"""Edit an optical stack without changing the current refinement until Apply."""
from dataclasses import replace

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .diffraction_dialog import action, field, fill, table
from .gixrd_optics import MAX_LAYERS, Layer, Stack, reflectivity
from .localization import tr
from .localized_widgets import PlotWidget, QCheckBox, QComboBox, QDialog
from .widgets import label


class StackEditor(QDialog):
    def __init__(self, parent, layers, stack, incidence, phases, wavelength, repeats=None):
        super().__init__(parent)
        self.setWindowTitle("Волновая оптика GIXRD")
        self.resize(860, 680)
        self.wavelength = wavelength
        self.repeats = repeats
        self.layers = list(layers)
        self.stack = None
        self.phase_count = len(phases)
        root = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.angle = field(controls, "α, °", 0, 89.9999, incidence, 4)
        self.angle.setSingleStep(0.005)
        self.angle.setSpecialValueText(tr("Задайте α"))
        self.interference = QCheckBox("Многократные отражения и интерференция")
        self.interference.setChecked(stack is None or stack.interference)
        self.interference.setToolTip("При отключении сохраняются преломление и однократное прохождение границ.")
        controls.addWidget(self.interference)
        controls.addStretch()
        controls.addWidget(label(f"λ₁ = {wavelength:g} Å", "secondary"))
        root.addLayout(controls)

        tools = QHBoxLayout()
        tools.addWidget(label("Слои от воздуха к подложке"))
        tools.addStretch()
        self.add = action(tools, "Дублировать слой", self.duplicate)
        self.up = action(tools, "Вверх", lambda: self.move_layer(-1))
        self.down = action(tools, "Вниз", lambda: self.move_layer(1))
        self.remove = action(tools, "Удалить слой", self.delete)
        root.addLayout(tools)
        self.grid = table(("№", "t, нм", "αкр, °", "μ, см⁻¹", "σ, нм", "ε⊥, %", "Дифракция"))
        self.grid.setColumnHidden(5, repeats is None)
        self.grid.setColumnWidth(0, 52)
        self.grid.setMinimumHeight(126)
        self.grid.setAccessibleName(tr("Слои от воздуха к подложке"))
        self.grid.currentCellChanged.connect(self.load_row)
        root.addWidget(self.grid, 2)
        edit = QHBoxLayout()
        self.depth = field(edit, "t, нм", 0.001, 1e7, 1, 3)
        self.critical = field(edit, "αкр, °", 0, 5, 0, 4)
        self.critical.setSingleStep(0.005)
        self.mu = field(edit, "μ, см⁻¹", 0, 1e7, 0, 3)
        self.rough = field(edit, "σ, нм", 0, 1e6, 0, 4)
        self.rough.setSingleStep(0.01)
        self.rough.setToolTip("Среднеквадратичная шероховатость верхней границы выбранного слоя.")
        if repeats is not None:
            root.addLayout(edit)
            edit = QHBoxLayout()
            edit.addWidget(label(tr("Периодов {0} · поверхность (001)").format(repeats)))
            self.strain = field(edit, "ε⊥, %", -20, 20, 0, 4)
            self.strain.setSingleStep(0.01)
            self.strain.setToolTip("Изменение расстояний вдоль нормали к поверхности относительно CIF.")
            self.strain.valueChanged.connect(self.edit_row)
        self.phase = QComboBox()
        self.phase.setAccessibleName("Дифракция")
        self.phase.addItem("Все фазы CIF", None)
        self.phase.addItem("Только оптика", -1)
        for i, phase in enumerate(phases):
            self.phase.addItem(f"{i + 1} · {phase.label}", i)
        self.phase.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.phase.setMinimumContentsLength(16)
        edit.addWidget(self.phase, 1)
        root.addLayout(edit)

        support = QHBoxLayout()
        support.addWidget(label("Полубесконечная подложка"))
        self.critical_sub = field(support, "αкр, °", 0, 5, stack.substrate_critical_deg if stack else 0, 4)
        self.critical_sub.setSingleStep(0.005)
        self.mu_sub = field(support, "μ, см⁻¹", 0, 1e7, stack.substrate_mu_cm if stack else 0, 3)
        self.rough_sub = field(support, "σ, нм", 0, 1e6, stack.substrate_roughness_nm if stack else 0, 4)
        self.rough_sub.setSingleStep(0.01)
        self.rough_sub.setToolTip("Среднеквадратичная шероховатость границы с подложкой.")
        support.addStretch()
        support.addWidget(label("Задайте αкр для λ₁", "secondary"))
        root.addLayout(support)
        self.preview = PlotWidget(background="#101d2b")
        self.preview.setMinimumHeight(155)
        self.preview.setLabel("left", "Отражение R")
        self.preview.setLabel("bottom", "α, °")
        self.preview.getAxis("bottom").enableAutoSIPrefix(False)
        self.preview.setLogMode(y=True)
        self.preview.showGrid(x=True, y=True, alpha=0.2)
        self.preview.addLegend(offset=(-12, 8))
        root.addWidget(self.preview, 3)
        footer = QHBoxLayout()
        self.status = label("", "secondary")
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        action(footer, "Отмена", self.reject)
        self.apply = action(footer, "Применить", self.commit, "primary")
        root.addLayout(footer)
        for spin in (self.depth, self.critical, self.mu, self.rough):
            spin.valueChanged.connect(self.edit_row)
        self.phase.currentIndexChanged.connect(self.edit_row)
        for spin in (self.angle, self.critical_sub, self.mu_sub, self.rough_sub):
            spin.valueChanged.connect(self.plot)
        self.interference.toggled.connect(self.plot)
        self.refresh(0)

    def refresh(self, index):
        rows = []
        for j, layer in enumerate(self.layers):
            name = self.phase.itemText(0 if layer.phase is None else layer.phase + 2)
            rows.append((j + 1, f"{layer.thickness_nm:.3f}", f"{layer.critical_deg:.4f}",
                         f"{layer.mu_cm:.3f}", f"{layer.roughness_nm:.4f}", f"{layer.strain_pct:+.4f}", name))
        with QSignalBlocker(self.grid):
            fill(self.grid, rows)
            self.grid.setCurrentCell(index, 0)
        self.load_row()
        self.plot()

    def load_row(self):
        index = self.grid.currentRow()
        if index < 0:
            return
        layer = self.layers[index]
        for spin, value in ((self.depth, layer.thickness_nm), (self.critical, layer.critical_deg),
                            (self.mu, layer.mu_cm), (self.rough, layer.roughness_nm)):
            with QSignalBlocker(spin):
                spin.setValue(value)
        if self.repeats is not None:
            with QSignalBlocker(self.strain):
                self.strain.setValue(layer.strain_pct)
        with QSignalBlocker(self.phase):
            self.phase.setCurrentIndex(0 if layer.phase is None else layer.phase + 2)
        self.add.setEnabled(len(self.layers) < MAX_LAYERS)
        self.up.setEnabled(index > 0)
        self.down.setEnabled(index + 1 < len(self.layers))
        self.remove.setEnabled(len(self.layers) > 1)

    def edit_row(self):
        index = self.grid.currentRow()
        strain = self.strain.value() if self.repeats is not None else self.layers[index].strain_pct
        previous = self.layers[index]
        self.layers[index] = replace(previous, thickness_nm=self.depth.value(), critical_deg=self.critical.value(),
                                     mu_cm=self.mu.value(), phase=self.phase.currentData(),
                                     roughness_nm=self.rough.value(), strain_pct=strain)
        if previous.phase != self.phase.currentData():
            self.layers[index] = replace(self.layers[index], edge_symbol="", edge_shift_ev=0.)
        self.refresh(index)

    def duplicate(self):
        index = self.grid.currentRow()
        self.layers.insert(index + 1, self.layers[index])
        self.refresh(index + 1)

    def delete(self):
        index = self.grid.currentRow()
        self.layers.pop(index)
        self.refresh(min(index, len(self.layers) - 1))

    def move_layer(self, step):
        index = self.grid.currentRow()
        self.layers.insert(index + step, self.layers.pop(index))
        self.refresh(index + step)

    def plot(self):
        self.preview.clear()
        self.stack = None
        self.apply.setEnabled(False)
        try:
            stack = Stack(self.angle.value(), tuple(self.layers), self.critical_sub.value(),
                          self.mu_sub.value(), self.interference.isChecked(), self.rough_sub.value())
            n = self.repeats or 1
            maximum = max(stack.substrate_critical_deg, *(layer.critical_deg for layer in self.layers))
            end = min(89.99999, max(0.5, maximum * 2.5, stack.incidence_deg * 1.2))
            angles = np.linspace(0.0001, end, 1600)
            if stack.interference:
                single = reflectivity(replace(stack, interference=False), angles, self.wavelength)
                self.preview.plot(angles, single.clip(min=1e-12), name=tr("Первая граница"),
                                  pen=pg.mkPen("#afbdd7", style=Qt.PenStyle.DashLine))
            curve = reflectivity(stack, angles, self.wavelength, n)
            if stack.substrate_roughness_nm or any(layer.roughness_nm for layer in stack.layers):
                smooth = replace(stack, layers=tuple(replace(layer, roughness_nm=0) for layer in stack.layers),
                                 substrate_roughness_nm=0)
                self.preview.plot(angles, reflectivity(smooth, angles, self.wavelength, n).clip(min=1e-12),
                                  name=tr("Гладкие границы"), pen=pg.mkPen("#c1a8ff", style=Qt.PenStyle.DotLine))
            self.preview.plot(angles, curve.clip(min=1e-12), pen=pg.mkPen("#56e0c3", width=2),
                              name=tr("Все границы" if stack.interference else "Первая граница"))
            self.preview.addLine(x=stack.incidence_deg, pen=pg.mkPen("#ffb960", width=2))
            self.preview.enableAutoRange()
            value = reflectivity(stack, [stack.incidence_deg], self.wavelength, n)[0]
            if self.repeats is not None and any(layer.phase in (None, -1) for layer in stack.layers):
                raise ValueError("Для сверхрешётки назначьте каждому слою одну фазу CIF.")
            stack.hosts(self.phase_count)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.stack = stack
        self.apply.setEnabled(True)
        depth = n * sum(layer.thickness_nm for layer in stack.layers)
        self.status.setText(tr("Толщина {0} нм · R при α = {1}° составляет {2}").format(
            f"{depth:g}", f"{stack.incidence_deg:g}", f"{value:.4%}"))

    def commit(self):
        if self.stack is not None:
            self.accept()
