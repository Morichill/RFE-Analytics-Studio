from dataclasses import asdict
import json

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget,
)
from .localized_widgets import PlotWidget
from .localized_widgets import (
    QInputDialog, QMenu, QMessageBox,
)

from .model import NAMES
from .view_state import CARDS, ORIGINAL_CARDS, PinnedMetric, ViewSettings
from .widgets import ACCENTS, InstrumentPanel, button, frame, header, label


class BenchCard(QWidget):
    def __init__(self, kind, trace=False):
        super().__init__()
        self.kind = kind
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        card = frame()
        layout.addWidget(card)
        section = QVBoxLayout(card)
        section.setContentsMargins(15, 13, 15, 13)
        section.setSpacing(7)
        title = QHBoxLayout()
        title.addWidget(label(NAMES[kind], "sectionTitle"), 1)
        self.open_panel = button("Панель", "subtle")
        title.addWidget(self.open_panel)
        section.addLayout(title)
        self.connection = label("Не подключён", "connection")
        section.addWidget(self.connection)
        self.graph = None
        if trace:
            self.graph = PlotWidget(background="#101721", enableMenu=False)
            self.graph.setMinimumHeight(148)
            self.graph.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
            self.graph.showGrid(x=True, y=True, alpha=0.25)
            self.graph.getPlotItem().hideButtons()
            self.graph.getAxis("left").setWidth(46)
            for name in ("left", "bottom"):
                axis = self.graph.getAxis(name)
                axis.setPen("#52647a")
                axis.setTextPen("#a9bace")
            self.curve = self.graph.plot(pen=pg.mkPen(ACCENTS[kind], width=1.5))
            section.addWidget(self.graph, 1)
        readings = QGridLayout()
        readings.setHorizontalSpacing(14)
        readings.setVerticalSpacing(2)
        self.values = []
        for column in range(2):
            name, number = label("Показание" if column == 0 else "—", "secondary"), label("—", "benchValue")
            for widget in (name, number):
                widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            number.setStyleSheet(f"color: {ACCENTS[kind]};")
            readings.setColumnStretch(column, 1)
            readings.addWidget(name, 0, column)
            readings.addWidget(number, 1, column)
            self.values.append((name, number))
        section.addLayout(readings)
        self.details = label("", "secondary")
        self.details.setWordWrap(True)
        self.details.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        section.addWidget(self.details)
        self.pinned_metric = PinnedMetric()
        self.metric_view = label("", "secondary")
        self.metric_view.hide()
        section.addWidget(self.metric_view)
        self.addresses = set()

    def connected(self, devices, usb=()):
        addresses = {device.address for device in devices}
        if addresses != self.addresses:
            self.clear()
        self.addresses = addresses
        description = "Не подключён"
        if devices:
            description = devices[0].address if len(devices) == 1 else f"Подключено: {len(devices)}"
        elif usb:
            description = usb[0].status
        self.connection.setText(description)
        self.connection.setToolTip("\n".join([device.label for device in devices]
                                              + [f"{item.model} · {item.hint}" for item in usb]))
        self.connection.setStyleSheet("color: #77dfc4;" if devices else "color: #ffc98c;" if usb else "")

    def clear(self):
        for name, value in self.values:
            name.setText("—")
            value.setText("—")
            value.setToolTip("")
        self.details.clear()
        self.details.setToolTip("")
        if self.graph:
            self.curve.clear()

    def display(self, result, address, time):
        entries = [
            (key, value, result.units.get(key, ""))
            for key, value in result.values.items() if isinstance(value, (int, float))
        ]
        if self.kind == "rigol" and "Vpp" in result.values:
            entries = [("Vpp", result.values["Vpp"], "В"), ("Канал", f"CH{result.values.get('Канал', '—')}", "")]
        for column, (name, value) in enumerate(self.values):
            key, number, unit = entries[column] if column < len(entries) else ("—", None, "")
            name.setText(key)
            value.setText(InstrumentPanel.format_reading(number, unit, precision=4))
            value.setToolTip(InstrumentPanel.format_reading(number, unit))
        connected_address = address if len(self.addresses) != 1 else ""
        secondary = "   ·   ".join(filter(None, (connected_address, time[11:19], result.values.get("Выход", ""),
                                                 result.values.get("Источник симуляции", ""))))
        self.details.setText(secondary)
        self.details.setToolTip(secondary)
        if self.graph and len(result.x) > 1:
            self.graph.setLabel("bottom", result.x_label)
            self.curve.setData(result.x, np.asarray(result.y, dtype=float), connect="finite")
            self.graph.enableAutoRange()


class Workbench(QWidget):
    panel_requested = Signal(str)
    sample_requested = Signal()
    demo_recipe_requested = Signal()
    demo_stress_requested = Signal()
    export_requested = Signal()

    def __init__(self, path=None):
        super().__init__()
        self.cards = {}
        self.can_sample = False
        self.view_path = path
        try:
            self.view = ViewSettings.load(path) if path else ViewSettings().normalized()
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            self.view = ViewSettings().normalized()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(25, 23, 25, 23)
        layout.setSpacing(14)
        layout.addLayout(header("Рабочий стол", "Показания подключённых приборов и последние осциллограммы"))
        self.sample = button("Снять показания", "primary")
        self.sample.clicked.connect(self.sample_requested.emit)
        self.sample.setEnabled(False)
        self.export = button("Снимок CSV")
        self.export.clicked.connect(self.export_requested.emit)
        self.export.setEnabled(False)
        options = button("Вид…")
        view_menu = QMenu(options)
        view_menu.addAction("Настроить рабочий стол…").triggered.connect(self.configure)
        view_menu.addAction("Закрепить показатель…").triggered.connect(self.pin_metric)
        options.setMenu(view_menu)
        self.mode_card = frame("summary")
        modes = QHBoxLayout(self.mode_card)
        modes.setContentsMargins(15, 10, 15, 10)
        self.mode_label = label("", "mode")
        modes.addWidget(self.mode_label)
        self.activity = label("Ожидание опроса", "secondary")
        self.activity.setWordWrap(True)
        modes.addWidget(self.activity, 1)
        self.demo_recipe = button("Демо-эксперимент")
        demo_menu = QMenu(self.demo_recipe)
        demo_menu.addAction("Короткий сценарий").triggered.connect(self.demo_recipe_requested.emit)
        demo_menu.addAction("Сценарий из 1000 шагов").triggered.connect(self.demo_stress_requested.emit)
        self.demo_recipe.setMenu(demo_menu)
        modes.addWidget(self.demo_recipe)
        layout.addWidget(self.mode_card)
        toolbar = QHBoxLayout()
        toolbar.addWidget(self.sample)
        toolbar.addWidget(self.export)
        toolbar.addStretch()
        toolbar.addWidget(options)
        layout.addLayout(toolbar)
        self.grid = QGridLayout()
        self.grid.setSpacing(12)
        for kind in CARDS:
            self.add_card(kind, trace=kind in ("s100", "rigol", "scope"))
        layout.addLayout(self.grid, 1)
        self.rearrange()
        self.metric_timer = QTimer(self)
        self.metric_timer.timeout.connect(self.refresh_metrics)
        self.metric_timer.start(1000)

    def rearrange(self):
        columns = min(self.view.columns, 1 if 0 < self.width() < 660 else self.view.columns)
        visible = [kind for kind in self.view.order if kind in ORIGINAL_CARDS or self.cards[kind].addresses]
        for kind, card in self.cards.items():
            self.grid.removeWidget(card)
            card.setVisible(kind in visible)
        for index, kind in enumerate(visible):
            last = index == len(visible) - 1
            span = columns - index % columns if last else 1
            self.grid.addWidget(self.cards[kind], index // columns, index % columns, 1, span)
            self.grid.setColumnStretch(index % columns, 1)
        self.refresh_metrics()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "grid") and (event.oldSize().width() < 660) != (event.size().width() < 660):
            self.rearrange()

    def configure(self):
        settings = json.dumps(asdict(self.view), ensure_ascii=False, indent=2)
        text, accepted = QInputDialog.getMultiLineText(self, "Настроить рабочий стол",
            "Порядок карточек: s100, rigol, e7, gw, owon, dmm, scope, supply, generator, scpi. Колонок: 1–3.", settings)
        if accepted:
            self.apply_view(lambda: ViewSettings(**json.loads(text)))

    def pin_metric(self):
        kind, accepted = QInputDialog.getItem(self, "Закрепить показатель", "Прибор", list(CARDS), editable=False)
        if not accepted:
            return
        entries = dict(self.view.metrics)
        example = entries.get(kind, {"parameter": "U", "formula": "value", "unit": "В", "digits": 6})
        text, accepted = QInputDialog.getMultiLineText(self, "Метрика карточки",
            "Укажите имя параметра и формулу с value. Пустое поле снимает метрику.",
            json.dumps(example, ensure_ascii=False, indent=2))
        if accepted:
            try:
                if text.strip():
                    entries[kind] = json.loads(text)
                else:
                    entries.pop(kind, None)
            except ValueError as error:
                QMessageBox.warning(self, "Метрика карточки", str(error))
                return
            self.cards[kind].pinned_metric = PinnedMetric()
            self.apply_view(lambda: ViewSettings(self.view.order, self.view.columns, entries))

    def apply_view(self, make):
        try:
            view = make().normalized()
            if self.view_path:
                view.save(self.view_path)
            self.view = view
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            QMessageBox.warning(self, "Рабочий стол", str(error))
            return
        self.rearrange()

    def refresh_metrics(self):
        for kind, card in self.cards.items():
            card.metric_view.setVisible(kind in self.view.metrics)
            if kind in self.view.metrics:
                card.metric_view.setText(card.pinned_metric.label())

    def add_card(self, kind, trace=False):
        card = BenchCard(kind, trace)
        card.open_panel.clicked.connect(lambda: self.panel_requested.emit(kind))
        self.cards[kind] = card
        return card

    def set_devices(self, devices, demo, usb=()):
        self.mode_label.setText("Виртуальная лаборатория" if demo else "Лабораторный стенд")
        self.mode_label.setStyleSheet("color: #ffc98c;" if demo else "")
        self.demo_recipe.setVisible(demo)
        self.can_sample = bool(devices)
        for kind, card in self.cards.items():
            card.connected([device for device in devices if device.kind == kind],
                           [item for item in usb if item.kind == kind])
        self.rearrange()
        text = f"Готовы: {len(devices)}  ·  Видны по USB: {len(usb)}" if usb else (
            f"Приборов в работе: {len(devices)}" if devices else "Опросите приборы или включите демо-режим")
        self.activity.setText(text)

    def set_available(self, enabled):
        self.sample.setEnabled(enabled and self.can_sample)
        self.demo_recipe.setEnabled(enabled)

    def show_result(self, kind, result, address, time):
        card = self.cards[kind]
        card.display(result, address, time)
        card.metric_view.setText(card.pinned_metric.update(result, self.view.metrics.get(kind)))
