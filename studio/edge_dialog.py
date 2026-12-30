"""Preview the elemental corrections and their effect on a selected CIF reflection."""
from dataclasses import replace
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .diffraction_dialog import action, field, fill, table
from .edge_scan import edge_spectrum, nearest_jump, sharp_jumps
from .epitaxy import layer_reflections
from .file_io import atomic_csv
from .localization import tr
from .localized_widgets import PlotWidget, QCheckBox, QComboBox, QDialog, QFileDialog
from .widgets import label
from .xray_dispersion import CorrectionCurve, MAX_EV, MIN_EV


def _pen(color, dashed=False):
    return pg.mkPen(color, width=2, style=Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine)


class EdgeDialog(QDialog):
    def __init__(self, parent, geometry, phases, model, dispersion, lines):
        super().__init__(parent)
        self.setWindowTitle("Аномальное рассеяние · спектры по энергии")
        self.resize(1020, 770)
        self.dispersion = dispersion
        self.geometry = geometry
        self.lines = lines
        self.cells = layer_reflections(geometry, phases, model.hkl)
        self.hkl = model.hkl
        self.spectrum = None
        for line in lines:
            dispersion.corrections(line.wavelength)
        jump = nearest_jump(dispersion.symbols, lines)
        root = QVBoxLayout(self)
        selection = QHBoxLayout()
        selection.addWidget(label("Элемент"))
        self.element = QComboBox()
        self.element.setAccessibleName("Элемент")
        self.element.addItems(dispersion.symbols)
        if jump:
            self.element.setCurrentText(jump[1])
        selection.addWidget(self.element)
        selection.addWidget(label("Слой"))
        self.layer = QComboBox()
        self.layer.setAccessibleName("Слой")
        for i, layer in enumerate(geometry.layers, 1):
            self.layer.addItem(f"{i} · {phases[layer.phase].label.rsplit(' · ', 1)[-1]}")
        self.layer.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.layer.setMinimumContentsLength(12)
        selection.addWidget(self.layer, 1)
        selection.addWidget(label("({} {} {})".format(*self.hkl)))
        self.mode = QComboBox()
        self.mode.setAccessibleName("Структурный фактор")
        self.mode.addItems(("|F|² и |F₀|²", "Re F и Im F", "|F(hkl)|² − |F(−h−k−l)|²", "δ", "β", "μ"))
        selection.addWidget(self.mode)
        self.load = action(selection, "Импорт f′, f″…", self.import_csv)
        self.load.setToolTip("CSV для выбранного элемента. Столбцы energy_eV, f_prime, f_double_prime.")
        self.reset = action(selection, "Убрать CSV", self.reset_curve)
        root.addLayout(selection)

        controls = QHBoxLayout()
        self.center = field(controls, "Центр, эВ", MIN_EV, MAX_EV, lines[0].energy, 4)
        self.center.setSingleStep(.1)
        self.span = field(controls, "± эВ", .01, MAX_EV, 80., 2)
        self.span.setSingleStep(10.)
        self.focus = action(controls, "К скачку f″", self.focus_edge)
        self.focus.setToolTip("Ближайшая к центру пара узлов Henke с резким ростом f″. Положение края приблизительное.")
        self.overview = action(controls, "Все энергии", self.show_all)
        self.local = QCheckBox("CSV только для слоя")
        self.local.setToolTip("При импорте и удалении CSV использовать выбранный слой. Его таблица имеет приоритет над общей.")
        controls.addWidget(self.local)
        controls.addStretch()
        self.origin = label("", "secondary")
        controls.addWidget(self.origin)
        root.addLayout(controls)

        self.atomic = PlotWidget(background="#101d2b")
        self.reflection = PlotWidget(background="#101d2b")
        self.atomic.setLabel("left", "f′, f″ (e)")
        self.atomic.setAccessibleName("Атомные поправки по энергии")
        self.reflection.setAccessibleName("Структурный фактор по энергии")
        self.reflection.setLabel("bottom", "Энергия, эВ")
        for plot in (self.atomic, self.reflection):
            plot.setMinimumHeight(126)
            plot.showGrid(x=True, y=True, alpha=.15)
            plot.addLegend(offset=(-12, 8), colCount=2)
            plot.getAxis("left").setWidth(85)
            plot.getAxis("bottom").enableAutoSIPrefix(False)
            plot.scene().sigMouseMoved.connect(lambda point, p=plot: self.inspect(p, point))
            root.addWidget(plot, 2)
        self.atomic.setXLink(self.reflection)
        self.readout = label("")
        self.readout.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.readout)
        self.has_drift = any(line.drift_band for line in self.lines)
        columns = ("Скан", "E, эВ", "λ, Å", "f′", "f″", "|F|²", "Δ к |F₀|²", "Источник", "FWHM, эВ")
        self.grid = table((*columns, "Диапазон E(t), эВ") if self.has_drift else columns)
        self.grid.setAccessibleName("Поправки для каждой линии")
        self.grid.setMinimumHeight(128)
        self.grid.setToolTip("Выберите строку, чтобы перейти к её энергии. Для XRR используются только оптические константы.")
        root.addWidget(self.grid, 3)
        self.note = label("", "secondary")
        self.note.setWordWrap(True)
        root.addWidget(self.note)
        footer = QHBoxLayout()
        self.export = action(footer, "Экспорт спектра…", self.export_csv)
        self.status = label("", "secondary")
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        action(footer, "Отмена", self.reject)
        self.apply = action(footer, "Применить", self.accept, "primary")
        root.addLayout(footer)
        self.grid.currentCellChanged.connect(self.center_line)
        self.element.currentIndexChanged.connect(self.select_element)
        self.layer.currentIndexChanged.connect(self.select_scope)
        self.local.toggled.connect(self.refresh)
        self.center.valueChanged.connect(self.refresh)
        self.span.valueChanged.connect(self.refresh)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.select_element()

    @property
    def symbol(self):
        return self.element.currentText()

    @property
    def cell(self):
        return self.cells[self.layer.currentIndex()]

    @property
    def shift(self):
        return self.dispersion.shift(self.symbol, self.layer.currentIndex())

    @property
    def scope(self):
        return self.layer.currentIndex() if self.local.isChecked() else None

    def select_scope(self):
        with QSignalBlocker(self.local):
            self.local.setEnabled(self.symbol in dict(self.cell.sites))
            self.local.setChecked(self.dispersion.curve(self.symbol, self.layer.currentIndex()) is not None)
        self.refresh()

    def select_element(self):
        with QSignalBlocker(self.layer):
            for i, cell in enumerate(self.cells):
                if self.symbol in dict(cell.sites):
                    self.layer.setCurrentIndex(i)
                    break
        self.select_scope()
        jump = nearest_jump((self.symbol,), self.lines)
        self.focus.setEnabled(bool(jump))
        if jump and jump[0] <= 300:
            self.set_window(jump[2] + self.shift, max(8 if self.shift else 50, jump[0] * 1.3))
        else:
            self.show_all()

    def set_window(self, center, span):
        with QSignalBlocker(self.center), QSignalBlocker(self.span):
            self.center.setValue(center)
            self.span.setValue(span)
        self.refresh()

    def focus_edge(self):
        edge = min(sharp_jumps(self.symbol) + self.shift, key=lambda x: abs(x - self.center.value()))
        self.set_window(edge, 8. if self.shift else 50.)

    def show_all(self):
        energies = [line.energy for line in self.lines]
        lo, hi = min(energies), max(energies)
        self.set_window((hi + lo) / 2, max(10, .55 * (hi - lo)))

    def center_line(self, row):
        if row >= 0:
            self.set_window(self.lines[row].energy, self.span.value())

    def fill_table(self):
        rows = []
        ordinary = abs(self.cell.ordinary)**2
        for line in self.lines:
            corrections = self.dispersion.corrections(line.wavelength, self.layer.currentIndex())
            f = corrections[self.symbol]
            value, change = "—", "—"
            if line.label.startswith("GIXRD"):
                intensity = abs(self.cell.amplitude(corrections))**2
                value = f"{intensity:.5g}"
                if ordinary > 1e-20:
                    change = f"{intensity / ordinary - 1:+.2%}"
            row = (line.label, f"{line.energy:.4f}", f"{line.wavelength:.9f}",
                   f"{f.real:+.5f}", f"{f.imag:.5f}", value, change,
                   self.dispersion.source(self.symbol, line.energy, self.layer.currentIndex()),
                   f"{line.energy_fwhm_ev:g}")
            if self.has_drift:
                row += (" … ".join(f"{e:.5f}" for e in line.drift_band) if line.drift_band else "—",)
            rows.append(row)
        with QSignalBlocker(self.grid):
            selected = self.grid.currentRow()
            in_view = selected >= 0 and abs(self.lines[selected].energy - self.center.value()) <= self.span.value()
            if not in_view and any(line.energy_fwhm_ev for line in self.lines):
                selected = min(range(len(self.lines)), key=lambda i: abs(self.lines[i].energy - self.center.value()))
            fill(self.grid, rows)
            for i, line in enumerate(self.lines):
                self.grid.item(i, 0).setToolTip(line.name)
                if line.offset_ev or line.sigma_ev:
                    tip = (f"{line.energy - line.offset_ev:.5f} eV → {line.energy:.5f} eV\n"
                           f"{line.offset_ev:+.5f} ± {line.sigma_ev:.4g} eV")
                    if line.drift_band:
                        lo, hi = line.drift_band
                        tip += f"\nE(t) · {lo:.5f} … {hi:.5f} eV"
                    self.grid.item(i, 1).setToolTip(tip)
            if selected >= 0:
                self.grid.setCurrentCell(selected, 0)

    def refresh(self):
        self.status.clear()
        try:
            self.spectrum = edge_spectrum(self.cell, self.dispersion, self.symbol, self.lines,
                                          self.center.value(), self.span.value(), self.geometry, self.layer.currentIndex())
            self.fill_table()
        except ValueError as exc:
            self.spectrum = None
            self.status.setText(str(exc))
        self.export.setEnabled(self.spectrum is not None)
        self.apply.setEnabled(self.spectrum is not None)
        self.atomic.clear()
        self.reflection.clear()
        self.readout.clear()
        if self.spectrum is None:
            return
        self.draw()
        self.reset.setEnabled(self.dispersion.curve(self.symbol, self.scope) is not None)
        curve = self.dispersion.curve(self.symbol, self.layer.currentIndex()) or self.dispersion.curve(self.symbol)
        if curve is None:
            self.origin.setText("Henke · LBNL")
            note = tr("У края поглощения табличные поправки могут отличаться от данных конкретного образца.")
        else:
            hits = sum(int(curve.covers(line.energy - self.shift)) for line in self.lines)
            tag = tr("Слой") + f" {curve.layer+1}" if curve.layer is not None else "CSV"
            self.origin.setText(f"{tag} · {curve.energy[0]:g} – {curve.energy[-1]:g} eV")
            note = tr("Поправки из CSV для {0} из {1} линий. За пределами таблицы действуют общие данные.").format(
                hits, len(self.lines))
        if self.symbol not in dict(self.cell.sites):
            note += " " + tr("Элемент не входит в выбранный слой.")
        if not self.dispersion.anomalous:
            note += " " + tr("Предпросмотр с поправками. В уточнении GIXRD сейчас выбран только f₀.")
        if self.shift or any(line.energy_fwhm_ev for line in self.lines):
            self.origin.setText(f"{self.origin.text()} · ΔE {self.shift:+.4f} eV")
            if not self.has_drift:
                note += " " + tr("Полоса показывает FWHM выбранной линии. В таблице приведены значения в центре линии.")
        if self.has_drift:
            note += " " + tr("Зелёная полоса показывает диапазон E(t), синяя — FWHM. Значения в таблице относятся к середине интервала времени.")
        self.note.setText(note)

    def draw(self):
        s = self.spectrum
        energy = s.energy
        self.atomic.plot(energy, s.correction.real, pen=_pen("#56e0c3"), name="f′")
        self.atomic.plot(energy, s.correction.imag, pen=_pen("#ffb960"), name="f″")
        mode = self.mode.currentIndex()
        if mode == 0:
            baseline = np.full_like(energy, abs(self.cell.ordinary)**2)
            self.reflection.plot(energy, baseline, pen=_pen("#ada3ff", True), name="|F₀|²")
            self.reflection.plot(energy, s.intensity, pen=_pen("#86bcff"), name="|F|²")
        elif mode == 1:
            self.reflection.plot(energy, s.amplitude.real, pen=_pen("#86bcff"), name="Re F")
            self.reflection.plot(energy, s.amplitude.imag, pen=_pen("#ffb960"), name="Im F")
        elif mode == 2:
            difference = s.intensity - np.abs(s.opposite)**2
            # Suppress roundoff for centrosymmetric cells.
            if np.max(np.abs(difference)) < 1e-12 * max(1, s.intensity.max()):
                difference[:] = 0
            self.reflection.plot(energy, difference, pen=_pen("#86bcff"), name="Δ|F|²")
        else:
            values = (-s.index.real * 1e6, s.index.imag * 1e6, s.mu)[mode - 3]
            self.reflection.plot(energy, values, pen=_pen("#86bcff"), name=self.mode.currentText())
        self.reflection.setLabel("left", ("|F|² (e²)", "F (e)", "Δ|F|² (e²)", "δ × 10⁶", "β × 10⁶", "μ, см⁻¹")[mode])
        self.cursors = []
        markers = {line.energy for line in self.lines if energy[0] <= line.energy <= energy[-1]}
        row = self.grid.currentRow()
        for plot in (self.atomic, self.reflection):
            if row >= 0 and self.lines[row].energy_fwhm_ev:
                source = self.lines[row]
                half = source.energy_fwhm_ev / 2
                region = pg.LinearRegionItem((source.energy - half, source.energy + half),
                                             movable=False, brush=(90, 164, 255, 42),
                                             pen=pg.mkPen("#6096cd"))
                region.setZValue(-5)
                plot.addItem(region, ignoreBounds=True)
            if row >= 0 and self.lines[row].drift_band:
                drift = pg.LinearRegionItem(self.lines[row].drift_band, movable=False,
                                            brush=(86, 224, 195, 72), pen=pg.mkPen("#56e0c3"))
                drift.setZValue(-4)
                plot.addItem(drift, ignoreBounds=True)
            for e in sorted(markers):
                plot.addLine(x=e, pen=pg.mkPen("#c0cad6", style=Qt.PenStyle.DashLine))
            line = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen("#ffb960"))
            plot.addItem(line, ignoreBounds=True)
            self.cursors.append(line)
            plot.enableAutoRange(axis="y")
        self.reflection.setXRange(energy[0], energy[-1], padding=.01)
        self.read_at(self.center.value())

    def inspect(self, plot, point):
        if self.spectrum is not None and plot.getViewBox().sceneBoundingRect().contains(point):
            self.read_at(plot.getViewBox().mapSceneToView(point).x())

    def read_at(self, energy):
        s = self.spectrum
        i = min(np.searchsorted(s.energy, energy), len(s.energy) - 1)
        if i and energy - s.energy[i-1] < s.energy[i] - energy:
            i -= 1
        e, f, amp = s.energy[i], s.correction[i], s.amplitude[i]
        for line in self.cursors:
            line.setValue(float(e))
        phase = f"{np.angle(amp, deg=True):+.2f}°" if abs(amp) > 1e-12 else "—"
        self.readout.setText(f"{self.symbol}   ·   {e:.4f} eV   ·   f′ {f.real:+.5f}   ·   f″ {f.imag:.5f}"
                             f"   ·   |F|² {abs(amp)**2:.6g}   ·   φ {phase}")
        if self.mode.currentIndex() >= 3:
            n = s.index[i]
            mu = 4 * np.pi * n.imag * e / (self.lines[0].energy * self.lines[0].wavelength * 1e-8)
            self.readout.setText(f"{self.symbol}   ·   {e:.4f} eV   ·   δ {-n.real:.6g}   ·   β {n.imag:.6g}   ·   μ {mu:.5g} cm⁻¹")

    def import_csv(self):
        path, _ = QFileDialog.getOpenFileName(self, "Импорт f′, f″…", "", "CSV (*.csv *.txt)")
        if not path:
            return
        try:
            curve = CorrectionCurve.from_csv(path, self.symbol, layer=self.scope)
            if not any(curve.covers(line.energy - self.shift) for line in self.lines):
                raise ValueError("Диапазон таблицы не содержит ни одной энергии сканов.")
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))
            return
        self.replace_curve((curve,))
        lo, hi = max(curve.energy[0], MIN_EV), min(curve.energy[-1], MAX_EV)
        self.set_window(.5 * (hi + lo) + self.shift, max(.01, .5 * (hi - lo)))

    def replace_curve(self, curves):
        others = tuple(c for c in self.dispersion.curves if (c.symbol, c.layer) != (self.symbol, self.scope))
        self.dispersion = replace(self.dispersion, curves=others + curves)

    def reset_curve(self):
        self.replace_curve(())
        self.refresh()

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт спектра…", f"{self.symbol}-hkl.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            rows = self.spectrum.rows(self.dispersion, self.symbol, self.layer.currentIndex() + 1,
                                      self.hkl, self.cell, self.lines)
            atomic_csv(Path(path), rows)
            self.status.setText(tr("Сохранено · {0}").format(Path(path).name))
        except OSError as exc:
            self.status.setText(str(exc))
