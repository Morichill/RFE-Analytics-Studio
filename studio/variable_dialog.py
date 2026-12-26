from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHeaderView, QHBoxLayout, QTableWidgetItem, QVBoxLayout,
)
from .localized_widgets import (
    QComboBox, QDialog, QMessageBox, QTableWidget,
)

from .variables import TYPES, Variable, normalize_variables
from .widgets import button


class VariableDialog(QDialog):
    def __init__(self, variables, parent=None, *, series=False):
        super().__init__(parent)
        self.title = "Параметры серии" if series else "Параметры проекта"
        self.setWindowTitle(self.title)
        self.resize(690, 340)
        self.variables = variables
        self.series = series
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("Имя", "Тип", "Значение", "Минимум", "Максимум"))
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table)
        actions = QHBoxLayout()
        if not series:
            add = button("Добавить")
            add.clicked.connect(lambda: self.add_row(Variable("", "number", "")))
            actions.addWidget(add)
            remove = button("Удалить строку")
            remove.clicked.connect(self.remove_row)
            actions.addWidget(remove)
        actions.addStretch()
        cancel = button("Отмена")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        save = button("Применить", "primary")
        save.clicked.connect(self.apply)
        actions.addWidget(save)
        layout.addLayout(actions)
        for variable in variables:
            self.add_row(variable)

    def add_row(self, variable):
        row = self.table.rowCount()
        self.table.insertRow(row)
        for column, value in ((0, variable.name), (2, variable.value), (3, variable.minimum), (4, variable.maximum)):
            item = QTableWidgetItem("" if value is None else str(value))
            if self.series and column != 2:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, column, item)
        type_box = QComboBox()
        for key, title in TYPES.items():
            type_box.addItem(title, key)
        type_box.setCurrentIndex(type_box.findData(variable.type))
        type_box.setEnabled(not self.series)
        self.table.setCellWidget(row, 1, type_box)

    def remove_row(self):
        if self.table.currentRow() >= 0:
            self.table.removeRow(self.table.currentRow())

    def apply(self):
        try:
            self.variables = normalize_variables(tuple(
                Variable(self.table.item(row, 0).text().strip(), self.table.cellWidget(row, 1).currentData(),
                         self.table.item(row, 2).text(), self.table.item(row, 3).text().strip() or None,
                         self.table.item(row, 4).text().strip() or None) for row in range(self.table.rowCount())
            ))
        except ValueError as error:
            QMessageBox.warning(self, self.title, str(error))
            return
        self.accept()
