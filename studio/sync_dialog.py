from PySide6.QtWidgets import (
    QVBoxLayout,
)
from .localized_widgets import (
    QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QPushButton,
)

from .synchronization import SyncSettings


class SyncDialog(QDialog):
    def __init__(self, value, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Временная привязка и сопоставление")
        self.settings = value
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.source = QComboBox()
        self.source.addItem("Монотонная шкала компьютера", "host")
        self.source.addItem("Компьютер с заданной поправкой", "calibrated_host")
        self.source.setCurrentIndex(self.source.findData(value.source))
        form.addRow("Источник времени чтения", self.source)
        self.offset = self.add_number(form, "Поправка времени", value.offset_ms, -60000)
        self.uncertainty = self.add_number(form, "Неопределённость (0 — неизвестна)", value.uncertainty_ms, 0)
        self.match = QComboBox()
        self.match.addItem("Индекс измерения в событии", "event")
        self.match.addItem("Ближайшее время чтения", "time")
        self.match.setCurrentIndex(self.match.findData(value.match))
        form.addRow("Связать ряды по событию", self.match)
        self.window = self.add_number(form, "Допустимый интервал", value.window_ms, 0.001)
        layout.addLayout(form)
        save = QPushButton("Применить")
        save.clicked.connect(self.apply)
        layout.addWidget(save)

    @staticmethod
    def add_number(form, name, value, minimum):
        editor = QDoubleSpinBox()
        editor.setDecimals(3)
        editor.setRange(minimum, 60000)
        editor.setSuffix(" мс")
        editor.setValue(value)
        form.addRow(name, editor)
        return editor

    def apply(self):
        self.settings = SyncSettings(self.source.currentData(), self.offset.value(), self.uncertainty.value(),
                                     self.match.currentData(), self.window.value()).normalized()
        self.accept()
