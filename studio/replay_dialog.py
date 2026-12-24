from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .localized_widgets import QDialog, QDoubleSpinBox, QFormLayout, QLabel, QPushButton
from .localization import tr
from .model import ACTIONS, NAMES


class ReplayDialog(QDialog):
    def __init__(self, parent, replay):
        super().__init__(parent)
        self.setWindowTitle("Повтор записанного обмена")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        first = replay.frames[0]
        for caption, text in (("Файл", replay.path.name), ("Кадров", str(len(replay.frames))),
                              ("Первая операция", f"{tr(NAMES[first.kind])} · {tr(ACTIONS[first.kind][first.action].label)}")):
            label = QLabel()
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setText(text)
            label.setWordWrap(True)
            form.addRow(caption, label)
        self.speed = QDoubleSpinBox()
        self.speed.setRange(0, 10)
        self.speed.setSingleStep(0.25)
        self.speed.setDecimals(2)
        self.speed.setSpecialValueText(tr("Без ожидания"))
        self.speed.setValue(replay.speed)
        form.addRow("Скорость относительно записи", self.speed)
        layout.addLayout(form)
        text = QLabel("Подключите подходящий виртуальный сценарий и начните с первой операции записи.")
        text.setWordWrap(True)
        layout.addWidget(text)
        actions = QHBoxLayout()
        actions.addStretch()
        for caption, handler in (("Отмена", self.reject), ("Загрузить", self.accept)):
            button = QPushButton(caption)
            button.clicked.connect(handler)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.resize(500, self.sizeHint().height())
