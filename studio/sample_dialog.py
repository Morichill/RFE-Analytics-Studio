from PySide6.QtWidgets import (
    QHBoxLayout, QVBoxLayout,
)
from .localized_widgets import (
    QComboBox, QDialog, QFormLayout, QLineEdit, QMessageBox,
)

from .samples import Sample, SampleLibrary
from .power import PowerLimits
from .power_dialog import PowerFields
from .widgets import button, header, label


class SampleDialog(QDialog):
    def __init__(self, samples, selected, parent):
        super().__init__(parent)
        self.setWindowTitle("Паспорт образца")
        self.setMinimumWidth(495)
        self.samples, self.sample = list(samples), selected
        layout = QVBoxLayout(self)
        layout.addLayout(header("Паспорт образца", "Параметры образца сохраняются с результатами прогона"))
        row = QHBoxLayout()
        self.picker = QComboBox()
        self.picker.addItem("Новый образец")
        for sample in samples:
            self.picker.addItem(sample.code)
        row.addWidget(self.picker, 1)
        layout.addLayout(row)
        fields = QFormLayout()
        self.inputs = {}
        for key, name in (("code", "Код"), ("material", "Материал"), ("geometry", "Геометрия"),
                          ("area_mm2", "Площадь, мм²"), ("thickness_mm", "Толщина, мм")):
            editor = QLineEdit()
            self.inputs[key] = editor
            fields.addRow(name, editor)
        layout.addLayout(fields)
        layout.addWidget(label("Ограничения образца", "sectionTitle"))
        self.power = PowerFields(selected.power_limits if selected else PowerLimits(), self)
        layout.addWidget(self.power)
        hint = label("Пустые поля размеров допустимы. При наличии размеров рассчитывается отношение толщины к площади.", "secondary")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        buttons = QHBoxLayout()
        unset = button("Снять привязку")
        unset.clicked.connect(self.unset)
        buttons.addWidget(unset)
        buttons.addStretch()
        cancel = button("Отмена")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        choose = button("Сохранить и выбрать", "primary")
        choose.clicked.connect(self.apply)
        buttons.addWidget(choose)
        layout.addLayout(buttons)
        self.picker.currentIndexChanged.connect(self.load_sample)
        if selected:
            index = self.picker.findText(selected.code)
            if index >= 0:
                self.picker.setCurrentIndex(index)
            self.fill(selected)

    def fill(self, sample):
        for key, editor in self.inputs.items():
            value = getattr(sample, key) if sample else None
            editor.setText("" if value is None else str(value))
        self.power.load(sample.power_limits if sample else PowerLimits())

    def load_sample(self, index):
        self.fill(self.samples[index - 1] if index > 0 else None)

    def unset(self):
        self.sample = None
        self.accept()

    def apply(self):
        values = {key: editor.text().strip() for key, editor in self.inputs.items()}
        try:
            for key in ("area_mm2", "thickness_mm"):
                values[key] = float(values[key].replace(",", ".")) if values[key] else None
            sample = Sample(**values, power_limits=self.power.value()).normalized()
            remaining = [item for item in self.samples
                         if item.code.casefold() != sample.code.casefold()
                         or item.code != self.picker.sourceText()]
            self.samples = list(SampleLibrary.validated((*remaining, sample)))
        except ValueError as error:
            QMessageBox.warning(self, "Паспорт образца", str(error))
            return
        self.sample = sample
        self.accept()
