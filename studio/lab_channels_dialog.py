from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout

from .lab_channels import COUNT_UNITS, Channel, conversion, recorded_unit, trace_time_unit
from .lab_math import CHANNEL_INPUTS
from .localization import tr
from .localized_widgets import QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QLabel, QLineEdit, QSpinBox
from .widgets import button


class ChannelSelectionDialog(QDialog):
    def __init__(self, run, index, selected, cycle, parent):
        super().__init__(parent)
        self.setWindowTitle("Многоканальный анализ")
        self.resize(990, 470)
        self.index = tuple(index)
        self.selected = selected
        self.request = None
        layout = QVBoxLayout(self)
        title = QLabel(run.caption)
        title.setWordWrap(True)
        layout.addWidget(title)
        form = QFormLayout()
        self.mode = QComboBox()
        self.mode.addItem("По архивным отметкам чтения", "archive")
        self.mode.addItem("Относительно общего триггера", "trigger")
        form.addRow("Основа времени", self.mode)
        method_row = QHBoxLayout()
        self.method = QComboBox()
        self.method.addItem("Линейная интерполяция", "linear")
        self.method.addItem("Ближайшее измерение", "nearest")
        self.window = QDoubleSpinBox()
        self.window.setDecimals(6)
        self.window.setRange(0.000001, 60000)
        self.window.setSuffix(" мс")
        self.window.setValue(100)
        self.window.setAccessibleName(tr("Окно совмещения"))
        self.window.setToolTip(tr("Максимальное расстояние до опорных измерений"))
        method_row.addWidget(self.method, 1)
        method_row.addWidget(self.window)
        form.addRow("Способ и окно совмещения", method_row)
        frame_row = QHBoxLayout()
        self.cycle, self.measurement = QSpinBox(), QSpinBox()
        for field, initial, title in ((self.cycle, cycle or 1, "Цикл"), (self.measurement, 1, "Кадр")):
            field.setRange(1, 200_000)
            field.setValue(initial)
            field.setAccessibleName(tr(title))
            label = QLabel(title)
            label.setBuddy(field)
            frame_row.addWidget(label)
            frame_row.addWidget(field)
        self.trigger_confirmed = QCheckBox("Кадры имеют общую точку отсчёта")
        frame_row.addWidget(self.trigger_confirmed, 1)
        form.addRow(frame_row)
        self.count = QSpinBox()
        self.count.setRange(2, len(CHANNEL_INPUTS))
        form.addRow("Число каналов", self.count)
        layout.addLayout(form)
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        for column, heading in enumerate(("Аргумент", "Канал", "Исходная единица", "Единица в формуле", "Смещение")):
            grid.addWidget(QLabel(heading), 0, column)
        self.rows = []
        for row, alias in enumerate(CHANNEL_INPUTS, 1):
            name, picker, source_unit, target_unit, offset = QLabel(alias), QComboBox(), QLineEdit(), QLineEdit(), QDoubleSpinBox()
            picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            picker.setMinimumContentsLength(27)
            offset.setDecimals(6)
            offset.setRange(-60000, 60000)
            offset.setSuffix(" мс")
            for column, (widget, caption) in enumerate((
                (name, "Аргумент"), (picker, "Канал"), (source_unit, "Исходная единица"),
                (target_unit, "Единица в формуле"), (offset, "Смещение"),
            )):
                widget.setAccessibleName(f"{alias} · {tr(caption)}")
                grid.addWidget(widget, row, column)
            picker.currentIndexChanged.connect(lambda _, r=row - 1: self.update_units(r))
            self.rows.append((name, picker, source_unit, target_unit, offset))
        layout.addLayout(grid)
        description = QLabel("Шкала вычисления берётся из ch1. Положительное смещение сдвигает канал вперёд по времени.")
        description.setWordWrap(True)
        layout.addWidget(description)
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        commands = QHBoxLayout()
        commands.addStretch()
        cancel = button("Отмена")
        cancel.clicked.connect(self.reject)
        commands.addWidget(cancel)
        self.confirm = button("Совместить каналы", "primary")
        self.confirm.clicked.connect(self.apply)
        commands.addWidget(self.confirm)
        layout.addLayout(commands)
        if selected and trace_time_unit(selected):
            self.mode.setCurrentIndex(1)
        self.mode.currentIndexChanged.connect(self.update_channels)
        self.count.valueChanged.connect(self.update_rows)
        self.update_channels()

    def update_units(self, row):
        _, picker, source, target, _ = self.rows[row]
        series = picker.currentData()
        unit = recorded_unit(series) if series is not None else ""
        if unit in COUNT_UNITS:
            unit = "1"
        source.setText(unit)
        target.setText(unit)

    def update_channels(self):
        waveforms = self.mode.currentData() == "trigger"
        candidates = [series for series in self.index if (trace_time_unit(series) is not None if waveforms else not series.trace)]
        if self.selected in candidates:
            candidates.remove(self.selected)
            candidates.insert(0, self.selected)
        for row, (_, picker, _, _, offset) in enumerate(self.rows):
            picker.blockSignals(True)
            picker.clear()
            picker.addItem("Выберите канал", None)
            for series in candidates:
                picker.addItem(f"{series.instrument} · {series.address} · {series.caption} · {series.axis_y}", series)
            picker.setCurrentIndex(row + 1 if row < len(candidates) else 0)
            picker.blockSignals(False)
            self.update_units(row)
            offset.setValue(0)
        self.window.setValue(1 if waveforms else 100)
        self.trigger_confirmed.setChecked(False)
        for widget in (self.cycle, self.measurement, self.trigger_confirmed):
            widget.setEnabled(waveforms)
        self.count.setMaximum(max(2, min(len(candidates), len(CHANNEL_INPUTS))))
        self.confirm.setEnabled(len(candidates) >= 2)
        self.error.setText("" if len(candidates) >= 2 else "Для выбранной основы времени нужны два архивных канала")
        self.update_rows()

    def update_rows(self):
        for index, row in enumerate(self.rows):
            for widget in row:
                widget.setVisible(index < self.count.value())

    def apply(self):
        mode = self.mode.currentData()
        try:
            if mode == "trigger" and not self.trigger_confirmed.isChecked():
                raise ValueError(tr("Подтвердите общую точку отсчёта для выбранных кадров"))
            channels = tuple(Channel(picker.currentData(), source.text(), target.text(), offset.value())
                             for _, picker, source, target, offset in self.rows[:self.count.value()])
            if any(channel.series is None for channel in channels) or len({ch.series for ch in channels}) != len(channels):
                raise ValueError(tr("Выберите от двух до шести разных каналов"))
            for channel in channels:
                conversion(channel)
        except ValueError as error:
            self.error.setText(str(error))
            return
        self.request = channels, {
            "mode": mode, "cycle": self.cycle.value(), "measurement": self.measurement.value(),
            "method": self.method.currentData(), "window_ms": self.window.value(),
        }
        self.accept()
