from itertools import islice

from PySide6.QtWidgets import (
    QHBoxLayout, QListWidget, QVBoxLayout,
)
from .localized_widgets import (
    QCheckBox, QComboBox, QDialog, QFormLayout, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QSpinBox,
)

from .model import ACTIONS, NAMES
from .sweeps import Axis, SweepPlan
from .widgets import button


class AxisDialog(QDialog):
    def __init__(self, targets, axis=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Ось развёртки")
        self.targets = targets
        self.axis = None
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.target = QComboBox()
        for key, (caption, _) in targets.items():
            self.target.addItem(caption, key)
        self.mode = QComboBox()
        for key, caption in (("linear", "Линейная"), ("log", "Логарифмическая"), ("list", "Список значений")):
            self.mode.addItem(caption, key)
        self.group = QLineEdit(axis.group if axis else "")
        self.group.setPlaceholderText("Одинаковое имя связывает оси по строкам")
        self.first = QLineEdit(str(axis.first) if axis else "")
        self.last = QLineEdit(str(axis.last) if axis else "")
        self.count = QSpinBox()
        self.count.setRange(2, 10000)
        self.count.setValue(axis.count if axis else 5)
        self.rounding = QComboBox()
        for key, caption in (("nearest", "До ближайшего"), ("floor", "Вниз"), ("ceil", "Вверх")):
            self.rounding.addItem(caption, key)
        self.values = QPlainTextEdit("\n".join(map(str, axis.values)) if axis else "")
        self.values.setPlaceholderText("Одно значение в строке")
        for caption, editor in (("Поле шага", self.target), ("Ряд", self.mode), ("Связанная группа", self.group),
                                ("Начало", self.first), ("Конец", self.last), ("Точек", self.count),
                                ("Округление целых", self.rounding), ("Значения", self.values)):
            form.addRow(caption, editor)
        layout.addLayout(form)
        save = button("Применить", "primary")
        save.clicked.connect(self.apply)
        layout.addWidget(save)
        self.mode.currentIndexChanged.connect(self.update_fields)
        if axis:
            index = next((index for index, key in enumerate(targets) if key == (axis.step_id, axis.parameter)), 0)
            self.target.setCurrentIndex(index)
            self.mode.setCurrentIndex(self.mode.findData(axis.scale))
            self.rounding.setCurrentIndex(self.rounding.findData(axis.rounding))
        self.update_fields()

    def update_fields(self):
        custom = self.mode.currentData() == "list"
        for editor in (self.first, self.last, self.count, self.rounding):
            editor.setEnabled(not custom)
        self.values.setEnabled(custom)

    def apply(self):
        try:
            key = self.target.currentData()
            axis = Axis(*key, self.group.text(), self.mode.currentData(), self.first.text(), self.last.text(),
                        self.count.value(), self.rounding.currentData(),
                        tuple(line.strip() for line in self.values.toPlainText().splitlines() if line.strip()))
            self.axis, _ = axis.compile(self.targets[key][1])
        except ValueError as error:
            QMessageBox.warning(self, "Ось развёртки", str(error))
            return
        self.accept()


class SweepDialog(QDialog):
    def __init__(self, steps, plan=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Многофакторная развёртка")
        self.resize(690, 590)
        self.steps = steps
        self.plan = plan
        self.axes = list(plan.axes if plan else ())
        self.targets = {(step.id, parameter.key): (f"{row} · {NAMES[step.kind]} · {parameter.label}", parameter)
                        for row, step in enumerate(steps, 1) if step.id and step.enabled
                        for parameter in ACTIONS[step.kind][step.action].parameters if parameter.limits is not None}
        layout = QVBoxLayout(self)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _item: self.edit_axis())
        layout.addWidget(self.list)
        axis_actions = QHBoxLayout()
        for text, callback in (("Добавить ось…", lambda: self.edit_axis(new=True)),
                               ("Изменить…", self.edit_axis), ("Удалить", self.remove_axis),
                               ("↑", lambda: self.move_axis(-1)), ("↓", lambda: self.move_axis(1))):
            control = button(text)
            control.clicked.connect(callback)
            axis_actions.addWidget(control)
        layout.addLayout(axis_actions)
        self.return_pass = QCheckBox("Обратный ход")
        self.repeat_turn = QCheckBox("Повторить точку разворота")
        self.return_pass.setChecked(plan.return_pass if plan else False)
        self.repeat_turn.setChecked(plan.repeat_turn if plan else False)
        self.repeat_turn.setEnabled(self.return_pass.isChecked())
        self.return_pass.toggled.connect(self.repeat_turn.setEnabled)
        form = QFormLayout()
        form.addRow(self.return_pass, self.repeat_turn)
        self.seed = QLineEdit("" if plan is None or plan.seed is None else str(plan.seed))
        self.seed.setPlaceholderText("Пусто для заданного порядка")
        form.addRow("Seed перестановки", self.seed)
        self.shuffle = QComboBox()
        self.shuffle.addItem("Все точки", "all")
        self.shuffle.addItem("В пределах внутренней оси", "inner")
        if plan:
            self.shuffle.setCurrentIndex(self.shuffle.findData(plan.shuffle))
        form.addRow("Перестановка", self.shuffle)
        layout.addLayout(form)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        layout.addWidget(self.preview, 2)
        actions = QHBoxLayout()
        for text, callback in (("Обновить предпросмотр", self.update_preview), ("Удалить развёртку", self.clear_plan),
                               ("Отмена", self.reject), ("Применить", self.apply)):
            control = button(text)
            control.clicked.connect(callback)
            actions.addWidget(control)
        layout.addLayout(actions)
        self.refresh()

    def refresh(self, selected=0):
        self.list.clear()
        for axis in self.axes:
            name, _ = self.targets.get((axis.step_id, axis.parameter), (f"Отсутствующее поле · {axis.parameter}", None))
            count = len(axis.values) if axis.scale == "list" else axis.count
            group = f" · группа {axis.group}" if axis.group else ""
            self.list.addItem(f"{name} · {count} точек{group}")
        if self.axes:
            self.list.setCurrentRow(min(selected, len(self.axes) - 1))
        self.update_preview()

    def edit_axis(self, *, new=False):
        row = self.list.currentRow()
        if not self.targets or (not new and row < 0):
            return
        dialog = AxisDialog(self.targets, None if new else self.axes[row], self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if new:
                row = len(self.axes)
                self.axes.append(dialog.axis)
            else:
                self.axes[row] = dialog.axis
            self.refresh(row)

    def remove_axis(self):
        row = self.list.currentRow()
        if row >= 0:
            del self.axes[row]
            self.refresh(row)

    def move_axis(self, direction):
        row = self.list.currentRow()
        target = row + direction
        if row >= 0 and 0 <= target < len(self.axes):
            self.axes.insert(target, self.axes.pop(row))
            self.refresh(target)

    def current(self):
        raw = self.seed.text().strip()
        try:
            seed = int(raw) if raw else None
        except ValueError as error:
            raise ValueError("Seed должен быть целым числом") from error
        return SweepPlan(tuple(self.axes), self.return_pass.isChecked(), self.repeat_turn.isChecked(),
                         seed, self.shuffle.currentData()).compile(self.steps)

    def update_preview(self):
        self.preview.clear()
        try:
            compiled = self.current()
        except ValueError as error:
            self.summary.setText(str(error))
            return
        self.summary.setText(f"Циклов: {compiled.total} · первые {min(100, compiled.total)} точек")
        lines = []
        for cycle, point in enumerate(islice(compiled.points(), 100), 1):
            values = " · ".join(f"{key} = {value:g}" for key, value in point["values"].items())
            lines.append(f"{cycle} · {point['direction']} · исходная точка {point['original_index']} · {values}")
        self.preview.setPlainText("\n".join(lines))

    def apply(self):
        try:
            self.plan = self.current().plan
        except ValueError as error:
            QMessageBox.warning(self, "Развёртка", str(error))
            return
        self.accept()

    def clear_plan(self):
        self.plan = None
        self.accept()
