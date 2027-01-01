"""Preview bounded superlattice fits without mutating the open sample."""
from dataclasses import replace
from pathlib import Path
from threading import Event

import numpy as np
import pyqtgraph as pg
from periodictable.xsf import xray_wavelength
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractSpinBox, QHBoxLayout, QHeaderView, QTableWidgetItem, QVBoxLayout, QWidget

from .diffraction_dialog import CalculationDialog, action, field, table
from .diffraction_io import load_scan
from .energy_calibration import calibrated_wave
from .epitaxy import ScanInput, fit_epitaxy_series, simulated_superlattice, simulated_xrr
from .epitaxy_refinement import (OPTICAL_FIELDS, LayerVariable, ParameterSpace, optical_variables,
                                  suggested_variables, update_stack)
from .localization import tr
from .localized_widgets import PlotWidget, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QLineEdit
from .widgets import label
from .xrr import AXES, load_xrr
from .xray_dispersion import Dispersion, xray_energy


_NAMES = {"thickness_nm": "t, нм", "roughness_nm": "σ, нм", "strain_pct": "ε⊥, %",
          "density_e_a3": "ρₑ, e/Å³", "mu_cm": "μ, см⁻¹", "edge_shift_ev": "ΔE, эВ",
          "clock_offset_s": "Сдвиг часов, с"}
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
    limits = {"strain_pct": (-20, 20), "edge_shift_ev": (-100, 100)}
    box.setRange(*limits.get(field, (0, 1e7)))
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
        self.resize(1040, 770)
        self.phases = tuple(parent.phases)
        self.model, self.geometry = params["model"], params["geometry"]
        self.scans = [ScanInput(parent.caption.text(), parent.scan, self.geometry.incidence_deg,
                                energy_fwhm_ev=parent.energy_fwhm_ev, calibration=parent.energy_calibration,
                                time_min=parent.scan_time_min, timeline=parent.scan_timeline),
                      *parent.extra_gixrd_scans]
        self.xrr = list(parent.xrr_scans)
        self.params = params
        self.wavelength = params["wavelength"]
        self.correction_curves = parent.correction_curves
        self.stop_event = Event()
        self.progress = None
        self.fit = None
        self.profile_cache = None
        self.inputs = []
        self.pending_close = False
        self.saving = False
        previous = parent.refinement
        report = previous.refinement if previous is not None else None
        saved = {(e.variable.layer, e.variable.field): e for e in report.estimates} if report else {}
        loaded = parent.loaded_structure
        restored = None
        if not report and loaded and loaded[0] == parent.film.stack:
            restored = {(v.layer, v.field): v for v in loaded[1]}
        root = QVBoxLayout(self)
        self.panel = QWidget()
        root.addWidget(self.panel, 1)
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(0, 0, 0, 0)
        scans = QHBoxLayout()
        scans.addWidget(label("Сканы"))
        self.scan_picker = QComboBox()
        self.scan_picker.setAccessibleName("Сканы GIXRD и XRR")
        self.scan_picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.scan_picker.setMinimumContentsLength(18)
        scans.addWidget(self.scan_picker, 1)
        self.incidence_box = QWidget()
        incidence_layout = QHBoxLayout(self.incidence_box)
        incidence_layout.setContentsMargins(0, 0, 0, 0)
        self.incidence = field(incidence_layout, "α, °", 0, 89.9999, 0, 4)
        scans.addWidget(self.incidence_box)
        self.incidence.setSpecialValueText(tr("Задайте α"))
        self.incidence.setToolTip("Угол основного скана задаётся в «Слои периода…». Угол добавленного скана можно изменить здесь.")
        action(scans, "Добавить сканы…", self.open_scans)
        action(scans, "Добавить XRR…", lambda: self.open_scans(xrr=True))
        self.remove_scan = action(scans, "Убрать скан", self.drop_scan)
        layout.addLayout(scans)
        dispersion_row = QHBoxLayout()
        self.energy_model = QCheckBox("Табличная дисперсия")
        self.energy_model.setChecked(parent.dispersion_formula is not None)
        self.energy_model.setToolTip("Пересчитывает δ и μ по табличным f₁ и f₂ на длину волны каждого скана.")
        dispersion_row.addWidget(self.energy_model)
        dispersion_row.addWidget(label("Формула подложки"))
        self.substrate_formula = QLineEdit(parent.dispersion_formula or "")
        self.substrate_formula.setPlaceholderText("Формула подложки, например Si")
        self.substrate_formula.setAccessibleName("Формула подложки")
        self.substrate_formula.setMaximumWidth(128)
        dispersion_row.addWidget(self.substrate_formula)
        self.scan_wave = field(dispersion_row, "λ скана, Å", 0, 10, 0, 9)
        self.scan_wave.setSingleStep(.00001)
        self.scan_wave.setSpecialValueText(tr("Из файла / λ₁"))
        self.input_energy = field(dispersion_row, "E, эВ", 0, 30000, 0, 4)
        self.input_energy.setSpecialValueText("—")
        self.input_energy.setSingleStep(.1)
        self.input_energy.setToolTip("Ноль возвращает λ из файла. Энергию основного скана задают на вкладке излучения.")
        self.scan_energy = label("", "secondary")
        dispersion_row.addWidget(self.scan_energy)
        dispersion_row.addStretch()
        layout.addLayout(dispersion_row)
        band = QHBoxLayout()
        self.bandwidth = field(band, "FWHM энергии, эВ", 0, 100, 0, 4)
        self.bandwidth.setSingleStep(.1)
        self.bandwidth.setToolTip("Полная ширина на полувысоте для текущего скана. Ноль задаёт монохроматические линии.")
        self.shifts = QCheckBox("Сдвиги краёв по слоям")
        self.shifts.setChecked(any(layer.edge_symbol for layer in self.geometry.layers))
        band.addWidget(self.shifts)
        self.calibrate = action(band, "Калибровка…", self.edit_calibration)
        self.calibrate.setToolTip("Задать общий эталон и выбрать сканы для поправки энергии.")
        self.shift_hint = label("ΔE > 0 сдвигает край к большей энергии. Без флажка строки сдвиг фиксирован.", "secondary")
        self.shift_hint.setWordWrap(True)
        band.addWidget(self.shift_hint, 1)
        layout.addLayout(band)
        self.detector_settings = QWidget()
        detector_row = QHBoxLayout(self.detector_settings)
        detector_row.setContentsMargins(0, 0, 0, 0)
        self.low_angle = field(detector_row, "2θ min, °", 0, 180, 0, 4)
        self.high_angle = field(detector_row, "2θ max, °", 0, 180, 180, 4)
        self.file_doublet = QCheckBox("Дублет из файла")
        detector_row.addWidget(self.file_doublet)
        detector_row.addStretch()
        layout.addWidget(self.detector_settings)
        self.xrr_controls = QWidget()
        settings = QHBoxLayout(self.xrr_controls)
        settings.setContentsMargins(0, 0, 0, 0)
        settings.addWidget(label("Координата XRR"))
        self.xrr_axis = QComboBox()
        self.xrr_axis.addItems(("2θ, °", "α, °", "Qz, Å⁻¹"))
        self.xrr_axis.setAccessibleName("Координата XRR")
        settings.addWidget(self.xrr_axis)
        self.xrr_normalized = QCheckBox("Нормированное R")
        self.xrr_normalized.setToolTip("Для файла без 1σ. Использовать 3 % от R и абсолютный порог 10⁻⁶.")
        settings.addWidget(self.xrr_normalized)
        self.xrr_resolution = field(settings, "FWHM α, °", 0, 1, 0, 4)
        self.xrr_resolution.setToolTip("Гауссово разрешение по углу падения. Ноль отключает свёртку.")
        self.xrr_footprint = field(settings, "α полного освещения, °", 0, 10, 0, 4)
        self.xrr_footprint.setToolTip("Угол, начиная с которого пучок полностью попадает на образец. Ноль для скорректированных данных.")
        settings.addStretch()
        layout.addWidget(self.xrr_controls)
        tools = QHBoxLayout()
        tools.addWidget(label("Параметры одного периода"))
        tools.addStretch()
        self.offset = action(tools, "Сместить старт", self.offset_example)
        self.offset.setVisible(parent.epitaxy.example and len(self.geometry.layers) == 2)
        self.offset.setToolTip("Учебный пример. Меняются только начальные значения подбора.")
        self.demo_scans = action(tools, "Сканы симулятора", self.load_demo_scans)
        self.demo_scans.setVisible(parent.epitaxy.example)
        self.demo_xrr = action(tools, "XRR симулятора", self.load_demo_xrr)
        self.demo_xrr.setVisible(parent.epitaxy.example)
        action(tools, "Выбрать все", lambda: self.select(True))
        action(tools, "Снять выбор", lambda: self.select(False))
        layout.addLayout(tools)
        optical = QHBoxLayout()
        self.optical = QCheckBox("Уточнять электронную плотность и поглощение")
        optical.addWidget(self.optical)
        optical.addStretch()
        self.anomalous = QCheckBox("f′ и f″ в GIXRD")
        self.anomalous.setChecked(parent.anomalous)
        self.anomalous.setToolTip("Добавляет f′ + i f″ к f₀ каждого элемента. Оптические поля GIXRD и XRR используют дисперсию в обоих режимах.")
        optical.addWidget(self.anomalous)
        self.spectra = action(optical, "Спектры f′, f″…", self.open_spectra)
        self.clear_curves = action(optical, "Сброс CSV", self.reset_curves)
        self.spectra.setToolTip("Графики поправок и F(hkl) по энергии. Импорт экспериментальных f′ и f″.")
        self.compare = QCheckBox("Сравнить с f₀")
        self.compare.setToolTip("Та же структура и оптика. Масштаб и фон повторно подобраны для f₀.")
        optical.addWidget(self.compare)
        optical.addStretch()
        self.reference_label = label("", "secondary")
        optical.addWidget(self.reference_label)
        layout.addLayout(optical)
        self.grid = table(("Слой", "Параметр", "Старт", "Мин.", "Макс.", "Результат", "1σ", "Оценка"))
        self.grid.setMinimumHeight(202)
        self.grid.setAccessibleName(tr("Параметры одного периода"))
        self.grid.setSelectionMode(self.grid.SelectionMode.NoSelection)
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for col, width in enumerate((154, 96, 114, 114, 114, 100, 84)):
            self.grid.setColumnWidth(col, width)
        variables = suggested_variables(self.geometry, self.model.repeats) + optical_variables(self.geometry, self.primary)
        self.edge_elements = {}
        variables += tuple(LayerVariable(i, "edge_shift_ev", min(-5., layer.edge_shift_ev),
                                         max(5., layer.edge_shift_ev)) for i, layer in enumerate(self.geometry.layers))
        self.optical.setChecked(any(field in OPTICAL_FIELDS for _, field in (restored or saved)))
        self.grid.setRowCount(len(variables))
        for i, v in enumerate(variables):
            estimate = saved.get((v.layer, v.field))
            if estimate is not None:
                v = estimate.variable
            elif restored is not None:
                v = restored.get((v.layer, v.field), v)
            name = self.identify(v)
            selected = QCheckBox(name)
            shift = v.field == "edge_shift_ev"
            active = v.layer is not None and v.field not in OPTICAL_FIELDS and shift == parent.epitaxy.shift_example
            if restored is not None:
                active = (v.layer, v.field) in restored
            selected.setChecked(estimate is not None if report else active)
            selected.setAccessibleName(name + " · " + tr(_NAMES[v.field]))
            selected.setToolTip(name)
            self.grid.setCellWidget(i, 0, selected)
            self.grid.setItem(i, 1, QTableWidgetItem(tr(_NAMES[v.field])))
            if shift:
                layer = self.geometry.layers[v.layer]
                chooser = QComboBox()
                chooser.setAccessibleName(name + " · " + tr("Элемент химического сдвига"))
                chooser.setToolTip("Выберите элемент слоя. Значения ΔE и границы задаются в эВ.")
                if layer.phase not in (None, -1) and layer.phase < len(self.phases):
                    for symbol in sorted(set(self.phases[layer.phase].symbols)):
                        chooser.addItem(f"ΔE · {symbol}", symbol)
                    if layer.edge_symbol:
                        chooser.setCurrentIndex(chooser.findData(layer.edge_symbol))
                chooser.currentIndexChanged.connect(self.invalidate)
                self.grid.setCellWidget(i, 1, chooser)
                self.edge_elements[v.layer] = chooser
            start = estimate.value if estimate is not None else v.value(self.geometry, self.primary)
            if v.field in OPTICAL_FIELDS:
                tip = tr("Эффективная электронная плотность, эквивалентная αкр при λ₁."
                         if v.field == "density_e_a3" else "Линейный коэффициент поглощения при λ₁.")
                self.grid.item(i, 1).setToolTip(tip)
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
        self.scan_metrics = label("", "secondary")
        layout.addWidget(self.scan_metrics)
        self.status = label("", "secondary")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.analysis = QWidget()
        checks = QHBoxLayout(self.analysis)
        checks.setContentsMargins(0, 0, 0, 0)
        checks.addWidget(label("Диагностика результата"))
        checks.addStretch()
        self.residuals = action(checks, "Невязки…", self.show_residuals)
        self.uncertainty = action(checks, "Вклады в 1σ…", self.show_uncertainty)
        self.diagnostics = action(checks, "Связи параметров…", self.show_diagnostics)
        self.profile_button = action(checks, "Профиль Δχ²…", self.show_profile)
        root.addWidget(self.analysis)
        footer = QHBoxLayout()
        self.close_button = action(footer, "Отмена", self.reject)
        self.save_series_button = action(footer, "Сохранить серию…", self.save_series)
        self.save_series_button.setToolTip("Файл .rfefit содержит измерения, ячейки CIF, настройки и последний результат.")
        self.stop = action(footer, "Остановить", self.request_stop)
        self.stop.hide()
        footer.addStretch()
        self.run_button = action(footer, "Уточнить", self.run, "primary")
        self.apply = action(footer, "Применить результат", self.accept)
        root.addLayout(footer)
        self.timer.timeout.connect(self.show_progress)
        self.scan_picker.currentIndexChanged.connect(self.show_scan)
        self.incidence.valueChanged.connect(self.edit_incidence)
        self.xrr_axis.currentIndexChanged.connect(self.edit_xrr)
        self.xrr_normalized.toggled.connect(self.edit_xrr)
        self.xrr_resolution.valueChanged.connect(self.edit_xrr)
        self.xrr_footprint.valueChanged.connect(self.edit_xrr)
        self.energy_model.toggled.connect(self.toggle_dispersion)
        self.substrate_formula.textChanged.connect(self.invalidate)
        self.scan_wave.valueChanged.connect(self.edit_wavelength)
        self.input_energy.valueChanged.connect(self.edit_energy)
        self.bandwidth.valueChanged.connect(self.edit_bandwidth)
        self.shifts.toggled.connect(self.toggle_shifts)
        self.anomalous.toggled.connect(self.invalidate)
        self.compare.toggled.connect(self.show_scan)
        self.low_angle.valueChanged.connect(self.edit_detector)
        self.high_angle.valueChanged.connect(self.edit_detector)
        self.file_doublet.toggled.connect(self.edit_detector)
        self.optical.toggled.connect(self.invalidate)
        self.refresh_scans(1 if parent.epitaxy.shift_example and len(self.scans) > 1 else 0)
        self.invalidate()
        if report:
            self.present(previous)

    def showEvent(self, event):
        super().showEvent(event)
        if self.shifts.isChecked():
            self.grid.scrollToBottom()

    @property
    def primary(self):
        try:
            return calibrated_wave(self.wavelength, self.scans[0].calibration, minutes=self.scans[0].time_min)
        except ValueError:
            # Keep the editor accessible for removing a now-invalid calibration
            # after λ₁ changes. The solver still validates every selected line.
            return self.wavelength

    def parameter_name(self, variable):
        if variable.field == "edge_shift_ev":
            return f"ΔE · {self.fit.geometry.layers[variable.layer].edge_symbol} (eV)"
        return tr(_NAMES[variable.field])

    def edit_calibration(self):
        from .energy_calibration_dialog import CalibrationDialog
        try:
            editor = CalibrationDialog(self)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if editor.exec():
            entries = [replace(s, calibration=editor.calibration if check.isChecked() else None,
                               time_min=editor.scan_minutes(i), timeline=editor.clocks[i])
                       for i, (s, check) in enumerate(zip((*self.scans, *self.xrr), editor.selected, strict=True))]
            if any((a.calibration, a.time_min, a.timeline) != (b.calibration, b.time_min, b.timeline)
                   for a, b in zip((*self.scans, *self.xrr), entries)):
                self.scans, self.xrr = entries[:len(self.scans)], entries[len(self.scans):]
                if editor.calibration:
                    with QSignalBlocker(self.energy_model):
                        self.energy_model.setChecked(True)
                self.refresh_scans(self.scan_picker.currentIndex())
                self.invalidate()
        editor.deleteLater()

    def show_diagnostics(self):
        from .fit_diagnostics import FitDiagnosticsDialog
        dialog = FitDiagnosticsDialog(self, self.fit.refinement)
        dialog.exec()
        dialog.deleteLater()

    def show_residuals(self):
        from .residual_dialog import ResidualDialog
        dialog = ResidualDialog(self, self.fit)
        dialog.exec()
        dialog.deleteLater()

    def save_series(self):
        from .series_dialog import snapshot
        from .structure_series import save_series
        try:
            series = snapshot(self)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить серию…", "structure.rfefit", "RFE Studio (*.rfefit)")
        if not path:
            return
        if not path.lower().endswith(".rfefit"):
            path += ".rfefit"
            if Path(path).exists():
                self.status.setText("Файл .rfefit уже существует. Выберите его явно или укажите другое имя.")
                return
        self.saving = True
        self.start("Сохранение серии…", lambda: save_series(path, series),
                   lambda _: self.status.setText(tr("Серия сохранена в {0}").format(path)))

    def show_profile(self):
        from .profile_dialog import ProfileDialog
        dialog = ProfileDialog(self, self.fit.refinement, self.profile_cache)
        accepted = dialog.exec()
        self.profile_cache = dialog.cache
        if accepted and dialog.start_values:
            self.use_profile_start(dialog.start_values)
        dialog.deleteLater()

    def use_profile_start(self, values):
        report = self.fit.refinement
        starts = {(e.variable.layer, e.variable.field): x
                  for e, x in zip(report.estimates, values, strict=True)}
        if report.clock:
            clock = replace(self.series_clock(), offset_s=starts[None, "clock_offset_s"])
            reference = next(scan.calibration for scan in (*self.scans, *self.xrr) if scan.calibration)
            scale = replace(reference, clock=clock)

            def rebase(scan):
                return replace(scan, calibration=scale) if scan.calibration else scan

            self.scans = list(map(rebase, self.scans))
            self.xrr = list(map(rebase, self.xrr))
        for variable, selected, initial, *_ in self.inputs:
            if selected.isChecked():
                with QSignalBlocker(initial):
                    initial.setValue(starts[variable.layer, variable.field])
        self.invalidate()
        self.status.setText("Старт взят из профиля. Нажмите «Уточнить» для новой подгонки.")

    def show_uncertainty(self):
        from .energy_calibration_dialog import UncertaintyDialog
        cal = next(s.calibration for s in (*self.scans, *self.xrr) if s.calibration)
        dialog = UncertaintyDialog(self, self.fit, cal)
        dialog.exec()
        dialog.deleteLater()

    def identify(self, variable):
        if variable.field == "clock_offset_s":
            return tr("Вся серия")
        if variable.layer is None:
            return tr("Подложка")
        phase = self.geometry.layers[variable.layer].phase
        name = self.phases[phase].label.rsplit(" · ", 1)[-1] if phase is not None and phase >= 0 else "—"
        return f"{variable.layer + 1} · {name}"

    def refresh_scans(self, index):
        with QSignalBlocker(self.scan_picker):
            self.scan_picker.clear()
            for i, entry in enumerate(self.scans, 1):
                angle = f"α {entry.incidence_deg:g}°" if entry.incidence_deg else tr("Задайте α")
                wave = self.wavelength if i == 1 else entry.effective_wavelength(self.wavelength)
                self.scan_picker.addItem(f"{i} · {angle} · {wave:.9g} Å · {entry.name}")
            for entry in self.xrr:
                wave = entry.effective_wavelength(self.wavelength)
                self.scan_picker.addItem(f"XRR · {wave:.9g} Å · {entry.name}")
            self.scan_picker.setCurrentIndex(index)

    def edit_incidence(self, value):
        index = self.scan_picker.currentIndex()
        if 0 < index < len(self.scans):
            self.scans[index] = replace(self.scans[index], incidence_deg=value)
            self.refresh_scans(index)
            self.invalidate()

    def drop_scan(self):
        index = self.scan_picker.currentIndex()
        if index > 0:
            if index < len(self.scans):
                self.scans.pop(index)
            else:
                self.xrr.pop(index - len(self.scans))
            self.refresh_scans(min(index, len(self.scans) + len(self.xrr) - 1))
            self.invalidate()

    def open_scans(self, xrr=False):
        paths, _ = QFileDialog.getOpenFileNames(self, "Добавить XRR…" if xrr else "Добавить сканы GIXRD")
        if not paths:
            return

        def work():
            result = []
            for path in paths:
                name = Path(path).name
                try:
                    if xrr:
                        result.append(load_xrr(path))
                    else:
                        scan = load_scan(path)
                        result.append(ScanInput(name, scan, scan.incidence_deg or 0))
                except (ValueError, OSError) as exc:
                    raise ValueError(f"{name} · {tr(str(exc))}") from exc
            return result

        self.start("Чтение измерения…", work, lambda entries: self.append_scans(entries, xrr=xrr))

    def load_demo_scans(self):
        energy_model = self.energy_model.isChecked()

        def work():
            result = []
            for seed, angle in ((43, 0.24), (44, 0.38)):
                scan, *_ = simulated_superlattice(seed, incidence_deg=angle, energy_model=energy_model)
                result.append(ScanInput(tr("Симулятор Si / SiGe"), scan, angle, use_file_doublet=energy_model))
            return result

        self.start("Моделирование смеси…", work, self.append_scans)

    def load_demo_xrr(self):
        self.start("Чтение измерения…", simulated_xrr, lambda entry: self.append_scans((entry,), xrr=True))

    def append_scans(self, entries, xrr=False):
        if self.pending_close:
            return
        scans = self.xrr if xrr else self.scans
        previous_count = len(scans)
        for entry in entries:
            if not any(np.array_equal(entry.scan.angle, s.scan.angle) and
                       np.array_equal(entry.scan.intensity, s.scan.intensity) for s in scans):
                scans.append(entry)
        if len(scans) == previous_count:
            self.status.setText("Эти сканы уже добавлены.")
            return
        if any(not np.isclose(entry.effective_wavelength(self.wavelength), self.wavelength, rtol=0, atol=1e-8)
               for entry in scans[previous_count:]):
            with QSignalBlocker(self.energy_model):
                self.energy_model.setChecked(True)
        self.refresh_scans(previous_count + (len(self.scans) if xrr else 0))
        self.invalidate()

    def edit_bandwidth(self, value):
        i = self.scan_picker.currentIndex()
        data = self.scans if i < len(self.scans) else self.xrr
        if data is self.xrr:
            i -= len(self.scans)
        data[i] = replace(data[i], energy_fwhm_ev=value)
        if value:
            with QSignalBlocker(self.energy_model):
                self.energy_model.setChecked(True)
        self.invalidate()

    def toggle_shifts(self, enabled):
        if enabled:
            with QSignalBlocker(self.energy_model):
                self.energy_model.setChecked(True)
        self.invalidate()
        if enabled:
            self.grid.scrollToBottom()

    def toggle_dispersion(self, enabled):
        if not enabled:
            with QSignalBlocker(self.shifts):
                self.shifts.setChecked(False)
        self.invalidate()

    def edit_energy(self, energy):
        if energy and xray_wavelength(energy / 1000) > 10:
            self.status.setText("Табличная дисперсия доступна до 30 кэВ при λ не более 10 Å.")
            self.show_scan()
            return
        self.edit_wavelength(float(xray_wavelength(energy / 1000)) if energy else 0)

    def edit_wavelength(self, value):
        i = self.scan_picker.currentIndex()
        if i >= len(self.scans):
            position = i - len(self.scans)
            self.xrr[position] = replace(self.xrr[position], wavelength=value or None)
        elif i > 0:
            self.scans[i] = replace(self.scans[i], wavelength=value or None, use_file_doublet=False)
        else:
            return
        if value and not np.isclose(value, self.wavelength, rtol=0, atol=1e-8):
            with QSignalBlocker(self.energy_model):
                self.energy_model.setChecked(True)
        self.refresh_scans(i)
        self.invalidate()

    def edit_detector(self):
        i = self.scan_picker.currentIndex()
        if 0 < i < len(self.scans):
            self.scans[i] = replace(self.scans[i], limits=(self.low_angle.value(), self.high_angle.value()),
                                    use_file_doublet=self.file_doublet.isChecked())
            self.invalidate()

    def edit_xrr(self):
        index = self.scan_picker.currentIndex() - len(self.scans)
        if index >= 0:
            self.xrr[index] = replace(self.xrr[index], axis=AXES[self.xrr_axis.currentIndex()],
                                      normalized=self.xrr_normalized.isChecked(),
                                      resolution_deg=self.xrr_resolution.value(),
                                      footprint_deg=self.xrr_footprint.value())
            self.invalidate()

    def select(self, checked):
        for i, (_, selected, *_) in enumerate(self.inputs):
            with QSignalBlocker(selected):
                selected.setChecked(checked and not self.grid.isRowHidden(i))
        self.invalidate()

    def offset_example(self):
        if self.parent().epitaxy.shift_example:
            self.shifts.setChecked(True)
            for variable, selected, box, *_ in self.inputs:
                with QSignalBlocker(selected), QSignalBlocker(box):
                    selected.setChecked(variable.field == "edge_shift_ev")
                    if variable.field == "edge_shift_ev":
                        box.setValue(0)
            self.invalidate()
            return
        for (_, selected, box, *_), value in zip(self.inputs, (5.16, 0.33, -0.12, 3.89, 0.44, 1.90, 0.13)):
            with QSignalBlocker(box):
                box.setValue(value)
            with QSignalBlocker(selected):
                selected.setChecked(True)
        if self.optical.isChecked():
            for variable, selected, box, *_ in self.inputs:
                if variable.field in OPTICAL_FIELDS:
                    value = variable.value(self.geometry, self.primary)
                    factors = (0.96, 1.04) if variable.field == "density_e_a3" else (1.27, 0.8)
                    with QSignalBlocker(box), QSignalBlocker(selected):
                        box.setValue(value * factors[variable.layer])
                        selected.setChecked(True)
        self.invalidate()

    def invalidate(self):
        self.analysis.hide()
        self.profile_cache = None
        self.grid.horizontalHeaderItem(6).setText("1σ")
        self.reference_label.setText(f"λ₁ = {self.primary:.8g} Å")
        count_cal = sum(e.calibration is not None for e in (*self.scans, *self.xrr))
        self.calibrate.setText(tr("Калибровка…") if not count_cal else tr("Калибровка ({0})…").format(count_cal))
        self.fit = None
        self.apply.setEnabled(False)
        self.optical.setEnabled(bool(self.xrr))
        self.optical.setToolTip("Добавляет ρₑ и μ для каждого слоя. Выберите параметры, для которых есть чувствительность."
                                if self.xrr else "Для уточнения электронной плотности и поглощения добавьте скан XRR.")
        if not self.xrr and self.optical.isChecked():
            with QSignalBlocker(self.optical):
                self.optical.setChecked(False)
        optical = self.optical.isChecked()
        show_shifts = self.shifts.isChecked() and self.energy_model.isChecked()
        self.shift_hint.setVisible(show_shifts)
        count = 0
        visible = 0
        for i, (variable, selected, *boxes) in enumerate(self.inputs):
            shift = variable.field == "edge_shift_ev"
            hidden = (variable.field in OPTICAL_FIELDS and not optical) or (shift and not show_shifts)
            self.grid.setRowHidden(i, hidden)
            if hidden:
                with QSignalBlocker(selected):
                    selected.setChecked(False)
            visible += int(not hidden)
            active = selected.isChecked()
            count += int(active)
            for box in boxes:
                box.setEnabled(active or (shift and box is boxes[0]))
            for col in (5, 6):
                self.grid.setItem(i, col, QTableWidgetItem("—"))
            self.grid.setItem(i, 7, QTableWidgetItem("—" if active else tr("Фиксировано")))
            if not active and not shift:
                with QSignalBlocker(boxes[0]):
                    boxes[0].setValue(variable.value(self.geometry, self.primary))
        clock = self.series_clock()
        self.run_button.setEnabled(count > 0 or bool(clock and clock.refine))
        self.summary.setText(tr("Выбрано {0} из {1} · остальные параметры фиксированы.").format(count, visible))
        if clock and clock.refine:
            self.summary.setText(self.summary.text() + "  " + tr("Уточняется общий сдвиг часов от {0} до {1} с.").format(
                f"{clock.lower_s:g}", f"{clock.upper_s:g}"))
        self.status.setText("Укажите старт и границы. Изменения попадут в структуру после применения результата.")
        self.show_scan()

    def series_clock(self):
        return next((s.calibration.clock for s in (*self.scans, *self.xrr) if hasattr(s.calibration, "clock")), None)

    def result_entries(self):
        # Keep the original start and raw times in the editor until the user applies the fit.
        if not self.fit or not self.fit.refinement.clock:
            return self.scans, self.xrr
        scale = next(s.calibration for s in (*self.scans, *self.xrr) if s.calibration)
        scale = replace(scale, clock=replace(scale.clock, offset_s=self.fit.refinement.clock.value))
        def corrected(entries):
            return [replace(e, calibration=scale) if e.calibration else e for e in entries]
        return corrected(self.scans), corrected(self.xrr)

    def show_scan(self):
        index = self.scan_picker.currentIndex()
        if index < 0:
            return
        self.remove_scan.setEnabled(index > 0)
        is_xrr = index >= len(self.scans)
        spectral = self.energy_model.isChecked()
        self.substrate_formula.setEnabled(spectral)
        self.anomalous.setEnabled(spectral)
        self.spectra.setEnabled(spectral)
        self.clear_curves.setVisible(spectral and bool(self.correction_curves))
        self.compare.setEnabled(spectral and self.anomalous.isChecked() and not is_xrr and self.fit is not None)
        self.detector_settings.setVisible(spectral and not is_xrr and index > 0)
        scans, xrr = self.result_entries()
        data = xrr[index - len(scans)] if is_xrr else scans[index]
        wave = data.effective_wavelength(self.wavelength) if index else self.wavelength
        with QSignalBlocker(self.scan_wave):
            self.scan_wave.setValue((data.wavelength or 0) if index else self.wavelength)
        self.scan_wave.setEnabled(index > 0)
        energy = xray_energy(wave) * 1000
        with QSignalBlocker(self.input_energy):
            self.input_energy.setValue(energy if energy <= 30000.00005 else 0)
        self.input_energy.setEnabled(index > 0)
        with QSignalBlocker(self.bandwidth):
            self.bandwidth.setValue(data.energy_fwhm_ev)
        self.scan_energy.setText(f"{wave:.9g} Å")
        if data.calibration:
            try:
                offset, sigma = data.calibration.correction(energy, data.time_min)
                clock = data.timeline if getattr(data.calibration, "drift", False) else None
                stamp = f" · t = {data.time_min + data.calibration.clock.offset_s / 60:g} min" if clock else ""
                self.scan_energy.setText(f"→ {energy + offset:.4f} ± {sigma:.3g} eV{stamp}")
            except ValueError as exc:
                self.scan_energy.setText("⚠ " + tr("Калибровка…"))
                self.status.setText(str(exc))
        self.incidence.setEnabled(0 < index < len(self.scans))
        self.incidence_box.setVisible(not is_xrr)
        self.xrr_controls.setVisible(is_xrr)
        self.curve.clear()
        if self.curve.getAxis("left").logMode != is_xrr:
            # The linear range can contain counts too large to interpret as log coordinates.
            self.curve.setYRange(0, 1, padding=0)
            self.curve.setLogMode(y=is_xrr)
        self.curve.setLabel("bottom", "α, °" if is_xrr else "2θ, °")
        self.curve.setLabel("left", "R" if is_xrr and self.xrr[index - len(self.scans)].normalized else "Интенсивность")
        if is_xrr:
            self.show_xrr(index - len(self.scans))
            self.curve.enableAutoRange()
            return
        entry = self.scans[index]
        with QSignalBlocker(self.incidence):
            self.incidence.setValue(entry.incidence_deg)
        window = self.params["limits"]
        if spectral and index:
            window = entry.limits or (float(entry.scan.angle[0]), float(entry.scan.angle[-1]))
            with QSignalBlocker(self.low_angle), QSignalBlocker(self.high_angle), QSignalBlocker(self.file_doublet):
                self.low_angle.setValue(window[0])
                self.high_angle.setValue(window[1])
                self.file_doublet.setChecked(entry.use_file_doublet)
            self.file_doublet.setEnabled(entry.scan.doublet is not None and
                                         np.isclose(wave, entry.scan.doublet.alpha1, rtol=0, atol=1e-6))
        if self.fit is None:
            x = entry.scan.angle
            lo, hi = window
            keep = (x >= lo) & (x <= hi)
            self.curve.plot(x[keep], entry.scan.intensity[keep], pen="#56e0c3", name=tr("Измерение"))
            self.scan_metrics.setText(tr("Точек в интервале 2θ · {0}").format(np.count_nonzero(keep)))
        else:
            detail = self.fit.scans[index] if self.fit.scans else None
            fit = detail.fit if detail else self.fit
            initial = detail.initial_curve if detail else fit.refinement.initial_curve
            rwp = detail.initial_rwp if detail else fit.refinement.initial_rwp
            self.draw_comparison(fit, initial, rwp)
            self.compare.setEnabled(fit.ordinary_curve is not None)
            if fit.ordinary_curve is not None:
                self.scan_metrics.setText(f"{self.scan_metrics.text()}   ·   Rwp (f₀) {fit.ordinary_rwp:.3%}")
                if self.compare.isChecked():
                    self.curve.plot(fit.angle, fit.ordinary_curve, pen=pg.mkPen("#86bcff", width=1.5,
                                    style=Qt.PenStyle.DotLine), name=tr("Только f₀"))
        self.curve.enableAutoRange()

    def show_xrr(self, index):
        entry = self.xrr[index]
        with QSignalBlocker(self.xrr_axis), QSignalBlocker(self.xrr_normalized), \
                QSignalBlocker(self.xrr_resolution), QSignalBlocker(self.xrr_footprint):
            self.xrr_axis.setCurrentIndex(AXES.index(entry.axis))
            self.xrr_normalized.setChecked(entry.normalized)
            self.xrr_resolution.setValue(entry.resolution_deg)
            self.xrr_footprint.setValue(entry.footprint_deg)
        self.xrr_normalized.setEnabled(entry.uncertainty is None)
        if self.fit is None:
            try:
                alpha = entry.coordinates(entry.effective_wavelength(self.wavelength))
            except ValueError as exc:
                self.scan_metrics.setText(str(exc))
                return
            self.curve.plot(alpha, entry.scan.intensity, pen="#56e0c3", name=tr("Измерение"))
            weights = tr("1σ из файла" if entry.uncertainty is not None
                         else "Модель погрешности R" if entry.normalized else "Пуассоновские веса")
            self.scan_metrics.setText(f"{weights} · " + tr("Точек XRR · {0}").format(len(alpha)))
        else:
            detail = self.fit.xrr[index]
            self.draw_comparison(detail.fit, detail.initial_curve, detail.initial_rwp)

    def draw_comparison(self, fit, initial, rwp):
        self.curve.plot(fit.angle, fit.observed, symbol="o", symbolSize=3, pen=None,
                        symbolPen=None, symbolBrush="#56e0c3", name=tr("Измерение"))
        self.curve.plot(fit.angle, initial, pen=pg.mkPen("#ada3ff", style=Qt.PenStyle.DashLine),
                        name=tr("До уточнения"))
        self.curve.plot(fit.angle, fit.calculated, pen=pg.mkPen("#ffb960", width=2), name=tr("После уточнения"))
        self.scan_metrics.setText(tr("Rwp скана {0} → {1} · масштаб {2} · точек {3}").format(
            f"{rwp:.3%}", f"{fit.rwp:.3%}", f"{fit.scale:.6g}", len(fit.angle)))

    def starting_point(self):
        variables, start = [], []
        layers = list(self.geometry.layers)
        enabled = self.shifts.isChecked() and self.energy_model.isChecked()
        for v, selected, initial, low, high in self.inputs:
            if v.field == "edge_shift_ev":
                symbol = self.edge_elements[v.layer].currentData() if enabled else ""
                layers[v.layer] = replace(layers[v.layer], edge_symbol=symbol or "",
                                          edge_shift_ev=initial.value() if enabled else 0.)
            if selected.isChecked():
                variables.append(replace(v, lower=low.value(), upper=high.value()))
                start.append(initial.value())
        stack = replace(self.geometry, layers=tuple(layers))
        return update_stack(stack, variables, start, self.primary), tuple(variables)

    def dispersion(self, geometry):
        return Dispersion.from_stack(geometry, self.phases, self.substrate_formula.text(),
                                     anomalous=self.anomalous.isChecked(), curves=self.correction_curves)

    def reset_curves(self):
        self.correction_curves = ()
        self.invalidate()

    def open_spectra(self):
        from .edge_dialog import EdgeDialog
        from .edge_scan import series_lines
        try:
            geometry = self.fit.geometry if self.fit is not None else self.starting_point()[0]
            scans, xrr = self.result_entries()
            lines = tuple(series_lines(scans, xrr, self.wavelength, self.params["wavelength2"]))
            viewer = EdgeDialog(self, geometry, self.phases, self.model, self.dispersion(geometry), lines)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if viewer.exec() and self.correction_curves != viewer.dispersion.curves:
            self.correction_curves = viewer.dispersion.curves
            self.invalidate()
        viewer.deleteLater()

    def run(self):
        self.invalidate()
        try:
            geometry, variables = self.starting_point()
            ParameterSpace(geometry, variables, self.model.repeats, self.primary, self.series_clock())
            dispersion = self.dispersion(geometry) if self.energy_model.isChecked() else None
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.stop_event.clear()
        self.progress = None
        self.stop.setEnabled(True)
        self.stop.show()
        self.run_button.setEnabled(False)
        params = dict(self.params, geometry=geometry, variables=variables, capture_profile=True,
                      cancel=self.stop_event, progress=self.record_progress, xrr=tuple(self.xrr), dispersion=dispersion)
        scans = tuple(self.scans)
        self.start("Уточнение структуры…", lambda: fit_epitaxy_series(scans, self.phases, **params), self.present)

    def start(self, message, work, callback):
        self.progress = None
        self.save_series_button.setEnabled(False)
        self.analysis.setEnabled(False)
        self.apply.setEnabled(False)
        self.run_button.setEnabled(False)
        super().start(message, work, callback)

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
        if self.saving:
            self.status.setText("Дождитесь сохранения серии.")
            return
        if self.timer.isActive():
            self.pending_close = True
            self.request_stop()
        else:
            super().reject()

    def complete(self):
        super().complete()
        if not self.timer.isActive():
            self.saving = False
            self.analysis.setEnabled(True)
            self.apply.setEnabled(self.fit is not None)
            self.save_series_button.setEnabled(True)
            self.stop.hide()
            clock = self.series_clock()
            self.run_button.setEnabled(bool(clock and clock.refine) or
                                       any(selected.isChecked() for _, selected, *_ in self.inputs))
            if self.pending_close:
                super().reject()

    def present(self, fit):
        if self.stop_event.is_set():
            self.status.setText("Уточнение остановлено. Исходная структура сохранена.")
            return
        self.fit = fit
        report = fit.refinement
        self.residuals.setVisible(bool(report.residuals))
        self.profile_button.setVisible(report.profile_problem is not None)
        self.analysis.show()
        calibrated = any(e.calibration is not None for e in report.estimates)
        self.uncertainty.setVisible(calibrated)
        self.diagnostics.setVisible(len(report.estimates) > 1 or report.clock is not None)
        self.grid.horizontalHeaderItem(6).setText(tr("1σ общая") if calibrated else "1σ")
        rows = [i for i, (_, selected, *_) in enumerate(self.inputs) if selected.isChecked()]
        layers = (item for item in report.estimates if item.variable.field != "clock_offset_s")
        for i, e in zip(rows, layers, strict=True):
            self.grid.setItem(i, 5, QTableWidgetItem(f"{e.value:.6g}"))
            self.grid.setItem(i, 6, QTableWidgetItem("—" if e.stderr is None else f"{e.stderr:.3g}"))
            if calibrated:
                hint = tr("Подгонка {0} · шкала {1}").format(f"{e.statistical:.4g}", f"{e.calibration:.4g}")
                if e.timing is not None:
                    hint += " · " + tr("1σ времени") + f" {e.timing:.4g}"
                self.grid.item(i, 6).setToolTip(hint)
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
        if fit.scans:
            if fit.xrr:
                self.summary.setText(f"GIXRD {len(fit.scans)} + XRR {len(fit.xrr)} · {self.summary.text()}")
            else:
                self.summary.setText(tr("Сканов {0} · {1}").format(len(fit.scans), self.summary.text()))
        if report.clock:
            e = report.clock
            sigma = f" ± {e.stderr:.3g}" if e.stderr is not None else ""
            self.summary.setText(self.summary.text() + f"  ·  Δt = {e.value:+.5g}{sigma} s  ·  " + tr(_STATUS[e.status]))
        self.show_scan()
        self.status.setText("Проверьте выделенные оценки. Наведите указатель на оценку, чтобы увидеть связь параметров."
                            if report.warning else "1σ — локальная оценка. Проверьте устойчивость при другом старте.")
        if calibrated and not report.warning:
            self.status.setText("Общая 1σ учитывает калибровку. В «Вклады в 1σ…» показаны погрешности и разности сдвигов.")
        self.apply.setEnabled(True)
