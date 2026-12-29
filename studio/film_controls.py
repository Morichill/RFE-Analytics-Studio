"""Sample geometry and independent bare-substrate input for Rietveld scans."""
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Signal, Qt
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from .diffraction_dialog import action, field
from .diffraction_io import Scan, load_scan
from .film_geometry import FilmGeometry
from .localization import tr
from .localized_widgets import QComboBox, QFileDialog, QInputDialog
from .widgets import label


class FilmControls(QWidget):
    changed = Signal()

    def __init__(self, dialog):
        super().__init__(dialog)
        self.dialog = dialog
        self.substrate = None
        layout = QVBoxLayout(self)
        geometry = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.setAccessibleName("Геометрия съёмки")
        self.mode.addItems(("Объём · θ/2θ", "Плёнка · θ/2θ", "Плёнка · GIXRD"))
        geometry.addWidget(self.mode)
        self.incidence = field(geometry, "α, °", 0, 89.9999, 0, 4)
        self.incidence.setSpecialValueText(tr("Задайте α"))
        self.incidence.setToolTip("Постоянный угол падения к поверхности плёнки.")
        self.thickness = field(geometry, "t, нм", 0, 1e7, 0, 3)
        self.thickness.setSpecialValueText(tr("Задайте t"))
        self.thickness.setToolTip("Толщина однородной плёнки в нанометрах.")
        self.mu = field(geometry, "μ, см⁻¹", 0, 1e7, 0, 3)
        self.mu.setSpecialValueText(tr("Без поглощения"))
        self.mu.setToolTip("Линейный коэффициент поглощения материала плёнки. Ноль задаёт прозрачный слой.")
        self.critical = field(geometry, "αкр, °", 0, 89.9999, 0, 4)
        self.critical.setSpecialValueText(tr("Не задан"))
        self.critical.setToolTip("Нижняя граница для углов падения и выхода. Преломление не моделируется.")
        self.incidence.setSingleStep(0.1)
        self.critical.setSingleStep(0.01)
        geometry.addStretch()
        layout.addLayout(geometry)

        support = QHBoxLayout()
        self.open = action(support, "Подложка…", self.open_substrate)
        self.open.setToolTip("Скан чистой подложки в той же геометрии или CIF поликристалла.")
        self.name = label("", "secondary")
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.name.setMinimumWidth(84)
        support.addWidget(self.name, 1)
        self.remove = action(support, "Убрать подложку", lambda: self.set_substrate(None))
        self.scale = field(support, "Масштаб", 0, 1e6, 0, 7)
        self.scale.setSpecialValueText(tr("Авто"))
        self.scale.setSingleStep(0.1)
        self.scale.setToolTip("Авто уточняет масштаб подложки. Положительное значение фиксирует его.")
        self.width = field(support, "FWHM, °", 0, 3, 0, 4)
        self.width.setSpecialValueText(tr("Общая"))
        self.width.setSingleStep(0.01)
        self.width.setToolTip("Общая или фиксированная ширина линий подложки из CIF.")
        layout.addLayout(support)
        self.mode.currentIndexChanged.connect(self.refresh)
        for spin in (self.incidence, self.thickness, self.mu, self.critical, self.scale, self.width):
            spin.valueChanged.connect(lambda: self.changed.emit())
        self.refresh()

    def refresh(self):
        enabled = self.mode.currentIndex() != 0
        active = enabled and self.substrate is not None
        self.incidence.setEnabled(self.mode.currentIndex() == 2)
        for widget in (self.thickness, self.mu, self.critical, self.open):
            widget.setEnabled(enabled)
        self.remove.setEnabled(active)
        self.scale.setEnabled(active)
        self.width.setEnabled(active and not isinstance(self.substrate.data, Scan))
        name = self.substrate.label if active else tr("Без подложки")
        self.name.setText(self.name.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, 225))
        self.name.setToolTip(name)
        self.changed.emit()

    def reset(self, incidence):
        with QSignalBlocker(self):
            self.mode.setCurrentIndex(2 if incidence is not None else 0)
            self.incidence.setValue(incidence or 0)
            self.thickness.setValue(0)
            self.mu.setValue(0)
            self.critical.setValue(0)
            self.set_substrate(None)
        self.changed.emit()

    def set_substrate(self, substrate):
        self.substrate = substrate
        with QSignalBlocker(self):
            self.scale.setValue(0)
            self.width.setValue(0)
        self.refresh()

    def open_substrate(self):
        path, _ = QFileDialog.getOpenFileName(self, "Подложка · скан или CIF")
        if not path:
            return

        def load():
            from .crystal import read_cif
            if Path(path).suffix.lower() == ".cif":
                return read_cif(path)
            return load_scan(path)

        def ready(data):
            from .rietveld import Substrate
            name = Path(path).name
            if isinstance(data, list):
                choices = [f"{i + 1} · {p.label}" for i, p in enumerate(data)]
                index = 0
                if len(data) > 1:
                    chosen, ok = QInputDialog.getItem(self, "Подложка", "Структура CIF", choices, 0, False)
                    if not ok:
                        return
                    index = choices.index(chosen)
                data = data[index]
                name = data.label
            self.set_substrate(Substrate(data, name))

        self.dialog.start("Чтение подложки…", load, ready)

    def inputs(self):
        if not self.mode.currentIndex():
            return None, None
        incidence = self.incidence.value() if self.mode.currentIndex() == 2 else None
        layer = FilmGeometry(self.thickness.value(), self.mu.value(), incidence, self.critical.value())
        ref = self.substrate
        if ref:
            ref = replace(ref, scale=self.scale.value() or None, fwhm=self.width.value() or None)
        return layer, ref
