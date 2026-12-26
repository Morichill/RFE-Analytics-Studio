from pathlib import Path

from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QTableWidgetItem, QVBoxLayout

from .archive_links import preview_archive_links, repair_archive_links, verify_moved_archive
from .localization import tr
from .localized_widgets import QDialog, QFileDialog, QLineEdit, QMessageBox, QTableWidget
from .resource_lock import ResourceBusy
from .widgets import button


STATES = {"verified": "Ссылка доступна", "missing": "Цель отсутствует", "proposed": "Будет исправлено",
          "unreadable": "Ошибка чтения"}


class ArchiveLinkDialog(QDialog):
    def __init__(self, archive, parent):
        super().__init__(parent)
        self.setWindowTitle("Ссылки при переносе архива")
        self.resize(1090, 520)
        self.plan = None
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.former = QLineEdit()
        self.former.setPlaceholderText("Прежний абсолютный путь")
        self.archive = QLineEdit(str(archive))
        target = QHBoxLayout()
        target.addWidget(self.archive)
        browse = button("Обзор…")
        browse.clicked.connect(self.browse)
        target.addWidget(browse)
        form.addRow("Прежний архив", self.former)
        form.addRow("Текущий архив", target)
        self.summary = QLabel(tr("Укажите прежнее расположение для поиска переносимых ссылок."))
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(("Запись архива", "Исходная ссылка", "Цель ссылки", "Статус"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for index, width in enumerate((255, 290, 330, 160)):
            self.table.setColumnWidth(index, width)
        layout.addWidget(self.table)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        preview = button("Предпросмотр ссылок")
        preview.clicked.connect(self.preview)
        self.apply_button = button("Исправить ссылки")
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self.apply)
        verify = button("Проверить после переноса")
        verify.clicked.connect(self.verify)
        close = button("Закрыть")
        close.clicked.connect(self.accept)
        for action in (preview, self.apply_button, verify, close):
            actions.addWidget(action)
        self.former.textChanged.connect(self.invalidate)
        self.archive.textChanged.connect(self.invalidate)

    def browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Текущий архив", self.archive.text())
        if folder:
            self.archive.setText(folder)

    def invalidate(self):
        self.plan = None
        self.table.setRowCount(0)
        self.apply_button.setEnabled(False)
        self.summary.setText(tr("Выполните предпросмотр ссылок."))

    def paths(self):
        folder = self.archive.text().strip()
        if not folder:
            raise ValueError("Укажите текущую папку архива")
        return Path(folder), self.former.text().strip()

    def show_links(self, rows):
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            for column, value in enumerate((row.record, row.original, row.target, tr(STATES[row.status]))):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(index, column, item)
        proposed = sum(row.status == "proposed" for row in rows)
        missing = sum(row.status in ("missing", "unreadable") for row in rows)
        self.summary.setText(tr("Ссылок: {0} · к исправлению: {1} · недоступно: {2}").format(len(rows), proposed, missing))
        self.apply_button.setEnabled(self.plan is not None and proposed > 0)

    def preview(self):
        self.invalidate()
        try:
            self.plan = preview_archive_links(*self.paths())
            self.show_links(self.plan)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, self.windowTitle(), tr(str(error)))

    def apply(self):
        if self.plan is not None:
            try:
                root, former = self.paths()
                rows = repair_archive_links(root, former, self.plan)
                self.plan = None
                self.show_links(rows)
            except (OSError, ValueError, ResourceBusy) as error:
                self.invalidate()
                QMessageBox.warning(self, self.windowTitle(), tr(str(error)))

    def verify(self):
        try:
            result = verify_moved_archive(*self.paths())
            self.plan = None
            self.show_links(result.pop("links"))
            self.parent().show_json("Проверка после переноса", result, notice=self.summary.text())
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, self.windowTitle(), tr(str(error)))
