from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QHeaderView, QHBoxLayout, QSplitter, QVBoxLayout, QWidget

from .diffraction_dialog import CalculationDialog, action, field, fill, table
from .diffraction_io import CU_KA, load_scan
from .epitaxy_controls import EpitaxyControls
from .file_io import atomic_csv
from .film_controls import FilmControls
from .localization import tr
from .localized_widgets import PlotWidget, QCheckBox, QComboBox, QFileDialog, QTabWidget
from .widgets import label


class TextureInput(NamedTuple):
    """Keep edits, including an incomplete hkl, when the selected phase changes."""
    mode: int = 0
    hkl: tuple[int, int, int] = (0, 0, 1)
    r: float = 0.85

    def model(self):
        from .crystal import Texture
        return Texture(self.hkl, self.r, self.mode == 2) if self.mode else None


class RietveldDialog(CalculationDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Уточнение по Ритвельду")
        self.resize(1140, 840)
        self.scan = self.refinement = None
        self.loaded_structure = None
        self.extra_gixrd_scans = ()
        self.xrr_scans = ()
        self.dispersion_formula = None
        self.anomalous = True
        self.correction_curves = ()
        self.energy_fwhm_ev = 0.
        self.energy_calibration = None
        self.scan_time_min = None
        self.scan_timeline = None
        self.phases = []
        self.textures = []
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
        self.film_demo = action(files, "Пример плёнки", lambda: self.demo(film=True))
        self.gi_demo = action(files, "Пример GIXRD", lambda: self.demo(gixrd=True))
        files.addStretch()
        self.calculate = action(files, "Уточнить", self.run, "primary")
        self.export = action(files, "Экспорт CSV…", self.save)
        layout.addLayout(files)
        self.caption = label("Откройте скан 2θ и добавьте CIF или запустите пример.")
        self.caption.setWordWrap(True)
        layout.addWidget(self.caption)
        self.settings = QTabWidget()
        profile = QWidget()
        profile_layout = QVBoxLayout(profile)
        self.film = FilmControls(self)
        self.settings.addTab(profile, "Излучение и профиль")
        self.settings.addTab(self.film, "Плёнка и подложка")
        self.epitaxy = EpitaxyControls(self)
        self.settings.addTab(self.epitaxy, "Сверхрешётка")
        layout.addWidget(self.settings)
        source = QHBoxLayout()
        self.wave = field(source, "λ1, Å", 0.00001, 10, parent.wave.value(), 9)
        self.doublet = QCheckBox("Дублет Kα1/Kα2")
        self.doublet.setToolTip("Отключите для монохроматического скана и после удаления Kα2.")
        source.addWidget(self.doublet)
        self.wave2 = field(source, "λ2, Å", 0, 10, CU_KA.alpha2, 9)
        self.wave2.setSpecialValueText(tr("Задайте λ2"))
        self.ratio = field(source, "I2/I1", 0.0001, 1, CU_KA.ratio, 4)
        self.ratio.setToolTip("Отношение интегральных интенсивностей Kα2 и Kα1 источника.")
        for wave in (self.wave, self.wave2):
            wave.setSingleStep(0.0001)
        self.ratio.setSingleStep(0.01)
        self.copper = action(source, "Cu Kα", lambda: self.set_doublet(CU_KA))
        self.from_file = action(source, "Дублет из файла", lambda: self.set_doublet(self.scan.doublet))
        self.from_file.setEnabled(False)
        source.addStretch()
        profile_layout.addLayout(source)
        params = QHBoxLayout()
        self.first = field(params, "2θ min, °", 0, 180, 0, 4)
        self.last = field(params, "2θ max, °", 0, 180, 180, 4)
        self.width = field(params, "FWHM, °", 0.01, 3, 0.15, 4)
        self.zero = field(params, "Δ2θ, °", -1, 1, 0, 4)
        self.eta = field(params, "η", 0, 1, 0.5, 3)
        self.energy = field(params, "E₁, эВ", 0, 30000, 0, 4)
        self.energy.setSpecialValueText("—")
        self.energy.setSingleStep(.1)
        self.energy.setToolTip("Энергия λ₁ до 30 кэВ. Для дублета проверьте также λ₂.")
        self.energy.valueChanged.connect(self.edit_energy)
        self.wave.valueChanged.connect(self.show_energy)
        self.show_energy()
        params.addStretch()
        profile_layout.addLayout(params)
        options = QHBoxLayout()
        self.cells = QCheckBox("Уточнять размеры ячеек (±0,5 %)")
        self.poisson = QCheckBox("Пуассоновские веса")
        self.poisson.setChecked(True)
        options.addWidget(self.cells)
        options.addWidget(self.poisson)
        self.show_emission = QCheckBox("Показать Kα1 и Kα2")
        self.show_emission.setToolTip("Вклад каждой компоненты дублета без фона и подложки.")
        self.show_emission.toggled.connect(self.draw_profile)
        options.addWidget(self.show_emission)
        self.show_layers = QCheckBox("Плёнка и подложка")
        self.show_layers.setChecked(True)
        self.show_layers.toggled.connect(self.draw_profile)
        options.addWidget(self.show_layers)
        options.addStretch()
        self.geometry_note = label("", "secondary")
        options.addWidget(self.geometry_note)
        layout.addLayout(options)
        self.summary = table(("CIF", "ZM, u", "V, Å³", "Δa/a, %", "Текстура (h k l)", "r",
                              "Масштаб", "Масса, %", "1σ, п. п."))
        self.summary.setMinimumHeight(108)
        self.summary.horizontalHeader().setStretchLastSection(False)
        self.summary.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.summary.horizontalHeaderItem(8).setToolTip(tr("Стандартная погрешность доли в процентных пунктах."))
        tables = QHBoxLayout()
        tables.addWidget(self.summary, 1)
        self.satellites = table(("λ, Å", "m", "2θ, °", "Q⊥, Å⁻¹"))
        self.satellites.setMinimumHeight(108)
        self.satellites.horizontalHeader().setStretchLastSection(False)
        self.satellites.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.satellites.setAccessibleName(tr("Расчётные положения сателлитов"))
        self.satellites.cellDoubleClicked.connect(self.zoom_satellite)
        self.satellites.setToolTip(tr("Двойной щелчок увеличивает участок вокруг выбранного порядка."))
        tables.addWidget(self.satellites, 1)
        layout.addLayout(tables, 1)
        self.orientation = QWidget()
        orientation = QHBoxLayout(self.orientation)
        orientation.setContentsMargins(0, 0, 0, 0)
        orientation.addWidget(label("Текстура выбранной фазы"))
        self.texture_mode = QComboBox()
        self.texture_mode.addItems(("Без текстуры", "Задать r", "Уточнять r"))
        self.texture_mode.setAccessibleName("Текстура выбранной фазы")
        orientation.addWidget(self.texture_mode)
        self.axis = [field(orientation, name, -99, 99, int(name == "l"), 0) for name in "hkl"]
        self.texture_r = field(orientation, "r₀", 0.2, 5, 0.85, 4)
        self.texture_r.setSingleStep(0.05)
        self.texture_r.setToolTip("Начальное или фиксированное r. При r < 1 усилены нормали вдоль оси текстуры.")
        orientation.addStretch()
        orientation.addWidget(label("Марч–Доллаз · r = 1 без текстуры", "secondary"))
        layout.addWidget(self.orientation)
        self.metrics = label("")
        self.metrics.setWordWrap(True)
        layout.addWidget(self.metrics)
        plots = QSplitter(Qt.Orientation.Vertical)
        self.curve, self.residual = PlotWidget(background="#101d2b"), PlotWidget(background="#101d2b")
        self.curve.setMinimumHeight(140)
        self.residual.setMinimumHeight(100)
        self.curve.setLabel("left", "Интенсивность")
        self.residual.setLabel("left", "Iobs − Icalc")
        self.residual.setLabel("bottom", "2θ, °")
        self.residual.setXLink(self.curve)
        self.curve.addLegend(offset=(-10, 6), colCount=2, verSpacing=-2)
        plots.addWidget(self.curve)
        plots.addWidget(self.residual)
        plots.setSizes([320, 130])
        layout.addWidget(plots, 3)
        self.status = label("Доли нормированы по выбранным кристаллическим фазам.", "secondary")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.summary.currentCellChanged.connect(self.load_texture)
        self.film.changed.connect(self.invalidate)
        self.texture_mode.currentIndexChanged.connect(self.edit_texture)
        for spin in (*self.axis, self.texture_r):
            spin.valueChanged.connect(self.edit_texture)
        for spin in (self.wave, self.wave2, self.ratio, self.first, self.last, self.width, self.eta, self.zero):
            spin.valueChanged.connect(self.invalidate)
        for check in (self.poisson, self.cells, self.doublet):
            check.toggled.connect(self.invalidate)
        if parent.scan is not None:
            self.set_scan(parent.scan, parent.source.name, parent.wave.value())
        else:
            self.invalidate()

    def show_energy(self):
        from periodictable.xsf import xray_energy
        value = xray_energy(self.wave.value()) * 1000
        with QSignalBlocker(self.energy):
            self.energy.setValue(value if value <= 30000.0001 else 0)

    def edit_energy(self, energy):
        from periodictable.xsf import xray_wavelength
        if energy > 0:
            wave = xray_wavelength(energy / 1000)
            if wave > 10:
                self.status.setText("Табличная дисперсия доступна до 30 кэВ при λ не более 10 Å.")
            else:
                self.wave.setValue(wave)
        self.show_energy()

    def set_scan(self, scan, name, wavelength):
        self.loaded_structure = None
        self.epitaxy.example = False
        self.epitaxy.shift_example = False
        self.energy_fwhm_ev = 0.
        self.energy_calibration = None
        self.scan_time_min = None
        self.scan_timeline = None
        self.extra_gixrd_scans = ()
        self.xrr_scans = ()
        self.dispersion_formula = None
        self.anomalous = True
        self.correction_curves = ()
        self.scan = scan
        self.caption.setText(name)
        self.film.reset(scan.incidence_deg)
        self.settings.setCurrentIndex(1 if scan.incidence_deg is not None else 0)
        self.wave.setValue(wavelength or CU_KA.alpha1)
        self.doublet.setChecked(False)
        self.from_file.setEnabled(scan.doublet is not None)
        preset = scan.doublet or (CU_KA if abs(self.wave.value() - CU_KA.alpha1) < 0.0005 else None)
        self.wave2.setValue(preset.alpha2 if preset else 0)
        self.ratio.setValue(scan.doublet.ratio if scan.doublet else CU_KA.ratio)
        self.first.setValue(float(scan.angle[0]))
        self.last.setValue(float(scan.angle[-1]))
        self.invalidate()
        self.status.setText("В файле есть параметры дублета. Нажмите «Дублет из файла», если Kα2 сохранена."
                            if scan.doublet else "Проверьте длину волны и стартовые параметры профиля.")
        if scan.incidence_deg is not None:
            self.status.setText("Из файла взят постоянный угол падения. Задайте толщину, μ и проверьте излучение.")

    def set_doublet(self, source):
        self.wave.setValue(source.alpha1)
        self.wave2.setValue(source.alpha2)
        self.ratio.setValue(source.ratio)
        self.doublet.setChecked(True)

    def open_scan(self):
        path, _ = QFileDialog.getOpenFileName(self, "Открыть XRD…")
        if path:
            self.start("Чтение измерения…", lambda: load_scan(path),
                       lambda scan: self.set_scan(scan, Path(path).name, scan.wavelength))

    def open_series(self):
        from .structure_series import load_series
        path, _ = QFileDialog.getOpenFileName(self, "Открыть серию…", "", "RFE Studio (*.rfefit)")
        if path:
            self.start("Проверка содержимого серии…", lambda: load_series(path), self.preview_series)

    def open_structure_batch(self):
        from .structure_batch_dialog import StructureBatchDialog

        dialog = StructureBatchDialog(self, history_archive=self.parent().history_archive)
        dialog.exec()
        dialog.deleteLater()

    def preview_series(self, series):
        from .series_dialog import SeriesPreview
        preview = SeriesPreview(self, series)
        accepted = preview.exec()
        use_solution = preview.resume.isChecked()
        preview.deleteLater()
        if not accepted:
            self.status.setText("Открытие отменено. Текущие данные сохранены.")
            return
        if use_solution:
            series = series.from_solution()
        first = series.scans[0]
        self.phases = list(series.phases)
        self.textures = [TextureInput() for _ in self.phases]
        self.set_scan(first.scan, first.name, series.wavelength)
        self.energy_fwhm_ev = first.energy_fwhm_ev
        self.energy_calibration = first.calibration
        self.scan_time_min = first.time_min
        self.scan_timeline = first.timeline
        self.extra_gixrd_scans = series.scans[1:]
        self.xrr_scans = series.xrr
        self.dispersion_formula = series.substrate_formula
        self.anomalous = series.anomalous
        self.correction_curves = series.curves
        self.wave2.setValue(series.wavelength2 or 0.)
        self.doublet.setChecked(series.wavelength2 is not None)
        self.ratio.setValue(series.ratio)
        self.first.setValue(series.limits[0])
        self.last.setValue(series.limits[1])
        self.zero.setValue(series.zero)
        self.width.setValue(series.fwhm)
        self.eta.setValue(series.eta)
        self.poisson.setChecked(series.poisson)
        self.film.set_stack(series.geometry)
        self.epitaxy.set_model(series.model)
        self.loaded_structure = (self.film.stack, series.variables)
        self.settings.setCurrentWidget(self.epitaxy)
        self.invalidate()
        self.status.setText(tr("Загружено GIXRD {0} и XRR {1}. Нажмите «Уточнить слои…» для проверки настроек.").format(
            len(series.scans), len(series.xrr)))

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
        self.textures.extend(TextureInput() for _ in phases)
        self.invalidate()

    def remove_phase(self):
        index = self.summary.currentRow()
        if index >= 0:
            self.phases.pop(index)
            self.textures.pop(index)
            self.film.phase_removed(index)
            self.invalidate()

    def demo(self, film=False, gixrd=False, stack=False, epitaxy=False, energies=False, edge=False, shifts=False,
             calibrated=False, drift=False, timed=False, exposure=False, clock_demo=False, decay_demo=False):
        film = film or gixrd
        clock_demo = clock_demo or decay_demo
        exposure = exposure or clock_demo
        timed = timed or exposure
        drift = drift or timed
        calibrated = calibrated or drift
        shifts = shifts or calibrated
        edge = edge or shifts
        energies = energies or edge
        epitaxy = epitaxy or energies

        def work():
            from .rietveld import simulated_gixrd, simulated_mixture, simulated_stack
            if epitaxy:
                from .epitaxy import simulated_edge_series, simulated_energy_series, simulated_superlattice
                if timed:
                    from .epitaxy import simulated_shift_series
                    return simulated_shift_series(timed=True, exposure=exposure, clock_demo=clock_demo,
                                                  decay_demo=decay_demo)
                if drift:
                    from .epitaxy import simulated_drift_series
                    return simulated_drift_series()
                if calibrated:
                    from .epitaxy import simulated_calibration_series
                    return simulated_calibration_series()
                if shifts:
                    from .epitaxy import simulated_shift_series
                    return simulated_shift_series()
                if edge:
                    return simulated_edge_series()
                return simulated_energy_series() if energies else simulated_superlattice()
            if stack:
                return simulated_stack()
            return simulated_gixrd() if gixrd else simulated_mixture(film=film)

        def ready(data):
            scan, self.phases = data[:2]
            self.textures = ([TextureInput(2, (1, 1, 1)), TextureInput(2)] if film
                             else [TextureInput() for _ in self.phases])
            self.cells.setChecked(not epitaxy)
            self.poisson.setChecked(True)
            self.width.setValue(0.045 if epitaxy else 0.15)
            self.zero.setValue(0)
            self.eta.setValue(0.15 if epitaxy else 0.5)
            name = ("Симулятор · Плёнка · Si 62 % (111), r = 0,68 · 3C-SiC 38 % (001), r = 0,78 · Cu Kα"
                    if film else "Симулятор · Si 62 % / 3C-SiC 38 %")
            if gixrd:
                name = "Симулятор GIXRD · Si 62 % / 3C-SiC 38 % · Cu Kα · масштаб подложки 1,25"
            if stack:
                name = "Волновой GIXRD · Si 62 % / 3C-SiC 38 % · прослойка 4 нм · Cu Kα"
            if epitaxy:
                name = "Симулятор · Si / SiGe · 8 периодов по 9 нм · (113) · Cu Kα"
            if edge:
                name = "Симулятор · Si / SiGe (113) · Cu Kα и K-край Ge · 11 101 и 11 105 эВ"
            if shifts:
                name = "Симулятор · SiGe (113) · сдвиги Ge −1,35 и +1,75 эВ · старт с нуля"
            if calibrated:
                name = "Симулятор · SiGe (113) · эталон Ge · независимый дублет Cu Kα"
            if drift:
                name = "Симулятор · SiGe (113) · дрейф шкалы · независимый дублет Cu Kα"
            if timed:
                name = "Симулятор · SiGe (113) · дрейф внутри скана · независимый дублет Cu Kα"
            if exposure:
                name = "Симулятор · SiGe (113) · экспозиция и погрешность времени"
            if clock_demo:
                name = "Симулятор · SiGe (113) · сдвиг часов +24 с · корреляция меток 0,6"
            if decay_demo:
                name = "Симулятор · SiGe (113) · Δt = +24 с · ρ = 0,8 · τ = 60 с"
            self.set_scan(scan, name, scan.wavelength)
            if film or stack or epitaxy:
                self.set_doublet(scan.doublet)
            if stack or epitaxy:
                geometry = data[2]
                if shifts:
                    geometry = replace(geometry, layers=tuple(replace(layer, edge_shift_ev=0.)
                                                              for layer in geometry.layers))
                    self.epitaxy.shift_example = True
                self.film.set_stack(geometry)
                self.show_layers.setChecked(True)
            if epitaxy:
                if energies:
                    self.extra_gixrd_scans = data[4] if edge else (data[4],)
                    self.xrr_scans = data[5]
                    self.dispersion_formula = "Si"
                self.epitaxy.example = True
                self.epitaxy.set_model(data[3])
                self.settings.setCurrentWidget(self.epitaxy)
            if gixrd:
                layer, reference = data[2:]
                self.film.thickness.setValue(layer.thickness_nm)
                self.film.mu.setValue(layer.mu_cm)
                self.film.critical.setValue(layer.critical_deg)
                self.film.set_substrate(reference)
                self.show_layers.setChecked(True)
            self.summary.setCurrentCell(0, 0)

        self.start("Моделирование смеси…", work, ready)

    def load_texture(self):
        index = self.summary.currentRow()
        self.texture_mode.setEnabled(index >= 0)
        entry = self.textures[index] if index >= 0 else TextureInput()
        with QSignalBlocker(self.texture_mode):
            self.texture_mode.setCurrentIndex(entry.mode)
        for spin, value in zip((*self.axis, self.texture_r), (*entry.hkl, entry.r)):
            with QSignalBlocker(spin):
                spin.setValue(value)
            spin.setEnabled(bool(entry.mode))

    def edit_texture(self):
        index = self.summary.currentRow()
        if index >= 0:
            self.textures[index] = TextureInput(self.texture_mode.currentIndex(),
                                                tuple(spin.value() for spin in self.axis), self.texture_r.value())
            self.invalidate()

    def phase_table(self):
        result = None if self.film.epitaxial else self.refinement
        rows = []
        for i, phase in enumerate(self.phases):
            dilation = result.cell_scale[i] if result else 1
            entry = self.textures[i]
            r = result.textures[i].r if result and entry.mode else entry.r
            sigma = result.fraction_sigma if result else None
            rows.append((phase.label, f"{phase.mass:.4f}", f"{phase.volume * dilation**3:.4f}",
                         f"{100 * (dilation - 1):+.4f}" if result else "—",
                         "({} {} {})".format(*entry.hkl) if entry.mode else "—",
                         f"{r:.4f}" if entry.mode else "—",
                         f"{result.scale[i]:.6g}" if result else "—",
                         f"{100 * result.fractions[i]:.3f}" if result else "—",
                         f"{100 * sigma[i]:.3g}" if sigma is not None else "—"))
        index = max(0, min(self.summary.currentRow(), len(rows) - 1))
        with QSignalBlocker(self.summary):
            fill(self.summary, rows)
            if rows:
                self.summary.setCurrentCell(index, 0)
        self.load_texture()

    def invalidate(self):
        self.refinement = None
        mode = self.film.mode.currentIndex()
        coherent = self.film.epitaxial
        self.cells.setVisible(not coherent)
        self.orientation.setVisible(not coherent)
        self.calculate.setText("Рассчитать" if coherent else "Уточнить")
        self.satellites.setVisible(coherent)
        self.satellites.setRowCount(0)
        for col in range(3, self.summary.columnCount()):
            self.summary.setColumnHidden(col, coherent)
        self.show_layers.setVisible(bool(mode and self.film.substrate) or mode == 3)
        self.show_layers.setText("Независимые слои" if coherent else "Вклад слоёв" if mode == 3 else "Плёнка и подложка")
        if mode == 3:
            self.geometry_note.setText(f"GIXRD · α {self.film.incidence.value():g}°")
        elif mode:
            title = "GIXRD" if mode == 2 else "θ/2θ"
            if mode == 2:
                title += f" · α {self.film.incidence.value():g}°"
            self.geometry_note.setText(f"{title} · {self.film.thickness.value():g} " + tr("нм"))
        else:
            self.geometry_note.setText("Брэгг–Брентано · симметричный скан")
        self.wave2.setEnabled(self.doublet.isChecked())
        self.ratio.setEnabled(self.doublet.isChecked())
        self.show_emission.setEnabled(self.doublet.isChecked())
        self.export.setEnabled(False)
        self.calculate.setEnabled(self.scan is not None and bool(self.phases))
        self.epitaxy.refine.setEnabled(coherent and self.calculate.isEnabled())
        self.metrics.clear()
        self.curve.clear()
        self.residual.clear()
        self.phase_table()
        self.status.setText("Доли относятся к плёнке. Проверьте μ и углы падения и выхода."
                            if mode else "Доли нормированы по выбранным кристаллическим фазам.")
        if mode == 3:
            self.status.setText("Проверьте порядок слоёв, αкр и μ для λ₁. Доли относятся к кристаллическим фазам плёнки.")
        if coherent:
            self.status.setText("«Рассчитать» подбирает масштаб и фон. Для подбора толщин, σ и деформаций нажмите «Уточнить слои…».")
        if self.scan is not None:
            self.curve.plot(self.scan.angle, self.scan.intensity, pen="#56e0c3", name=tr("Измерение"))
            self.curve.enableAutoRange()

    def profile_params(self):
        try:
            geometry, substrate = self.film.inputs()
        except ValueError as error:
            self.settings.setCurrentWidget(self.film)
            self.status.setText(str(error))
            return
        params = dict(wavelength=self.wave.value(), fwhm=self.width.value(), zero=self.zero.value(),
                      geometry=geometry, substrate=substrate,
                      wavelength2=self.wave2.value() if self.doublet.isChecked() else None, ratio=self.ratio.value(),
                      eta=self.eta.value(), poisson=self.poisson.isChecked(), cells=self.cells.isChecked(),
                      limits=(self.first.value(), self.last.value()))
        if self.film.epitaxial:
            params.pop("cells")
            params.pop("substrate")
            params["model"] = self.epitaxy.model()
        return params

    def refine_structure(self):
        from .structure_fit_dialog import StructureFitDialog
        params = self.profile_params()
        if not params:
            return
        editor = StructureFitDialog(self, params)
        if editor.exec() and editor.fit is not None:
            scans, xrr = editor.result_entries()
            self.extra_gixrd_scans = tuple(scans[1:])
            self.energy_fwhm_ev = scans[0].energy_fwhm_ev
            self.energy_calibration = scans[0].calibration
            self.scan_time_min = scans[0].time_min
            self.scan_timeline = scans[0].timeline
            self.xrr_scans = tuple(xrr)
            dispersion = editor.fit.dispersion
            self.dispersion_formula = dispersion.substrate_formula if dispersion is not None else None
            self.anomalous = dispersion.anomalous if dispersion is not None else True
            self.correction_curves = dispersion.curves if dispersion is not None else ()
            self.film.set_stack(editor.fit.geometry)
            self.present(editor.fit)
        editor.deleteLater()

    def run(self):
        self.invalidate()
        params = self.profile_params()
        if not params:
            return
        scan, phases, textures = self.scan, tuple(self.phases), tuple(self.textures)
        if self.film.epitaxial:
            from .epitaxy import fit_epitaxy

            # A single-profile redraw must reuse the series offset. Only the joint
            # refinement dialog may estimate it again from the selected scans.
            calibration = self.energy_calibration
            clock = getattr(calibration, "clock", None)
            if clock:
                timed = self.scan_timeline and self.scan_timeline.has_uncertainty
                calibration = replace(calibration, clock=replace(clock, refine=False, rho=clock.rho if timed else 0.))

            def work():
                from .xray_dispersion import Dispersion
                dispersion = (Dispersion.from_stack(params["geometry"], phases, self.dispersion_formula,
                                                    anomalous=self.anomalous, curves=self.correction_curves)
                              if self.dispersion_formula is not None else None)
                return fit_epitaxy(scan, phases, **params, dispersion=dispersion, energy_fwhm_ev=self.energy_fwhm_ev,
                                   calibration=calibration, time_min=self.scan_time_min,
                                   timeline=self.scan_timeline)

            self.start("Расчёт сверхрешётки…", work, self.present)
            return

        def work():
            from .rietveld import refine
            return refine(scan, phases, textures=[entry.model() for entry in textures], **params)

        self.start("Уточнение профиля…", work, self.present)

    def draw_profile(self):
        result = self.refinement
        if result is None:
            return
        self.curve.clear()
        self.curve.plot(result.angle, result.observed, symbol="o", symbolSize=4, pen=None,
                        symbolPen=None, symbolBrush="#56e0c3", name=tr("Измерение"))
        self.curve.plot(result.angle, result.calculated, pen=pg.mkPen("#ffb960", width=2), name=tr("Расчёт"))
        self.curve.plot(result.angle, result.background, pen="#c1a8ff", name=tr("Фон"))
        if self.film.epitaxial:
            self.draw_satellites(result)
        elif result.layer_curves is not None and self.show_layers.isChecked():
            active = [j for j, layer in enumerate(result.geometry.layers) if layer.phase != -1]
            for index, j in enumerate(active):
                color = pg.intColor(index, hues=len(active), values=1, minHue=190, maxHue=357,
                                    sat=145, maxValue=250)
                name = tr("Слой {0}").format(j + 1) if len(active) <= 6 else None
                self.curve.plot(result.angle, result.layer_curves[j], pen=pg.mkPen(color, width=1.5), name=name)
        if not self.film.epitaxial and result.substrate_curve is not None and self.show_layers.isChecked():
            if result.layer_curves is None:
                self.curve.plot(result.angle, result.contributions.sum(axis=1), pen="#81caff", name=tr("Плёнка"))
            self.curve.plot(result.angle, result.substrate_curve, pen=pg.mkPen("#ff87ad", width=1.5),
                            name=tr("Подложка"))
        if result.emission is not None and self.show_emission.isChecked():
            for values, name, color in zip(result.emission, ("Kα1", "Kα2"), ("#a5e478", "#f7e684")):
                self.curve.plot(result.angle, values, pen=pg.mkPen(color, width=1.5), name=name)

    def draw_satellites(self, result):
        from .epitaxy import satellite_positions
        if self.show_layers.isChecked():
            self.curve.plot(result.angle, result.independent, pen="#c1df7d", name=tr("Независимые слои"))
        if self.epitaxy.markers.isChecked():
            markers = list(satellite_positions(result.angle, result.waves[0].order))
            for m, angle in sorted(markers, key=lambda item: abs(item[0]))[:15]:
                position = 0.83 if m < 0 else 0.27 if m == 0 else 0.65
                self.curve.addLine(x=angle, pen=pg.mkPen("#708aa5", style=Qt.PenStyle.DashLine),
                                   label=f"m={m}", labelOpts={"position": position, "color": "#a7bfd9"})

    def zoom_satellite(self, row, column):
        if self.refinement is not None:
            center = float(self.satellites.item(row, 2).text())
            half = max(self.refinement.fwhm * 6, 0.15)
            self.curve.setXRange(center - half, center + half, padding=0)

    def present_epitaxy(self, result):
        import numpy as np
        from .epitaxy import satellite_positions
        rows = []
        for wave in result.waves:
            for m, angle in satellite_positions(result.angle, wave.order):
                q = np.interp(angle, result.angle, wave.q_normal)
                rows.append((f"{wave.wavelength:g}", m, f"{angle:.5f}", f"{q:.5f}"))
        fill(self.satellites, sorted(rows, key=lambda row: (abs(row[1]), row[1])))
        step = 2 * np.pi / (10 * result.period_nm)
        self.metrics.setText(f"Λ {result.period_nm:g} " + tr("нм") +
                             f"   ·   N {result.model.repeats}   ·   ΔQ⊥ {step:.5f} Å⁻¹"
                             f"   ·   Rwp {result.rwp:.2%}   ·   R₁ {result.waves[0].reflectivity:.4%}")
        self.metrics.setToolTip("Метки показывают расчётные порядки λ₁. Некоторые сателлиты могут быть погашены.")
        self.status.setText("Когерентная модель (001). Подобраны масштаб и фон. Массовые доли не определяются.")
        if result.refinement:
            report = result.refinement
            self.status.setText(tr("Уточнено параметров {0} · Rwp {1} → {2}.").format(
                len(report.estimates), f"{report.initial_rwp:.3%}", f"{report.final_rwp:.3%}") + " " +
                tr("Проверьте предупреждения в «Уточнить слои…»." if report.warning else "Результат применён."))
            if report.clock:
                sigma = f" ± {report.clock.stderr:.3g}" if report.clock.stderr is not None else ""
                self.status.setText(self.status.text() + f"  ·  Δt = {report.clock.value:+.5g}{sigma} s")
        if result.xrr:
            self.metrics.setText(tr("Основной скан · {0}").format(self.metrics.text()))
            self.status.setText(f"GIXRD {len(result.scans)} + XRR {len(result.xrr)} · {self.status.text()}")
        elif result.scans:
            self.metrics.setText(tr("Основной скан · {0}").format(self.metrics.text()))
            self.status.setText(tr("Совместное уточнение по {0} сканам · {1}").format(
                len(result.scans), self.status.text()))
        if result.dispersion is not None:
            mode = "f₀ + f′ + i f″" if result.dispersion.anomalous else "f₀"
            self.metrics.setText(f"{self.metrics.text()}   ·   {mode}")

    def present(self, result):
        self.refinement = result
        self.phase_table()
        self.draw_profile()
        self.residual.plot(result.angle, result.difference, pen="#89baff")
        self.residual.addLine(y=0, pen="#c3ccd5")
        self.curve.setXRange(result.angle[0], result.angle[-1], padding=0)
        if self.film.epitaxial:
            self.present_epitaxy(result)
            self.export.setEnabled(True)
            return
        metrics = (f"Rp {result.rp:.2%}   ·   Rwp {result.rwp:.2%}   ·   "
                   f"√(ΣwΔ²/ν) {result.gof:.3g}   ·   FWHM {result.fwhm:.4f}°   ·   "
                   f"η {result.eta:.3f}   ·   Δ2θ {result.zero:+.4f}°")
        if result.waves:
            metrics += f"   ·   R₁ {result.waves[0].reflectivity:.3%}"
        elif result.paths:
            transmission = result.paths.transmission
            metrics += f"   ·   T {transmission.min():.2%}–{transmission.max():.2%}"
        if result.substrate:
            metrics += "   ·   " + tr("Масштаб подложки {0}").format(f"{result.substrate_scale:.6g}")
        self.metrics.setText(metrics)
        self.metrics.setToolTip("T показывает долю сигнала подложки, прошедшую через плёнку."
                                if result.paths else "")
        if result.waves:
            self.metrics.setToolTip("R₁ — зеркальное отражение при заданном угле падения для λ₁.")
        self.status.setText(result.uncertainty_note or
                            "1σ учитывает статистику и корреляции параметров. Систематические ошибки не включены.")
        self.export.setEnabled(True)

    def save(self):
        from .rietveld import refinement_rows
        name = "superlattice.csv" if self.film.epitaxial else "rietveld.csv"
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт CSV", name, "CSV (*.csv)")
        if path:
            try:
                if self.film.epitaxial:
                    from .epitaxy import epitaxy_rows
                    rows = epitaxy_rows(self.refinement, self.phases, self.poisson.isChecked())
                else:
                    rows = refinement_rows(self.refinement, self.phases, self.wave.value(), self.poisson.isChecked())
                atomic_csv(Path(path), rows)
                self.status.setText(tr("Сохранено · {0}").format(path))
            except OSError as error:
                self.status.setText(str(error))
