"""Batch refinement of portable series without changing the open diffraction model."""
from pathlib import Path
from threading import Event

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from .diffraction_dialog import CalculationDialog, action, fill, table
from .localization import tr
from .localized_widgets import QCheckBox, QFileDialog, QTabWidget
from .structure_batch import (PARAMETER_HEAD, SERIES_HEAD, BatchSeries, estimate_row, export_batch_xlsx,
                              run_batch, series_row)
from .widgets import label


_SUMMARY_ORDER = (0, 1, 6, 3, 4, 7, 8, 9, 5, 10, 11, 2, 12)
_PARAMETER_ORDER = (0, 1, 2, 5, 6, 10, 11, 16, 15, 3, 4, 7, 8, 9, 12, 13, 14)


def _display(row, order, percent):
    values = []
    for i in order:
        value = row[i]
        if i == 1:
            value = Path(value).name
        if value is None:
            value = "—"
        elif isinstance(value, float):
            value = f"{value:.5%}" if i in percent else f"{value:.8g}"
        values.append(value)
    return tuple(values)


class StructureBatchDialog(CalculationDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Пакетный пересчёт дифракционных серий")
        self.resize(1120, 670)
        self.paths = []
        self.results = ()
        self.stop_event = Event()
        self.pending_close = False
        self.working = ""
        self.progress = None
        root = QVBoxLayout(self)
        self.panel = QWidget()
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.panel)
        controls = QHBoxLayout()
        self.add_files = action(controls, "Добавить серии…", self.choose)
        self.clear = action(controls, "Очистить список", self.reset_files)
        controls.addStretch()
        self.saved = QCheckBox("Начать с сохранённых оценок")
        self.saved.setToolTip("Если в файле нет сохранённых оценок, используются исходные значения.")
        controls.addWidget(self.saved)
        self.calculate = action(controls, "Пересчитать пакет", self.calculate_batch, "primary")
        layout.addLayout(controls)

        self.tabs = QTabWidget()
        self.summary = table(tuple(SERIES_HEAD[i] for i in _SUMMARY_ORDER))
        self.summary.setAccessibleName("Итоги пересчёта по сериям")
        self.details = table(tuple(PARAMETER_HEAD[i] for i in _PARAMETER_ORDER))
        self.details.setAccessibleName("Общая таблица параметров")
        self.tabs.addTab(self.summary, "Серии")
        parameters = QWidget()
        detail_panel = QVBoxLayout(parameters)
        self.selected = QCheckBox("Параметры выбранной серии")
        self.selected.toggled.connect(self.fill_parameters)
        detail_panel.addWidget(self.selected)
        detail_panel.addWidget(self.details)
        self.tabs.addTab(parameters, "Параметры")
        layout.addWidget(self.tabs, 1)
        self.summary.currentCellChanged.connect(self.fill_parameters)

        self.status = label("Добавьте файлы .rfefit для пакетного пересчёта.", "secondary")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        footer = QHBoxLayout()
        self.stop = action(footer, "Остановить", self.request_stop)
        self.stop.hide()
        footer.addStretch()
        self.export = action(footer, "Экспорт Excel…", self.save)
        action(footer, "Закрыть", self.reject)
        root.addLayout(footer)
        self.timer.timeout.connect(self.update_progress)
        self.refresh()

    def choose(self):
        names, _ = QFileDialog.getOpenFileNames(self, "Выберите серии .rfefit", "", "RFE Studio (*.rfefit)")
        if not names:
            return
        added = tuple(dict.fromkeys(Path(name).resolve() for name in names))
        self.paths = list(dict.fromkeys([*self.paths, *added]))
        by_path = {Path(result.path): result for result in self.results}
        self.results = tuple(by_path.get(path, BatchSeries(str(path), "not_run")) for path in self.paths)
        self.status.setText(tr("Файлов в пакете {0}.").format(len(self.paths)))
        self.refresh()

    def reset_files(self):
        self.paths.clear()
        self.results = ()
        self.status.setText("Добавьте файлы .rfefit для пакетного пересчёта.")
        self.refresh()

    def refresh(self):
        with QSignalBlocker(self.summary):
            fill(self.summary, [_display(series_row(i, row), _SUMMARY_ORDER, (7, 8, 9, 10))
                                for i, row in enumerate(self.results, 1)])
            for i, row in enumerate(self.results):
                self.summary.item(i, 1).setToolTip(row.path)
                if row.error:
                    self.summary.item(i, 2).setToolTip(tr(row.error))
            if self.results:
                self.summary.setCurrentCell(0, 0)
        self.clear.setEnabled(bool(self.paths))
        self.calculate.setEnabled(bool(self.paths))
        self.export.setEnabled(any(row.status != "not_run" for row in self.results) and not self.working)
        self.fill_parameters()

    def fill_parameters(self, *_):
        current = self.summary.currentRow()
        rows = [estimate_row(i, row, p) for i, row in enumerate(self.results, 1)
                if not self.selected.isChecked() or i == current + 1 for p in row.parameters]
        fill(self.details, [_display(row, _PARAMETER_ORDER, (16,)) for row in rows])
        for i, row in enumerate(rows):
            self.details.item(i, 1).setToolTip(row[1])

    def calculate_batch(self):
        paths = tuple(self.paths)
        use_saved = self.saved.isChecked()
        self.progress = None
        self.stop_event.clear()
        self.working = "fit"
        self.export.setEnabled(False)
        self.stop.setEnabled(True)
        self.stop.show()
        self.start("Пакетный пересчёт…",
                   lambda: run_batch(paths, use_saved=use_saved, cancel=self.stop_event, progress=self.record_progress),
                   self.present)

    def record_progress(self, index, total, path, calls, rwp):
        self.progress = (index, total, Path(path).name, calls, rwp)

    def update_progress(self):
        if not self.timer.isActive() or self.working != "fit" or self.progress is None or self.stop_event.is_set():
            return
        index, total, name, calls, rwp = self.progress
        self.status.setText(tr("Серия {0} из {1} · {2} · расчётов {3}").format(index, total, name, calls))

    def present(self, results):
        self.results = results
        counts = {key: sum(r.status == key for r in results)
                  for key in ("completed", "fixed", "invalid", "failed", "cancelled", "not_run")}
        self.status.setText(tr("Уточнено {0} · фиксировано {1} · ошибок {2} · прервано {3} · не запущено {4}").format(
            counts["completed"], counts["fixed"], counts["invalid"] + counts["failed"],
            counts["cancelled"], counts["not_run"]))

    def save(self):
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт Excel…", "diffraction-batch.xlsx", "Excel (*.xlsx)")
        if not path:
            return
        target = Path(path)
        if not target.suffix:
            target = target.with_suffix(".xlsx")
            if target.exists():
                self.status.setText("Файл .xlsx уже существует. Выберите его явно или укажите другое имя.")
                return
        results = self.results
        self.working = "export"
        self.export.setEnabled(False)
        self.start("Сохранение отчёта Excel…", lambda: export_batch_xlsx(target, results),
                   lambda _: self.status.setText(tr("Отчёт Excel сохранён в {0}").format(target)))

    def request_stop(self):
        self.stop_event.set()
        self.stop.setEnabled(False)
        self.status.setText("Остановка пакетного пересчёта…")

    def reject(self):
        if self.timer.isActive():
            if self.working == "fit":
                self.pending_close = True
                self.request_stop()
            else:
                self.status.setText("Дождитесь сохранения отчёта Excel.")
            return
        super().reject()

    def complete(self):
        super().complete()
        if not self.timer.isActive():
            self.working = ""
            self.stop.hide()
            self.refresh()
            if self.pending_close:
                super().reject()
