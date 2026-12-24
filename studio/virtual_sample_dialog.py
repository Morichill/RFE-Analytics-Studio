from dataclasses import asdict
import json

from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from .localized_widgets import QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton
from .localization import tr
from .simulation_tools import PROFILE_FIELDS, PROFILES, VirtualSample
from .widgets import scroll


class VirtualSampleDialog(QDialog):
    def __init__(self, parent, current):
        super().__init__(parent)
        self.setWindowTitle("Виртуальный образец")
        layout = QVBoxLayout(self)
        body = QWidget()
        form = QFormLayout(body)
        presets = QComboBox()
        presets.addItem("Текущий профиль", current)
        for profile in PROFILES.values():
            presets.addItem(profile.name, profile)
        form.addRow("Шаблон", presets)
        self.fields = {"name": QLineEdit()}
        form.addRow("Название", self.fields["name"])
        for key, (title, unit, _, _) in PROFILE_FIELDS.items():
            editor = self.fields[key] = QLineEdit()
            form.addRow(f"{tr(title)} ({unit})" if unit else tr(title), editor)
        self.peaks = QPlainTextEdit()
        self.peaks.setAccessibleName("Пики спектра · центр, ширина, высота")
        self.peaks.setMaximumHeight(135)
        form.addRow("Пики спектра · центр, ширина, высота", self.peaks)
        form.addRow(QLabel("Первые два значения пика задаются в нм. Для ёмкости можно ввести, например, 47 нФ."))
        for field in self.fields.values():
            field.returnPressed.connect(self.apply)
        presets.currentIndexChanged.connect(lambda: self.fill(presets.currentData()))
        layout.addWidget(scroll(body))
        self.feedback = QLabel("")
        self.feedback.setWordWrap(True)
        layout.addWidget(self.feedback)
        actions = QHBoxLayout()
        for title, action in (("Импорт…", self.read_profile), ("Экспорт…", self.write_profile),
                              ("Отмена", self.reject), ("Применить", self.apply)):
            button = QPushButton(title)
            button.clicked.connect(action)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.fill(current)
        self.resize(690, 540)

    def fill(self, profile):
        values = asdict(profile)
        for key, editor in self.fields.items():
            editor.setText(str(values[key]))
        self.peaks.setPlainText(json.dumps(values["spectrum_peaks"], indent=2))
        self.feedback.clear()

    def read_profile(self):
        path, _ = QFileDialog.getOpenFileName(self, "Профиль виртуального образца", "", "JSON (*.json)")
        if path:
            try:
                self.fill(VirtualSample.load(path))
            except (OSError, ValueError) as error:
                self.feedback.setText(str(error))

    def profile(self):
        values = {key: editor.text() for key, editor in self.fields.items()}
        values["spectrum_peaks"] = json.loads(self.peaks.toPlainText())
        return VirtualSample.from_values(values)

    def write_profile(self):
        try:
            profile = self.profile()
            path, _ = QFileDialog.getSaveFileName(self, "Профиль виртуального образца", "", "JSON (*.json)")
            if path:
                profile.save(path)
        except (OSError, ValueError) as error:
            self.feedback.setText(str(error))

    def apply(self):
        try:
            self.selected = self.profile()
        except ValueError as error:
            self.feedback.setText(str(error))
            return
        self.accept()
