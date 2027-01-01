"""Preview self-contained fit inputs before replacing the current experiment."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .diffraction_dialog import action, fill, table
from .localization import tr
from .localized_widgets import QCheckBox, QDialog
from .structure_series import StructureSeries
from .widgets import label


def snapshot(editor):
    geometry, variables = editor.starting_point()
    report = editor.fit.refinement if editor.fit else None
    formula = editor.substrate_formula.text().strip() if editor.energy_model.isChecked() else None
    settings = {name: editor.params[name] for name in ("wavelength", "wavelength2", "ratio", "fwhm", "eta", "zero",
                                                        "limits", "poisson")}
    return StructureSeries(
        editor.phases, geometry, editor.model, tuple(editor.scans), tuple(editor.xrr), variables,
        substrate_formula=formula, anomalous=editor.anomalous.isChecked(),
        curves=editor.correction_curves if formula is not None else (),
        solution=tuple(e.value for e in report.estimates) if report else (),
        rwp=report.final_rwp if report else None, **settings)


def _time(scan):
    if scan.timeline:
        times = scan.timeline.times
        return f"{times[0]:g} → {times[-1]:g}"
    return "—" if scan.time_min is None else f"{scan.time_min:g}"


class SeriesPreview(QDialog):
    def __init__(self, parent, series):
        from .structure_fit_dialog import _NAMES
        super().__init__(parent)
        self.setWindowTitle("Открыть серию GIXRD и XRR")
        self.resize(915, 645)
        root = QVBoxLayout(self)
        title = tr("Проверена контрольная сумма · фаз {0} · слоёв {1} · периодов {2}").format(
            len(series.phases), len(series.geometry.layers), series.model.repeats)
        root.addWidget(label(title))
        self.scans = table(("Скан", "Точек", "λ, Å", "α, °", "Время, мин", "Эталон", "Измерение"))
        self.scans.setAccessibleName("Измерения в файле серии")
        rows = []
        for kind, entries in (("GIXRD", series.scans), ("XRR", series.xrr)):
            for i, entry in enumerate(entries, 1):
                wave = series.wavelength if kind == "GIXRD" and i == 1 else entry.effective_wavelength(series.wavelength)
                incidence = f"{entry.incidence_deg:g}" if kind == "GIXRD" else "—"
                rows.append((f"{kind} {i}", len(entry.scan.angle), f"{wave:.9g}", incidence, _time(entry),
                             entry.calibration.name if entry.calibration else "—", entry.name))
        fill(self.scans, rows)
        root.addWidget(self.scans, 3)
        info = tr("Ячейки из CIF · {0}").format("  /  ".join(phase.label for phase in series.phases))
        phases = label("", "secondary")
        phases.setTextFormat(Qt.TextFormat.PlainText)
        phases.setText(info)
        phases.setWordWrap(True)
        root.addWidget(phases)
        self.grid = table(("Слой", "Параметр", "Мин.", "Макс.", "Старт", "Сохранённое значение"))
        self.grid.setAccessibleName("Границы и сохранённые значения")
        values = []
        for v in series.variables:
            target = tr("Подложка") if v.layer is None else str(v.layer + 1)
            values.append((target, tr(_NAMES[v.field]), v.lower, v.upper, v.value(series.geometry, series.primary)))
        clock = getattr(series.reference, "clock", None)
        if clock and clock.refine:
            values.append((tr("Вся серия"), tr(_NAMES["clock_offset_s"]), clock.lower_s, clock.upper_s, clock.offset_s))
        fill(self.grid, [(t, name, f"{low:.7g}", f"{high:.7g}", f"{start:.8g}",
                          f"{series.solution[i]:.8g}" if series.solution else "—")
                         for i, (t, name, low, high, start) in enumerate(values)])
        self.grid.setVisible(bool(values))
        root.addWidget(self.grid, 2)
        self.resume = QCheckBox("Использовать сохранённый результат как старт")
        self.resume.setVisible(bool(series.solution))
        self.resume.setChecked(bool(series.solution))
        row = QHBoxLayout()
        row.addWidget(self.resume)
        if series.solution:
            row.addWidget(label(f"Rwp = {series.rwp:.5%}", "secondary"))
        row.addStretch()
        root.addLayout(row)
        warning = label("Открытие заменит текущие сканы, фазы и настройки в этом окне. "
                        "Для проверки результата выполните уточнение заново.", "secondary")
        warning.setWordWrap(True)
        root.addWidget(warning)
        footer = QHBoxLayout()
        footer.addStretch()
        action(footer, "Отмена", self.reject)
        self.open_button = action(footer, "Открыть серию", self.accept, "primary")
        root.addLayout(footer)
