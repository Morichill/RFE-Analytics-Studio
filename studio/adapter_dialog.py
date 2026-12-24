import json

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QVBoxLayout,
)
from .localized_widgets import (
    QComboBox, QDialog, QFileDialog, QFormLayout, QLabel,
    QLineEdit, QMessageBox, QPushButton, QPlainTextEdit,
)

from .adapters import operate


class AdapterJob(QThread):
    complete = Signal(object, object)

    def __init__(self, adapter, action, arguments, parent):
        super().__init__(parent)
        self.adapter, self.action, self.arguments = adapter, action, arguments

    def run(self):
        try:
            answer = operate(self.adapter, self.action, self.arguments)
        except Exception as error:
            self.complete.emit(None, error)
        else:
            self.complete.emit(answer, None)


class AdapterDialog(QDialog):
    def __init__(self, parent, registry, guide):
        super().__init__(parent)
        self.registry = registry
        self.setWindowTitle("Локальные адаптеры")
        self.resize(665, 540)
        self.worker = None
        self.layout = QVBoxLayout(self)
        self.select = QComboBox()
        self.layout.addWidget(self.select)
        self.notes = QLabel()
        self.notes.setWordWrap(True)
        self.layout.addWidget(self.notes)
        self.form = QFormLayout()
        self.layout.addLayout(self.form)
        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.layout.addWidget(self.result)
        line = QHBoxLayout()
        self.layout.addLayout(line)
        self.actions = []
        for title, action in (("Добавить адаптер…", self.register), ("Идентификация", lambda: self.start("identify")),
                              ("Измерить", lambda: self.start("acquire")), ("Открыть SDK", guide)):
            button = QPushButton(title)
            button.clicked.connect(action)
            line.addWidget(button)
            self.actions.append(button)
        self.select.currentIndexChanged.connect(self.update_form)
        self.reload()

    def reload(self):
        self.select.clear()
        self.select.addItem("Выберите адаптер", None)
        for adapter in self.registry.load().values():
            self.select.addItem(f"{adapter.title} · API {adapter.api}", adapter)

    def update_form(self):
        while self.form.rowCount():
            self.form.removeRow(0)
        self.fields = {}
        adapter = self.select.currentData()
        text = f"{adapter.permissions}\n{adapter.firmware_notes}\n{adapter.entry}" if adapter else ""
        self.notes.setText(text)
        if not adapter:
            return
        for key, spec in adapter.parameters.items():
            if spec.get("hidden"):
                continue
            if spec["type"] == "choice":
                control = QComboBox()
                for value in spec["choices"]:
                    control.addItem(str(value), value)
                control.setCurrentIndex(control.findData(spec["default"]))
            else:
                control = QLineEdit(str(spec["default"]))
                control.setToolTip(f"{spec.get('min', '')} … {spec.get('max', '')}" if spec["type"] == "number" else "")
            self.form.addRow(spec.get("label", key), control)
            self.fields[key] = control

    def register(self):
        path, _ = QFileDialog.getOpenFileName(self, "Манифест локального адаптера", "", "JSON (*.json)")
        if not path:
            return
        answer = QMessageBox.question(self, "Доверенный адаптер",
                                     "Адаптер запускает выбранный локальный Python-код с правами текущего пользователя. Добавить?")
        if answer == QMessageBox.StandardButton.Yes:
            try:
                self.registry.register(path)
                self.reload()
            except (OSError, ValueError, TypeError, RuntimeError) as error:
                QMessageBox.warning(self, "Регистрация адаптера", str(error))

    def start(self, action):
        adapter = self.select.currentData()
        if not adapter:
            return
        args = {key: control.currentData() if isinstance(control, QComboBox) else control.text()
                for key, control in self.fields.items()}
        worker = AdapterJob(adapter, action, args, self)
        self.worker = worker
        worker.complete.connect(self.show_result)
        worker.finished.connect(self.finished_job)
        self.select.setEnabled(False)
        for button in self.actions:
            button.setEnabled(False)
        worker.start()

    def show_result(self, value, error):
        self.result.setPlainText(str(error) if error else json.dumps(value, ensure_ascii=False, indent=2))

    def finished_job(self):
        self.worker.deleteLater()
        self.worker = None
        self.select.setEnabled(True)
        for button in self.actions:
            button.setEnabled(True)

    def reject(self):
        if self.worker is None:
            super().reject()

    def closeEvent(self, event):
        if self.worker is not None:
            event.ignore()
        else:
            super().closeEvent(event)
