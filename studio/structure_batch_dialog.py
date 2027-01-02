"""Batch refinement of portable series without changing the open diffraction model."""
from dataclasses import replace
from pathlib import Path, PureWindowsPath
from threading import Event

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from .diffraction_dialog import CalculationDialog, action, fill, table
from .localization import tr
from .localized_widgets import QCheckBox, QComboBox, QDialog, QFileDialog, QLineEdit, QTabWidget
from .structure_batch import (PARAMETER_HEAD, SERIES_HEAD, BatchSeries, estimate_row, export_batch_xlsx,
                              run_batch, series_row)
from .widgets import label
from .structure_compare import (CHECK_HEAD, CHECK_STATUS, TEMPLATE_FILTER, Comparison, ComparisonTemplate,
                                Tolerance, describe_key, load_comparison_template, save_comparison_template)
from .structure_check_history import record_batch_checks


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
    def __init__(self, parent, *, history_archive=None):
        super().__init__(parent)
        self.setWindowTitle("Пакетный пересчёт дифракционных серий")
        self.resize(1120, 670)
        self.paths = []
        self.results = ()
        self.comparison = None
        self.history_archive = history_archive
        self.template_name = ""
        self.recorded = None
        self.batch_ready = False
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
        quality = QHBoxLayout()
        self.configure = action(quality, "Опорная серия и допуски…", self.configure_comparison)
        self.open_template = action(quality, "Открыть шаблон…", self.load_template)
        self.write_template = action(quality, "Сохранить шаблон…", self.save_template)
        self.reference_label = label("", "secondary")
        self.reference_label.setTextFormat(Qt.TextFormat.PlainText)
        self.reference_label.setWordWrap(True)
        quality.addWidget(self.reference_label, 1)
        layout.addLayout(quality)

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
        self.checks = table(CHECK_HEAD)
        self.tabs.addTab(self.checks, "Допуски")
        self.tabs.setTabVisible(2, False)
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
        self.record = action(footer, "В историю проекта", self.remember_check)
        self.record.setVisible(history_archive is not None)
        action(footer, "Закрыть", self.reject)
        root.addLayout(footer)
        self.timer.timeout.connect(self.update_progress)
        self.refresh()

    def choose(self):
        names, _ = QFileDialog.getOpenFileNames(self, "Выберите серии .rfefit", "", "RFE Studio (*.rfefit)")
        if not names:
            return
        added = tuple(dict.fromkeys(Path(name).resolve() for name in names))
        if any(path not in self.paths for path in added):
            self.batch_ready = False
        self.paths = list(dict.fromkeys([*self.paths, *added]))
        by_path = {Path(result.path): result for result in self.results}
        self.results = tuple(by_path.get(path, BatchSeries(str(path), "not_run")) for path in self.paths)
        self.status.setText(tr("Файлов в пакете {0}.").format(len(self.paths)))
        self.refresh()

    def reset_files(self):
        self.paths.clear()
        self.results = ()
        self.batch_ready = False
        if isinstance(self.comparison, Comparison):
            self.comparison = None
        self.status.setText("Добавьте файлы .rfefit для пакетного пересчёта.")
        self.refresh()

    def refresh(self):
        order = _SUMMARY_ORDER
        headings = SERIES_HEAD
        statuses, checks = self.comparison.evaluate(self.results) if self.comparison else ((), ())
        if self.comparison:
            headings += ("Контроль допуска",)
            order = (*order[:3], 13, *order[3:])
        with QSignalBlocker(self.summary):
            self.summary.setColumnCount(len(order))
            self.summary.setHorizontalHeaderLabels(tuple(headings[i] for i in order))
            fill(self.summary, [_display(series_row(i, row) +
                                         ((tr(CHECK_STATUS[statuses[i-1]]),) if self.comparison else ()),
                                         order, (7, 8, 9, 10))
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
        self.record.setEnabled(self.can_record() and not self.working)
        template = isinstance(self.comparison, ComparisonTemplate)
        has_reference = any(row.rwp is not None for row in self.results)
        self.configure.setEnabled(template or has_reference)
        valid_reference = template or (self.comparison is not None and
                                      self.results[self.comparison.reference].rwp is not None)
        self.write_template.setEnabled(bool(valid_reference and self.comparison.limits))
        self.tabs.setTabVisible(2, self.comparison is not None)
        fill(self.checks, [_display(row, range(len(CHECK_HEAD)), ()) for row in checks])
        caption = ""
        if template:
            caption = tr("Опора из шаблона · {0} · допусков {1}").format(
                PureWindowsPath(self.comparison.source).name, len(self.comparison.limits))
        elif self.comparison:
            caption = tr("Опорная серия № {0} · допусков {1}").format(
                self.comparison.reference + 1, len(self.comparison.limits))
        self.reference_label.setText(caption)
        self.fill_parameters()

    def load_template(self):
        path, _ = QFileDialog.getOpenFileName(self, "Открыть шаблон сравнения…", "", TEMPLATE_FILTER)
        if not path:
            return
        try:
            template = load_comparison_template(path)
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        self.comparison = template
        self.template_name = Path(path).name
        self.refresh()
        self.status.setText("Шаблон сравнения применён.")

    def save_template(self):
        name, _ = QFileDialog.getSaveFileName(self, "Сохранить шаблон сравнения…", "comparison.rfecompare",
                                             TEMPLATE_FILTER)
        if not name:
            return
        path = Path(name)
        if not path.suffix:
            path = path.with_suffix(".rfecompare")
            if path.exists():
                self.status.setText("Шаблон уже существует. Выберите его явно или укажите другое имя.")
                return
        if path.suffix.lower() != ".rfecompare":
            self.status.setText("Выберите расширение .rfecompare для шаблона.")
            return
        try:
            save_comparison_template(path, self.comparison.snapshot(self.results))
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        self.status.setText(tr("Шаблон сравнения сохранён в {0}").format(path))

    def configure_comparison(self):
        window = ToleranceDialog(self, self.results, self.comparison)
        if window.exec():
            self.comparison = window.comparison
            self.refresh()
        window.deleteLater()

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
        self.recorded = None
        self.batch_ready = False
        self.stop_event.clear()
        self.working = "fit"
        self.export.setEnabled(False)
        self.record.setEnabled(False)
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
        self.batch_ready = True
        counts = {key: sum(r.status == key for r in results)
                  for key in ("completed", "fixed", "invalid", "failed", "cancelled", "not_run")}
        self.status.setText(tr("Уточнено {0} · фиксировано {1} · ошибок {2} · прервано {3} · не запущено {4}").format(
            counts["completed"], counts["fixed"], counts["invalid"] + counts["failed"],
            counts["cancelled"], counts["not_run"]))
        if self.can_record():
            self.remember_check()

    def can_record(self):
        return (self.batch_ready and self.history_archive is not None and isinstance(self.comparison, ComparisonTemplate)
                and bool(self.comparison.limits) and any(row.status != "not_run" for row in self.results)
                and self.recorded != (self.results, self.comparison))

    def remember_check(self):
        if not self.can_record():
            return
        try:
            record_batch_checks(self.history_archive, self.comparison, self.template_name, self.results)
        except (OSError, ValueError) as error:
            self.status.setText(tr("Не удалось записать проверку в архив проекта. {0}").format(tr(str(error))))
            return
        self.recorded = self.results, self.comparison
        self.record.setEnabled(False)
        self.status.setText(self.status.text() + " · " + tr("Проверка записана в архив проекта."))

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
        comparison = self.comparison
        self.working = "export"
        self.export.setEnabled(False)
        self.record.setEnabled(False)
        self.start("Сохранение отчёта Excel…", lambda: export_batch_xlsx(target, results, comparison),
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


class ToleranceDialog(QDialog):
    def __init__(self, parent, results, previous):
        super().__init__(parent)
        self.setWindowTitle("Опорная серия и допуски")
        self.resize(880, 510)
        self.results = results
        self.limits = {limit.key: limit.maximum for limit in previous.limits} if previous else {}
        self.template = previous if isinstance(previous, ComparisonTemplate) else None
        self.comparison = None
        self.inputs = {}
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(label("Опорная серия"))
        self.reference = QComboBox()
        self.reference.setAccessibleName("Опорная серия")
        if self.template:
            text = tr("Опора из шаблона · {0}").format(self.template.source)
            self.reference.addItem(text, -1)
        for i, result in enumerate(results):
            if result.rwp is not None:
                self.reference.addItem(f"{i+1} · {result.path}", i)
        self.reference.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.reference.setMinimumContentsLength(25)
        top.addWidget(self.reference, 1)
        root.addLayout(top)
        help_text = label("Допуск задаёт максимальное абсолютное отклонение. Пустое поле отключает проверку. "
                          "Для Rwp укажите допуск в процентных пунктах.", "secondary")
        help_text.setWordWrap(True)
        root.addWidget(help_text)
        self.grid = table(("Параметр", "Область", "Фаза", "Элемент", "Единица", "Опорное значение", "Допуск ±"))
        root.addWidget(self.grid, 1)
        self.status = label("")
        root.addWidget(self.status)
        footer = QHBoxLayout()
        action(footer, "Отключить сравнение", self.accept)
        footer.addStretch()
        action(footer, "Отмена", self.reject)
        self.apply = action(footer, "Применить", self.apply_limits, "primary")
        root.addLayout(footer)
        if isinstance(previous, Comparison):
            index = self.reference.findData(previous.reference)
            if index >= 0:
                self.reference.setCurrentIndex(index)
        self.reference.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        # Preserve text for parameters shared by two references while editing.
        self.limits.update({key: box.text() for key, box in self.inputs.items()})
        index = self.reference.currentData()
        template = self.template if index == -1 else Comparison(index, ()).snapshot(self.results)
        keys, rows = [], []
        for key, value in template.values:
            target, field, phase, element, unit = describe_key(key)
            keys.append(key)
            rows.append((field, target, phase, element, unit, f"{value:.9g}", ""))
        fill(self.grid, rows)
        self.inputs = {}
        self.grid.setColumnWidth(6, 130)
        for i, key in enumerate(keys):
            box = QLineEdit(str(self.limits.get(key, "")))
            box.setAccessibleName(tr("Допуск ±") + " · " + str(rows[i][0]) + " · " + str(rows[i][1]))
            self.grid.setCellWidget(i, 6, box)
            self.grid.setRowHeight(i, max(35, box.sizeHint().height()))
            self.inputs[key] = box
        self.status.clear()

    def apply_limits(self):
        try:
            limits = tuple(Tolerance(key, float(box.text().strip().replace(",", ".")))
                           for key, box in self.inputs.items() if box.text().strip())
        except ValueError:
            self.status.setText("Допуск должен быть конечным неотрицательным числом.")
            return
        index = self.reference.currentData()
        self.comparison = replace(self.template, limits=limits) if index == -1 else Comparison(index, limits)
        self.accept()
