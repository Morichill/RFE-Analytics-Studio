from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QTableWidgetItem, QVBoxLayout,
)
from .localized_widgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QLabel,
    QLineEdit, QMessageBox, QPushButton, QSpinBox, QTableWidget,
)


class CatalogDialog(QDialog):
    open_requested = Signal(object)
    rebuild_requested = Signal()

    def __init__(self, catalog, parent):
        super().__init__(parent)
        self.setWindowTitle("Каталог прогонов")
        self.resize(820, 480)
        self.catalog = catalog
        layout = QVBoxLayout(self)
        filters = QHBoxLayout()
        self.search = QLineEdit(getattr(parent, "catalog_search", ""))
        self.search.setPlaceholderText("Название, прибор, образец или заметки")
        self.collection = QLineEdit()
        self.collection.setPlaceholderText("Метка коллекции")
        self.favorite = QCheckBox("Избранное")
        for control in (self.search, self.collection, self.favorite):
            filters.addWidget(control)
        layout.addLayout(filters)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("Прогон", "Образец", "Исход", "Метки", "Папка"))
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.itemDoubleClicked.connect(lambda _item: self.open_run())
        layout.addWidget(self.table)
        self.status = QLabel()
        layout.addWidget(self.status)
        row = QHBoxLayout()
        for text, action in (("Открыть прогон", self.open_run), ("Группировать результаты…", self.tag),
                             ("Экспорт коллекции…", self.export), ("Пересобрать каталог", self.rebuild_requested.emit)):
            button = QPushButton(text)
            button.clicked.connect(action)
            row.addWidget(button)
        layout.addLayout(row)
        self.search.textChanged.connect(self.refresh)
        self.collection.textChanged.connect(self.refresh)
        self.favorite.toggled.connect(self.refresh)
        self.refresh()

    def refresh(self):
        self.parent().catalog_search = self.search.text()
        self.rows = self.catalog.query(self.search.text(), self.collection.text(), self.favorite.isChecked())
        self.table.setRowCount(len(self.rows))
        for index, row in enumerate(self.rows):
            status = "Папка отсутствует" if row.missing else "Ошибка данных" if row.error else row.status
            for column, value in enumerate((("★ " if row.favorite else "") + row.title, row.sample, status, row.tags, row.path)):
                item = QTableWidgetItem(value)
                item.setToolTip(row.error or row.instruments or value)
                self.table.setItem(index, column, item)
        self.status.setText(f"Прогонов в выборке: {len(self.rows)}")

    def selected(self):
        row = self.table.currentRow()
        return self.rows[row] if row >= 0 else None

    def open_run(self):
        row = self.selected()
        if row and not row.missing:
            self.open_requested.emit(self.catalog.root / row.path)
            self.accept()

    def tag(self):
        row = self.selected()
        if not row:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Группировать результаты")
        layout = QVBoxLayout(dialog)
        tags = QLineEdit(row.tags)
        tags.setPlaceholderText("Метки через запятую")
        favorite = QCheckBox("В избранное")
        favorite.setChecked(bool(row.favorite))
        layout.addWidget(tags)
        layout.addWidget(favorite)
        button = QPushButton("Сохранить")
        button.clicked.connect(dialog.accept)
        layout.addWidget(button)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.catalog.tag(row.path, tags.text(), favorite.isChecked())
            self.refresh()

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт коллекции", "collection.json", "JSON (*.json)")
        if path:
            self.catalog.export(path, self.rows)


class BigTableDialog(QDialog):
    def __init__(self, indexed, series, cycle, parent):
        super().__init__(parent)
        self.setWindowTitle("Все строки ряда")
        self.indexed, self.series, self.cycle = indexed, series, cycle
        self.resize(850, 480)
        self.limit = 250
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.order = QComboBox()
        self.order.addItems(("В порядке записи", "По возрастанию значения", "По убыванию значения"))
        controls.addWidget(self.order)
        self.page = QSpinBox()
        self.page.setMinimum(1)
        controls.addWidget(self.page)
        self.details = QLabel()
        controls.addWidget(self.details)
        export = QPushButton("Экспорт выбранного ряда…")
        export.clicked.connect(self.export)
        controls.addWidget(export)
        layout.addLayout(controls)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("Время", "Цикл", "Измерение", series.axis_x, series.axis_y))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table)
        self.page.valueChanged.connect(self.refresh)
        self.order.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        count, rows = self.indexed.page(self.series, self.cycle, (self.page.value() - 1) * self.limit,
                                        self.limit, self.order.currentIndex())
        self.page.setMaximum(max(1, (count + self.limit - 1) // self.limit))
        self.details.setText(f"Строк: {count:,}")
        self.table.setRowCount(len(rows))
        for row, values in enumerate(rows):
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(str(value)))

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт ряда", "series.csv", "CSV (*.csv)")
        if path:
            try:
                self.indexed.export(path, self.series, self.cycle, self.order.currentIndex())
            except OSError as error:
                QMessageBox.warning(self, self.windowTitle(), str(error))
