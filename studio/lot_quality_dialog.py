import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHeaderView, QHBoxLayout, QLabel, QTableWidgetItem, QVBoxLayout

from .localization import tr
from .localized_widgets import QComboBox, QDialog, QInputDialog, PlotWidget, QTableWidget
from .lot_quality import BASELINE, METRICS, SIGNALS
from .widgets import button


class LotQualityDialog(QDialog):
    def __init__(self, summaries, parent):
        super().__init__(parent)
        self.setWindowTitle("Качество по партиям")
        self.resize(1060, 730)
        self.summaries = summaries
        self.target_run = None
        layout = QVBoxLayout(self)
        self.lots = QTableWidget(len(summaries), 9)
        self.lots.setHorizontalHeaderLabels(("Партия", "Режим", "Стенд", "Шаблон анализа", "В допуске",
                                            "Вне допуска", "Без оценки", "Доля прошедших", "Оповещения"))
        self.lots.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.lots.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.lots.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.lots.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        for index, row in enumerate(summaries):
            passed, failed = (row.counts[key] for key in ("within_tolerance", "out_of_tolerance"))
            ratio = row.pass_rate
            cells = (row.lot or tr("Без партии"), tr("Демо") if row.demo else tr("Реальный"),
                     row.stand or "—", row.template, str(passed), str(failed),
                     str(row.counts.total() - passed - failed), "—" if ratio is None else f"{ratio:.1%}",
                     str(len(row.alerts)))
            for column, value in enumerate(cells):
                item = QTableWidgetItem(value)
                item.setToolTip(row.digest if column == 3 and row.digest else value)
                self.lots.setItem(index, column, item)
        layout.addWidget(self.lots, 2)

        controls = QHBoxLayout()
        metric_label = QLabel(tr("Метрика контрольной карты"))
        self.metric = QComboBox()
        for key, title in METRICS.items():
            self.metric.addItem(title, key)
        metric_label.setBuddy(self.metric)
        controls.addWidget(metric_label)
        controls.addWidget(self.metric)
        controls.addStretch()
        layout.addLayout(controls)
        self.note = QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.plot = PlotWidget(background="#101721", axisItems={"bottom": pg.DateAxisItem(orientation="bottom")})
        self.plot.setLabel("bottom", tr("Начало прогона"))
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.curve = self.plot.plot(pen="#8abbdc", connect="finite", symbolSize=8)
        boundary = pg.mkPen("#ffbd73", style=Qt.PenStyle.DashLine)
        self.lines = tuple(self.plot.addLine(y=0, pen=pen) for pen in (boundary, pg.mkPen("#6ce2c0"), boundary))
        layout.addWidget(self.plot, 4)

        self.alerts = QTableWidget(0, 4)
        self.alerts.setHorizontalHeaderLabels(("Начало прогона", "Метрика", "Оповещение о дрейфе", "Прогон"))
        self.alerts.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.alerts.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.alerts.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.alerts.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.alerts, 2)
        actions = QHBoxLayout()
        actions.addStretch()
        self.open_button = button("Открыть прогон")
        self.open_button.clicked.connect(lambda: self.open_alert(self.alerts.currentRow()))
        actions.addWidget(self.open_button)
        close = button("Закрыть")
        close.clicked.connect(self.accept)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.lots.currentCellChanged.connect(self.refresh)
        self.metric.currentIndexChanged.connect(self.refresh)
        self.alerts.cellActivated.connect(lambda row, _: self.open_alert(row))
        self.alerts.currentCellChanged.connect(lambda row, *_: self.open_button.setEnabled(row >= 0))
        self.curve.sigPointsClicked.connect(self.open_point)
        if summaries:
            self.lots.setCurrentCell(0, 0)
        self.refresh()

    def refresh(self):
        index = self.lots.currentRow()
        summary = self.summaries[index] if index >= 0 else None
        metric = self.metric.currentData()
        chart = summary.charts.get(metric) if summary else None
        self.curve.clear()
        for line in self.lines:
            line.setVisible(bool(chart and chart.limits))
        if chart is None:
            message = "Карта доступна для указанной партии и версии шаблона" if summary else "В архиве нет проверок"
            self.note.setText(tr(message))
        else:
            self.plot.setLabel("left", tr(METRICS[metric]))
            self.curve.setData(
                [point.row.started.timestamp() for point in chart.points],
                [float("nan") if point.value is None else point.value for point in chart.points],
                data=[point.row.run.directory for point in chart.points],
                symbol=["t1" if point.signals else "s" if point.baseline else "o" for point in chart.points],
                symbolBrush=["#ffbd73" if point.signals else "#9ccaff" for point in chart.points],
            )
            if chart.limits:
                for line, value in zip(self.lines, chart.limits, strict=True):
                    line.setValue(value)
                lower, center, upper = chart.limits
                self.note.setText(tr("Контрольные границы: {0:.6g} и {2:.6g} · среднее: {1:.6g}").format(lower, center, upper))
            else:
                self.note.setText(tr("Для контрольных границ нужно {0} проверок с метриками").format(BASELINE))
            self.plot.enableAutoRange()
        self.plot.setVisible(chart is not None)
        self.visible_alerts = summary.alerts if summary else ()
        self.alerts.setRowCount(len(self.visible_alerts))
        self.alerts.clearSelection()
        self.alerts.setCurrentCell(-1, -1)
        self.open_button.setEnabled(False)
        for index, (field, point) in enumerate(self.visible_alerts):
            cells = (point.row.started.isoformat(sep=" ", timespec="seconds"), tr(METRICS[field]),
                     " · ".join(tr(SIGNALS[signal]) for signal in point.signals), point.row.run.title)
            for column, value in enumerate(cells):
                self.alerts.setItem(index, column, QTableWidgetItem(value))

    def open_alert(self, index):
        if 0 <= index < len(self.visible_alerts):
            self.target_run = self.visible_alerts[index][1].row.run.directory
            self.accept()

    def open_point(self, _curve, points, _event):
        paths = tuple(dict.fromkeys(point.data() for point in points))
        if not paths:
            return
        if len(paths) == 1:
            self.target_run = paths[0]
        else:
            labels = {f"{index} · {path.name}": path for index, path in enumerate(paths, 1)}
            choice, accepted = QInputDialog.getItem(self, "Открыть прогон", "Прогоны в выбранной точке",
                                                   list(labels), editable=False)
            if not accepted:
                return
            self.target_run = labels[choice]
        self.accept()
