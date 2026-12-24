from PySide6.QtWidgets import (
    QHBoxLayout, QTableWidgetItem, QVBoxLayout, QWidget,
)
from .localized_widgets import (
    QComboBox, QDialog, QFormLayout, QLineEdit, QMessageBox,
    QPushButton, QTableWidget,
)

from .power import ChannelRule, PowerLimits
from .quantities import parse_setting


class PowerFields(QWidget):
    def __init__(self, limits=PowerLimits(), parent=None):
        super().__init__(parent)
        layout = QFormLayout(self)
        self.inputs = {}
        for key, title, unit in (("volts", "Максимальное напряжение", "В"),
                                 ("amps", "Максимальный ток", "А"), ("watts", "Максимальная мощность", "Вт")):
            editor = QLineEdit()
            editor.setPlaceholderText(f"{unit} · пусто для отсутствующего предела")
            self.inputs[key] = (editor, unit)
            layout.addRow(title, editor)
        self.load(limits)

    def load(self, limits):
        for key, (editor, _) in self.inputs.items():
            value = getattr(limits, key)
            editor.setText("" if value is None else str(value))

    def value(self):
        values = {key: float(parse_setting(editor.text(), unit)) if editor.text().strip() else None
                  for key, (editor, unit) in self.inputs.items()}
        return PowerLimits(**values).normalized()


class StandPowerDialog(QDialog):
    def __init__(self, stand, parent):
        super().__init__(parent)
        self.setWindowTitle("Ограничения питания стенда")
        self.resize(740, 410)
        self.limits, self.start = stand.power_limits, stand.power_start
        self.rules = stand.channel_rules
        layout = QVBoxLayout(self)
        self.fields = PowerFields(self.limits)
        layout.addWidget(self.fields)
        form = QFormLayout()
        self.expected = QComboBox()
        self.expected.addItem("Сохранить считанное состояние", "any")
        self.expected.addItem("Все выходы OWON выключены", "off")
        self.expected.setCurrentIndex(self.expected.findData(self.start))
        form.addRow("При запуске", self.expected)
        layout.addLayout(form)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("Роль или адрес OWON", "Канал", "Нагрузка", "Действия set/on/off", "Макс. с"))
        layout.addWidget(self.table)
        controls = QHBoxLayout()
        add = QPushButton("Привязать нагрузку")
        add.clicked.connect(lambda: self.add_row())
        remove = QPushButton("Удалить привязку")
        remove.clicked.connect(self.remove_row)
        controls.addWidget(add)
        controls.addWidget(remove)
        layout.addLayout(controls)
        for rule in self.rules:
            self.add_row(rule)
        save = QPushButton("Применить")
        save.clicked.connect(self.apply)
        layout.addWidget(save)

    def apply(self):
        try:
            self.limits = self.fields.value()
            rules = []
            for row in range(self.table.rowCount()):
                target, channel, load, actions, duration = (self.table.item(row, column).text().strip() for column in range(5))
                enabled = set(actions.split("/")) - {""}
                if enabled - {"set", "on", "off"}:
                    raise ValueError(f"Строка {row + 1} · допустимы только set/on/off")
                rules.append(ChannelRule(target, int(channel), load, "set" in enabled, "on" in enabled, "off" in enabled,
                                         float(duration.replace(",", ".")) if duration else 0).normalized())
            self.rules = tuple(rules)
        except ValueError as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
            return
        self.start = self.expected.currentData()
        self.accept()

    def add_row(self, rule=None):
        row = self.table.rowCount()
        self.table.insertRow(row)
        if rule is None:
            fields = ("role:", "1", "", "set/on/off", "0")
        else:
            actions = "/".join(action for action, permitted in (("set", rule.allow_set), ("on", rule.allow_on),
                                                                ("off", rule.allow_off)) if permitted)
            fields = (rule.target, str(rule.channel), rule.load, actions, f"{rule.max_on_seconds:g}")
        for column, value in enumerate(fields):
            self.table.setItem(row, column, QTableWidgetItem(value))

    def remove_row(self):
        if self.table.currentRow() >= 0:
            self.table.removeRow(self.table.currentRow())
