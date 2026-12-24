import csv

from PySide6.QtWidgets import (
    QHBoxLayout, QVBoxLayout,
)
from .localized_widgets import (
    QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QLineEdit, QMessageBox, QPlainTextEdit, QSpinBox,
)

from .planning import RunMetadata, load_cycle_table
from .flow_dialog import FlowDialog
from .metrology_dialog import MetrologyDialog
from .datasets import RECORD_MODES
from .parallel_dialog import ParallelDialog
from .services import ServiceSettings
from .sweep_dialog import SweepDialog
from .sync_dialog import SyncDialog
from .synchronization import SyncSettings
from .telemetry import TelemetrySettings
from .localization import tr
from .widgets import button, header, label


class PlanOptions(QDialog):
    def __init__(self, metadata, cycle_table, parent=None, *, sweep_plan=None, steps=(), flow=(),
                 disk_reserve_mib=64, telemetry=TelemetrySettings(), services=ServiceSettings(), parallel=(),
                 sync=SyncSettings(), calibrations=(), uncertainty=None, storage_mode="both"):
        super().__init__(parent)
        self.setWindowTitle("Настройки эксперимента")
        self.setMinimumWidth(560)
        self.metadata = metadata
        self.cycle_table = cycle_table
        self.sweep_plan = sweep_plan
        self.steps = steps
        self.flow = flow
        self.disk_reserve_mib = disk_reserve_mib
        self.telemetry = telemetry
        self.services = services
        self.parallel = parallel
        self.sync = sync
        self.calibrations, self.uncertainty = calibrations, uncertainty
        self.storage_mode = storage_mode
        layout = QVBoxLayout(self)
        layout.addLayout(header("Настройки эксперимента", "Образец, оператор и параметры циклов"))
        fields = QFormLayout()
        self.sample = QLineEdit(metadata.sample)
        self.operator = QLineEdit(metadata.operator)
        self.notes = QPlainTextEdit(metadata.notes)
        self.notes.setMaximumHeight(100)
        self.disk_reserve = QSpinBox()
        self.disk_reserve.setRange(0, 1000000)
        self.disk_reserve.setSuffix(" МиБ")
        self.disk_reserve.setValue(disk_reserve_mib)
        self.capacity = QSpinBox()
        self.capacity.setRange(16, 4096)
        self.capacity.setValue(telemetry.capacity)
        self.interval = QSpinBox()
        self.interval.setRange(20, 1000)
        self.interval.setSuffix(" мс")
        self.interval.setValue(telemetry.interval_ms)
        fields.addRow("Образец", self.sample)
        fields.addRow("Оператор", self.operator)
        fields.addRow("Заметки", self.notes)
        fields.addRow("Резерв свободного места", self.disk_reserve)
        self.storage = QComboBox()
        for key, text in RECORD_MODES.items():
            self.storage.addItem(text, key)
        self.storage.setCurrentIndex(self.storage.findData(storage_mode))
        fields.addRow("Записываемый объём", self.storage)
        fields.addRow("Буфер событий экрана", self.capacity)
        fields.addRow("Обновление экрана", self.interval)
        self.point_limit = QSpinBox()
        self.point_limit.setRange(1_000, 1_000_000)
        self.point_limit.setSingleStep(1000)
        self.point_limit.setValue(telemetry.point_limit)
        fields.addRow("Предел точек в буфере", self.point_limit)
        self.profile_every = QSpinBox()
        self.profile_every.setRange(0, 1024)
        self.profile_every.setSpecialValueText(tr("Выключено"))
        self.profile_every.setValue(telemetry.profile_every)
        fields.addRow("Один замер профиля на N операций", self.profile_every)
        self.io_timeout, self.cleanup_timeout, self.camera_overhead = (QDoubleSpinBox() for _ in range(3))
        for caption, editor, value, maximum in (
            ("Тайм-аут I/O", self.io_timeout, services.io_seconds, 120),
            ("Тайм-аут очистки", self.cleanup_timeout, services.cleanup_seconds, 20),
            ("Ожидание SDK сверх экспозиции", self.camera_overhead, services.camera_overhead, 120),
        ):
            editor.setRange(0.1, maximum)
            editor.setValue(value)
            editor.setSuffix(" с")
            fields.addRow(caption, editor)
        layout.addLayout(fields)

        self.table_info = label("", "secondary")
        self.table_info.setWordWrap(True)
        layout.addWidget(self.table_info)
        layout.addWidget(label("Заголовок CSV задаёт шаг и параметр. Пример: 1.frequency;2.exposure_ms", "secondary"))
        table_controls = QHBoxLayout()
        load = button("Импорт CSV…")
        load.clicked.connect(self.import_csv)
        clear = button("Удалить таблицу")
        clear.clicked.connect(self.clear_table)
        table_controls.addWidget(load)
        table_controls.addWidget(clear)
        sweep = button("Многофакторная развёртка…")
        sweep.clicked.connect(self.open_sweep)
        table_controls.addWidget(sweep)
        time_source = button("Источник времени…")
        time_source.clicked.connect(self.open_sync)
        table_controls.addWidget(time_source)
        table_controls.addStretch()
        layout.addLayout(table_controls)
        controls = QHBoxLayout()
        flow_button = button("Управление выполнением…")
        flow_button.clicked.connect(self.open_flow)
        controls.addWidget(flow_button)
        parallel_button = button("Параллельные группы…")
        parallel_button.clicked.connect(self.open_parallel)
        controls.addWidget(parallel_button)
        metrology = button("Калибровка…")
        metrology.clicked.connect(self.open_metrology)
        controls.addWidget(metrology)
        controls.addStretch()
        cancel = button("Отмена")
        cancel.clicked.connect(self.reject)
        apply = button("Применить", "primary")
        apply.clicked.connect(self.apply)
        controls.addWidget(cancel)
        controls.addWidget(apply)
        layout.addLayout(controls)
        self.summarize_table()

    def summarize_table(self):
        if self.sweep_plan:
            self.table_info.setText(f"Многофакторная развёртка · осей: {len(self.sweep_plan.axes)}")
            return
        columns = list(dict.fromkeys(column for row in self.cycle_table for column in row))
        text = f"Таблица циклов: {len(self.cycle_table)} строк · {', '.join(columns[:12])}" if columns else "Таблица циклов не задана"
        self.table_info.setText(text)

    def import_csv(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выбрать таблицу циклов", "", "CSV (*.csv)")
        if path:
            try:
                self.cycle_table = load_cycle_table(path)
                self.sweep_plan = None
            except (OSError, ValueError, csv.Error) as error:
                QMessageBox.warning(self, "Таблица циклов", str(error))
                return
            self.summarize_table()

    def clear_table(self):
        self.cycle_table = ()
        self.summarize_table()

    def open_sweep(self):
        dialog = SweepDialog(self.steps, self.sweep_plan, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.sweep_plan = dialog.plan
            if self.sweep_plan:
                self.cycle_table = ()
            self.summarize_table()

    def open_flow(self):
        dialog = FlowDialog(self.steps, self.flow, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.flow = dialog.blocks

    def open_parallel(self):
        dialog = ParallelDialog(self.steps, self.parallel, self.flow, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.parallel = dialog.groups

    def open_sync(self):
        dialog = SyncDialog(self.sync, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.sync = dialog.settings

    def open_metrology(self):
        dialog = MetrologyDialog(self.calibrations, self.uncertainty, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.calibrations, self.uncertainty = dialog.calibrations, dialog.uncertainty

    def apply(self):
        try:
            self.metadata = RunMetadata(self.sample.text(), self.operator.text(), self.notes.toPlainText()).normalized()
            self.disk_reserve_mib = self.disk_reserve.value()
            self.storage_mode = self.storage.currentData()
            self.telemetry = TelemetrySettings(self.capacity.value(), self.interval.value(),
                                               self.point_limit.value(), self.profile_every.value()).normalized()
            self.services = ServiceSettings(self.io_timeout.value(), self.cleanup_timeout.value(),
                                            self.camera_overhead.value()).normalized()
        except ValueError as error:
            QMessageBox.warning(self, "Данные эксперимента", str(error))
            return
        self.accept()
