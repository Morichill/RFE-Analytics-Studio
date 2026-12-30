"""Preview one reference correction without changing the source scans."""
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from .diffraction_dialog import action, field, fill, table
from .energy_calibration import EnergyCalibration, calibrated_wave, locate_edge, read_reference
from .localization import tr
from .localized_widgets import PlotWidget, QCheckBox, QDialog, QFileDialog, QLineEdit
from .widgets import label
from .xray_dispersion import MAX_EV, line_energy


class CalibrationDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Калибровка энергии по эталону")
        self.resize(880, 710)
        entries = [*parent.scans, *parent.xrr]
        previous = next((e.calibration for e in entries if e.calibration), None)
        self.source = previous.source if previous else ""
        self.spectrum = None
        self.calibration = None
        self.waves = []
        self.selected = []
        layout = QVBoxLayout(self)
        head = QHBoxLayout()
        head.addWidget(label("Эталон"))
        self.name = QLineEdit(previous.name if previous else "")
        self.name.setPlaceholderText("Название и номер образца")
        self.name.setAccessibleName("Эталон")
        head.addWidget(self.name, 1)
        self.load = action(head, "Спектр эталона…", self.load_csv)
        self.load.setToolTip("CSV с заголовком energy_eV,mu или energy_keV,mu. Нужен спектр поглощения.")
        layout.addLayout(head)

        for measured in (True, False):
            row = QHBoxLayout()
            energy = field(row, "Измерено, эВ" if measured else "По эталону, эВ", 0, MAX_EV, 0, 5)
            sigma = field(row, "1σ измерения, эВ" if measured else "1σ эталона, эВ", 0, MAX_EV, 0, 5)
            for box in (energy, sigma):
                box.setMinimumWidth(140)
                box.setSingleStep(.01)
            if measured:
                self.measured, self.measured_sigma = energy, sigma
                if previous:
                    energy.setValue(previous.measured_ev)
                    sigma.setValue(previous.measured_sigma_ev)
            else:
                self.reference, self.reference_sigma = energy, sigma
                if previous:
                    energy.setValue(previous.reference_ev)
                    sigma.setValue(previous.reference_sigma_ev)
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
        toolbar = QHBoxLayout()
        self.summary = label("")
        toolbar.addWidget(self.summary, 1)
        action(toolbar, "Выбрать все", lambda: self.select(True))
        action(toolbar, "Снять выбор", lambda: self.select(False))
        layout.addLayout(toolbar)
        self.grid = table(("Применить", "E₁ до, эВ", "E₁ после, эВ", "Измерение"))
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
            rows.append(("", f"{line_energy(waves[0]):.5f}", "—", entry.name))
            box = QCheckBox(tag)
            box.setAccessibleName(tag + " · " + entry.name)
            box.setChecked(bool(entry.calibration) if previous else True)
            self.selected.append(box)
        fill(self.grid, rows)
        for i, box in enumerate(self.selected):
            self.grid.setCellWidget(i, 0, box)
            box.toggled.connect(self.refresh)
        self.grid.setColumnWidth(0, 122)
        self.grid.setColumnWidth(2, 140)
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
        self.measured.valueChanged.connect(self.manual_entry)
        for box in (self.reference, self.measured_sigma, self.reference_sigma):
            box.valueChanged.connect(self.refresh)
        self.refresh()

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
        for i in range(len(self.selected)):
            self.grid.item(i, 2).setText("—")
        try:
            cal = EnergyCalibration(self.name.text().strip(), self.measured.value(), self.reference.value(),
                                    self.measured_sigma.value(), self.reference_sigma.value(), self.source)
            count = sum(box.isChecked() for box in self.selected)
            if not count:
                raise ValueError("Отметьте сканы, снятые на одной энергетической шкале.")
            for i, box in enumerate(self.selected):
                if box.isChecked():
                    corrected = [calibrated_wave(wave, cal) for wave in self.waves[i]]
                    self.grid.item(i, 2).setText(f"{line_energy(corrected[0]):.5f}")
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
        root.addWidget(label(f"{calibration.name} · {calibration.offset:+.5f} ± {calibration.sigma:.4g} eV"))
        self.grid = table(("Слой", "Параметр", "Значение", "1σ подгонки", "1σ шкалы", "1σ общая", "∂p/∂E"))
        self.grid.setMinimumHeight(106)
        rows = []
        for e in fit.refinement.estimates:
            v = e.variable
            field = parent.parameter_name(v)
            rows.append((parent.identify(v), field, f"{e.value:.6g}", f"{e.statistical:.4g}",
                         f"{e.calibration:.4g}", f"{e.stderr:.4g}", f"{e.sensitivity:+.5g}"))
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
        note.setWordWrap(True)
        root.addWidget(note)
        footer = QHBoxLayout()
        footer.addStretch()
        action(footer, "Закрыть", self.accept)
        root.addLayout(footer)
