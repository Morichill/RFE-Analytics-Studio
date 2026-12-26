from PySide6.QtWidgets import QHeaderView, QHBoxLayout, QTableWidgetItem, QVBoxLayout

from .channel_profiles import ChannelProfile, model_key, read_profile_json
from .localization import tr
from .localized_widgets import QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QMessageBox, QTabWidget, QTableWidget
from .model import NAMES
from .profile_diagnostics import EXAMPLE_IDENTITIES, describe_profile, simulate_profile
from .resource_lock import ResourceBusy
from .widgets import button


STATUS = {"passed": "Подтверждено", "failed": "Ошибка", "sample": "Образец разобран", "skipped": "Не проверено"}


class ProfileDiagnosticsDialog(QDialog):
    def __init__(self, store, devices, sample, parent):
        super().__init__(parent)
        self.setWindowTitle("Диагностика профилей SCPI")
        self.resize(930, 565)
        self.store, self.sample = store, sample
        self.devices = tuple(device for device in devices if device.transport in {"serial", "visa"}
                             and device.kind not in {"e7", "s100"})
        self.profiles = store.load()
        self.live_device = None
        layout = QVBoxLayout(self)
        fields = QFormLayout()
        self.source = QComboBox()
        self.source.setMinimumContentsLength(38)
        self.identity = QLineEdit()
        fields.addRow("Прибор или пример", self.source)
        fields.addRow("Идентификатор для симулятора", self.identity)
        layout.addLayout(fields)
        self.profile = QLabel()
        self.profile.setWordWrap(True)
        layout.addWidget(self.profile)
        self.tabs = QTabWidget()
        self.channels = self.table(("Канал", "Имя", "Единица", "Описание"), 3)
        self.checks = self.table(("Канал", "Запрос", "Ответ", "Статус"), 2)
        self.tabs.addTab(self.channels, "Каналы")
        self.tabs.addTab(self.checks, "Проверка запросов")
        layout.addWidget(self.tabs, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        import_button = button("Импорт описания каналов…")
        import_button.clicked.connect(self.import_description)
        actions.addWidget(import_button)
        actions.addStretch()
        self.live = button("Сверить *IDN? подключённого прибора")
        self.live.setToolTip("Прибору отправляется только запрос идентификатора")
        self.live.clicked.connect(self.request_live_identity)
        actions.addWidget(self.live)
        self.simulate = button("Проверить на симуляторе", "primary")
        self.simulate.clicked.connect(self.run_simulation)
        actions.addWidget(self.simulate)
        close = button("Закрыть")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.source.currentIndexChanged.connect(self.choose_source)
        self.identity.textChanged.connect(self.refresh)
        self.populate_sources()

    @staticmethod
    def table(headers, stretch):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setColumnWidth(0, 80)
        table.setColumnWidth(1, 200)
        table.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
        return table

    @staticmethod
    def fill(table, rows):
        table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            for column, value in enumerate(row):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                table.setItem(index, column, item)

    def populate_sources(self, selected=None):
        self.source.blockSignals(True)
        self.source.clear()
        if self.devices:
            for device in self.devices:
                self.source.addItem(f"{device.label}", (device.identity, device))
        examples = dict.fromkeys((*EXAMPLE_IDENTITIES, *(item.identity for item in self.profiles.values())))
        for identity in examples:
            vendor, model = model_key(identity)
            self.source.addItem(f"{tr('Симулятор')} · {vendor} {model}", (identity, None))
        self.source.setCurrentIndex(next((index for index in range(self.source.count())
                                         if self.source.itemData(index) == (selected, None)), 0))
        self.source.blockSignals(False)
        self.choose_source()

    def choose_source(self):
        identity, _ = self.source.currentData()
        self.identity.setText(identity)
        self.refresh()

    def refresh(self):
        self.status.clear()
        self.checks.setRowCount(0)
        identity = self.identity.text().strip()
        _, device = self.source.currentData()
        self.live.setEnabled(device is not None and device.identity == identity)
        self.simulate.setEnabled(False)
        try:
            profile = describe_profile(identity)
            description = self.profiles.get(model_key(identity))
        except ValueError as error:
            self.profile.setText(tr(str(error)))
            self.channels.setRowCount(0)
            return
        title = f"{profile.model} · {tr(NAMES[profile.kind])} · {profile.dialect}"
        if profile.kind != "scpi":
            title += f" · {tr('Каналов по профилю: {0}').format(profile.channels)}"
        self.profile.setText(title)
        named = {channel.number: channel for channel in description.channels} if description else {}
        numbers = set(range(1, profile.channels + 1)) if profile.kind != "scpi" else set()
        self.fill(self.channels, [(str(n), named[n].name, named[n].unit, named[n].description) if n in named else
                                  (str(n), f"CH{n}", "", "") for n in sorted(numbers | named.keys())])
        self.simulate.setEnabled(True)

    def import_description(self):
        path, _ = QFileDialog.getOpenFileName(self, "Импорт описания каналов", "", "JSON (*.json)")
        if not path:
            return
        try:
            profile = ChannelProfile.from_record(read_profile_json(path))
            profiles = self.store.load()
            former = profiles.get(model_key(profile.identity))
            if former is not None and former != profile and QMessageBox.question(
                    self, self.windowTitle(), "Заменить описание каналов этой модели?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No
            ) != QMessageBox.StandardButton.Yes:
                return
            self.store.save(profile, expected=former)
            self.profiles = self.store.load()
            self.populate_sources(profile.identity)
            self.tabs.setCurrentWidget(self.channels)
            self.status.setText(tr("Импортировано каналов: {0}").format(len(profile.channels)))
        except (OSError, ValueError, ResourceBusy) as error:
            QMessageBox.warning(self, self.windowTitle(), tr(str(error)))

    def run_simulation(self):
        identity = self.identity.text().strip()
        self.checks.setRowCount(0)
        try:
            checks = simulate_profile(identity, self.profiles.get(model_key(identity)), sample=self.sample)
        except (ValueError, KeyError) as error:
            self.status.setText(tr(str(error)))
            return
        self.fill(self.checks, [(str(check.channel) if check.channel is not None else "—",
                                 tr(check.command), tr(check.reply), tr(STATUS[check.status])) for check in checks])
        self.tabs.setCurrentWidget(self.checks)
        self.status.setText(tr("Проверки на симуляторе: {0} · ошибок: {1}").format(
            len(checks), sum(check.status == "failed" for check in checks)))

    def request_live_identity(self):
        _, device = self.source.currentData()
        if self.live.isEnabled() and device is not None:
            self.live_device = device
            self.accept()
