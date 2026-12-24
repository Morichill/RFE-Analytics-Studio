import json
from threading import Event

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

    def __init__(self, adapter, action, arguments, firmware, parent):
        super().__init__(parent)
        self.adapter, self.action, self.arguments = adapter, action, arguments
        self.firmware = firmware
        self.cancel = Event()
        self.diagnostics = parent.registry.path.parent / "adapter-diagnostics"

    def run(self):
        try:
            answer = operate(self.adapter, self.action, self.arguments, firmware=self.firmware,
                             cancel=self.cancel, diagnostics=self.diagnostics)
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
        self.close_pending = False
        self.last_operation = None
        self.layout = QVBoxLayout(self)
        self.select = QComboBox()
        self.layout.addWidget(self.select)
        self.notes = QLabel()
        self.notes.setWordWrap(True)
        self.layout.addWidget(self.notes)
        self.firmware = QComboBox()
        self.firmware.currentIndexChanged.connect(self.update_form)
        self.layout.addWidget(self.firmware)
        self.form = QFormLayout()
        self.layout.addLayout(self.form)
        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.layout.addWidget(self.result)
        line = QHBoxLayout()
        self.layout.addLayout(line)
        self.actions = []
        self.operation_buttons = {}
        for title, action in (("Добавить адаптер…", self.register), ("Идентификация", lambda: self.start("identify")),
                              ("Измерить", lambda: self.start("acquire")), ("Матрица функций", self.show_capabilities),
                              ("Открыть SDK", guide)):
            button = QPushButton(title)
            button.clicked.connect(action)
            line.addWidget(button)
            self.actions.append(button)
        self.operation_buttons["identify"], self.operation_buttons["acquire"] = self.actions[1:3]
        extra = QHBoxLayout()
        self.layout.addLayout(extra)
        for title, action in (("Настроить адаптер", "configure"), ("Проверить закрытие адаптера", "close")):
            button = QPushButton(title)
            button.clicked.connect(lambda checked=False, operation=action: self.start(operation))
            self.operation_buttons[action] = button
            extra.addWidget(button)
        self.restart = QPushButton("Перезапустить адаптер")
        self.restart.clicked.connect(self.restart_operation)
        extra.addWidget(self.restart)
        self.stop = QPushButton("Остановить адаптер")
        self.stop.clicked.connect(self.cancel_operation)
        extra.addWidget(self.stop)
        self.select.currentIndexChanged.connect(self.select_adapter)
        self.reload()

    def reload(self):
        self.select.clear()
        self.select.addItem("Выберите адаптер", None)
        for adapter in self.registry.load().values():
            self.select.addItem(f"{adapter.title} · API {adapter.api}", adapter)

    def select_adapter(self):
        self.last_operation = None
        adapter = self.select.currentData()
        self.firmware.blockSignals(True)
        self.firmware.clear()
        self.firmware.addItem("Прошивка не указана", "")
        if adapter:
            for name in adapter.firmware:
                self.firmware.addItem(name, name)
        self.firmware.blockSignals(False)
        self.update_form()

    def update_form(self):
        while self.form.rowCount():
            self.form.removeRow(0)
        self.fields = {}
        adapter = self.select.currentData()
        text = f"{adapter.permissions}\n{adapter.firmware_notes}\n{adapter.manifest or adapter.entry}" if adapter else ""
        self.notes.setText(text)
        self.set_actions()
        if not adapter:
            return
        for key, spec in adapter.visible_parameters(self.firmware.currentData() or "").items():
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
                self.select.setCurrentIndex(self.select.count() - 1)
            except (OSError, ValueError, TypeError, RuntimeError) as error:
                QMessageBox.warning(self, "Регистрация адаптера", str(error))

    def show_capabilities(self):
        adapter = self.select.currentData()
        if adapter:
            self.show_result(adapter.capabilities(self.firmware.currentData() or ""), None)

    def set_actions(self):
        adapter = self.select.currentData()
        busy = self.worker is not None
        self.select.setEnabled(not busy)
        self.firmware.setEnabled(not busy and bool(adapter and adapter.firmware))
        for button in self.actions:
            button.setEnabled(not busy)
        for action, button in self.operation_buttons.items():
            button.setEnabled(not busy and bool(adapter and action in adapter.commands))
        self.restart.setEnabled(not busy and self.last_operation is not None)
        self.stop.setEnabled(busy)

    def start(self, action):
        adapter = self.select.currentData()
        if not adapter or self.worker is not None or action not in adapter.commands:
            return
        args = {key: control.currentData() if isinstance(control, QComboBox) else control.text()
                for key, control in self.fields.items()}
        self.last_operation = adapter, action, args, self.firmware.currentData() or ""
        self.launch()

    def launch(self):
        worker = AdapterJob(*self.last_operation, self)
        self.worker = worker
        worker.complete.connect(self.show_result)
        worker.finished.connect(self.finished_job)
        self.set_actions()
        worker.start()

    def restart_operation(self):
        if self.last_operation is not None and QMessageBox.question(
            self, "Перезапустить адаптер", "Повторить последнюю операцию в новом процессе?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self.launch()

    def cancel_operation(self):
        if self.worker is not None:
            self.worker.cancel.set()

    def show_result(self, value, error):
        self.result.setPlainText(str(error) if error else json.dumps(value, ensure_ascii=False, indent=2))

    def finished_job(self):
        self.worker.deleteLater()
        self.worker = None
        self.set_actions()
        if self.close_pending:
            super().reject()

    def reject(self):
        if self.worker is None:
            super().reject()
        else:
            self.close_pending = True
            self.cancel_operation()

    def closeEvent(self, event):
        if self.worker is not None:
            self.close_pending = True
            self.cancel_operation()
            event.ignore()
        else:
            super().closeEvent(event)
