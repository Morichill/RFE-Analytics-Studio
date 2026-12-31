"""Preview the energy scale and its uncertainties without changing the source scans."""
from math import ceil, log10, sqrt
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QAbstractItemView, QHBoxLayout, QHeaderView, QTableWidgetItem, QVBoxLayout, QWidget

from .clock_preview import CorrelationDialog, correlation_fields
from .diffraction_dialog import action, field, fill, table
from .energy_calibration import (ClockSettings, EnergyCalibration, EnergyTrace, MultiPointCalibration, ReferencePoint, Timeline, calibrated_wave,
                                 locate_edge, point_values, read_points, read_reference)
from .localization import tr
from .localized_widgets import PlotWidget, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QLineEdit, QTabWidget
from .reference_audit_dialog import ReferenceAuditDialog
from .widgets import button, label
from .xray_dispersion import MAX_EV, line_energy


class PointEditor(QWidget):
    changed = Signal()

    def __init__(self, previous, name):
        super().__init__()
        self.name = name
        self.source = ""
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.quadratic = QCheckBox("Квадратичная шкала")
        self.drift = QCheckBox("Дрейф во времени")
        self.time_squared = QCheckBox("Член t²")
        self.time_squared.setToolTip("Квадратичный дрейф во времени. Измерьте эталоны минимум в три момента времени.")
        self.quadratic.setChecked(previous.quadratic if previous else False)
        self.drift.setChecked(previous.drift if previous else False)
        self.time_squared.setChecked(previous.quadratic_drift if previous else False)
        self.time_squared.setEnabled(self.drift.isChecked())
        self.drift.toggled.connect(self.time_squared.setEnabled)
        controls.addWidget(self.quadratic)
        controls.addWidget(self.drift)
        controls.addWidget(self.time_squared)
        controls.addStretch()
        self.load = action(controls, "Импорт точек…", self.load_csv)
        self.load.setToolTip("CSV · measured_eV,reference_eV,measured_1sigma_eV,reference_1sigma_eV,time_min")
        action(controls, "Добавить точку", self.append_row)
        action(controls, "Удалить точку", self.remove_row)
        layout.addLayout(controls)
        settings = previous.clock if previous else ClockSettings()
        self.clock_panel = QWidget()
        panel = QVBoxLayout(self.clock_panel)
        panel.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.refine_clock = QCheckBox("Уточнять сдвиг часов")
        self.refine_clock.setChecked(settings.refine)
        row.addWidget(self.refine_clock)
        self.offset = field(row, "Δt, с", -6e8, 6e8, settings.offset_s, 4)
        # A fitted offset has more precision than the editor displays. Merely
        # opening and accepting a calibration must not perturb a previous fit.
        self.initial_offset = self.offset.value(), settings.offset_s
        self.offset.setToolTip("К меткам выбранных сканов прибавляется Δt. Времена эталонов остаются исходными.")
        self.lower = field(row, "Мин., с", -6e8, 6e8, settings.lower_s, 4)
        self.upper = field(row, "Макс., с", -6e8, 6e8, settings.upper_s, 4)
        for box in (self.offset, self.lower, self.upper):
            row.setStretchFactor(box, 1)
        for box in (self.lower, self.upper):
            box.setEnabled(settings.refine)
            self.refine_clock.toggled.connect(box.setEnabled)
        panel.addLayout(row)
        row = QHBoxLayout()
        self.rho, self.tau, self.scope = correlation_fields(row, settings)
        self.preview = button("График ρ…")
        self.preview.setAutoDefault(False)
        self.preview.setToolTip("Проверьте корреляцию между точками выбранных сканов и настройте время убывания.")
        row.addWidget(self.preview)
        panel.addLayout(row)
        layout.addWidget(self.clock_panel)
        self.clock_panel.setVisible(self.drift.isChecked())
        self.drift.toggled.connect(self.clock_panel.setVisible)
        self.refine_clock.toggled.connect(lambda: self.changed.emit())
        self.scope.currentIndexChanged.connect(lambda: self.changed.emit())
        for box in (self.offset, self.lower, self.upper, self.rho, self.tau):
            box.valueChanged.connect(lambda: self.changed.emit())
        self.grid = table(("Измерено, эВ", "По эталону, эВ", "1σ измерения, эВ", "1σ эталона, эВ",
                           "Время, мин", "Остаток, эВ"))
        self.grid.setMinimumHeight(155)
        self.grid.setAccessibleName("Точки калибровки")
        self.grid.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked |
                                  QAbstractItemView.EditTrigger.EditKeyPressed |
                                  QAbstractItemView.EditTrigger.AnyKeyPressed)
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.grid, 1)
        self.metrics = label("", "secondary")
        self.metrics.setWordWrap(True)
        layout.addWidget(self.metrics)
        if previous:
            self.populate(previous.points, previous.source)
        else:
            self.append_row()
            self.append_row()
        self.grid.cellChanged.connect(self.edited)
        self.quadratic.toggled.connect(lambda: self.changed.emit())
        self.drift.toggled.connect(lambda: self.changed.emit())
        self.time_squared.toggled.connect(lambda: self.changed.emit())

    def edited(self):
        self.source = ""
        self.changed.emit()

    def correlation(self):
        return ClockSettings(rho=self.rho.value(), per_scan=self.scope.currentIndex() == 1,
                             correlation_time_s=self.tau.value())

    def set_correlation(self, clock):
        with QSignalBlocker(self):
            self.rho.setValue(clock.rho)
            self.scope.setCurrentIndex(int(clock.per_scan))
            self.tau.setValue(clock.correlation_time_s)
        self.changed.emit()

    def insert(self, values):
        i = self.grid.rowCount()
        self.grid.insertRow(i)
        for col, value in enumerate(values):
            self.grid.setItem(i, col, QTableWidgetItem(str(value)))
        item = QTableWidgetItem("—")
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.grid.setItem(i, 5, item)

    def append_row(self):
        if self.grid.rowCount() >= 256:
            return
        with QSignalBlocker(self.grid):
            self.insert(("", "", "", "0", "0"))
            self.grid.setCurrentCell(self.grid.rowCount()-1, 0)
        self.edited()

    def remove_row(self):
        i = self.grid.currentRow()
        if i >= 0:
            with QSignalBlocker(self.grid):
                self.grid.removeRow(i)
            self.edited()

    def populate(self, points, source):
        with QSignalBlocker(self.grid):
            self.grid.setRowCount(0)
            for point in points:
                self.insert(point_values(point))
        self.source = source
        self.changed.emit()

    def load_csv(self):
        path, _ = QFileDialog.getOpenFileName(self, "Импорт точек…", "", "CSV (*.csv *.txt)")
        if not path:
            return
        try:
            points = read_points(path)
        except (ValueError, OSError) as exc:
            self.metrics.setText(str(exc))
            return
        if not self.name.text().strip():
            self.name.setText(Path(path).stem)
        self.populate(points, Path(path).name)

    def model(self):
        with QSignalBlocker(self.grid):
            for i in range(self.grid.rowCount()):
                self.grid.item(i, 5).setText("—")
        self.metrics.setText("Время эталонов и сканов отсчитывается от одного начала серии.")
        values = []
        for i in range(self.grid.rowCount()):
            try:
                row = [float(self.grid.item(i, j).text().replace(",", ".")) for j in range(5)]
            except ValueError as exc:
                raise ValueError(tr("Заполните все пять полей в строке {0}.").format(i+1)) from exc
            values.append(ReferencePoint(*row))
        clock = ClockSettings()
        if self.drift.isChecked():
            displayed, original = self.initial_offset
            offset = original if self.offset.value() == displayed else self.offset.value()
            clock = ClockSettings(offset, self.refine_clock.isChecked(), self.lower.value(),
                                  self.upper.value(), self.rho.value(), self.scope.currentIndex() == 1,
                                  self.tau.value())
        cal = MultiPointCalibration(self.name.text().strip(), tuple(values), self.quadratic.isChecked(),
                                    self.drift.isChecked(), self.source,
                                    quadratic_drift=self.drift.isChecked() and self.time_squared.isChecked(), clock=clock)
        with QSignalBlocker(self.grid):
            for i, residual in enumerate(cal.residuals):
                item = self.grid.item(i, 5)
                item.setText(f"{residual:+.6f}" if abs(residual) >= .5e-6 else "0")
        metrics = []
        if cal.drift:
            idx = cal.terms.index("t")
            sigma = sqrt(cal.covariance[idx, idx]) / cal.duration
            rate = f"{cal.rate:+.6g} ± {sigma:.2g}"
            if cal.quadratic_drift:
                metrics.append(tr("Дрейф при t = {0} мин · {1} эВ/мин").format(f"{cal.epoch:g}", rate))
                sigma = sqrt(cal.covariance[-1, -1]) / cal.duration**2
                metrics.append(f"t² · {cal.time_curvature:+.6g} ± {sigma:.2g} eV/min²")
            else:
                metrics.append(tr("Дрейф {0} эВ/мин").format(rate))
        if cal.quadratic:
            sigma = sqrt(cal.covariance[2, 2]) / cal.span**2
            metrics.append(f"c₂/ΔE² = {cal.curvature:+.6g} ± {sigma:.2g} eV⁻¹")
        dof = len(cal.points) - len(cal.terms)
        metrics.append(f"χ²/ν = {cal.chi2/dof:.4g}" if dof else tr("Нет избыточных точек для проверки"))
        if self.source:
            metrics.append(self.source)
        self.metrics.setText("  ·  ".join(metrics))
        return cal


class _ClockAxis(pg.AxisItem):
    def tickStrings(self, values, scale, spacing):
        # A few meV of drift on a 10 keV axis exceed the default six significant figures.
        decimals = min(10, max(0, ceil(-log10(spacing * scale)) + 1)) if spacing * scale > 0 else 5
        return [f"{value * scale:.{decimals}f}" for value in values]


class ScanClockDialog(QDialog):
    """Edit a full scan's acquisition times without committing partial changes."""
    def __init__(self, parent, index):
        super().__init__(parent)
        self.setWindowTitle("Дрейф внутри скана")
        self.resize(855, 620)
        self.count = parent.sizes[index]
        self.scale = parent.model
        self.waves = parent.waves[index]
        current = parent.clocks[index]
        self.imported = current if current and len(current.times) > 2 else None
        box = QVBoxLayout(self)
        caption = QHBoxLayout()
        name = label(parent.selected[index].accessibleName())
        name.setWordWrap(True)
        caption.addWidget(name, 1)
        self.component = QComboBox()
        self.component.addItems(["λ₁", "λ₂"])
        self.component.setVisible(len(self.waves) > 1 and self.waves[1] is not None)
        caption.addWidget(self.component)
        box.addLayout(caption)
        note = label("Метка задаёт середину экспозиции. Время в минутах от начала серии, длительность и 1σ в секундах. "
                     "Для обратной съёмки укажите убывающее время.", "secondary")
        note.setWordWrap(True)
        box.addWidget(note)
        row = QHBoxLayout()
        start = parent.scan_minutes(index)
        self.first = field(row, "Первая, мин", 0, 1e7, current.times[0] if current else start or 0, 5)
        self.last = field(row, "Последняя, мин", 0, 1e7, current.times[-1] if current else start or 0, 5)
        self.load = action(row, "Метки CSV…", self.load_csv)
        self.load.setToolTip("CSV · time_min,exposure_s,time_1sigma_s")
        self.manual = action(row, "Равный шаг", self.reset_csv)
        self.manual.setToolTip("Равномерное время и общие параметры первой точки для всего скана.")
        box.addLayout(row)
        row = QHBoxLayout()
        self.exposure = field(row, "Экспозиция, с", 0., 6e8, 0., 6)
        self.time_sigma = field(row, "1σ метки, с", 0., 6e8, 0., 6)
        for control in (self.exposure, self.time_sigma):
            control.setSingleStep(.1)
            control.setMinimumWidth(128)
        self.clock_details = label("", "secondary")
        self.clock_details.setWordWrap(True)
        row.addWidget(self.clock_details, 1)
        box.addLayout(row)
        self.load_parameters(current)
        self.graph = PlotWidget(background="#101d2b", axisItems={"left": _ClockAxis("left"),
                                                                 "bottom": _ClockAxis("bottom")})
        self.graph.setMinimumHeight(190)
        self.graph.setLabel("bottom", "Время, мин")
        self.graph.setLabel("left", "Энергия, эВ")
        self.graph.showGrid(x=True, y=True, alpha=.2)
        box.addWidget(self.graph, 1)
        self.status = label("", "secondary")
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        row = QHBoxLayout()
        self.clear = action(row, "Одно время на скан", self.remove)
        self.clear.setEnabled(current is not None)
        row.addStretch()
        action(row, "Отмена", self.reject)
        self.apply = action(row, "Применить", self.accept, "primary")
        box.addLayout(row)
        self.first.valueChanged.connect(self.refresh)
        self.last.valueChanged.connect(self.refresh)
        self.component.currentIndexChanged.connect(self.refresh)
        self.exposure.valueChanged.connect(self.refresh)
        self.time_sigma.valueChanged.connect(self.refresh)
        self.refresh()

    def load_parameters(self, clock, *, only_columns=False):
        if clock is not None:
            for control, value in ((self.exposure, clock.exposure_s), (self.time_sigma, clock.time_sigma_s)):
                if only_columns and not isinstance(value, tuple):
                    continue
                with QSignalBlocker(control):
                    control.setValue(value[0] if isinstance(value, tuple) else value)

    def reset_csv(self):
        self.imported = None
        self.refresh()

    def remove(self):
        self.timeline = None
        self.accept()

    def load_csv(self):
        path, _ = QFileDialog.getOpenFileName(self, "Метки CSV…", "", "CSV (*.csv *.txt)")
        if not path:
            return
        try:
            self.imported = Timeline.from_csv(path, self.count)
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))
            self.apply.setEnabled(False)
            self.manual.setEnabled(True)
            return
        with QSignalBlocker(self.first), QSignalBlocker(self.last):
            self.first.setValue(self.imported.times[0])
            self.last.setValue(self.imported.times[-1])
        self.load_parameters(self.imported, only_columns=True)
        self.refresh()

    def refresh(self):
        self.manual.setEnabled(self.imported is not None)
        self.first.setEnabled(self.imported is None)
        self.last.setEnabled(self.imported is None)
        per_point = []
        parameters = {}
        for control, name, key in ((self.exposure, "exposure_s", "T"), (self.time_sigma, "time_sigma_s", "σt")):
            values = getattr(self.imported, name, None)
            control.setEnabled(not isinstance(values, tuple))
            if isinstance(values, tuple):
                per_point.append(f"{key} {min(values):g} … {max(values):g} s")
                parameters[name] = values
            else:
                parameters[name] = control.value()
        self.clock_details.setText("CSV · " + " · ".join(per_point) if per_point else tr("Общие значения для всех точек"))
        self.apply.setEnabled(False)
        self.graph.clear()
        self.timeline = None
        try:
            times = self.imported.times if self.imported else (self.first.value(), self.last.value())
            clock = Timeline(times, **parameters)
            gate = clock.acquisition(self.count)
            minutes = gate.minutes
            info = [tr("Точек {0} · время от начала серии, мин").format(self.count)]
            if self.scale.clock.offset_s or self.scale.clock.refine:
                info.append(f"Δt = {self.scale.clock.offset_s:+.5g} s")
            for i, wave in enumerate(self.waves):
                if wave is None:
                    continue
                trace = EnergyTrace.for_line(wave, self.scale, gate)
                if i != self.component.currentIndex():
                    continue
                color = (86, 224, 195) if i == 0 else (255, 193, 120)
                y, u = trace.energy, trace.sigma
                edge = pg.mkPen((*color, 125), width=1)
                low = self.graph.plot(minutes, y-u, pen=edge)
                high = self.graph.plot(minutes, y+u, pen=edge)
                self.graph.addItem(pg.FillBetweenItem(low, high, brush=pg.mkBrush((*color, 52))), ignoreBounds=True)
                self.graph.plot(minutes, y, pen=pg.mkPen(color, width=2))
                self.graph.setRange(xRange=(minutes.min(), minutes.max()),
                                    yRange=((y-u).min(), (y+u).max()), padding=.055)
                info.append(f"λ{i+1} · {y.min():.5f} … {y.max():.5f} eV · ±1σ")
                if trace.resolved:
                    info.append(tr("Макс. вклад времени в 1σ энергии {0} эВ").format(f"{trace.clock_sigma.max():.4g}"))
            self.status.setText("   ·   ".join(info))
            self.timeline = clock
            self.apply.setEnabled(True)
        except ValueError as exc:
            self.status.setText(str(exc))


class CalibrationDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.pool = parent.pool
        self.setWindowTitle("Калибровка энергии по эталону")
        self.resize(1080, min(820, self.screen().availableGeometry().height() - 52))
        entries = [*parent.scans, *parent.xrr]
        self.sizes = [len(e.scan.angle) for e in entries]
        self.windows = [slice(None)] * len(entries)
        for i, entry in enumerate(parent.scans):
            limits = getattr(entry, "limits", None) if i else parent.params.get("limits")
            if limits is not None:
                # The full file defines the acquisition clock. Restrict its points
                # to the same inclusive angular window used by the joint fit.
                x = entry.scan.angle
                self.windows[i] = slice(np.searchsorted(x, limits[0]), np.searchsorted(x, limits[1], side="right"))
        self.clocks = [e.timeline for e in entries]
        self.clock_buttons = []
        previous = next((e.calibration for e in entries if e.calibration), None)
        multi = previous if isinstance(previous, MultiPointCalibration) else None
        single = previous if isinstance(previous, EnergyCalibration) else None
        self.source = single.source if single else ""
        self.spectrum = None
        self.calibration = None
        self.waves = []
        self.selected = []
        root = QVBoxLayout(self)
        head = QHBoxLayout()
        head.addWidget(label("Эталон"))
        self.name = QLineEdit(previous.name if previous else "")
        self.name.setPlaceholderText("Название и номер образца")
        self.name.setAccessibleName("Эталон")
        head.addWidget(self.name, 1)
        self.audit = action(head, "Проверить эталон…", self.audit_reference)
        self.audit.setToolTip("Исключить каждую точку по очереди и проверить прогноз по остальным. Исходные данные сохранятся.")
        root.addLayout(head)
        self.tabs = QTabWidget()
        one = QWidget()
        layout = QVBoxLayout(one)
        self.points = PointEditor(multi, self.name)
        self.points.preview.clicked.connect(self.preview_correlation)
        self.tabs.addTab(one, "Одна точка")
        self.tabs.addTab(self.points, "Несколько точек")
        self.tabs.setCurrentIndex(1 if multi else 0)
        root.addWidget(self.tabs, 4)
        self.load = action(layout, "Спектр эталона…", self.load_csv)
        self.load.setToolTip("CSV с заголовком energy_eV,mu или energy_keV,mu. Нужен спектр поглощения.")

        for measured in (True, False):
            row = QHBoxLayout()
            energy = field(row, "Измерено, эВ" if measured else "По эталону, эВ", 0, MAX_EV, 0, 5)
            sigma = field(row, "1σ измерения, эВ" if measured else "1σ эталона, эВ", 0, MAX_EV, 0, 5)
            for box in (energy, sigma):
                box.setMinimumWidth(140)
                box.setSingleStep(.01)
            if measured:
                self.measured, self.measured_sigma = energy, sigma
                if single:
                    energy.setValue(single.measured_ev)
                    sigma.setValue(single.measured_sigma_ev)
            else:
                self.reference, self.reference_sigma = energy, sigma
                if single:
                    energy.setValue(single.reference_ev)
                    sigma.setValue(single.reference_sigma_ev)
            layout.addLayout(row)

        self.preview = QWidget()
        inset = QVBoxLayout(self.preview)
        inset.setContentsMargins(0, 0, 0, 0)
        self.graph = PlotWidget(background="#101d2b")
        self.graph.setMinimumHeight(130)
        self.graph.setLabel("bottom", "Энергия, эВ")
        self.graph.setLabel("left", "μ")
        inset.addWidget(self.graph)
        find = QHBoxLayout()
        self.low = field(find, "От, эВ", 0, MAX_EV, 0, 5)
        self.high = field(find, "До, эВ", 0, MAX_EV, 0, 5)
        self.find = action(find, "Найти максимум dμ/dE", self.find_edge)
        inset.addLayout(find)
        layout.addWidget(self.preview, 2)
        self.preview.hide()
        self.note = label("Введите энергии одного и того же признака края. Задайте обе 1σ независимо. "
                          "Ноль исключает соответствующий вклад.", "secondary")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        layout = root
        toolbar = QHBoxLayout()
        self.summary = label("")
        toolbar.addWidget(self.summary, 1)
        action(toolbar, "Выбрать все", lambda: self.select(True))
        action(toolbar, "Снять выбор", lambda: self.select(False))
        layout.addLayout(toolbar)
        self.grid = table(("Применить", "E₁ до, эВ", "E₁ после, эВ", "Время, мин", "1σ шкалы",
                           "Внутри скана", "Измерение"))
        self.times = []
        self.grid.setMinimumHeight(155)
        rows = []
        for i, entry in enumerate(entries):
            if i < len(parent.scans):
                tag = f"GIXRD {i+1}"
                waves = ((parent.wavelength, parent.params["wavelength2"]) if i == 0
                         else entry.emission(parent.wavelength)[:2])
            else:
                tag = f"XRR {i-len(parent.scans)+1}"
                waves = (entry.effective_wavelength(parent.wavelength),)
            self.waves.append(waves)
            rows.append(("", f"{line_energy(waves[0]):.5f}", "—", "", "—", "", entry.name))
            box = QCheckBox(tag)
            box.setAccessibleName(tag + " · " + entry.name)
            box.setChecked(bool(entry.calibration) if previous else True)
            self.selected.append(box)
        fill(self.grid, rows)
        for i, box in enumerate(self.selected):
            self.grid.setCellWidget(i, 0, box)
            box.toggled.connect(self.refresh)
            minutes = QDoubleSpinBox()
            minutes.setDecimals(5)
            minutes.setRange(-1, 1e7)
            minutes.setSpecialValueText("—")
            minutes.setKeyboardTracking(False)
            minutes.setAccessibleName(box.text() + " · " + tr("Время, мин"))
            minutes.setValue(entries[i].time_min if entries[i].time_min is not None else -1)
            self.times.append(minutes)
            self.grid.setCellWidget(i, 3, minutes)
            clock = button("Задать…")
            clock.setAutoDefault(False)
            clock.setAccessibleName(box.text() + " · " + tr("Дрейф внутри скана"))
            clock.clicked.connect(lambda checked=False, row=i: self.edit_clock(row))
            self.clock_buttons.append(clock)
            self.grid.setCellWidget(i, 5, clock)
            self.grid.setRowHeight(i, max(34, minutes.sizeHint().height(), clock.sizeHint().height()))
            minutes.valueChanged.connect(self.refresh)
        self.grid.setColumnWidth(0, 122)
        self.grid.setColumnWidth(2, 140)
        self.grid.setColumnWidth(3, 134)
        self.grid.setColumnWidth(4, 108)
        self.grid.setColumnWidth(5, 152)
        layout.addWidget(self.grid, 3)
        self.status = label("", "secondary")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        footer = QHBoxLayout()
        self.clear = action(footer, "Убрать калибровку", self.remove)
        self.clear.setEnabled(previous is not None)
        footer.addStretch()
        action(footer, "Отмена", self.reject)
        self.apply = action(footer, "Применить", self.accept, "primary")
        layout.addLayout(footer)
        self.name.textChanged.connect(self.refresh)
        self.tabs.currentChanged.connect(self.refresh)
        self.points.changed.connect(self.refresh)
        self.measured.valueChanged.connect(self.manual_entry)
        for box in (self.reference, self.measured_sigma, self.reference_sigma):
            box.valueChanged.connect(self.refresh)
        self.refresh()

    def scan_minutes(self, index):
        if self.clocks[index] is not None:
            return self.clocks[index].midpoint
        value = self.times[index].value()
        return value if value >= 0 else None

    def audit_reference(self):
        if not isinstance(self.model, MultiPointCalibration):
            return
        dialog = ReferenceAuditDialog(self, self.model)
        if dialog.exec() and dialog.selected_index is not None:
            grid = self.points.grid
            grid.setCurrentCell(dialog.selected_index, 0)
            grid.scrollToItem(grid.currentItem(), QAbstractItemView.ScrollHint.PositionAtCenter)
            grid.setFocus()
        dialog.deleteLater()

    def preview_correlation(self):
        try:
            window = CorrelationDialog(self)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if window.exec():
            self.points.set_correlation(window.clock)
        window.deleteLater()

    def edit_clock(self, index):
        window = ScanClockDialog(self, index)
        if window.exec():
            self.clocks[index] = window.timeline
            if window.timeline is not None:
                with QSignalBlocker(self.times[index]):
                    self.times[index].setValue(window.timeline.midpoint)
            self.refresh()
        window.deleteLater()

    def select(self, on):
        for box in self.selected:
            with QSignalBlocker(box):
                box.setChecked(on)
        self.refresh()

    def remove(self):
        self.calibration = None
        self.accept()

    def manual_entry(self):
        self.source = ""
        self.refresh()

    def load_csv(self):
        path, _ = QFileDialog.getOpenFileName(self, "Спектр эталона…", "", "CSV (*.csv *.txt)")
        if not path:
            return
        try:
            self.spectrum = read_reference(path)
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))
            return
        self.filename = Path(path).name
        if not self.name.text().strip():
            self.name.setText(Path(path).stem)
        x, y = self.spectrum
        self.graph.clear()
        self.graph.plot(x, y, pen=pg.mkPen("#56e0c3", width=2))
        self.marker = self.graph.addLine(x=x[0], pen=pg.mkPen("#ffb960", width=2))
        self.graph.enableAutoRange()
        self.low.setValue(x[0])
        self.high.setValue(x[-1])
        self.preview.show()
        self.find_edge()

    def find_edge(self):
        try:
            energy = locate_edge(*self.spectrum, self.low.value(), self.high.value())
        except ValueError as exc:
            self.measured.setValue(0)
            self.status.setText(str(exc))
            return
        with QSignalBlocker(self.measured):
            self.measured.setValue(energy)
        self.source = f"{self.filename} · max dμ/dE [{self.low.value():.5f}, {self.high.value():.5f}] eV"
        self.refresh()

    def refresh(self):
        if self.spectrum is not None:
            self.marker.setValue(self.measured.value())
            self.marker.setVisible(self.measured.value() > 0)
        self.apply.setEnabled(False)
        self.calibration = None
        self.model = None
        self.summary.clear()
        multi = self.tabs.currentIndex() == 1
        self.audit.setVisible(multi)
        self.audit.setEnabled(False)
        drifting = multi and self.points.drift.isChecked()
        self.grid.setColumnHidden(3, not multi)
        self.grid.setColumnHidden(5, not drifting)
        for i in range(len(self.selected)):
            self.grid.item(i, 2).setText("—")
            self.grid.item(i, 4).setText("—")
            clock = self.clocks[i]
            self.times[i].setEnabled(self.selected[i].isChecked() and clock is None)
            btn = self.clock_buttons[i]
            btn.setEnabled(False)
            if clock:
                prefix = "CSV · " if len(clock.times) > 2 else ""
                btn.setText(f"{prefix}{clock.times[0]:g} → {clock.times[-1]:g}")
            else:
                btn.setText("Задать…")
            btn.setToolTip(tr("Дрейф внутри скана") + (f" · {clock.times[0]} → {clock.times[-1]} min" if clock else ""))
        try:
            name = self.name.text().strip()
            if multi:
                cal = self.points.model()
                self.audit.setEnabled(True)
            else:
                cal = EnergyCalibration(name, self.measured.value(), self.reference.value(),
                                        self.measured_sigma.value(), self.reference_sigma.value(), self.source)
            self.model = cal
            count = sum(box.isChecked() for box in self.selected)
            if not count:
                raise ValueError("Отметьте сканы, снятые на одной энергетической шкале.")
            problems, gates = [], []
            for i, box in enumerate(self.selected):
                if box.isChecked():
                    self.clock_buttons[i].setEnabled(drifting)
                    t = self.scan_minutes(i)
                    try:
                        corrected = [calibrated_wave(wave, cal, minutes=t) for wave in self.waves[i]]
                        if drifting and self.clocks[i] is not None:
                            gate = self.clocks[i].acquisition(self.sizes[i])
                            gate.check_range(cal)
                            gates.append(gate[self.windows[i]])
                        elif drifting:
                            cal.clock.validate_times(cal, t)
                        sigma = cal.correction(line_energy(self.waves[i][0]), t)[1]
                    except ValueError as exc:
                        self.grid.item(i, 2).setText("⚠")
                        problems.append(f"{box.text()} · {tr(str(exc))}")
                        continue
                    self.grid.item(i, 2).setText(f"{line_energy(corrected[0]):.5f}")
                    self.grid.item(i, 4).setText(f"{sigma:.5g}")
            if problems:
                raise ValueError(problems[0])
            if multi:
                cal.clock.check_uncertainties(gates)
                self.summary.setText(tr("Точек {0} · сканов {1} из {2}").format(len(cal.points), count, len(self.selected)))
                self.status.setText("Время эталонов и сканов отсчитывается от одного начала серии.")
                if drifting:
                    self.status.setText("Здесь показана энергия в середине скана. Откройте интервал, чтобы задать экспозицию и 1σ метки.")
                    if cal.clock.refine:
                        self.status.setText("Стартовая энергия учитывает Δt. Общий сдвиг прибавляется ко времени выбранных сканов при уточнении.")
            else:
                self.summary.setText(tr("Поправка {0} ± {1} эВ · сканов {2} из {3}").format(
                    f"{cal.offset:+.5f}", f"{cal.sigma:.4g}", count, len(self.selected)))
                self.status.setText(self.source or tr("Поправка общая для отмеченных сканов и обеих линий дублета."))
            self.calibration = cal
            self.apply.setEnabled(True)
        except ValueError as exc:
            self.status.setText(str(exc))


class UncertaintyDialog(QDialog):
    def __init__(self, parent, fit, calibration):
        super().__init__(parent)
        self.setWindowTitle("Вклады в неопределённость")
        self.resize(840, 420)
        root = QVBoxLayout(self)
        multi = isinstance(calibration, MultiPointCalibration)
        if multi:
            root.addWidget(label(calibration.name + " · " + tr("Точки калибровки") + f" · {len(calibration.points)}"))
            sensitivity = tuple(f"∂p/∂c({name})" for name in calibration.terms)
            self.resize(1100, 440)
        else:
            root.addWidget(label(f"{calibration.name} · {calibration.offset:+.5f} ± {calibration.sigma:.4g} eV"))
            sensitivity = ("∂p/∂E",)
        timed = any(e.timing is not None for e in fit.refinement.estimates)
        contributions = ("1σ подгонки", "1σ шкалы") + (("1σ времени",) if timed else ()) + ("1σ общая",)

        def breakdown(item):
            values = [item.statistical, item.calibration]
            if timed:
                values.append(item.timing)
            return [f"{value:.4g}" for value in (*values, item.stderr)]

        self.grid = table(("Слой", "Параметр", "Значение", *contributions, *sensitivity))
        self.grid.setMinimumHeight(106)
        rows = []
        for e in fit.refinement.estimates:
            v = e.variable
            field = parent.parameter_name(v)
            rows.append((parent.identify(v), field, f"{e.value:.6g}", *breakdown(e),
                         *(f"{v:+.5g}" for v in e.sensitivities)))
        fill(self.grid, rows)
        root.addWidget(self.grid)
        if fit.refinement.differences:
            self.pairs = table(("Слои B − A", "ΔEᵦ − ΔEₐ, эВ", *contributions))
            root.addWidget(label("Разности химических сдвигов с учётом общей ошибки шкалы, эВ"))
            fill(self.pairs, [(f"{d.second+1} − {d.first+1}", f"{d.value:+.6g}", *breakdown(d))
                              for d in fit.refinement.differences])
            root.addWidget(self.pairs)
        note = label("∂p/∂E показывает, как меняется параметр при увеличении поправки на 1 эВ. "
                     "Общая ошибка может частично компенсироваться в разности сдвигов.", "secondary")
        if multi:
            note.setText("Вклад шкалы учитывает ковариацию коэффициентов. Чувствительности даны для нормированных координат энергии и времени.")
        if timed:
            note.setText(tr("Вклад времени учитывает независимые ошибки меток точек. Обе линии дублета получают одну и ту же метку."))
            if multi and calibration.clock.rho:
                scope = tr("Внутри каждого скана" if calibration.clock.per_scan else "Общая для серии")
                tau = calibration.clock.correlation_time_s
                if tau:
                    note.setText(tr("Корреляция меток ρ = {0} · τ = {1} с · {2}. Вклад времени учитывает убывание корреляции.").format(
                        f"{calibration.clock.rho:g}", f"{tau:g}", scope))
                else:
                    note.setText(tr("Корреляция меток ρ = {0} · {1}. Вклад времени учитывает совместное изменение сигналов.").format(
                        f"{calibration.clock.rho:g}", scope))
        note.setWordWrap(True)
        root.addWidget(note)
        footer = QHBoxLayout()
        footer.addStretch()
        action(footer, "Закрыть", self.accept)
        root.addLayout(footer)
