from PySide6.QtCore import QDate, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDateEdit, QHBoxLayout, QLabel, QTableWidgetItem, QVBoxLayout

from .localization import tr
from .localized_widgets import QCheckBox, QComboBox, QDialog, QMessageBox, QTableWidget
from .resource_lock import ResourceBusy
from .series_reports import FILES, rebuild_series_report, series_report_history
from .widgets import button


STATUS = {"completed": "Завершён", "out_of_limit": "Вне допуска", "failed": "Ошибка", "cancelled": "Отменено"}


class SeriesReportDialog(QDialog):
    def __init__(self, archive, parent):
        super().__init__(parent)
        self.archive = archive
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
        self.reports, self.errors = series_report_history(archive)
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

    def refresh(self):
        start, end = self.since.date().toPython(), self.until.date().toPython()
        period, status = self.period.isChecked(), self.status.currentData()
        self.since.setEnabled(period)
        self.until.setEnabled(period)
        self.visible = [row for row in self.reports if (status is None or row.status == status)
                        and (not period or start <= row.generated.date() <= end)]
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
            self.reports, self.errors = series_report_history(self.archive)
            self.refresh()
        except (OSError, ValueError, ImportError, ResourceBusy) as error:
            QMessageBox.warning(self, self.windowTitle(), tr(str(error)))
