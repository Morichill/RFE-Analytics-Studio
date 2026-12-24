from dataclasses import replace

from PySide6.QtWidgets import (
    QHBoxLayout, QListWidget, QVBoxLayout,
)
from .localized_widgets import (
    QDialog, QInputDialog, QMessageBox,
)

from .model import NAMES
from .parallel import ParallelGroup, compile_groups
from .widgets import button


class ParallelDialog(QDialog):
    def __init__(self, steps, groups, flow, parent):
        super().__init__(parent)
        self.setWindowTitle("Параллельные группы")
        self.resize(530, 320)
        self.steps, self.flow, self.groups = steps, flow, tuple(groups)
        layout = QVBoxLayout(self)
        self.list = QListWidget()
        layout.addWidget(self.list)
        actions = QHBoxLayout()
        controls = (("Добавить параллельную группу…", self.add), ("Редактировать запуск…", self.edit_launch),
                    ("Удалить", self.remove), ("Применить", self.apply))
        for caption, callback in controls:
            control = button(caption)
            control.clicked.connect(callback)
            actions.addWidget(control)
        layout.addLayout(actions)
        self.refresh()

    def refresh(self):
        self.list.clear()
        positions = {step.id: str(row) for row, step in enumerate(self.steps, 1)}
        for group in self.groups:
            setup = " · с проверкой готовности" if group.staged else ""
            self.list.addItem("Строки: " + ", ".join(positions.get(identity, "?") for identity in group.steps) + setup)

    def edit_launch(self):
        row = self.list.currentRow()
        if row < 0:
            return
        options = ("Сразу начать независимые чтения", "Проверить все соединения, затем запустить чтения")
        button_text, accepted = QInputDialog.getItem(self, "Подготовить и запустить", "Режим",
                                                      options, int(self.groups[row].staged), editable=False)
        if accepted:
            self.groups = (*self.groups[:row], replace(self.groups[row], staged=button_text == options[1]),
                           *self.groups[row + 1:])
            self.refresh()
            self.list.setCurrentRow(row)

    def add(self):
        if len(self.steps) < 2:
            return
        names = [f"{row} · {NAMES[step.kind]} · {step.label}" for row, step in enumerate(self.steps, 1)]
        first, accepted = QInputDialog.getItem(self, self.windowTitle(), "Первый шаг", names[:-1], editable=False)
        if not accepted:
            return
        start = names.index(first)
        last, accepted = QInputDialog.getItem(self, self.windowTitle(), "Последний шаг",
                                               names[start + 1:start + 8], editable=False)
        if not accepted:
            return
        group = ParallelGroup(tuple(step.id for step in self.steps[start:names.index(last) + 1]))
        try:
            self.groups, _ = compile_groups((*self.groups, group), self.steps, self.flow)
        except ValueError as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
        self.refresh()

    def remove(self):
        row = self.list.currentRow()
        if row >= 0:
            self.groups = self.groups[:row] + self.groups[row + 1:]
            self.refresh()

    def apply(self):
        try:
            self.groups, _ = compile_groups(self.groups, self.steps, self.flow)
        except ValueError as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
            return
        self.accept()
