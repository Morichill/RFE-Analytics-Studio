"""Controls for the single-reflection alternative to powder refinement."""
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from .diffraction_dialog import action, field
from .localized_widgets import QCheckBox
from .widgets import label


class EpitaxyControls(QWidget):
    def __init__(self, dialog):
        super().__init__(dialog)
        self.dialog = dialog
        self.example = False
        self.shift_example = False
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        self.active = QCheckBox("Когерентный расчёт (001)")
        top.addWidget(self.active)
        self.repeats = field(top, "Периоды", 1, 256, 8, 0)
        self.edit = action(top, "Слои периода…", dialog.film.edit_stack)
        self.refine = action(top, "Уточнить слои…", dialog.refine_structure)
        top.addStretch()
        self.open_series = action(top, "Открыть серию…", dialog.open_series)
        self.open_series.setToolTip("Сканы, ячейки CIF, эталон и параметры подгонки в одном файле .rfefit.")
        self.batch = action(top, "Пакетный пересчёт…", dialog.open_structure_batch)
        root.addLayout(top)
        row = QHBoxLayout()
        row.addWidget(label("Отражение"))
        self.hkl = [field(row, name, 1 if name == "l" else -99, 99, value, 0)
                    for name, value in zip("hkl", (1, 1, 3))]
        self.acceptance = field(row, "σ∥, Å⁻¹", 0.00001, 10, 0.12, 5)
        self.acceptance.setSingleStep(0.005)
        self.acceptance.setToolTip("Стандартное отклонение гауссова окна по Q∥ для интенсивности.")
        row.addStretch()
        self.markers = QCheckBox("Порядки сателлитов")
        self.markers.setChecked(True)
        self.markers.toggled.connect(dialog.draw_profile)
        row.addWidget(self.markers)
        self.logarithmic = QCheckBox("Лог. шкала")
        self.logarithmic.toggled.connect(self.change_scale)
        row.addWidget(self.logarithmic)
        root.addLayout(row)
        examples = QHBoxLayout()
        self.demo = action(examples, "Пример Si / SiGe", lambda: dialog.demo(epitaxy=True))
        self.energy_demo = action(examples, "Пример разных λ", lambda: dialog.demo(energies=True))
        self.edge_demo = action(examples, "K-край Ge", lambda: dialog.demo(edge=True))
        self.edge_demo.setToolTip("Три GIXRD и два XRR. Парные сканы по обе стороны K-края Ge.")
        self.shift_demo = action(examples, "Сдвиги краёв Ge", lambda: dialog.demo(shifts=True))
        self.shift_demo.setToolTip("Два слоя SiGe, разные химические сдвиги и конечная ширина полосы пучка.")
        self.calibration_demo = action(examples, "Эталон Ge", lambda: dialog.demo(calibrated=True))
        self.calibration_demo.setToolTip("Шесть сканов со смещённой шкалой и независимый дублет Cu Kα.")
        root.addLayout(examples)
        examples = QHBoxLayout()
        self.drift_demo = action(examples, "Дрейф шкалы", lambda: dialog.demo(drift=True))
        self.drift_demo.setToolTip("Три эталонные линии, девять измерений за 40 минут и нелинейная шкала энергии.")
        self.timed_demo = action(examples, "Дрейф в скане", lambda: dialog.demo(timed=True))
        self.timed_demo.setToolTip("Нелинейный дрейф по 15 точкам, прямой и обратный ход скана.")
        self.exposure_demo = action(examples, "Экспозиция", lambda: dialog.demo(exposure=True))
        self.exposure_demo.setToolTip("Усреднение сигнала за время экспозиции и погрешность меток времени для GIXRD и XRR.")
        self.clock_demo = action(examples, "Часы", lambda: dialog.demo(clock_demo=True))
        self.clock_demo.setToolTip("Общий сдвиг часов +24 с и корреляция ошибок меток 0,6 в серии GIXRD и XRR.")
        self.decay_demo = action(examples, "Затухание корреляции", lambda: dialog.demo(decay_demo=True))
        self.decay_demo.setToolTip("Часы с поправкой +24 с, ρ = 0,8 и τ = 60 с. Пауза внутри GIXRD и обратный ход XRR.")
        root.addLayout(examples)
        self.active.toggled.connect(self.toggle)
        dialog.film.mode.currentIndexChanged.connect(self.mode_changed)
        for spin in (self.repeats, *self.hkl, self.acceptance):
            spin.valueChanged.connect(dialog.invalidate)
        self.set_controls(False)

    def set_controls(self, active):
        for widget in (self.repeats, self.edit, self.refine, *self.hkl, self.acceptance, self.markers, self.logarithmic):
            widget.setEnabled(active)

    def change_scale(self):
        curve = self.dialog.curve
        curve.setLogMode(y=self.active.isChecked() and self.logarithmic.isChecked())
        curve.enableAutoRange(axis="y")

    def toggle(self, active):
        self.set_controls(active)
        self.change_scale()
        film = self.dialog.film
        film.epitaxial = active
        if active:
            film.mode.setCurrentIndex(3)
        film.refresh()

    def mode_changed(self, index):
        if index != 3:
            self.active.setChecked(False)

    def set_model(self, model):
        for spin, value in zip(self.hkl, model.hkl):
            spin.setValue(value)
        self.acceptance.setValue(model.sigma_parallel)
        self.repeats.setValue(model.repeats)
        self.active.setChecked(True)

    def model(self):
        from .epitaxy import Superlattice
        return Superlattice(tuple(spin.value() for spin in self.hkl), self.repeats.value(), self.acceptance.value())
