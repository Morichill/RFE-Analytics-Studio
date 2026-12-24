from PySide6.QtWidgets import (
    QHeaderView, QHBoxLayout, QTableWidgetItem, QVBoxLayout,
)
from .localized_widgets import (
    QComboBox, QDialog, QMessageBox, QTableWidget,
)

from .variables import TYPES, Variable, normalize_variables
from .widgets import button


class VariableDialog(QDialog):
    def __init__(self, variables, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Параметры проекта")
        self.resize(540, 340)
        self.variables = variables
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(("Имя", "Тип", "Значение"))
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table)
        actions = QHBoxLayout()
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
        self.table.setItem(row, 0, QTableWidgetItem(variable.name))
        type_box = QComboBox()
        for key, title in TYPES.items():
            type_box.addItem(title, key)
        type_box.setCurrentIndex(type_box.findData(variable.type))
        self.table.setCellWidget(row, 1, type_box)
        self.table.setItem(row, 2, QTableWidgetItem(str(variable.value)))

    def remove_row(self):
        if self.table.currentRow() >= 0:
            self.table.removeRow(self.table.currentRow())

    def apply(self):
        try:
            self.variables = normalize_variables(tuple(
                Variable(self.table.item(row, 0).text().strip(), self.table.cellWidget(row, 1).currentData(),
                         self.table.item(row, 2).text()) for row in range(self.table.rowCount())
            ))
        except ValueError as error:
            QMessageBox.warning(self, "Параметры проекта", str(error))
            return
        self.accept()
