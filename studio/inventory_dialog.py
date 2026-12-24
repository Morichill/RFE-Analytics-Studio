from PySide6.QtCore import QDate, Signal
from PySide6.QtWidgets import (
    QApplication, QDateEdit, QHBoxLayout, QHeaderView, QTableWidgetItem,
    QVBoxLayout,
)
from .localized_widgets import (
    QCheckBox, QDialog, QFileDialog, QInputDialog, QMessageBox,
    QPlainTextEdit, QTableWidget,
)

from .widgets import button, header, label


class InventoryDialog(QDialog):
    profile_requested = Signal(str, object)
    probe_requested = Signal(str)
    history_requested = Signal(str)

    def __init__(self, report, parent=None):
        super().__init__(parent)
        self.report = report
        self.setWindowTitle("USB-диагностика")
        self.resize(930, 530)
        layout = QVBoxLayout(self)
        layout.addLayout(header("USB-диагностика", f"Снимок Windows · {report.captured_at}"))
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("Устройство", "Ожидаемая модель", "Номер USB", "Источник", "Состояние"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText("Выберите устройство для просмотра сведений Windows")
        layout.addWidget(self.details, 2)
        actions = QHBoxLayout()
        self.rename = button("Имя на стенде")
        self.rename.clicked.connect(self.rename_device)
        self.confirm = button("Модель по шильдику")
        self.confirm.clicked.connect(self.confirm_model)
        self.probe = button("Перепроверить строку")
        self.probe.clicked.connect(self.probe_device)
        self.history = button("История")
        self.history.clicked.connect(self.show_history)
        for action in (self.rename, self.confirm, self.probe, self.history):
            actions.addWidget(action)
        actions.addStretch()
        self.copy = button("Копировать запись")
        self.copy.clicked.connect(lambda: QApplication.clipboard().setText(self.details.toPlainText()))
        self.copy.setEnabled(False)
        save = button("Сохранить JSON", "primary")
        save.clicked.connect(self.save)
        done = button("Закрыть")
        done.clicked.connect(self.accept)
        for action in (self.copy, save, done):
            actions.addWidget(action)
        layout.addLayout(actions)
        self.table.currentCellChanged.connect(self.update_details)
        self.set_report(report)

    def set_report(self, report):
        selected = self.selected_device()
        self.report = report
        self.table.blockSignals(True)
        self.table.setRowCount(len(report.usb))
        chosen = 0
        for index, device in enumerate(report.usb):
            source = {"model": "Описание USB", "family": "Семейство USB", "protocol": "Ответ прибора"}[device.confidence]
            if device.confidence == "family" and device.operator_model:
                source = "Шильдик · оператор"
            title = f"{device.alias} · {device.model}" if device.alias else device.model
            for column, value in enumerate((title, device.expected_model, device.serial, source, device.status)):
                entry = QTableWidgetItem(value)
                entry.setToolTip(value)
                self.table.setItem(index, column, entry)
            if selected and selected.key == device.key:
                chosen = index
        if report.usb:
            self.table.selectRow(chosen)
        self.table.blockSignals(False)
        self.update_details(chosen if report.usb else -1)
        self.set_busy(False)

    def selected_device(self):
        row = self.table.currentRow()
        return self.report.usb[row] if 0 <= row < len(self.report.usb) else None

    def set_busy(self, busy):
        chosen = self.selected_device()
        unique = chosen and sum(device.key == chosen.key for device in self.report.usb) == 1
        for action in (self.rename, self.confirm, self.probe, self.history):
            action.setEnabled(bool(unique) and not busy)
        self.table.setEnabled(not busy)
        self.probe.setText("Опрос…" if busy else "Перепроверить строку")

    def update_details(self, row, *_):
        self.copy.setEnabled(row >= 0)
        if row < 0:
            self.details.setPlainText("\n".join(self.report.notes))
            return
        device = self.report.usb[row]
        fields = (
            device.model, device.status, device.evidence,
            f"Модель по шильдику  {device.operator_model} · {device.operator_basis}" if device.operator_model else "",
            "Модель по шильдику противоречит данным прибора. Активный драйвер выбирается по ответу прибора."
            if device.model_conflict else "",
            f"Идентификатор Windows  {device.instance_id}",
            f"Серийный номер USB  {device.serial or 'не опубликован'}",
            f"Драйвер  {device.driver_inf or 'не указан'}",
            f"Служба  {device.service or 'не указана'}",
            f"Рабочий адрес  {device.endpoint or 'нет подтверждённого адреса'}",
            f"Дочерний порт Windows  {device.associated_com}" if device.associated_com else "",
            f"Путь подключения  {'; '.join(device.location) or 'не указан'}",
            device.hint if device.state != "ready" else "",
        )
        self.details.setPlainText("\n".join(field for field in fields if field))
        self.set_busy(False)

    def rename_device(self):
        device = self.selected_device()
        if device:
            alias, accepted = QInputDialog.getText(self, "Имя на стенде", "Оставьте поле пустым, чтобы убрать имя",
                                                   text=device.alias)
            if accepted:
                self.profile_requested.emit(device.key, {"alias": alias})

    def confirm_model(self):
        device = self.selected_device()
        if not device:
            return
        model, accepted = QInputDialog.getText(self, "Модель по шильдику", "Модель с корпуса прибора",
                                               text=device.operator_model or device.expected_model)
        if accepted:
            if not model.strip():
                self.profile_requested.emit(device.key, {"model": "", "basis": ""})
                return
            basis, confirmed = QInputDialog.getText(self, "Основание подтверждения", "Где указана эта модель",
                                                    text=device.operator_basis or "Шильдик прибора")
            if confirmed:
                self.profile_requested.emit(device.key, {"model": model, "basis": basis})

    def probe_device(self):
        device = self.selected_device()
        if device:
            self.probe_requested.emit(device.key)

    def show_history(self):
        device = self.selected_device()
        if device:
            self.history_requested.emit(device.key)

    def save(self):
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить USB-диагностику", "connections.json", "JSON (*.json)")
        if path:
            try:
                self.report.save(path)
            except OSError as error:
                QMessageBox.warning(self, "USB-диагностика", str(error))


class DeviceHistoryDialog(QDialog):
    def __init__(self, profiles, key, parent=None):
        super().__init__(parent)
        self.profiles, self.key = profiles, key
        self.setWindowTitle("История приборов")
        self.resize(800, 420)
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.since = QDateEdit(QDate(2000, 1, 1))
        self.until = QDateEdit(QDate.currentDate())
        self.all_devices = QCheckBox("Все приборы")
        for title, control in (("С", self.since), ("По", self.until)):
            controls.addWidget(label(title))
            control.setCalendarPopup(True)
            controls.addWidget(control)
            control.dateChanged.connect(self.refresh)
        self.all_devices.toggled.connect(self.refresh)
        controls.addWidget(self.all_devices)
        controls.addStretch()
        export = button("Экспорт CSV")
        export.clicked.connect(self.export)
        controls.addWidget(export)
        layout.addLayout(controls)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(("Время", "ID экземпляра", "Событие", "Подробности"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table)
        self.refresh()

    def filters(self):
        return (None if self.all_devices.isChecked() else self.key,
                self.since.date().toString("yyyy-MM-dd"), self.until.date().toString("yyyy-MM-dd"))

    def refresh(self):
        rows = self.profiles.history(*self.filters())
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            for column, value in enumerate(row):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(index, column, item)

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт истории", "device-history.csv", "CSV (*.csv)")
        if path:
            try:
                self.profiles.export_history(path, *self.filters())
            except OSError as error:
                QMessageBox.warning(self, "Экспорт истории", str(error))
