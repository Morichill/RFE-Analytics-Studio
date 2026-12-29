from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QSplitter, QVBoxLayout, QWidget

from .diffraction_dialog import CalculationDialog, action, field, fill, table
from .diffraction_io import load_scan
from .file_io import atomic_csv
from .localization import tr
from .localized_widgets import PlotWidget, QCheckBox, QFileDialog
from .widgets import label


class RietveldDialog(CalculationDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Уточнение по Ритвельду")
        self.resize(1140, 810)
        self.scan = self.refinement = None
        self.phases = []
        root = QVBoxLayout(self)
        self.panel = QWidget()
        root.addWidget(self.panel)
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(0, 0, 0, 0)
        files = QHBoxLayout()
        action(files, "Открыть XRD…", self.open_scan)
        action(files, "Добавить CIF…", self.open_phases)
        action(files, "Убрать фазу", self.remove_phase)
        action(files, "Пример Si / SiC", self.demo)
        files.addStretch()
        self.calculate = action(files, "Уточнить", self.run, "primary")
        self.export = action(files, "Экспорт CSV…", self.save)
        layout.addLayout(files)
        self.caption = label("Откройте порошковый скан и добавьте CIF или запустите пример.")
        layout.addWidget(self.caption)
        params = QHBoxLayout()
        self.wave = field(params, "λ, Å", 0.00001, 10, parent.wave.value(), 6)
        self.first = field(params, "2θ min, °", 0, 180, 0, 4)
        self.last = field(params, "2θ max, °", 0, 180, 180, 4)
        self.width = field(params, "FWHM, °", 0.01, 3, 0.15, 4)
        self.zero = field(params, "Δ2θ, °", -1, 1, 0, 4)
        self.eta = field(params, "η", 0, 1, 0.5, 3)
        layout.addLayout(params)
        options = QHBoxLayout()
        self.cells = QCheckBox("Уточнять размеры ячеек (±0,5 %)")
        self.poisson = QCheckBox("Пуассоновские веса")
        self.poisson.setChecked(True)
        options.addWidget(self.cells)
        options.addWidget(self.poisson)
        options.addStretch()
        options.addWidget(label("Порошок · Брэгг–Брентано · одна длина волны", "secondary"))
        layout.addLayout(options)
        self.summary = table(("CIF", "ZM, u", "V, Å³", "Δa/a, %", "Масштаб", "Масса, %"))
        self.summary.setMinimumHeight(98)
        layout.addWidget(self.summary, 1)
        self.metrics = label("")
        layout.addWidget(self.metrics)
        plots = QSplitter(Qt.Orientation.Vertical)
        self.curve, self.residual = PlotWidget(background="#101d2b"), PlotWidget(background="#101d2b")
        self.curve.setLabel("left", "Интенсивность")
        self.residual.setLabel("left", "Iobs − Icalc")
        self.residual.setLabel("bottom", "2θ, °")
        self.residual.setXLink(self.curve)
        self.curve.addLegend(offset=(-10, 10))
        plots.addWidget(self.curve)
        plots.addWidget(self.residual)
        plots.setSizes([320, 130])
        layout.addWidget(plots, 3)
        self.status = label("Доли нормированы по выбранным кристаллическим фазам.", "secondary")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        for spin in (self.wave, self.first, self.last, self.width, self.eta, self.zero):
            spin.valueChanged.connect(self.invalidate)
        for check in (self.poisson, self.cells):
            check.toggled.connect(self.invalidate)
        if parent.scan is not None:
            self.set_scan(parent.scan, parent.source.name, parent.wave.value())
        else:
            self.invalidate()

    def set_scan(self, scan, name, wavelength):
        self.scan = scan
        self.caption.setText(name)
        self.wave.setValue(wavelength or 1.5406)
        self.first.setValue(float(scan.angle[0]))
        self.last.setValue(float(scan.angle[-1]))
        self.invalidate()
        self.status.setText("Проверьте длину волны и стартовые параметры профиля.")

    def open_scan(self):
        path, _ = QFileDialog.getOpenFileName(self, "Открыть XRD…")
        if path:
            self.start("Чтение измерения…", lambda: load_scan(path),
                       lambda scan: self.set_scan(scan, Path(path).name, scan.wavelength))

    def open_phases(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Добавить CIF…", "", "CIF (*.cif *.CIF)")
        if not paths:
            return

        def work():
            from .crystal import read_cif
            return [phase for path in paths for phase in read_cif(path)]

        self.start("Чтение CIF…", work, self.add_phases)

    def add_phases(self, phases):
        if len(self.phases) + len(phases) > 8:
            raise ValueError(tr("Можно выбрать до восьми фаз."))
        self.phases.extend(phases)
        self.invalidate()

    def remove_phase(self):
        index = self.summary.currentRow()
        if index >= 0:
            self.phases.pop(index)
            self.invalidate()

    def demo(self):
        def work():
            from .rietveld import simulated_mixture
            return simulated_mixture()

        def ready(data):
            scan, self.phases = data
            self.cells.setChecked(True)
            self.poisson.setChecked(True)
            self.width.setValue(0.15)
            self.zero.setValue(0)
            self.eta.setValue(0.5)
            self.set_scan(scan, tr("Симулятор · Si 62 % / 3C-SiC 38 %"), scan.wavelength)

        self.start("Моделирование смеси…", work, ready)

    def phase_table(self):
        result = self.refinement
        rows = []
        for i, phase in enumerate(self.phases):
            dilation = result.cell_scale[i] if result else 1
            rows.append((phase.label, f"{phase.mass:.4f}", f"{phase.volume * dilation**3:.4f}",
                         f"{100 * (dilation - 1):+.4f}" if result else "—",
                         f"{result.scale[i]:.6g}" if result else "—",
                         f"{100 * result.fractions[i]:.3f}" if result else "—"))
        fill(self.summary, rows)

    def invalidate(self):
        self.refinement = None
        self.export.setEnabled(False)
        self.calculate.setEnabled(self.scan is not None and bool(self.phases))
        self.metrics.clear()
        self.curve.clear()
        self.residual.clear()
        self.phase_table()
        self.status.setText("Доли нормированы по выбранным кристаллическим фазам.")
        if self.scan is not None:
            self.curve.plot(self.scan.angle, self.scan.intensity, pen="#56e0c3", name=tr("Измерение"))
            self.curve.enableAutoRange()

    def run(self):
        self.invalidate()
        params = dict(wavelength=self.wave.value(), fwhm=self.width.value(), zero=self.zero.value(),
                      eta=self.eta.value(), poisson=self.poisson.isChecked(), cells=self.cells.isChecked(),
                      limits=(self.first.value(), self.last.value()))
        scan, phases = self.scan, tuple(self.phases)

        def work():
            from .rietveld import refine
            return refine(scan, phases, **params)

        self.start("Уточнение профиля…", work, self.present)

    def present(self, result):
        self.refinement = result
        self.phase_table()
        self.curve.clear()
        self.curve.plot(result.angle, result.observed, symbol="o", symbolSize=4, pen=None,
                        symbolPen=None, symbolBrush="#56e0c3", name=tr("Измерение"))
        self.curve.plot(result.angle, result.calculated, pen=pg.mkPen("#ffb960", width=2), name=tr("Расчёт"))
        self.curve.plot(result.angle, result.background, pen="#c1a8ff", name=tr("Фон"))
        self.residual.plot(result.angle, result.difference, pen="#89baff")
        self.residual.addLine(y=0, pen="#c3ccd5")
        self.curve.setXRange(result.angle[0], result.angle[-1], padding=0)
        self.metrics.setText(f"Rp {result.rp:.2%}   ·   Rwp {result.rwp:.2%}   ·   "
                             f"√(ΣwΔ²/ν) {result.gof:.3g}   ·   FWHM {result.fwhm:.4f}°   ·   "
                             f"η {result.eta:.3f}   ·   Δ2θ {result.zero:+.4f}°")
        self.status.setText("Параметр на границе диапазона. Проверьте модель и невязку." if result.boundary
                            else "Доли нормированы по выбранным кристаллическим фазам.")
        self.export.setEnabled(True)

    def save(self):
        from .rietveld import refinement_rows
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт CSV", "rietveld.csv", "CSV (*.csv)")
        if path:
            try:
                atomic_csv(Path(path), refinement_rows(self.refinement, self.phases, self.wave.value(),
                                                       self.poisson.isChecked()))
                self.status.setText(tr("Сохранено · {0}").format(path))
            except OSError as error:
                self.status.setText(str(error))
