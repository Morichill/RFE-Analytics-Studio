from PySide6.QtWidgets import (
    QHBoxLayout, QListWidget, QVBoxLayout, QWidget,
)
from .localized_widgets import (
    QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QLabel,
    QLineEdit, QMessageBox, QSpinBox, QTabWidget,
)

from .flow import COMPARISONS, FlowBlock, Monitor, Retry, Threshold, compile_flow
from .model import NAMES
from .widgets import button


class ThresholdFields(QWidget):
    def __init__(self, value=None, parent=None):
        super().__init__(parent)
        layout = QFormLayout(self)
        self.form = layout
        self.parameter = QLineEdit(value.parameter if value else "")
        self.operator = QComboBox()
        self.operator.addItems(COMPARISONS)
        if value:
            self.operator.setCurrentText(value.comparison)
        self.value = QLineEdit(str(value.value) if value else "")
        self.unit = QLineEdit(value.unit if value else "")
        for caption, widget in (("Имя показания", self.parameter), ("Сравнение", self.operator),
                                ("Порог", self.value), ("Единица из результата", self.unit)):
            layout.addRow(caption, widget)

    def condition(self):
        return Threshold(self.parameter.text(), self.operator.sourceText(),
                         float(self.value.text().replace(",", ".")), self.unit.text()).normalized()


class BlockControlDialog(QDialog):
    def __init__(self, steps, conditional, block=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Условие" if conditional else "Вложенное повторение")
        self.block = None
        self.conditional = conditional
        layout = QVBoxLayout(self)
        fields = QFormLayout()
        self.first, self.last, self.otherwise, self.source = (QComboBox() for _ in range(4))
        self.otherwise.addItem("Без ветви «ложь»", "")
        for number, step in enumerate(steps, 1):
            title = f"{number} · {NAMES[step.kind]} · {step.label}"
            for selection in (self.first, self.last, self.otherwise):
                selection.addItem(title, step.id)
            if step.kind != "wait":
                self.source.addItem(title, step.id)
        fields.addRow("Первый шаг", self.first)
        fields.addRow("Последний шаг", self.last)
        self.count = QSpinBox()
        self.count.setRange(1, 1000)
        self.count.setValue(block.count if block else 2)
        self.threshold = ThresholdFields(block.condition if block else None)
        if conditional:
            fields.addRow("Источник перед блоком", self.source)
            fields.addRow("Первый шаг ветви «ложь»", self.otherwise)
        else:
            fields.addRow("Повторов", self.count)
        layout.addLayout(fields)
        if conditional:
            layout.addWidget(self.threshold)
        if block:
            for selector, identity in ((self.first, block.first), (self.last, block.last),
                                       (self.source, block.source), (self.otherwise, block.otherwise)):
                selector.setCurrentIndex(max(0, selector.findData(identity)))
        save = button("Применить", "primary")
        save.clicked.connect(self.apply)
        layout.addWidget(save)

    def apply(self):
        try:
            condition = self.threshold.condition() if self.conditional else None
            source = self.source.currentData() if self.conditional else ""
            if self.conditional and not source:
                raise ValueError("Выберите источник перед условным блоком")
            self.block = FlowBlock(self.first.currentData(), self.last.currentData(),
                                   1 if self.conditional else self.count.value(), source, condition,
                                   self.otherwise.currentData() if self.conditional else "")
        except ValueError as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
            return
        self.accept()


class FlowDialog(QDialog):
    def __init__(self, steps, blocks, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Управление выполнением")
        self.resize(540, 340)
        self.steps = steps
        self.blocks = tuple(blocks)
        layout = QVBoxLayout(self)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _item: self.edit())
        layout.addWidget(self.list)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        actions = QHBoxLayout()
        for text, callback in (
            ("Добавить условие…", lambda: self.edit(True)), ("Завернуть блок в цикл…", lambda: self.edit(False)),
            ("Изменить…", self.edit), ("Удалить", self.remove), ("Применить", self.apply),
        ):
            control = button(text)
            control.clicked.connect(callback if callback != self.edit else lambda: self.edit())
            actions.addWidget(control)
        layout.addLayout(actions)
        self.refresh()

    def refresh(self):
        self.list.clear()
        rows = {step.id: str(row) for row, step in enumerate(self.steps, 1)}
        for block in self.blocks:
            span = f"{rows.get(block.first, '?')}…{rows.get(block.last, '?')}"
            if block.condition:
                condition = block.condition
                description = f"Условие · {condition.parameter} {condition.comparison} {condition.value:g} {condition.unit}"
            else:
                description = f"Повторы · ×{block.count}"
            self.list.addItem(f"Шаги {span} · {description}")
        try:
            _, _, size = compile_flow(self.blocks, self.steps, 1)
            self.summary.setText(f"До {size} действий в цикле")
        except ValueError as error:
            self.summary.setText(str(error))

    def edit(self, conditional=None):
        if not self.steps:
            return
        row = self.list.currentRow() if conditional is None else -1
        if conditional is None and row < 0:
            return
        old = self.blocks[row] if row >= 0 else None
        dialog = BlockControlDialog(self.steps, bool(old.condition) if old else conditional, old, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            entries = list(self.blocks)
            if row < 0:
                entries.append(dialog.block)
            else:
                entries[row] = dialog.block
            self.blocks = tuple(entries)
            self.refresh()

    def remove(self):
        row = self.list.currentRow()
        if row >= 0:
            self.blocks = self.blocks[:row] + self.blocks[row + 1:]
            self.refresh()

    def apply(self):
        try:
            self.blocks, _, _ = compile_flow(self.blocks, self.steps, 1)
        except ValueError as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
            return
        self.accept()


class ReactionDialog(QDialog):
    def __init__(self, monitor, retry, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Реакция шага")
        self.monitor, self.retry = monitor, retry
        layout = QVBoxLayout(self)
        pages = QTabWidget()
        monitor_page = QWidget()
        monitor_layout = QVBoxLayout(monitor_page)
        self.wait_mode = QComboBox()
        for caption, mode in (("Одиночное чтение", ""), ("Ждать порога", "threshold"), ("Ждать стабилизации", "stable")):
            self.wait_mode.addItem(caption, mode)
        self.wait_mode.setCurrentIndex(self.wait_mode.findData(monitor.mode if monitor else ""))
        monitor_layout.addWidget(self.wait_mode)
        self.threshold = ThresholdFields(monitor.condition if monitor else None)
        monitor_layout.addWidget(self.threshold)
        durations = QFormLayout()
        self.interval, self.timeout = QDoubleSpinBox(), QDoubleSpinBox()
        for editor, value in ((self.interval, monitor.interval if monitor else 0.3),
                              (self.timeout, monitor.timeout if monitor else 15)):
            editor.setRange(0.05, 3600)
            editor.setValue(value)
            editor.setSuffix(" с")
        self.confirmations = QSpinBox()
        self.confirmations.setRange(1, 100)
        self.confirmations.setValue(monitor.confirmations if monitor else 1)
        durations.addRow("Интервал", self.interval)
        durations.addRow("Тайм-аут", self.timeout)
        durations.addRow("Совпадений подряд", self.confirmations)
        self.durations = durations
        monitor_layout.addLayout(durations)
        pages.addTab(monitor_page, "Ожидание условия")
        retry_page = QWidget()
        retry_layout = QFormLayout(retry_page)
        self.attempts = QSpinBox()
        self.attempts.setRange(1, 10)
        self.attempts.setValue(retry.attempts if retry else 1)
        self.delay = QDoubleSpinBox()
        self.delay.setRange(0, 60)
        self.delay.setValue(retry.delay if retry else 0.2)
        self.delay.setSuffix(" с")
        self.error = QComboBox()
        self.error.addItem("Тайм-аут", "timeout")
        self.error.addItem("Тайм-аут и ошибки ввода-вывода", "io")
        if retry:
            self.error.setCurrentIndex(self.error.findData(retry.error))
        retry_layout.addRow("Попыток всего", self.attempts)
        retry_layout.addRow("Пауза перед повтором", self.delay)
        retry_layout.addRow("Класс ошибки", self.error)
        pages.addTab(retry_page, "Повтор при ошибке")
        layout.addWidget(pages)
        save = button("Применить", "primary")
        save.clicked.connect(self.apply)
        layout.addWidget(save)
        self.wait_mode.currentIndexChanged.connect(self.update_wait)
        self.update_wait()

    def update_wait(self):
        from .localization import tr

        mode = self.wait_mode.currentData()
        stable = mode == "stable"
        self.threshold.setVisible(bool(mode))
        self.threshold.form.setRowVisible(self.threshold.operator, not stable)
        self.threshold.form.labelForField(self.threshold.value).setText(tr("Допустимый разброс" if stable else "Порог"))
        self.durations.labelForField(self.confirmations).setText(tr("Отсчётов подряд" if stable else "Совпадений подряд"))
        self.confirmations.setMinimum(2 if stable else 1)
        for editor in (self.interval, self.timeout, self.confirmations):
            editor.setEnabled(bool(mode))

    def apply(self):
        try:
            mode = self.wait_mode.currentData()
            self.monitor = Monitor(self.threshold.condition(), self.interval.value(), self.timeout.value(),
                                   self.confirmations.value(), mode).normalized() if mode else None
            self.retry = Retry(self.attempts.value(), self.delay.value(), self.error.currentData()).normalized() if self.attempts.value() > 1 else None
        except ValueError as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
            return
        self.accept()
