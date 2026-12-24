from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .localized_widgets import QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QPushButton, QSpinBox
from .model import ACTIONS, NAMES
from .simulation_tools import Fault


FAULT_CAPTIONS = {"disconnect": "Обрыв связи", "overload": "Перегрузка", "timeout": "Тайм-аут"}


class FaultDialog(QDialog):
    def __init__(self, parent, fault=None):
        super().__init__(parent)
        fault = fault or Fault("rigol", 1, "timeout")
        self.setWindowTitle("Искусственный отказ")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.kind = QComboBox()
        for kind in ("e7", "gw", "owon", "s100", "rigol"):
            self.kind.addItem(NAMES[kind], kind)
        self.kind.setCurrentIndex(self.kind.findData(fault.kind))
        form.addRow("Прибор", self.kind)
        self.action = QComboBox()
        self.kind.currentIndexChanged.connect(self.update_actions)
        self.update_actions()
        self.action.setCurrentIndex(self.action.findData(fault.action))
        form.addRow("Операция", self.action)
        self.mode = QComboBox()
        for mode, caption in FAULT_CAPTIONS.items():
            self.mode.addItem(caption, mode)
        self.mode.setCurrentIndex(self.mode.findData(fault.mode))
        form.addRow("Тип отказа", self.mode)
        self.after = QSpinBox()
        self.after.setRange(1, 20_000)
        self.after.setValue(fault.after)
        form.addRow("Первый вызов для отказа", self.after)
        self.times = QSpinBox()
        self.times.setRange(1, 100)
        self.times.setValue(fault.times)
        form.addRow("Отказов подряд", self.times)
        self.delay = QDoubleSpinBox()
        self.delay.setRange(0, 60)
        self.delay.setDecimals(3)
        self.delay.setValue(fault.seconds)
        form.addRow("Задержка, с", self.delay)
        layout.addLayout(form)
        actions = QHBoxLayout()
        actions.addStretch()
        for caption, handler in (("Отмена", self.reject), ("Применить", self.accept)):
            button = QPushButton(caption)
            button.clicked.connect(handler)
            actions.addWidget(button)
        layout.addLayout(actions)

    def update_actions(self):
        self.action.clear()
        self.action.addItem("Все операции прибора", "")
        for key, action in ACTIONS[self.kind.currentData()].items():
            self.action.addItem(action.label, key)

    def fault(self):
        return Fault(self.kind.currentData(), self.after.value(), self.mode.currentData(),
                     self.delay.value(), self.action.currentData(), self.times.value()).normalized()
