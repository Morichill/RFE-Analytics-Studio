from dataclasses import replace
from uuid import uuid4

from PySide6.QtWidgets import (
    QHBoxLayout, QHeaderView, QTableWidgetItem, QVBoxLayout,
)
from .localized_widgets import (
    QCheckBox, QComboBox, QDialog, QInputDialog, QLineEdit,
    QMessageBox, QPlainTextEdit, QTableWidget,
)

from .connection_dialog import ConnectionDialog
from .model import NAMES
from .power_dialog import StandPowerDialog
from .stands import Role, Route, Stand, StandStore
from .trigger_routes import TriggerPort, TriggerRoute
from .widgets import button, header, label


class StandDialog(QDialog):
    def __init__(self, stands, active, devices, usb, parent=None):
        super().__init__(parent)
        self.stands, self.active = list(stands), active
        self.devices, self.usb = devices, usb
        self.last_index = next(index for index, stand in enumerate(stands) if stand.id == active)
        self.setWindowTitle("Лабораторные стенды")
        self.resize(915, 535)
        layout = QVBoxLayout(self)
        layout.addLayout(header("Лабораторные стенды", "Адреса связи и роли приборов для каждого рабочего места"))
        row = QHBoxLayout()
        self.choice = QComboBox()
        for stand in stands:
            self.choice.addItem(stand.name, stand.id)
        self.choice.setCurrentIndex(self.last_index)
        row.addWidget(self.choice, 1)
        for title, action in (("Новый стенд…", self.add_stand), ("Переименовать…", self.rename),
                              ("Связь…", self.connection), ("Схема…", self.routes), ("Питание…", self.power)):
            control = button(title)
            control.clicked.connect(action)
            row.addWidget(control)
        layout.addLayout(row)
        roles = QHBoxLayout()
        roles.addWidget(label("Карта привязок", "sectionTitle"), 1)
        add = button("Назначить роль")
        add.clicked.connect(lambda: self.insert_role(self.table.rowCount()))
        remove = button("Убрать роль")
        remove.clicked.connect(self.remove_role)
        refresh = button("Проверить привязки")
        refresh.clicked.connect(self.refresh_bindings)
        for control in (add, remove, refresh):
            roles.addWidget(control)
        trigger = button("Маршруты триггера…")
        trigger.clicked.connect(self.trigger_routes)
        roles.addWidget(trigger)
        layout.addLayout(roles)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(("Роль", "Тип", "Экземпляр", "Модель содержит", "Обязательная", "Состояние"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table, 1)
        self.info = label("", "secondary")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        footer = QHBoxLayout()
        footer.addStretch()
        cancel = button("Отмена")
        cancel.clicked.connect(self.reject)
        use = button("Применить стенд", "primary")
        use.clicked.connect(self.apply)
        footer.addWidget(cancel)
        footer.addWidget(use)
        layout.addLayout(footer)
        self.choice.currentIndexChanged.connect(self.switch)
        self.populate(self.stands[self.last_index])

    def populate(self, stand):
        self.table.setRowCount(0)
        for role in stand.roles:
            self.insert_role(self.table.rowCount(), role)
        self.show_setup(stand)
        self.display_bindings(stand)

    def show_setup(self, stand):
        self.info.setText(f"VISA {stand.visa_backend}   ·   Ручных адресов: {len(stand.addresses)}"
                          f"   ·   Маршрутов: {len(stand.routes)}")

    def insert_role(self, row, role=None):
        self.table.insertRow(row)
        name, kind, target, model, required = QLineEdit(), QComboBox(), QComboBox(), QLineEdit(), QCheckBox()
        for key, label_text in NAMES.items():
            if key != "wait":
                kind.addItem(label_text, key)
        target.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        if role:
            name.setText(role.name)
            kind.setCurrentIndex(kind.findData(role.kind))
            model.setText(role.model)
        required.setChecked(role.required if role else True)
        for column, widget in enumerate((name, kind, target, model, required)):
            self.table.setCellWidget(row, column, widget)
        self.fill_targets(target, kind.currentData(), role.target if role else "")
        kind.currentIndexChanged.connect(lambda: self.fill_targets(target, kind.currentData(), ""))
        self.table.setItem(row, 5, QTableWidgetItem("Проверить"))

    def fill_targets(self, target, kind, selected):
        target.clear()
        target.addItem("Автовыбор", "")
        for device in self.devices:
            if device.kind == kind:
                target.addItem(device.label, device.stable_id or device.address)
        for item in self.usb:
            if item.kind == kind and target.findData(item.key) < 0:
                target.addItem(f"USB · {item.model} · {item.serial}", item.key)
        if selected and target.findData(selected) < 0:
            target.addItem(selected, selected)
        target.setCurrentIndex(max(0, target.findData(selected)))

    def current_roles(self):
        roles = []
        for row in range(self.table.rowCount()):
            name, kind, target, model, required = (self.table.cellWidget(row, col) for col in range(5))
            roles.append(Role(name.text(), kind.currentData(), target.currentData(), model.text(), required.isChecked()))
        return tuple(roles)

    def update_current(self):
        stand = replace(self.stands[self.last_index], roles=self.current_roles()).normalized()
        self.stands[self.last_index] = stand
        return stand

    def display_bindings(self, stand):
        bindings = stand.bindings(self.devices)
        for row, role in enumerate(stand.roles):
            device, issue = bindings[role.key]
            state = device.label if device else issue
            item = QTableWidgetItem(state)
            item.setToolTip(state)
            self.table.setItem(row, 5, item)

    def refresh_bindings(self):
        try:
            self.display_bindings(self.update_current())
        except ValueError as error:
            QMessageBox.warning(self, "Карта привязок", str(error))

    def switch(self, index):
        try:
            self.update_current()
        except ValueError as error:
            self.choice.blockSignals(True)
            self.choice.setCurrentIndex(self.last_index)
            self.choice.blockSignals(False)
            QMessageBox.warning(self, "Лабораторные стенды", str(error))
            return
        self.last_index = index
        self.populate(self.stands[index])

    def add_stand(self):
        name, accepted = QInputDialog.getText(self, "Новый стенд", "Имя стенда")
        if accepted:
            try:
                self.update_current()
                stand = Stand(uuid4().hex, name).normalized()
                StandStore.validated([*self.stands, stand], stand.id)
            except ValueError as error:
                QMessageBox.warning(self, "Новый стенд", str(error))
                return
            self.stands.append(stand)
            self.choice.addItem(stand.name, stand.id)
            self.choice.setCurrentIndex(len(self.stands) - 1)

    def rename(self):
        stand = self.stands[self.last_index]
        name, accepted = QInputDialog.getText(self, "Переименовать стенд", "Новое имя", text=stand.name)
        if accepted:
            try:
                renamed = replace(stand, name=name).normalized()
                StandStore.validated([renamed if item.id == stand.id else item for item in self.stands], stand.id)
            except ValueError as error:
                QMessageBox.warning(self, "Имя стенда", str(error))
                return
            self.stands[self.last_index] = renamed
            self.choice.setItemText(self.last_index, renamed.name)

    def connection(self):
        stand = self.stands[self.last_index]
        dialog = ConnectionDialog(stand.addresses, stand.visa_backend, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.stands[self.last_index] = replace(stand, addresses=tuple(dialog.addresses), visa_backend=dialog.backend)
            self.show_setup(self.stands[self.last_index])

    def routes(self):
        draft = replace(self.stands[self.last_index], roles=self.current_roles())
        dialog = QDialog(self)
        dialog.setWindowTitle("Схема соединений")
        dialog.resize(640, 345)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("Строка маршрута: источник:канал → получатель:канал; тип сигнала; да/нет"))
        layout.addWidget(label("Например: генератор:OUT → осциллограф:CH1; запуск; да", "secondary"))
        editor = QPlainTextEdit("\n".join(
            f"{route.source} → {route.destination}; {route.signal}; {'да' if route.required else 'нет'}"
            for route in draft.routes
        ))
        layout.addWidget(editor, 1)
        save = button("Применить схему", "primary")
        layout.addWidget(save)

        def apply_routes():
            try:
                routes = []
                for index, line in enumerate(editor.toPlainText().splitlines(), 1):
                    if not line.strip():
                        continue
                    fields = [cell.strip() for cell in line.replace("->", "→").split(";")]
                    endpoints = [cell.strip() for cell in fields[0].split("→")]
                    if len(fields) != 3 or len(endpoints) != 2 or fields[2].casefold() not in ("да", "нет"):
                        raise ValueError(f"Строка {index}: нужен маршрут, тип сигнала и да/нет")
                    routes.append(Route(*endpoints, fields[1], fields[2].casefold() == "да"))
                stand = replace(draft, routes=tuple(routes)).normalized()
            except ValueError as error:
                QMessageBox.warning(dialog, "Схема соединений", str(error))
                return
            self.stands[self.last_index] = stand
            self.show_setup(stand)
            dialog.accept()

        save.clicked.connect(apply_routes)
        dialog.exec()

    def remove_role(self):
        row = self.table.currentRow()
        if row >= 0:
            self.table.removeRow(row)

    def power(self):
        try:
            stand = self.update_current()
        except ValueError as error:
            QMessageBox.warning(self, "Питание стенда", str(error))
            return
        dialog = StandPowerDialog(stand, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                configured = replace(stand, power_limits=dialog.limits, power_start=dialog.start,
                                     channel_rules=dialog.rules).normalized()
            except ValueError as error:
                QMessageBox.warning(self, "Питание стенда", str(error))
                return
            self.stands[self.last_index] = configured

    def trigger_routes(self):
        try:
            stand = self.update_current()
        except ValueError as error:
            QMessageBox.warning(self, "Маршруты триггера", str(error))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Маршруты аппаратного триггера")
        dialog.resize(780, 455)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("Разъёмы: роль | разъём | out/in | тип сигнала | нижний уровень, В | верхний уровень, В | фронт"))
        ports = QPlainTextEdit("\n".join(f"{port.role} | {port.name} | {port.direction} | {port.signal} | "
                                          f"{port.low:g} | {port.high:g} | {port.edge}" for port in stand.trigger_ports))
        layout.addWidget(ports, 1)
        layout.addWidget(label("Маршруты: роль:выход | роль:вход | rising/falling"))
        routes = QPlainTextEdit("\n".join(f"{route.source} | {route.receiver} | {route.edge}" for route in stand.triggers))
        layout.addWidget(routes, 1)
        save = button("Сохранить маршрут", "primary")
        layout.addWidget(save)

        def prefixed(value):
            return value if value.startswith("role:") else "role:" + value

        def apply_routes():
            try:
                configured_ports = []
                for line in ports.toPlainText().splitlines():
                    if line.strip():
                        role, name, direction, signal, low, high, edge = (part.strip() for part in line.split("|"))
                        configured_ports.append(TriggerPort(prefixed(role.casefold()), name, direction, signal,
                                                            float(low.replace(",", ".")), float(high.replace(",", ".")), edge))
                configured_routes = []
                for line in routes.toPlainText().splitlines():
                    if line.strip():
                        source, destination, edge = (part.strip() for part in line.split("|"))
                        configured_routes.append(TriggerRoute(prefixed(source), prefixed(destination), edge))
                self.stands[self.last_index] = replace(stand, trigger_ports=tuple(configured_ports),
                                                       triggers=tuple(configured_routes)).normalized()
            except ValueError as error:
                QMessageBox.warning(dialog, dialog.windowTitle(), str(error))
                return
            dialog.accept()

        save.clicked.connect(apply_routes)
        dialog.exec()

    def apply(self):
        try:
            chosen = self.update_current()
            self.stands, self.active = StandStore.validated(self.stands, chosen.id)
        except ValueError as error:
            QMessageBox.warning(self, "Лабораторные стенды", str(error))
            return
        self.accept()
