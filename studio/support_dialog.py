import json

from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .localization import tr
from .localized_widgets import QCheckBox, QDialog, QFileDialog, QLabel, QMessageBox, QPlainTextEdit, QPushButton
from .support_package import SUPPORT_LOGS, SupportRequest, prepare_support, write_support


SUPPORT_REASONS = {"missing": "Файл отсутствует", "unreadable": "Нет доступа к файлу",
                   "invalid": "Неверный формат журнала", "too_large": "Превышен лимит размера",
                   "empty": "Журнал пуст"}


class SupportDialog(QDialog):
    def __init__(self, parent, state, environment):
        super().__init__(parent)
        self.state, self.environment = state, environment
        self.package = None
        self.setWindowTitle("Собрать пакет поддержки")
        layout = QVBoxLayout(self)
        hint = QLabel("Опишите сбой без личных данных. Текст описания попадёт в пакет дословно.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.note = QPlainTextEdit()
        self.note.setAccessibleName(tr("Описание проблемы"))
        self.note.setMaximumHeight(110)
        layout.addWidget(self.note)
        self.logs = {key: QCheckBox(title) for key, title in SUPPORT_LOGS.items()}
        for key, box in self.logs.items():
            box.setChecked(key == "environment")
            box.toggled.connect(self.invalidate)
            layout.addWidget(box)
        self.note.textChanged.connect(self.invalidate)
        self.preview = QPlainTextEdit()
        self.preview.setAccessibleName(tr("Состав пакета поддержки"))
        self.preview.setReadOnly(True)
        layout.addWidget(self.preview, 1)
        actions = QHBoxLayout()
        inspect = QPushButton("Показать состав пакета")
        inspect.clicked.connect(self.inspect)
        self.save_button = QPushButton("Сохранить пакет поддержки")
        self.save_button.clicked.connect(self.save)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        for button in (inspect, self.save_button, close):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.invalidate()
        self.resize(690, 540)

    def invalidate(self):
        self.package = None
        self.preview.clear()
        self.save_button.setEnabled(False)

    def inspect(self):
        self.invalidate()
        request = SupportRequest(self.note.toPlainText(), tuple(key for key, box in self.logs.items() if box.isChecked()))
        try:
            self.package = prepare_support(request, self.state, self.environment)
        except (ValueError, OSError) as error:
            self.preview.setPlainText(tr(str(error)))
            return
        sections = [tr("Состав пакета поддержки") + "\n" + json.dumps(
            self.package.manifest()["files"], ensure_ascii=False, indent=2)]
        if self.package.skipped:
            sections.extend(f"{tr(SUPPORT_LOGS[key])} · {tr(SUPPORT_REASONS[reason])}"
                            for key, reason in self.package.skipped.items())
        self.preview.setPlainText("\n".join(sections))
        self.save_button.setEnabled(True)

    def save(self):
        if self.package is None:
            return
        target, _ = QFileDialog.getSaveFileName(self, "Сохранить пакет поддержки", "RFE-support.zip", "ZIP (*.zip)")
        if target:
            try:
                write_support(target, self.package)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, "Пакет поддержки", str(error))
                return
            self.accept()
