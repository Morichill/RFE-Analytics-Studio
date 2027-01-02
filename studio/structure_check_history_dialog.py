"""Archive view for trends in template-based diffraction checks."""
from pathlib import PureWindowsPath

import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from .diffraction_dialog import CalculationDialog, action, fill, table
from .localization import tr
from .localized_widgets import PlotWidget, QCheckBox, QComboBox
from .structure_batch import STATUS
from .structure_check_history import load_check_history
from .structure_compare import CHECK_STATUS
from .widgets import label


def _key(check):
    return check.target, check.parameter, check.phase, check.element, check.unit


def _metric_name(key):
    target, parameter, phase, element, unit = key
    target = tr({"series": "Вся серия", "substrate": "Подложка"}.get(target, target))
    detail = " · ".join(str(item) for item in (target, phase, element) if item)
    return f"{'Rwp' if parameter == 'rwp' else parameter} ({tr('п.п.') if unit == 'pp' else unit}) · {detail}"


def _number(value):
    return "—" if value is None else f"{value:.8g}"


class StructureCheckHistoryDialog(CalculationDialog):
    def __init__(self, parent, archive):
        super().__init__(parent)
        self.archive = archive
        self.records = ()
        self.keys = ()
        self.setWindowTitle("История проверок дифракции")
        self.resize(1260, 730)
        root = QVBoxLayout(self)
        self.panel = QWidget()
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.panel, 1)
        controls = QHBoxLayout()
        controls.addWidget(label("Шаблон сравнения"))
        self.templates = QComboBox()
        self.templates.setAccessibleName("Шаблон сравнения")
        controls.addWidget(self.templates, 1)
        self.outside = QCheckBox("Только вне допуска")
        controls.addWidget(self.outside)
        action(controls, "Обновить", self.reload)
        layout.addLayout(controls)
        metric_row = QHBoxLayout()
        metric_row.addWidget(label("Отклонение"))
        self.metrics = QComboBox()
        self.metrics.setAccessibleName("Параметр отклонения")
        metric_row.addWidget(self.metrics, 1)
        layout.addLayout(metric_row)
        self.plot = PlotWidget(background="#101721")
        self.plot.setAccessibleName(tr("График отклонения от опоры"))
        self.plot.setLabel("bottom", tr("№ серии в истории"))
        self.plot.getAxis("left").enableAutoSIPrefix(False)
        self.plot.getAxis("left").setWidth(66)
        self.plot.showGrid(x=True, y=True, alpha=.25)
        layout.addWidget(self.plot, 3)
        headings = ("№ серии", "Время UTC", "Файл серии", "Состояние", "Контроль допуска",
                    "Результат проверки", "Опорное значение", "Оценка", "Отклонение", "Допуск ±")
        self.grid = table(headings)
        self.grid.setAccessibleName("История проверок дифракции")
        layout.addWidget(self.grid, 2)
        self.status = label("", "secondary")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        footer = QHBoxLayout()
        footer.addStretch()
        action(footer, "Закрыть", self.reject)
        root.addLayout(footer)
        self.templates.currentIndexChanged.connect(self.pick_template)
        self.metrics.currentIndexChanged.connect(self.render)
        self.outside.toggled.connect(self.render)
        self.reload()

    def reload(self):
        self.start("Чтение истории проверок…", lambda: load_check_history(self.archive), self.present)

    def present(self, loaded):
        self.records, self.unreadable = loaded
        previous = self.templates.currentData()
        with QSignalBlocker(self.templates):
            self.templates.clear()
            names = {}
            for row in reversed(self.records):
                names.setdefault(row.template_id, PureWindowsPath(row.template_name or row.reference_source).name)
            for identity, name in names.items():
                self.templates.addItem(f"{name} · {identity[:8]}", identity)
            i = self.templates.findData(previous)
            if i >= 0:
                self.templates.setCurrentIndex(i)
        self.pick_template()

    def pick_template(self):
        previous = self.keys[self.metrics.currentIndex()] if self.metrics.currentIndex() >= 0 else None
        identity = self.templates.currentData()
        self.selected = tuple(row for row in self.records if row.template_id == identity)
        keys = dict.fromkeys(_key(check) for row in self.selected for entry in row.series for check in entry.checks)
        self.keys = tuple(sorted(keys, key=lambda key: (key[1] != "rwp", _metric_name(key))))
        with QSignalBlocker(self.metrics):
            self.metrics.clear()
            self.metrics.addItems([_metric_name(key) for key in self.keys])
            if previous in self.keys:
                self.metrics.setCurrentIndex(self.keys.index(previous))
        self.render()

    def render(self):
        self.plot.clear()
        points, rows, paths = [], [], []
        limit = None
        index = 0
        if self.metrics.currentIndex() >= 0:
            key = self.keys[self.metrics.currentIndex()]
            unit = tr("п.п.") if key[-1] == "pp" else key[-1]
            self.plot.setLabel("left", tr("Отклонение") + f" ({unit})")
            for batch in self.selected:
                for series in batch.series:
                    index += 1
                    check = next((c for c in series.checks if _key(c) == key), None)
                    if check is None:
                        continue
                    limit = check.maximum
                    if self.outside.isChecked() and series.status != "outside":
                        continue
                    rows.append((index, batch.recorded.isoformat(timespec="seconds"), PureWindowsPath(series.path).name,
                                 tr(STATUS[series.fit_status]), tr(CHECK_STATUS[series.status]),
                                 tr(CHECK_STATUS[check.status]), *map(_number, (
                                     check.reference, check.value, check.deviation, check.maximum))))
                    paths.append(series.path)
                    if check.deviation is not None:
                        points.append({"pos": (index, check.deviation), "data": len(rows)-1,
                                       "symbol": "t" if check.status == "outside" else "o",
                                       "brush": "#ffb36b" if check.status == "outside" else "#63dcc6"})
        if limit is not None:
            self.plot.addLine(y=0, pen=pg.mkPen("#8693a4"))
            for value in dict.fromkeys((-limit, limit)):
                self.plot.addLine(y=value, pen=pg.mkPen("#edbb79", style=Qt.PenStyle.DashLine))
        scatter = pg.ScatterPlotItem(size=9, pen=pg.mkPen("#101721"))
        scatter.addPoints(points)
        scatter.sigClicked.connect(self.select_point)
        self.plot.addItem(scatter)
        self.plot.autoRange()
        tick_step = max(1, (index + 9) // 10)
        self.plot.getAxis("bottom").setTickSpacing(tick_step, tick_step)
        self.plot.setXRange(.5, max(1.5, index + .5), padding=0)
        fill(self.grid, rows)
        for i, path in enumerate(paths):
            self.grid.item(i, 2).setToolTip(path)
        message = tr("Пакетов {0} · строк {1} · точек на графике {2}").format(len(self.selected), len(rows), len(points))
        if self.unreadable:
            message += " · " + tr("Не прочитано записей {0}").format(self.unreadable)
        self.status.setText(message)

    def select_point(self, item, points, *_):
        if points:
            self.grid.setCurrentCell(points[0].data(), 0)
