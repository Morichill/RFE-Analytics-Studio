"""Preview the energy scale and its uncertainties without changing the source scans."""
from math import sqrt
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QAbstractItemView, QHBoxLayout, QHeaderView, QTableWidgetItem, QVBoxLayout, QWidget

from .diffraction_dialog import action, field, fill, table
from .energy_calibration import (EnergyCalibration, MultiPointCalibration, ReferencePoint, calibrated_wave,
                                 locate_edge, point_values, read_points, read_reference)
from .localization import tr
from .localized_widgets import PlotWidget, QCheckBox, QDialog, QDoubleSpinBox, QFileDialog, QLineEdit, QTabWidget
from .widgets import label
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
        self.drift = QCheckBox("Линейный дрейф")
        self.quadratic.setChecked(previous.quadratic if previous else False)
        self.drift.setChecked(previous.drift if previous else False)
        controls.addWidget(self.quadratic)
        controls.addWidget(self.drift)
        controls.addStretch()
        self.load = action(controls, "Импорт точек…", self.load_csv)
        self.load.setToolTip("CSV · measured_eV,reference_eV,measured_1sigma_eV,reference_1sigma_eV,time_min")
        action(controls, "Добавить точку", self.append_row)
        action(controls, "Удалить точку", self.remove_row)
        layout.addLayout(controls)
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

    def edited(self):
        self.source = ""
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
        cal = MultiPointCalibration(self.name.text().strip(), tuple(values), self.quadratic.isChecked(),
                                    self.drift.isChecked(), self.source)
        with QSignalBlocker(self.grid):
            for i, residual in enumerate(cal.residuals):
                item = self.grid.item(i, 5)
                item.setText(f"{residual:+.6f}" if abs(residual) >= .5e-6 else "0")
        metrics = []
        if cal.drift:
            sigma = sqrt(cal.covariance[-1, -1]) / cal.duration
            metrics.append(tr("Дрейф {0} эВ/мин").format(f"{cal.rate:+.6g} ± {sigma:.2g}"))
        if cal.quadratic:
            sigma = sqrt(cal.covariance[2, 2]) / cal.span**2
            metrics.append(f"c₂/ΔE² = {cal.curvature:+.6g} ± {sigma:.2g} eV⁻¹")
        dof = len(cal.points) - len(cal.terms)
        metrics.append(f"χ²/ν = {cal.chi2/dof:.4g}" if dof else tr("Нет избыточных точек для проверки"))
        if self.source:
            metrics.append(self.source)
        self.metrics.setText("  ·  ".join(metrics))
        return cal


class CalibrationDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Калибровка энергии по эталону")
        self.resize(990, 785)
        entries = [*parent.scans, *parent.xrr]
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
        root.addLayout(head)
        self.tabs = QTabWidget()
        one = QWidget()
        layout = QVBoxLayout(one)
        self.points = PointEditor(multi, self.name)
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
        self.grid = table(("Применить", "E₁ до, эВ", "E₁ после, эВ", "Время, мин", "1σ шкалы", "Измерение"))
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
            rows.append(("", f"{line_energy(waves[0]):.5f}", "—", "", "—", entry.name))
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
            self.grid.setRowHeight(i, max(34, minutes.sizeHint().height()))
            minutes.valueChanged.connect(self.refresh)
        self.grid.setColumnWidth(0, 122)
        self.grid.setColumnWidth(2, 140)
        self.grid.setColumnWidth(3, 134)
        self.grid.setColumnWidth(4, 108)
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
        value = self.times[index].value()
        return value if value >= 0 else None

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
        self.summary.clear()
        multi = self.tabs.currentIndex() == 1
        self.grid.setColumnHidden(3, not multi)
        for i in range(len(self.selected)):
            self.grid.item(i, 2).setText("—")
            self.grid.item(i, 4).setText("—")
            self.times[i].setEnabled(self.selected[i].isChecked())
        try:
            name = self.name.text().strip()
            if multi:
                cal = self.points.model()
            else:
                cal = EnergyCalibration(name, self.measured.value(), self.reference.value(),
                                        self.measured_sigma.value(), self.reference_sigma.value(), self.source)
            count = sum(box.isChecked() for box in self.selected)
            if not count:
                raise ValueError("Отметьте сканы, снятые на одной энергетической шкале.")
            problems = []
            for i, box in enumerate(self.selected):
                if box.isChecked():
                    t = self.scan_minutes(i)
                    try:
                        corrected = [calibrated_wave(wave, cal, minutes=t) for wave in self.waves[i]]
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
                self.summary.setText(tr("Точек {0} · сканов {1} из {2}").format(len(cal.points), count, len(self.selected)))
                self.status.setText("Время эталонов и сканов отсчитывается от одного начала серии.")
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
        self.grid = table(("Слой", "Параметр", "Значение", "1σ подгонки", "1σ шкалы", "1σ общая", *sensitivity))
        self.grid.setMinimumHeight(106)
        rows = []
        for e in fit.refinement.estimates:
            v = e.variable
            field = parent.parameter_name(v)
            rows.append((parent.identify(v), field, f"{e.value:.6g}", f"{e.statistical:.4g}",
                         f"{e.calibration:.4g}", f"{e.stderr:.4g}", *(f"{v:+.5g}" for v in e.sensitivities)))
        fill(self.grid, rows)
        root.addWidget(self.grid)
        if fit.refinement.differences:
            self.pairs = table(("Слои B − A", "ΔEᵦ − ΔEₐ, эВ", "1σ подгонки", "1σ шкалы", "1σ общая"))
            root.addWidget(label("Разности химических сдвигов с учётом общей ошибки шкалы, эВ"))
            fill(self.pairs, [(f"{d.second+1} − {d.first+1}", f"{d.value:+.6g}", f"{d.statistical:.4g}",
                               f"{d.calibration:.4g}", f"{d.stderr:.4g}") for d in fit.refinement.differences])
            root.addWidget(self.pairs)
        note = label("∂p/∂E показывает, как меняется параметр при увеличении поправки на 1 эВ. "
                     "Общая ошибка может частично компенсироваться в разности сдвигов.", "secondary")
        if multi:
            note.setText("Вклад шкалы учитывает ковариацию коэффициентов. Чувствительности даны для нормированных координат энергии и времени.")
        note.setWordWrap(True)
        root.addWidget(note)
        footer = QHBoxLayout()
        footer.addStretch()
        action(footer, "Закрыть", self.accept)
        root.addLayout(footer)
