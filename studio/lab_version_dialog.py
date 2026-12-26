from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .lab_functions import compare_revisions
from .localized_widgets import QComboBox, QDialog, QFormLayout, QPlainTextEdit
from .localization import tr
from .widgets import button


def version_choice(combo, history, active):
    combo.clear()
    for item in history:
        caption = item.caption
        if item.id == active:
            caption += f" · {tr('Активная редакция')}"
        combo.addItem(caption, item.id)


class FunctionHistoryDialog(QDialog):
    def __init__(self, library, name, revision, parent):
        super().__init__(parent)
        self.setWindowTitle("История пользовательских функций")
        self.resize(790, 560)
        self.library = library
        self.revision = None
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.functions, self.before, self.after = QComboBox(), QComboBox(), QComboBox()
        for key in sorted({item.name for item in library.revisions.values()}):
            self.functions.addItem(key, key)
        form.addRow("Функция", self.functions)
        form.addRow("Редакция для сравнения", self.before)
        form.addRow("Выбранная редакция", self.after)
        layout.addLayout(form)
        self.diff = QPlainTextEdit()
        self.diff.setReadOnly(True)
        self.diff.setAccessibleName(tr("Различия редакций"))
        layout.addWidget(self.diff, 1)
        actions = QHBoxLayout()
        actions.addStretch()
        self.load_button = button("Загрузить редакцию", "primary")
        self.load_button.clicked.connect(self.load_version)
        actions.addWidget(self.load_button)
        close = button("Закрыть")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.functions.setCurrentIndex(max(0, self.functions.findData(name)))
        self.populate(revision)
        self.functions.currentIndexChanged.connect(lambda: self.populate())
        self.before.currentIndexChanged.connect(self.render)
        self.after.currentIndexChanged.connect(self.render)

    def populate(self, revision=None):
        name = self.functions.currentData()
        active = self.library.heads.get(name)
        history = self.library.history(name)
        for combo in (self.before, self.after):
            combo.blockSignals(True)
            version_choice(combo, history, active)
        self.after.setCurrentIndex(max(0, self.after.findData(revision or active)))
        if history:
            current = self.library.revisions[self.after.currentData()]
            parent = self.before.findData(current.parent)
            self.before.setCurrentIndex(parent if parent >= 0 else min(1, len(history) - 1))
        for combo in (self.before, self.after):
            combo.blockSignals(False)
        self.load_button.setEnabled(bool(history))
        self.render()

    def render(self):
        before, after = (self.library.revisions.get(choice.currentData()) for choice in (self.before, self.after))
        if before is None or after is None:
            text = tr("История функций пока пуста")
        elif before.id == after.id:
            text = after.preset.function.source
        else:
            text = compare_revisions(before, after) or tr("Изменений нет")
        self.diff.setPlainText(text)

    def load_version(self):
        self.revision = self.after.currentData()
        if self.revision is not None:
            self.accept()


class DependencyPinsDialog(QDialog):
    def __init__(self, library, names, selected, parent):
        super().__init__(parent)
        self.setWindowTitle("Версии зависимостей")
        self.setMinimumWidth(530)
        self.pins = {}
        self.choices = {}
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        complete = True
        for name in names:
            combo = QComboBox()
            active = library.heads.get(name)
            history = library.history(name)
            version_choice(combo, history, active)
            if history:
                combo.setCurrentIndex(max(0, combo.findData(selected.get(name, active))))
            else:
                combo.addItem("Сначала сохраните зависимость", None)
                combo.setEnabled(False)
                complete = False
            combo.setAccessibleName(name)
            form.addRow(name, combo)
            self.choices[name] = combo
        controls = QHBoxLayout()
        controls.addStretch()
        cancel = button("Отмена")
        cancel.clicked.connect(self.reject)
        controls.addWidget(cancel)
        apply = button("Закрепить", "primary")
        apply.setEnabled(complete)
        apply.clicked.connect(self.apply)
        controls.addWidget(apply)
        layout.addLayout(controls)

    def apply(self):
        pins = {name: combo.currentData() for name, combo in self.choices.items()}
        if all(pins.values()):
            self.pins = pins
            self.accept()
