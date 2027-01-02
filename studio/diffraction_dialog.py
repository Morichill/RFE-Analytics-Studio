from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QRectF, QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QSplitter, QTableWidgetItem, QVBoxLayout, QWidget

from .diffraction import assignments, detect_peaks, fit_mixture, identify, lattice_fft, radial_profile, two_theta
from .diffraction_io import load_image, load_scan
from .file_io import atomic_csv, csv_text
from .localization import tr
from .localized_widgets import (PlotWidget, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QInputDialog,
                                QLineEdit, QSpinBox, QTableWidget, QTabWidget)
from .powder_catalog import PowderCatalog
from .widgets import button, label


def table(headings):
    grid = QTableWidget(0, len(headings))
    grid.setHorizontalHeaderLabels(headings)
    grid.setEditTriggers(grid.EditTrigger.NoEditTriggers)
    grid.setSelectionBehavior(grid.SelectionBehavior.SelectRows)
    grid.setSelectionMode(grid.SelectionMode.SingleSelection)
    grid.verticalHeader().hide()
    grid.horizontalHeader().setStretchLastSection(True)
    grid.setAlternatingRowColors(True)
    return grid


def fill(grid, rows):
    grid.setRowCount(0)
    grid.setRowCount(len(rows))
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            item = QTableWidgetItem(str(value))
            item.setToolTip(str(value))
            grid.setItem(i, j, item)
    grid.resizeColumnsToContents()
    for col in range(grid.columnCount()):
        grid.setColumnWidth(col, min(grid.columnWidth(col) + 10, 250))


def action(layout, title, callback, style=""):
    widget = button(title, style)
    widget.setAutoDefault(False)
    widget.clicked.connect(callback)
    layout.addWidget(widget)
    return widget


def field(layout, title, low, high, value, decimals=2):
    widget = QDoubleSpinBox() if decimals else QSpinBox()
    if decimals:
        widget.setDecimals(decimals)
    widget.setRange(low, high)
    widget.setValue(value)
    widget.setKeyboardTracking(False)
    caption = label(title)
    caption.setBuddy(widget)
    widget.setAccessibleName(title)
    layout.addWidget(caption)
    layout.addWidget(widget)
    return widget


class CalculationDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.pool = parent.pool
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.complete)

    def start(self, message, work, callback):
        self.panel.setEnabled(False)
        self.status.setText(message)
        self.callback = callback
        self.future = self.pool.submit(work)
        self.timer.start(40)

    def complete(self):
        if not self.future.done():
            return
        self.timer.stop()
        self.panel.setEnabled(True)
        try:
            self.callback(self.future.result())
        except Exception as error:
            self.status.setText(str(error))
        finally:
            self.future = self.callback = None


class DiffractionDialog(CalculationDialog):
    def __init__(self, parent):
        super().__init__(parent)
        project = getattr(parent, "project", None)
        self.history_archive = project.archive if project else None
        self.setWindowTitle("Дифракция · XRD и SAED")
        self.resize(1250, 800)
        self.settings = parent.settings
        self.catalog = self.card = self.scan = self.image = self.peaks = self.profile = None
        self.source = None
        self.pitch = None
        self.indices = []
        self.selected = {}
        self.mixture = None
        root = QVBoxLayout(self)
        self.panel = QWidget()
        root.addWidget(self.panel, 1)
        body = QVBoxLayout(self.panel)
        body.setContentsMargins(0, 0, 0, 0)
        files = QHBoxLayout()
        action(files, "Каталог PDF‑2…", self.choose_catalog)
        self.library = label("Каталог не подключён", "secondary")
        files.addWidget(self.library)
        files.addStretch()
        action(files, "Открыть XRD…", lambda: self.open_file(False))
        action(files, "Электронограмма…", lambda: self.open_file(True))
        action(files, "БПФ микроснимка…", lambda: self.open_file(True, fft=True))
        self.export = action(files, "Экспорт CSV…", self.export_csv)
        self.export.setEnabled(False)
        body.addLayout(files)
        self.caption = label("Найдите карточку или откройте измерение.", "secondary")
        self.caption.setWordWrap(True)
        body.addWidget(self.caption)
        body.addWidget(label("Бирюзовый · измерение   /   Оранжевый · карточка PDF‑2", "secondary"))

        options = QHBoxLayout()
        self.wave = field(options, "λ, Å", 0.00001, 10, 1.5406, 6)
        self.constant = field(options, "K, Å·px", 0, 1e7, 0, 6)
        self.constant.setSpecialValueText(tr("Задайте K"))
        self.threshold = field(options, "Порог, %", 0.01, 100, 5)
        self.tolerance = field(options, "Допуск d, %", 0.001, 10, 0.5, 3)
        options.addStretch()
        self.calculate = action(options, "Рассчитать и найти фазы", self.analyze, "primary")
        self.calculate.setEnabled(False)
        action(options, "Ритвельд · CIF…", self.open_refinement)
        body.addLayout(options)

        self.image_controls = QWidget()
        controls = QHBoxLayout(self.image_controls)
        controls.setContentsMargins(0, 0, 0, 0)
        self.cx = field(controls, "X, px", 0, 100000, 0)
        self.cy = field(controls, "Y, px", 0, 100000, 0)
        self.mask = field(controls, "Маска, px", 1, 100000, 10, 0)
        controls.addStretch()
        controls.addWidget(label("Щелчок по снимку"))
        self.click_mode = QComboBox()
        self.click_mode.addItems(["Задать центр", "Калибровать по d", "Измерить рефлекс"])
        controls.addWidget(self.click_mode)
        body.addWidget(self.image_controls)
        self.image_controls.hide()

        panes = QSplitter()
        body.addWidget(panes, 1)
        left = QWidget()
        side = QVBoxLayout(left)
        side.setContentsMargins(0, 0, 0, 0)
        search = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("Номер, формула или название")
        self.query.returnPressed.connect(self.find)
        search.addWidget(self.query, 1)
        action(search, "Найти карточки", self.find)
        side.addLayout(search)
        self.candidates = table(("В смесь", "PDF", "Формула", "Пики", "Сходство", "Поиск"))
        self.candidates.currentCellChanged.connect(self.preview)
        self.candidates.itemChanged.connect(self.choose_phase)
        side.addWidget(self.candidates, 2)
        self.description = label("")
        self.description.setWordWrap(True)
        side.addWidget(self.description)
        self.mixture_panel = QWidget()
        selection = QVBoxLayout(self.mixture_panel)
        selection.setContentsMargins(0, 0, 0, 0)
        mixture = QHBoxLayout()
        self.fit = action(mixture, "Оценить смесь", self.fit_selected)
        self.fit.setEnabled(False)
        action(mixture, "Снять выбор", self.clear_selection)
        selection.addLayout(mixture)
        self.fractions = table(("PDF", "Формула", "RIR", "Сигнал, %", "Масса ≈ %"))
        selection.addWidget(self.fractions, 1)
        self.fit_note = label("", "secondary")
        self.fit_note.setWordWrap(True)
        selection.addWidget(self.fit_note)
        side.addWidget(self.mixture_panel, 1)
        self.mixture_panel.hide()
        panes.addWidget(left)
        right = QSplitter(Qt.Orientation.Vertical)
        self.views = QTabWidget()
        self.plot = PlotWidget(background="#101d2b")
        self.picture = PlotWidget(background="#0a111c")
        self.picture.setAspectLocked(True)
        self.picture.invertY(True)
        self.picture.scene().sigMouseClicked.connect(self.image_click)
        self.views.addTab(self.plot, "Профиль")
        self.views.addTab(self.picture, "Электронограмма и кольца")
        right.addWidget(self.views)
        self.tables = QTabWidget()
        self.measured = table(("2θ / R", "I, %", "d, Å", "PDF · d, Å", "Δd, %", "h k l"))
        self.reference = table(("h k l", "d, Å", "I, %", "2θ, °", "R, px"))
        self.tables.addTab(self.measured, "Измеренные пики")
        self.tables.addTab(self.reference, "Рефлексы карточки")
        right.addWidget(self.tables)
        right.setSizes([380, 210])
        panes.addWidget(right)
        panes.setSizes([500, 700])
        self.status = label("Кандидаты требуют проверки. Сходство не является вероятностью.", "secondary")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        for widget in (self.wave, self.constant, self.threshold, self.tolerance, self.cx, self.cy, self.mask):
            widget.valueChanged.connect(self.invalidate)
        path = self.settings.value("diffraction/pdf2", "", type=str)
        if path:
            self.open_catalog(path)

    def open_refinement(self):
        from .rietveld_dialog import RietveldDialog

        dialog = RietveldDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def choose_catalog(self):
        directory = QFileDialog.getExistingDirectory(self, "Папка с PDF2.DAT")
        if directory:
            self.open_catalog(directory)

    def open_catalog(self, path):
        self.start("Чтение карточек PDF‑2…", lambda: PowderCatalog(path), self.catalog_ready)

    def catalog_ready(self, catalog):
        self.catalog = catalog
        self.settings.setValue("diffraction/pdf2", str(catalog.path))
        self.library.setText(tr("Карточек · {0}").format(len(catalog.starts)))
        self.library.setToolTip(str(catalog.path))
        self.show_cards([])
        self.invalidate()
        self.status.setText("Каталог открыт только для чтения. Найдите карточку или рассчитайте пики.")

    def open_file(self, electron, *, fft=False):
        filters = ("SAED (*.png *.tif *.tiff *.jpg *.jpeg *.bmp)" if electron else
                   "XRD (*.raw *.uxd *.brml *.xrdml *.xml *.xy *.xye *.dat *.csv *.txt)")
        path, _ = QFileDialog.getOpenFileName(self, "Открыть данные дифракции", "", filters + ";;* (*)")
        if not path:
            return
        pitch = None
        if fft:
            pitch, ok = QInputDialog.getDouble(self, "БПФ микроснимка", "Размер пикселя HRTEM, Å/px",
                                               0.1, 0.000001, 1000, 6)
            if not ok:
                return
        self.load(Path(path), electron, pitch=pitch)

    def load(self, path, electron, *, pitch=None):
        def work():
            data = load_image(path) if electron else load_scan(path)
            return lattice_fft(data) if pitch else data

        self.start("Чтение измерения…", work, lambda data: self.set_source(path, data, electron, pitch))

    def set_source(self, path, data, electron, pitch):
        self.peaks = None
        self.show_cards([])
        self.source = path
        self.pitch = pitch
        self.image = data if electron else None
        self.scan = None if electron else data
        self.image_controls.setVisible(electron)
        self.mixture_panel.setVisible(not electron)
        self.wave.setEnabled(not electron)
        self.constant.setEnabled(electron and not pitch)
        for control in (self.cx, self.cy, self.click_mode):
            control.setEnabled(not pitch)
        if electron:
            h, w = data.shape
            for field, length in ((self.cx, w), (self.cy, h)):
                with QSignalBlocker(field):
                    field.setRange(0, length - 1)
                    field.setValue(length // 2 if pitch else (length - 1) / 2)
            self.click_mode.setCurrentIndex(2 if pitch else 0)
            detail = f"{w} × {h} px"
            if pitch:
                detail = f"FFT · {detail} · {pitch:g} Å/px"
                self.status.setText("БПФ центрального квадрата. Щёлкните по рефлексу для измерения d.")
            else:
                self.status.setText("Задайте центр и K = R × d или калибруйте по известному кольцу.")
        else:
            with QSignalBlocker(self.wave):
                self.wave.setValue(data.wavelength or 1.5406)
            self.status.setText("Проверьте длину волны перед расчётом.")
            detail = tr("λ из файла") if data.wavelength else tr("λ не указана · проверьте значение")
        self.caption.setText(f"{path.name} · {detail}")
        self.caption.setToolTip(str(path))
        with QSignalBlocker(self.constant):
            self.constant.setValue(pitch * data.shape[0] if pitch else 0)
        self.views.setCurrentIndex(int(electron))
        self.calculate.setEnabled(True)
        self.invalidate()

    def invalidate(self):
        reset = self.peaks is not None
        self.peaks = self.profile = None
        self.export.setEnabled(False)
        self.clear_selection()
        if reset:
            self.show_cards([])
            self.status.setText("Параметры изменились. Выполните расчёт заново.")
        self.draw()

    def analyze(self):
        image, scan, catalog = self.image, self.scan, self.catalog
        scale = self.constant.value() if image is not None else self.wave.value()
        center = self.cx.value(), self.cy.value()
        mask = self.mask.value()
        threshold, tolerance = self.threshold.value() / 100, self.tolerance.value() / 100
        if not scale:
            self.status.setText("Задайте центр и K = R × d или калибруйте по известному кольцу.")
            return

        def work():
            profile = radial_profile(image, center, mask) if image is not None else (scan.angle, scan.intensity)
            peaks = detect_peaks(*profile, scale, threshold, electron=image is not None)
            matches = identify(catalog, peaks, tolerance) if catalog and len(peaks.d) > 1 else []
            return profile, peaks, matches

        self.start("Поиск пиков и сравнение с карточками…", work, self.results)

    def results(self, result):
        self.profile, self.peaks, matches = result
        self.clear_selection()
        self.show_cards([m.index for m in matches], matches)
        if not matches:
            self.draw()
        self.tables.setCurrentIndex(0)
        self.export.setEnabled(True)
        note = "Кандидаты требуют проверки. Сходство не является вероятностью."
        if not matches:
            note = "Нет совпадений по двум пикам. Проверьте каталог и калибровку."
        elif any(m.residual for m in matches):
            note = "Сходство не является вероятностью. Остаток рассчитан без пиков первого кандидата."
        self.status.setText(tr("Пиков · {0}").format(len(self.peaks.d)) + "   " + tr(note))

    def find(self):
        if not self.catalog:
            self.status.setText("Сначала выберите каталог PDF‑2.")
            return
        indices = self.catalog.find(self.query.text())
        self.show_cards(indices[:100])
        if not indices:
            self.draw()
        self.status.setText(tr("Карточек найдено · {0}. Показано · {1}").format(len(indices), len(self.indices)))

    def show_cards(self, indices, matches=None):
        self.indices = indices
        self.card = None
        self.description.setText("")
        rows = []
        for i, index in enumerate(indices):
            code = self.catalog.numbers[index]
            match = matches[i] if matches else None
            rows.append(("", f"{code[:2]}-{code[2:]}", self.catalog.formulas[index],
                         match.hits if match else "", f"{match.score:.3f}" if match else "",
                         tr("Остаток" if match.residual else "Все") if match else ""))
        grid = self.candidates
        with QSignalBlocker(grid):
            enabled = self.peaks is not None and not self.peaks.electron
            grid.setColumnHidden(0, not enabled)
            for column in (3, 4):
                grid.setColumnHidden(column, not matches)
            grid.setColumnHidden(5, not matches or not any(m.residual for m in matches))
            fill(grid, rows)
            for i, index in enumerate(indices):
                grid.item(i, 2).setToolTip(self.catalog.names[index] + " · " + self.catalog.formulas[index])
            if matches:
                grid.setColumnWidth(2, 112)
            if enabled:
                for i, index in enumerate(indices):
                    item = grid.item(i, 0)
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(Qt.CheckState.Checked if index in self.selected else Qt.CheckState.Unchecked)
        if indices:
            grid.setCurrentCell(0, 1)
            if self.peaks is None:
                self.tables.setCurrentIndex(1)

    def preview(self, row, *_):
        if row < 0:
            return
        try:
            self.card = self.catalog.card(self.indices[row])
            self.description.setText(f"{self.card.number} · {self.card.name} · {self.card.formula} · RIR {self.card.rir or '—'}")
        except (OSError, ValueError) as error:
            self.card = None
            self.status.setText(str(error))
        self.draw()

    def draw(self):
        electron = self.image is not None
        self.measured.horizontalHeaderItem(0).setText("R, px" if electron else "2θ, °")
        lines = self.card.lines if self.card else ()
        d = np.array([line.d for line in lines])
        angles = two_theta(d, self.wave.value())
        constant = self.constant.value()
        radii = constant / d
        values = [(line.hkl, f"{line.d:g}", f"{100 * line.intensity:.2f}",
                   f"{angle:.4f}" if np.isfinite(angle) else "—", f"{r:.2f}" if constant else "—")
                  for line, angle, r in zip(lines, angles, radii)]
        fill(self.reference, values)
        self.plot.clear()
        self.plot.setLabel("bottom", "Радиус, px" if electron else "2θ, °")
        self.plot.setLabel("left", "Интенсивность")
        profile = self.profile
        if self.scan is not None:
            profile = self.scan.angle, self.scan.intensity
        measured = []
        maximum = 100
        if profile:
            x, y = profile
            maximum = max(float(y.max()), 1)
            self.plot.plot(x, y, pen=pg.mkPen("#51d6c1", width=1.5))
            if self.peaks is not None:
                peaks = self.peaks
                self.plot.plot(peaks.position, np.interp(peaks.position, x, y), pen=None, symbol="o",
                               symbolSize=6, symbolBrush="#d4f570")
                hits = assignments(self.card, peaks, self.tolerance.value() / 100) if self.card else {}
                for i, (pos, spacing, height) in enumerate(zip(peaks.position, peaks.d, peaks.height)):
                    line = hits.get(i)
                    measured.append((f"{pos:.4f}", f"{height * 100:.2f}", f"{spacing:.6g}",
                                     f"{line.d:g}" if line else "—",
                                     f"{100 * (spacing / line.d - 1):+.3f}" if line else "—",
                                     line.hkl if line else ""))
        fill(self.measured, measured)
        if lines and (not electron or constant):
            positions = radii if electron else angles
            visible = np.isfinite(positions)
            if profile:
                visible &= (positions >= x[0]) & (positions <= x[-1])
            heights = np.array([line.intensity for line in lines]) * maximum
            coords = np.repeat(positions[visible], 2)
            sticks = np.zeros(len(coords))
            sticks[1::2] = heights[visible]
            self.plot.plot(coords, sticks, connect="pairs", pen=pg.mkPen("#ffb960", width=2))
        self.plot.enableAutoRange()
        self.draw_rings(radii)

    def draw_rings(self, radii):
        self.picture.clear()
        if self.image is not None:
            h, w = self.image.shape
            cx, cy = self.cx.value(), self.cy.value()
            pixels = pg.ImageItem(np.log1p(self.image) if self.pitch else self.image, axisOrder="row-major")
            pixels.setRect(QRectF(-0.5, -0.5, w, h))
            self.picture.addItem(pixels)
            limit = max(np.hypot(x - cx, y - cy) for x in (0, w) for y in (0, h))
        else:
            cx = cy = 0
            limit = np.inf
            if self.card and not self.constant.value():
                # Uncalibrated preview is in reciprocal Å, never treated as measured pixels.
                radii = np.array([1 / line.d for line in self.card.lines])
        units = "px" if self.image is not None or self.constant.value() else "Å⁻¹"
        self.picture.setLabel("bottom", "X, " + units)
        self.picture.setLabel("left", "Y, " + units)
        self.picture.plot([cx], [cy], symbol="+", symbolSize=14, symbolBrush="#f4fcff", pen=None)
        for rings, color in ((radii, "#ffb960"), (self.peaks.position if self.image is not None
                                                   and self.peaks is not None else [], "#51d6c1")):
            visible = np.array([r for r in rings if 0 < r <= limit])
            if len(visible):
                t = np.r_[np.linspace(0, 2 * np.pi, 361), np.nan]
                xs = cx + visible[:, None] * np.cos(t)
                ys = cy + visible[:, None] * np.sin(t)
                self.picture.plot(xs.ravel(), ys.ravel(), connect="finite", pen=pg.mkPen(color, width=1.2))
        if self.image is not None:
            self.picture.setRange(QRectF(-0.5, -0.5, w, h), padding=0.01)
        else:
            self.picture.enableAutoRange()

    def image_click(self, event):
        if self.image is None or event.button() != Qt.MouseButton.LeftButton:
            return
        point = self.picture.getViewBox().mapSceneToView(event.scenePos())
        x, y = point.x(), point.y()
        h, w = self.image.shape
        if 0 <= x < w and 0 <= y < h:
            self.measure_at(x, y)

    def measure_at(self, x, y):
        mode = self.click_mode.currentIndex()
        if mode == 0:
            with QSignalBlocker(self.cx), QSignalBlocker(self.cy):
                self.cx.setValue(x)
                self.cy.setValue(y)
            self.invalidate()
            return
        radius = np.hypot(x - self.cx.value(), y - self.cy.value())
        if radius < 1:
            self.status.setText("Выберите точку за пределами центрального пучка.")
            return
        if mode == 1:
            known, ok = QInputDialog.getDouble(self, "Калибровка SAED", "Известное d, Å", 2, 0.00001, 1000, 6)
            if ok:
                self.constant.setValue(radius * known)
                self.click_mode.setCurrentIndex(2)
            else:
                return
        elif not self.constant.value():
            self.status.setText("Задайте центр и K = R × d или калибруйте по известному кольцу.")
            return
        d = self.constant.value() / radius
        message = f"R = {radius:.2f} px   ·   d = {d:.5f} Å"
        if self.card and self.card.lines:
            line = min(self.card.lines, key=lambda ref: abs(d / ref.d - 1))
            error = 100 * (d / line.d - 1)
            if abs(error) <= self.tolerance.value():
                message += f"   ·   PDF {self.card.number}   ({line.hkl or '—'})   Δd = {error:+.3f}%"
        self.status.setText(message)

    def choose_phase(self, item):
        if item.column() != 0:
            return
        index = self.indices[item.row()]
        if item.checkState() == Qt.CheckState.Checked:
            try:
                if len(self.selected) >= 6:
                    raise ValueError("Можно выбрать до шести фаз.")
                self.selected[index] = self.catalog.card(index)
            except (OSError, ValueError) as error:
                with QSignalBlocker(self.candidates):
                    item.setCheckState(Qt.CheckState.Unchecked)
                self.status.setText(str(error))
                return
        else:
            self.selected.pop(index, None)
        self.show_mixture(None)

    def clear_selection(self):
        self.selected.clear()
        with QSignalBlocker(self.candidates):
            for row in range(self.candidates.rowCount()):
                self.candidates.item(row, 0).setCheckState(Qt.CheckState.Unchecked)
        self.show_mixture(None)

    def fit_selected(self):
        try:
            self.show_mixture(fit_mixture(list(self.selected.values()), self.peaks, self.tolerance.value() / 100))
        except ValueError as error:
            self.status.setText(str(error))

    def show_mixture(self, result):
        self.mixture = result
        self.fit.setEnabled(len(self.selected) >= 2)
        rows = []
        for i, card in enumerate(self.selected.values()):
            signal = f"{100 * result.signal[i]:.2f}" if result else "—"
            mass = f"{100 * result.mass[i]:.2f}" if result and result.mass is not None else "—"
            rows.append((card.number, card.formula, card.rir or "—", signal, mass))
        fill(self.fractions, rows)
        note = "Для оценки смеси отметьте от двух до шести фаз XRD."
        if result:
            note = ("Нет RIR для всех фаз. Доступны только доли сигнала." if result.mass is None else
                    "Оценка по RIR только среди выбранных кристаллических фаз.")
            note = tr(note) + "   " + tr("Невязка · {0}").format(f"{result.residual:.1%}")
        self.fit_note.setText(note)

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт CSV", self.source.stem + "-diffraction.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            atomic_csv(Path(path), self.report())
            self.status.setText(tr("Сохранено · {0}").format(path))
        except OSError as error:
            self.status.setText(str(error))

    def report(self):
        electron = self.peaks.electron
        mode = "HRTEM-FFT" if self.pitch else ("SAED" if electron else "XRD")
        yield ("file", csv_text(self.source.name), "mode", mode)
        if self.pitch:
            yield ("pixel_pitch_A", self.pitch, "crop_px", self.image.shape[0])
        if electron:
            yield ("K_A_px", self.constant.value(), "x_px", self.cx.value(), "y_px", self.cy.value(),
                   "mask_px", self.mask.value())
        else:
            yield ("wavelength_A", self.wave.value())
        yield ("threshold_pct", self.threshold.value(), "tolerance_pct", self.tolerance.value(),
               "reference", self.card.number if self.card else "")
        yield ("radius_px" if electron else "two_theta_deg", "net_pct", "d_A", "reference_d_A", "delta_pct", "hkl")
        for i in range(self.measured.rowCount()):
            yield tuple(self.measured.item(i, j).text() for j in range(6))
        if self.mixture:
            yield ()
            yield ("relative_residual", self.mixture.residual)
            yield ("phase", "formula", "RIR", "signal_pct", "estimated_crystalline_mass_pct")
            for i, card in enumerate(self.selected.values()):
                yield (card.number, csv_text(card.formula), card.rir, self.mixture.signal[i] * 100,
                       self.mixture.mass[i] * 100 if self.mixture.mass is not None else "")
