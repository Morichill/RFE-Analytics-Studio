from PySide6.QtWidgets import (
    QHBoxLayout, QPlainTextEdit, QVBoxLayout,
)
from .localized_widgets import (
    QComboBox, QDialog, QFormLayout, QLineEdit, QMessageBox,
)

from .localization import tr
from .samples import Lot, Sample, SampleLibrary
from .power import PowerLimits
from .power_dialog import PowerFields
from .widgets import button, header, label


class SampleDialog(QDialog):
    def __init__(self, samples, selected, parent, *, lots=()):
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
        self.lots = [None, *lots]
        self.lot_picker = QComboBox()
        self.lot_picker.addItem("Без партии")
        for lot in lots:
            self.lot_picker.addItem(f"{lot.code} · {lot.name}" if lot.name else lot.code)
        fields.addRow("Партия", self.lot_picker)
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
        lot = sample.lot if sample else None
        if lot not in self.lots:
            self.lots.append(lot)
            self.lot_picker.addItem(f"{lot.code} · {tr('Сохранённая карточка партии')}")
        self.lot_picker.setCurrentIndex(self.lots.index(lot))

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
            sample = Sample(**values, power_limits=self.power.value(),
                            lot=self.lots[self.lot_picker.currentIndex()]).normalized()
            remaining = [item for item in self.samples
                         if item.code.casefold() != sample.code.casefold()
                         or item.code != self.picker.sourceText()]
            self.samples = list(SampleLibrary.validated((*remaining, sample)))
        except ValueError as error:
            QMessageBox.warning(self, "Паспорт образца", str(error))
            return
        self.sample = sample
        self.accept()


class LotDialog(QDialog):
    def __init__(self, lots, parent):
        super().__init__(parent)
        self.setWindowTitle("Карточки партий")
        self.setMinimumWidth(480)
        self.lots = (None, *lots)
        self.lot = self.original = None
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.picker = QComboBox()
        self.picker.addItem("Новая партия")
        for lot in lots:
            self.picker.addItem(f"{lot.code} · {lot.name}" if lot.name else lot.code)
        form.addRow("Партия", self.picker)
        self.code, self.name, self.supplier = QLineEdit(), QLineEdit(), QLineEdit()
        form.addRow("Код партии", self.code)
        form.addRow("Название", self.name)
        form.addRow("Поставщик", self.supplier)
        self.notes = QPlainTextEdit()
        form.addRow("Заметки", self.notes)
        layout.addLayout(form)
        controls = QHBoxLayout()
        controls.addStretch()
        cancel = button("Отмена")
        cancel.clicked.connect(self.reject)
        controls.addWidget(cancel)
        save = button("Сохранить", "primary")
        save.clicked.connect(self.apply)
        controls.addWidget(save)
        layout.addLayout(controls)
        self.picker.currentIndexChanged.connect(self.fill)

    def fill(self, index):
        self.original = self.lots[index]
        lot = self.original or Lot("")
        self.code.setReadOnly(self.original is not None)
        self.code.setText(lot.code)
        self.name.setText(lot.name)
        self.supplier.setText(lot.supplier)
        self.notes.setPlainText(lot.notes)

    def apply(self):
        try:
            self.lot = Lot(self.code.text(), self.name.text(), self.supplier.text(), self.notes.toPlainText()).normalized()
        except ValueError as error:
            QMessageBox.warning(self, "Карточки партий", str(error))
            return
        self.accept()
