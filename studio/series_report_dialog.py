from PySide6.QtCore import QDate, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDateEdit, QHBoxLayout, QLabel, QTableWidgetItem, QVBoxLayout

from .localization import tr
from .localized_widgets import QCheckBox, QComboBox, QDialog, QInputDialog, QLineEdit, QMessageBox, QTableWidget
from .resource_lock import ResourceBusy
from .series_reports import (
    FILES, compare_series_reports, rebuild_series_report, report_search_entries, resolve_series_run, series_report_history,
    verify_series_report,
)
from .series_report_search import SeriesQuery, read_queries, save_query
from .widgets import button


STATUS = {"completed": "Завершён", "out_of_limit": "Вне допуска", "failed": "Ошибка", "cancelled": "Отменено"}


class SeriesReportDialog(QDialog):
    def __init__(self, archive, parent, *, query_path=None):
        super().__init__(parent)
        self.archive = archive
        self.query_path = query_path
        self.applying_query = False
        self.target_run = None
        self.setWindowTitle("История отчётов серий")
        self.resize(930, 500)
        layout = QVBoxLayout(self)
        filters = QHBoxLayout()
        layout.addLayout(filters)
        self.status = QComboBox()
        self.status.addItem("Все статусы", None)
        for key, label in STATUS.items():
            self.status.addItem(label, key)
        filters.addWidget(self.status)
        self.period = QCheckBox("За период")
        filters.addWidget(self.period)
        self.since = QDateEdit(QDate.currentDate())
        self.until = QDateEdit(QDate.currentDate())
        for text, widget in (("С даты", self.since), ("По дату", self.until)):
            filters.addWidget(QLabel(tr(text)))
            widget.setAccessibleName(tr(text))
            widget.setCalendarPopup(True)
            widget.setDisplayFormat("yyyy-MM-dd")
            filters.addWidget(widget)
        filters.addStretch()
        search_controls = QHBoxLayout()
        layout.addLayout(search_controls)
        self.search, self.sample, self.operator, self.template = (QLineEdit() for _ in range(4))
        for field, caption in ((self.search, "Поиск по сериям"), (self.sample, "Образец"),
                               (self.operator, "Оператор"), (self.template, "Шаблон анализа")):
            field.setAccessibleName(tr(caption))
            field.setPlaceholderText(caption)
            field.textChanged.connect(self.refresh)
            search_controls.addWidget(field)
        saved = QHBoxLayout()
        layout.addLayout(saved)
        self.saved_queries = QComboBox()
        self.saved_queries.setAccessibleName(tr("Сохранённые запросы серий"))
        saved.addWidget(self.saved_queries, 1)
        save = button("Сохранить запрос…")
        save.setEnabled(query_path is not None)
        save.clicked.connect(self.save_current_query)
        saved.addWidget(save)
        self.saved_queries.activated.connect(self.apply_saved_query)
        self.note = QLabel()
        layout.addWidget(self.note)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("Дата отчёта", "Серия образцов", "Редакция", "Статус", "Задания серии"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        for index, width in enumerate((220, 270, 125, 145, 110)):
            self.table.setColumnWidth(index, width)
        layout.addWidget(self.table)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.excel = button("Открыть Excel")
        self.pdf = button("Открыть PDF")
        self.rebuild = button("Сформировать отчёты заново")
        self.excel.clicked.connect(lambda: self.open_file(FILES[0]))
        self.pdf.clicked.connect(lambda: self.open_file(FILES[1]))
        self.rebuild.clicked.connect(self.rebuild_selected)
        for control in (self.excel, self.pdf, self.rebuild):
            actions.addWidget(control)
        actions.addStretch()
        close = button("Закрыть")
        close.clicked.connect(self.accept)
        actions.addWidget(close)
        provenance = QHBoxLayout()
        layout.addLayout(provenance)
        self.sources = button("Исходные прогоны…")
        self.verify = button("Проверить контрольные суммы")
        self.compare = button("Сравнить редакции…")
        self.sources.clicked.connect(self.open_source)
        self.verify.clicked.connect(self.verify_selected)
        self.compare.clicked.connect(self.compare_selected)
        for control in (self.sources, self.verify, self.compare):
            provenance.addWidget(control)
        provenance.addStretch()
        self.load_reports()
        self.load_queries()
        if self.reports:
            for widget, report in ((self.since, self.reports[-1]), (self.until, self.reports[0])):
                date = report.generated.date()
                widget.setDate(QDate(date.year, date.month, date.day))
        self.status.currentIndexChanged.connect(self.refresh)
        self.period.toggled.connect(self.refresh)
        self.since.dateChanged.connect(self.refresh)
        self.until.dateChanged.connect(self.refresh)
        self.table.itemSelectionChanged.connect(self.update_actions)
        self.refresh()

    def load_reports(self):
        self.reports, self.errors = series_report_history(self.archive)
        cache = {}
        self.search_entries = {row.folder: report_search_entries(self.archive, row, cache) for row in self.reports}

    def load_queries(self):
        self.queries = {}
        self.saved_queries.clear()
        self.saved_queries.addItem("Сохранённые запросы серий", None)
        if self.query_path is not None:
            try:
                self.queries = read_queries(self.query_path)
            except (OSError, ValueError) as error:
                self.saved_queries.setToolTip(tr(str(error)))
        for name in sorted(self.queries, key=str.casefold):
            self.saved_queries.addItem(name, name)

    def query(self):
        return SeriesQuery(self.search.text().strip(), self.sample.text().strip(), self.operator.text().strip(),
                           self.template.text().strip(), self.status.currentData() or "",
                           self.since.date().toString("yyyy-MM-dd") if self.period.isChecked() else "",
                           self.until.date().toString("yyyy-MM-dd") if self.period.isChecked() else "")

    def save_current_query(self):
        name, accepted = QInputDialog.getText(self, "Сохранить запрос", "Название запроса")
        name = name.strip()
        if not accepted or not name:
            return
        if name in self.queries and QMessageBox.question(
            self, "Сохранить запрос", "Заменить сохранённый запрос?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            save_query(self.query_path, name, self.query())
            self.load_queries()
            self.saved_queries.setCurrentIndex(self.saved_queries.findData(name))
        except (OSError, ValueError, ResourceBusy) as error:
            QMessageBox.warning(self, self.windowTitle(), tr(str(error)))

    def apply_saved_query(self):
        query = self.queries.get(self.saved_queries.currentData())
        if query is None:
            return
        self.applying_query = True
        try:
            for field, value in ((self.search, query.text), (self.sample, query.sample),
                                 (self.operator, query.operator), (self.template, query.template)):
                field.setText(value)
            self.status.setCurrentIndex(max(0, self.status.findData(query.status)))
            for field, value in ((self.since, query.since), (self.until, query.until)):
                if value:
                    field.setDate(QDate.fromString(value, "yyyy-MM-dd"))
            self.period.setChecked(bool(query.since or query.until))
        finally:
            self.applying_query = False
        self.refresh()

    def refresh(self):
        if self.applying_query:
            return
        start, end = self.since.date().toPython(), self.until.date().toPython()
        period = self.period.isChecked()
        self.since.setEnabled(period)
        self.until.setEnabled(period)
        query = self.query()
        self.visible = [row for row in self.reports if query.matches(row, self.search_entries[row.folder])]
        if period and start > end:
            self.note.setText(tr("Дата начала позже даты окончания"))
        else:
            self.note.setText(tr("Показано отчётов: {0} · ошибок чтения: {1}").format(len(self.visible), len(self.errors)))
        self.note.setToolTip("\n".join(self.errors))
        self.table.clearSelection()
        self.table.setRowCount(len(self.visible))
        for index, row in enumerate(self.visible):
            values = (row.generated.isoformat(sep=" ", timespec="seconds"), row.series,
                      row.revision[:8] or tr("Исходный отчёт"), tr(STATUS[row.status]), str(len(row.jobs)))
            for column, value in enumerate(values):
                self.table.setItem(index, column, QTableWidgetItem(value))
        if self.visible:
            self.table.selectRow(0)
        self.update_actions()

    def selected(self):
        indexes = self.table.selectionModel().selectedRows()
        return self.visible[indexes[0].row()] if indexes else None

    def update_actions(self):
        row = self.selected()
        self.excel.setEnabled(row is not None and (row.folder / FILES[0]).is_file())
        self.pdf.setEnabled(row is not None and (row.folder / FILES[1]).is_file())
        self.rebuild.setEnabled(row is not None)
        self.sources.setEnabled(row is not None and any(job.result for job in row.jobs))
        self.verify.setEnabled(row is not None)
        self.compare.setEnabled(row is not None and any(other.series == row.series and other != row for other in self.reports))

    def open_source(self):
        row = self.selected()
        if row is None:
            return
        labels = {f"{job.position} · {job.sample} · {job.title}": job.result for job in row.jobs if job.result}
        if not labels:
            return
        choice, accepted = QInputDialog.getItem(self, "Исходные прогоны", "Выберите прогон",
                                                list(labels), editable=False)
        if accepted:
            try:
                path = resolve_series_run(self.archive, labels[choice])
                if not (path / "results.csv").is_file():
                    raise ValueError(f"{tr('Исходный прогон недоступен')} · {path}")
                self.target_run = path
                self.accept()
            except ValueError as error:
                QMessageBox.warning(self, self.windowTitle(), tr(str(error)))

    def verify_selected(self):
        row = self.selected()
        if row is not None:
            try:
                report = verify_series_report(self.archive, row)
                self.parent().show_json("Контрольные суммы отчёта", report,
                                        notice=tr("verified — совпадает; changed — изменён; missing — отсутствует; "
                                                  "unrecorded — сумма не записана; unreadable — ошибка чтения."))
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, self.windowTitle(), tr(str(error)))

    def compare_selected(self):
        row = self.selected()
        if row is None:
            return
        options = {f"{other.generated.isoformat(sep=' ', timespec='seconds')} · "
                   f"{other.revision or tr('Исходный отчёт')}": other
                   for other in self.reports if other.series == row.series and other.revision != row.revision}
        if not options:
            return
        choice, accepted = QInputDialog.getItem(self, "Сравнить редакции", "Выберите редакцию для сравнения",
                                                list(options), editable=False)
        if accepted:
            other = options[choice]
            before, after = sorted((row, other), key=lambda item: (item.generated, item.revision))
            self.parent().show_json("Сравнение редакций отчёта", compare_series_reports(before, after))

    def open_file(self, name):
        row = self.selected()
        if row is not None:
            path = row.folder / name
            if not path.is_file() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                QMessageBox.warning(self, self.windowTitle(), f"{tr('Не удалось открыть отчёт')} · {path}")

    def rebuild_selected(self):
        row = self.selected()
        if row is None:
            return
        try:
            rebuild_series_report(self.archive, row)
            self.load_reports()
            self.refresh()
        except (OSError, ValueError, ImportError, ResourceBusy) as error:
            QMessageBox.warning(self, self.windowTitle(), tr(str(error)))
