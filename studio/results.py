import csv
from collections import deque
from dataclasses import dataclass
from datetime import datetime
import json
from math import isfinite
from pathlib import Path

import pyqtgraph as pg
from pyqtgraph.exporters import ImageExporter
from PySide6.QtCore import QBuffer, QIODevice, QSettings, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout, QHeaderView, QListWidget, QSizePolicy, QTableWidgetItem,
    QVBoxLayout, QWidget,
)
from .localized_widgets import PlotWidget
from .localized_widgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QInputDialog, QMenu,
    QMessageBox, QTabWidget, QTableWidget,
)

from .datasets import atomic_json, file_digest
from .experiment import CSV_HEADER, LEGACY_CSV_HEADER
from .localization import tr
from .trace_windows import WindowBuilder, chunked_rows, csv_reader, window_rows
from .widgets import button, frame, header, label


TABLE_LIMIT = 500
PLOT_LIMIT = 60_000
MAX_LAYERS = 8
LAYER_POINT_BUDGET = 120_000
TIME, CYCLE, STEP, DEVICE, ADDRESS, ACTION, RECORD, PARAMETER, VALUE, UNIT, X, Y, X_AXIS, Y_AXIS = range(len(LEGACY_CSV_HEADER))


@dataclass(frozen=True)
class Run:
    directory: Path
    title: str
    status: str
    demo: bool
    sample: str = ""
    operator: str = ""
    notes: str = ""

    @property
    def caption(self):
        prefix = "Демо · " if self.demo else ""
        stamp = self.directory.name[:15]
        try:
            stamp = datetime.strptime(stamp, "%Y%m%d-%H%M%S").strftime("%d.%m %H:%M:%S")
        except ValueError:
            pass
        return f"{prefix}{stamp} · {self.title}"


@dataclass(frozen=True)
class Series:
    instrument: str
    step: str
    address: str
    action: str
    parameter: str
    axis_x: str
    axis_y: str
    trace: bool

    @property
    def caption(self):
        return f"Шаг {self.step} · {self.action} · {self.parameter or self.axis_y}"

    @property
    def axes_key(self):
        return self.instrument, self.action, self.parameter, self.axis_x, self.axis_y, self.trace


@dataclass
class SeriesData:
    rows: list
    x: list
    y: list
    total: int
    numeric: int
    minimum: float | None
    maximum: float | None
    mean: float | None
    axis_x: str = ""
    windows: tuple | None = None


def describe_run(directory):
    directory = Path(directory).resolve()
    if not (directory / "results.csv").is_file():
        raise ValueError(f"В папке {directory.name} нет файла results.csv")
    title = directory.name
    status = "Неизвестен"
    demo = directory.parent.name == "demo"
    metadata = {}
    try:
        with (directory / "journal.jsonl").open("rb") as stream:
            start = json.loads(stream.readline())
            title = start.get("recipe", title)
            metadata = start.get("metadata") or {}
            demo = demo or any(row.get("transport") == "demo" for row in start.get("devices", []))
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - 16000))
            for line in reversed(stream.read().splitlines()):
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if event.get("event") == "finish":
                    status = {"completed": "Завершён", "cancelled": "Остановлен", "out_of_limit": "Вне допуска",
                              "failed": "Ошибка"}.get(event.get("status"), status)
                    break
    except (OSError, ValueError, UnicodeError, AttributeError):
        pass
    if not isinstance(metadata, dict):
        metadata = {}
    return Run(directory, title, status, demo, str(metadata.get("sample", "")),
               str(metadata.get("operator", "")), str(metadata.get("notes", "")))


def discover_runs(root):
    root = Path(root)
    paths = []
    for parent in (root, root / "demo"):
        if parent.is_dir():
            paths.extend(child for child in parent.iterdir() if (child / "results.csv").is_file())
    return [describe_run(path) for path in sorted(paths, key=lambda path: path.name, reverse=True)]


def result_rows(directory, *, strict=False):
    with (directory / "results.csv").open("r", encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, delimiter=";")
        columns = tuple(next(rows, []))
        if columns not in (CSV_HEADER, LEGACY_CSV_HEADER):
            raise ValueError("Формат результатов не распознан")
        for line, row in enumerate(rows, 2):
            if len(row) == len(columns):
                yield row
            elif strict and row:
                raise ValueError(f"Строка {line} · неверное число столбцов результатов")


def row_series(row):
    if row[PARAMETER]:
        y_axis = f"{row[PARAMETER]}, {row[UNIT]}" if row[UNIT] else row[PARAMETER]
        return Series(row[DEVICE], row[STEP], row[ADDRESS], row[ACTION],
                      row[PARAMETER], "Отсчёт", y_axis, False)
    if row[X_AXIS] and row[Y_AXIS]:
        return Series(row[DEVICE], row[STEP], row[ADDRESS], row[ACTION],
                      "", row[X_AXIS], row[Y_AXIS], True)
    return None


def index_run(directory, *, check_cancel=lambda: None):
    index = {}
    for number, row in enumerate(result_rows(directory)):
        if number % 4096 == 0:
            check_cancel()
        key = row_series(row)
        if key is not None:
            cycles = index.setdefault(key, set())
            if row[CYCLE].isdigit():
                cycles.add(int(row[CYCLE]))
    return {key: tuple(sorted(cycles)) for key, cycles in index.items()}


def match_series(selected, index):
    if selected in index:
        return selected
    compatible = [key for key in index if selected.axes_key == key.axes_key]
    same_step = [key for key in compatible if selected.step == key.step]
    if len(same_step) == 1:
        return same_step[0]
    return compatible[0] if len(compatible) == 1 else None


def cycle_order(directory):
    indices = {}
    try:
        with (Path(directory) / "journal.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if entry.get("event") == "cycle" and type(entry.get("original_index")) is int:
                    indices[str(entry["cycle"])] = entry["original_index"]
    except (OSError, UnicodeError):
        return {}
    return indices


def describe_associations(directory):
    matches = missing = unmatched = groups = 0
    details = deque(maxlen=150)
    with (Path(directory) / "journal.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("event") != "association":
                continue
            groups += 1
            unmatched += len(row["unmatched"])
            for entry in row["matches"]:
                matches += max(len(entry["readings"]) - 1, 0)
                missing += len(entry["missing_steps"])
                readings = ", ".join(f"{item['step']}.{item['measurement']} ({item['offset_ms']:+g} мс)"
                                     for item in entry["readings"])
                message = f"Группа {row['id']} · {readings}"
                if entry["missing_steps"]:
                    message += " · без пары: " + ", ".join(map(str, entry["missing_steps"]))
                details.append(message)
            if row["unmatched"]:
                details.append(f"Группа {row['id']} · лишние измерения: "
                               + ", ".join(f"{item['step']}.{item['measurement']}" for item in row["unmatched"]))
    summary = f"Групп: {groups} · связанных чтений: {matches} · отсутствующих: {missing} · лишних: {unmatched}"
    return summary, "\n".join(details)


def trace_rows(directory, series, cycle, region, builder, windows, check_cancel):
    with (directory / "results.csv").open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv_reader(stream)
        columns = tuple(next(reader, []))
        if columns not in (CSV_HEADER, LEGACY_CSV_HEADER):
            raise ValueError("Формат результатов не распознан")
        if builder is None:
            yield from window_rows(stream, columns, windows, region, check_cancel)
            return
        expected = str(cycle)
        for row, valid in chunked_rows(stream, reader, columns, builder, check_cancel):
            matched = valid and row[CYCLE] == expected and row_series(row) == series
            x = None
            if matched:
                try:
                    value = float(row[X])
                    if isfinite(value):
                        x = value
                except ValueError:
                    pass
            builder.add(x, matched)
            if matched:
                yield row


def read_series(directory, series, cycle, restore_order=False, region=None, *, exact_limit=None,
                check_cancel=lambda: None, plot_limit=None, build_windows=False, windows=None):
    indices = cycle_order(directory) if restore_order and not series.trace else {}
    rows, xs, ys = [], [], []
    total = numeric = encountered = 0
    lowest = highest = mean = None
    width = 1
    buckets = []
    first_point = last_point = None
    plot_limit = max(6, PLOT_LIMIT if plot_limit is None else plot_limit)
    bucket_limit = max(2, 4 * ((plot_limit - 2) // 4))
    builder = WindowBuilder() if series.trace and build_windows else None
    source = (trace_rows(directory, series, cycle, region, builder, windows, check_cancel)
              if builder is not None or windows is not None and region is not None else result_rows(directory))

    def combine(first, second):
        a, b = first
        c, d = second
        return (a if a[2] <= c[2] else c), (b if b[2] >= d[2] else d)

    for row_number, row in enumerate(source):
        if row_number % 4096 == 0:
            check_cancel()
        if builder is None and (row_series(row) != series or (series.trace and row[CYCLE] != str(cycle))):
            continue
        encountered += 1
        x = row[X] if series.trace else indices.get(row[CYCLE], encountered)
        if region is not None:
            try:
                if not region[0] <= float(x) <= region[1]:
                    continue
            except ValueError:
                continue
        total += 1
        y = row[Y] if series.trace else row[VALUE]
        if len(rows) < TABLE_LIMIT:
            rows.append((row[TIME], row[CYCLE], row[RECORD], str(x), y))
        try:
            fx, fy = float(x), float(y)
        except ValueError:
            continue
        if not (isfinite(fx) and isfinite(fy)):
            continue
        numeric += 1
        lowest = min(lowest, fy) if lowest is not None else fy
        highest = max(highest, fy) if highest is not None else fy
        mean = (mean + (fy - mean) / numeric) if mean is not None else fy
        if exact_limit is not None:
            if numeric > exact_limit:
                raise ValueError(f"В выбранном участке больше {exact_limit} точек · сузьте диапазон X")
            xs.append(fx)
            ys.append(fy)
            continue
        point = numeric, fx, fy
        if first_point is None:
            first_point = point
        last_point = point
        if (numeric - 1) % width == 0:
            buckets.append((point, point))
        else:
            buckets[-1] = combine(buckets[-1], (point, point))
        if len(buckets) >= bucket_limit and numeric % width == 0:
            buckets = [combine(buckets[index], buckets[index + 1])
                       for index in range(0, len(buckets) - 1, 2)] + (buckets[-1:] if len(buckets) % 2 else [])
            if width == 1:
                bucket_limit = max(2, 2 * ((plot_limit - 2) // 4))
            width *= 2
    if buckets:
        if first_point not in buckets[0]:
            xs.append(first_point[1])
            ys.append(first_point[2])
        for pair in buckets:
            for _, x, y in sorted(set(pair)):
                xs.append(x)
                ys.append(y)
        if last_point not in buckets[-1]:
            xs.append(last_point[1])
            ys.append(last_point[2])
    if indices and xs:
        ordered = sorted(zip(xs, ys, strict=True), key=lambda point: point[0])
        xs, ys = map(list, zip(*ordered, strict=True))
    check_cancel()
    return SeriesData(rows, xs, ys, total, numeric, lowest, highest, mean,
                      "Исходная точка" if indices else "", builder.result() if builder is not None else None)


class ResultsPage(QWidget):
    review_requested = Signal(str, object, object, str)
    reference_requested = Signal(str, object, object, int, object, bool, str, object)
    index_requested = Signal(object)
    series_requested = Signal(object, object, int, object, bool, object, int)
    supersede_plot = Signal()
    folder_requested = Signal(object)
    refresh_requested = Signal()
    associations_requested = Signal(object)
    dataset_requested = Signal(object, bool)
    catalog_requested = Signal()
    full_table_requested = Signal(object, object, int)
    analysis_requested = Signal(object, object, int, object)
    lab_requested = Signal()
    lab_channels_requested = Signal()
    lab_batch_requested = Signal()
    lab_template_requested = Signal()
    lab_check_requested = Signal(object)
    lab_history_requested = Signal()
    statistics_requested = Signal(object, object, int)
    repeat_requested = Signal(object)
    layers_requested = Signal(object, object, int, object)
    legacy_requested = Signal()
    export_runs_requested = Signal()
    export_one_requested = Signal(object, object, object, str)
    external_metadata_requested = Signal(object)
    provenance_requested = Signal(object)
    simulation_requested = Signal(object, object, int, object, object)

    def __init__(self):
        super().__init__()
        self.report_templates = None
        self.active_index = {}
        self.has_plot = False
        self.has_run = False
        self.runs = []
        self.visible_run = None
        self.last_baseline = None
        self.last_other = None
        self.plot_pending = False
        self.rendered_region = None
        self.zoom_enabled = False
        page = QVBoxLayout(self)
        page.setContentsMargins(25, 23, 25, 23)
        page.setSpacing(13)
        top = QHBoxLayout()
        top.addLayout(header("Результаты", "Архив прогонов, графики и сравнение измерений"), 1)
        self.refresh = button("Обновить")
        self.refresh.clicked.connect(self.refresh_requested.emit)
        self.browse = button("Загрузить прогон…")
        self.browse.clicked.connect(self.choose_folder)
        top.addWidget(self.refresh)
        top.addWidget(self.browse)
        page.addLayout(top)
        filters_card = frame()
        filters = QVBoxLayout(filters_card)
        filters.setContentsMargins(14, 11, 14, 11)
        filters.setSpacing(9)
        runs = QHBoxLayout()
        self.run = QComboBox()
        self.compare = QComboBox()
        for chooser in (self.run, self.compare):
            chooser.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        runs.addWidget(label("Прогон", "secondary"))
        runs.addWidget(self.run, 1)
        runs.addWidget(label("Сравнить с", "secondary"))
        runs.addWidget(self.compare, 1)
        filters.addLayout(runs)
        choices = QHBoxLayout()
        self.instrument = QComboBox()
        self.series = QComboBox()
        self.series.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cycle = QComboBox()
        choices.addWidget(label("Прибор", "secondary"))
        choices.addWidget(self.instrument)
        choices.addWidget(label("Ряд", "secondary"))
        choices.addWidget(self.series, 1)
        choices.addWidget(label("Цикл", "secondary"))
        choices.addWidget(self.cycle)
        self.point_order = QComboBox()
        self.point_order.addItem("По порядку измерений", False)
        self.point_order.addItem("По исходным точкам", True)
        choices.addWidget(self.point_order)
        filters.addLayout(choices)
        self.detail = QComboBox()
        self.detail.setAccessibleName("Детализация графика")
        for value in (4000, 16000, PLOT_LIMIT):
            self.detail.addItem(str(value), value)
        self.detail.setCurrentIndex(1)
        self.detail.currentIndexChanged.connect(self.request_series)
        choices.addWidget(label("Точек на ряд", "secondary"))
        choices.addWidget(self.detail)
        page.addWidget(filters_card)
        controls = QHBoxLayout()
        self.summary = label("Выполните эксперимент или загрузите сохранённый прогон", "secondary")
        self.summary.setWordWrap(True)
        controls.addWidget(self.summary, 1)
        self.open_directory = button("Папка прогона")
        self.open_directory.clicked.connect(self.open_run_directory)
        controls.addWidget(self.open_directory)
        self.associations = button("Сопоставления…", parent=self)
        self.associations.clicked.connect(lambda: self.associations_requested.emit(self.visible_run)
                                          if self.visible_run else None)
        self.dataset_info = button("Сводка и столбцы…", parent=self)
        self.dataset_info.clicked.connect(lambda: self.dataset_requested.emit(self.visible_run, False)
                                          if self.visible_run else None)
        self.dataset_verify = button("Проверить данные", parent=self)
        self.dataset_verify.clicked.connect(lambda: self.dataset_requested.emit(self.visible_run, True)
                                            if self.visible_run else None)
        self.catalog = button("Каталог…")
        self.catalog.clicked.connect(self.catalog_requested.emit)
        controls.addWidget(self.catalog)
        self.full_table = button("Все строки…")
        self.full_table.clicked.connect(self.request_full_table)
        controls.addWidget(self.full_table)
        self.analysis_button = button("Анализ…")
        self.analysis_button.clicked.connect(self.request_analysis)
        controls.addWidget(self.analysis_button)
        self.stats_button = button("Качество…")
        self.stats_button.clicked.connect(self.request_statistics)
        controls.addWidget(self.stats_button)
        self.tools = button("Действия…")
        menu = QMenu(self.tools)
        for caption, handler in (("Собрать протокол", self.open_report),
                                 ("Сопоставления", self.associations.click),
                                 ("Сводка и столбцы", self.dataset_info.click),
                                 ("Проверить данные", self.dataset_verify.click),
                                 ("Добавить прогоны слоями", self.choose_layers),
                                 ("Закрепить эталон", self.save_reference),
                                 ("Сравнить с закреплённым эталоном", self.compare_reference),
                                 ("Экспорт сравнения с эталоном", self.export_reference_comparison),
                                 ("Применить и сохранить цепочку обработки", self.save_replay),
                                 ("Повторить анализ", self.replay),
                                 ("Сравнить синтетику и опыт", self.fit_simulation),
                                 ("Свести два способа измерения", self.compare_methods),
                                 ("Применить функцию к ряду…", self.lab_requested.emit),
                                 ("Многоканальный анализ…", self.lab_channels_requested.emit),
                                 ("Пакетный анализ…", self.lab_batch_requested.emit),
                                 ("Применить шаблон пакетного анализа…", self.lab_template_requested.emit),
                                 ("Проверка по шаблону анализа…", lambda: self.lab_check_requested.emit(self.visible_run)),
                                 ("Сводка проверок по шаблонам…", self.lab_history_requested.emit),
                                 ("Повторить конфигурацию", self.repeat_run),
                                 ("Открыть исходный прогон", self.open_repeat_source),
                                 ("Собрать обзор", self.bundle), ("Сохранить векторный график", self.save_vector),
                                 ("Открыть старый TXT", self.legacy_requested.emit),
                                 ("Импорт внешних метаданных…", lambda: self.external_metadata_requested.emit(self.visible_run)),
                                 ("Экспорт происхождения данных…", lambda: self.provenance_requested.emit(self.visible_run)),
                                 ("Экспорт в Excel", lambda: self.export_current("xlsx")),
                                 ("Экспорт в CSV", lambda: self.export_current("csv")),
                                 ("Экспорт в Parquet", lambda: self.export_current("parquet")),
                                 ("Экспортировать группу", self.export_runs_requested.emit)):
            menu.addAction(caption).triggered.connect(handler)
        self.tools.setMenu(menu)
        controls.addWidget(self.tools)
        self.export = button("График PNG")
        self.export.clicked.connect(self.save_plot)
        self.export.setEnabled(False)
        controls.addWidget(self.export)
        page.addLayout(controls)
        self.tabs = QTabWidget()
        self.tabs.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.tabs.setMinimumHeight(295)
        self.plot = PlotWidget(background="#101721")
        self.plot.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.plot.showGrid(x=True, y=True, alpha=0.28)
        for direction in ("left", "bottom"):
            axis = self.plot.getAxis(direction)
            axis.setPen("#52647a")
            axis.setTextPen("#a9bace")
        self.plot.getAxis("left").setWidth(70)
        self.plot.addLegend(offset=(-12, 12))
        self.tabs.addTab(self.plot, "График")
        self.linked_plot = PlotWidget(background="#101721")
        self.tabs.addTab(self.linked_plot, "Связанный график")
        self.tabs.setTabVisible(1, False)
        self.scope_region = None
        self.zoom_timer = QTimer(self)
        self.zoom_timer.setSingleShot(True)
        self.zoom_timer.setInterval(300)
        self.zoom_timer.timeout.connect(self.zoom_series)
        self.plot.getViewBox().sigRangeChangedManually.connect(self.schedule_zoom)
        self.active_annotations = []
        self.current_axis = ""
        self.axis_link = QSettings("RFE", "Analytics Studio").value("results_axis_link", "Отдельные", type=str)
        self.link_button = button("Связать масштаб…", parent=self)
        self.link_button.clicked.connect(self.choose_axis_link)
        menu.addAction("Связать масштаб").triggered.connect(self.link_button.click)
        self.mark_button = button("Отметить область…", parent=self)
        self.mark_button.clicked.connect(self.annotate)
        menu.addAction("Отметить область").triggered.connect(self.mark_button.click)
        self.jump_button = button("Перейти к событию…", parent=self)
        self.jump_button.clicked.connect(self.focus_region)
        menu.addAction("Перейти к событию").triggered.connect(self.jump_button.click)
        menu.addAction("Приблизить длинную трассу…").triggered.connect(self.focus_region)
        for control in (self.associations, self.dataset_info, self.dataset_verify, self.link_button,
                        self.mark_button, self.jump_button):
            control.hide()
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("Время", "Цикл", "Измерение", "X", "Значение"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tabs.addTab(self.table, "Таблица")
        page.addWidget(self.tabs, 1)
        self.run.currentIndexChanged.connect(self.choose_run)
        self.instrument.currentIndexChanged.connect(self.choose_instrument)
        self.series.currentIndexChanged.connect(self.choose_series)
        self.cycle.currentIndexChanged.connect(self.request_series)
        self.compare.currentIndexChanged.connect(self.request_series)
        self.point_order.currentIndexChanged.connect(self.request_series)
        self.set_available(True)

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Папка прогона")
        if path:
            self.folder_requested.emit(Path(path))

    def set_runs(self, runs, selected=None):
        previous = self.visible_run
        self.runs = runs
        self.run.blockSignals(True)
        self.run.clear()
        self.run.addItem("Выберите прогон", None)
        for run in runs:
            self.run.addItem(run.caption, run)
            details = [run.title, str(run.directory)]
            details.extend(f"{name}: {value}" for name, value in (
                ("Образец", run.sample), ("Оператор", run.operator), ("Заметки", run.notes),
            ) if value)
            self.run.setItemData(self.run.count() - 1, "\n".join(details), Qt.ItemDataRole.ToolTipRole)
        wanted = next((i for i, run in enumerate(runs, 1)
                       if run.directory == selected or (selected is None and previous == run)), 0)
        self.run.setCurrentIndex(wanted)
        self.run.blockSignals(False)
        self.fill_comparison()
        return self.run.currentData()

    def fill_comparison(self):
        run = self.run.currentData()
        previous = self.compare.currentData()
        self.compare.blockSignals(True)
        self.compare.clear()
        self.compare.addItem("Без сравнения", None)
        for option in self.runs:
            if run and option != run:
                self.compare.addItem(option.caption, option)
                self.compare.setItemData(self.compare.count() - 1, f"{option.title}\n{option.directory}",
                                         Qt.ItemDataRole.ToolTipRole)
        self.compare.setCurrentIndex(max(0, self.compare.findData(previous)))
        self.compare.blockSignals(False)

    def choose_run(self):
        self.reference_comparison = None
        self.fill_comparison()
        run = self.run.currentData()
        if run:
            self.index_requested.emit(run)
        else:
            self.set_index(None, {})

    def set_index(self, run, index):
        self.supersede_plot.emit()
        self.zoom_timer.stop()
        self.zoom_enabled = False
        self.last_baseline = self.last_other = None
        self.visible_run = run
        self.active_index = index
        self.has_run = bool(run)
        self.has_plot = False
        self.plot_pending = False
        self.plot.clear()
        self.linked_plot.clear()
        self.table.setRowCount(0)
        self.instrument.blockSignals(True)
        self.instrument.clear()
        self.instrument.addItems(list(dict.fromkeys(key.instrument for key in index)))
        self.instrument.blockSignals(False)
        if not index:
            self.summary.setText("В прогоне пока нет измерений" if run else "Выполните эксперимент или загрузите сохранённый прогон")
        self.choose_instrument()

    def choose_instrument(self):
        self.series.blockSignals(True)
        self.series.clear()
        instrument = self.instrument.sourceText()
        for series in self.active_index:
            if series.instrument == instrument:
                self.series.addItem(series.caption, series)
        self.series.blockSignals(False)
        self.choose_series()

    def choose_series(self):
        self.zoom_timer.stop()
        self.zoom_enabled = False
        self.scope_region = None
        selected = self.series.currentData()
        self.cycle.blockSignals(True)
        self.cycle.clear()
        if selected and selected.trace:
            for cycle in self.active_index[selected]:
                self.cycle.addItem(str(cycle), cycle)
        else:
            self.cycle.addItem("Все", 1)
        self.cycle.blockSignals(False)
        self.request_series()

    def request_series(self):
        self.reference_comparison = None
        run = self.run.currentData()
        series = self.series.currentData()
        if run and series and self.cycle.currentData() is not None:
            self.zoom_timer.stop()
            self.plot_pending = True
            self.export.setEnabled(False)
            self.mark_button.setEnabled(False)
            self.summary.setText("Загрузка области графика…")
            self.series_requested.emit(run, series, self.cycle.currentData(), self.compare.currentData(),
                                       self.point_order.currentData(), self.scope_region, self.detail.currentData())

    def schedule_zoom(self, axes):
        bounds = tuple(self.plot.getViewBox().viewRange()[0])
        if (axes[0] and self.zoom_enabled and self.run.isEnabled() and bounds != self.scope_region
                and all(isfinite(value) for value in bounds) and bounds[0] < bounds[1]):
            self.supersede_plot.emit()
            self.zoom_timer.start()
            self.plot_pending = True
            self.export.setEnabled(False)
            self.mark_button.setEnabled(False)
            self.summary.setText("Запрошен новый масштаб…")

    def zoom_series(self):
        if self.zoom_enabled and self.run.isEnabled():
            bounds = tuple(self.plot.getViewBox().viewRange()[0])
            self.scope_region = bounds
            self.request_series()

    def choose_axis_link(self):
        options = ("Отдельные", "Ось X", "Ось Y", "Оси X и Y")
        value, accepted = QInputDialog.getItem(self, "Связать масштаб", "Связь графиков совместимых рядов",
                                               options, options.index(self.axis_link) if self.axis_link in options else 0,
                                               editable=False)
        if accepted:
            self.axis_link = value
            QSettings("RFE", "Analytics Studio").setValue("results_axis_link", value)
            self.request_series()

    def focus_region(self):
        if not self.has_run or not self.run.isEnabled():
            return
        current = "" if self.scope_region is None else " ".join(map(str, self.scope_region))
        text, accepted = QInputDialog.getText(self, "Перейти к событию", "Границы окна X. Пустое поле возвращает весь ряд.",
                                               text=current)
        if not accepted:
            return
        try:
            interval = tuple(map(float, text.split()))
            if interval and (len(interval) != 2 or not all(isfinite(value) for value in interval)
                             or interval[0] >= interval[1]):
                raise ValueError("Введите две возрастающие границы X")
        except ValueError as error:
            QMessageBox.warning(self, "Перейти к событию", str(error))
            return
        self.scope_region = interval or None
        self.request_series()

    def annotation_key(self):
        series = self.series.currentData()
        return f"{series!r}|{self.cycle.currentData()}|{self.current_axis}"

    def annotate(self):
        if not self.has_plot or not self.visible_run:
            return
        text, accepted = QInputDialog.getText(self, "Отметить область", "Начало и конец X, цвет #RRGGBB, текст",
                                               text="0 1 #5599dd Заметка")
        if not accepted:
            return
        try:
            first, last, color, note = text.split(maxsplit=3)
            begin, end = float(first), float(last)
            if not isfinite(begin) or not isfinite(end) or begin >= end or not pg.mkColor(color).isValid():
                raise ValueError("Проверьте границы и цвет")
            path = self.visible_run.directory / "annotations.json"
            items = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            items.setdefault(self.annotation_key(), []).append({"begin": begin, "end": end, "color": color, "text": note})
            atomic_json(path, items)
            self.draw_annotations()
        except (OSError, ValueError, TypeError) as error:
            QMessageBox.warning(self, "Аннотация", str(error))

    def draw_annotations(self):
        for marker in self.active_annotations:
            self.plot.removeItem(marker)
        self.active_annotations.clear()
        if not self.visible_run:
            return
        path = self.visible_run.directory / "annotations.json"
        try:
            items = json.loads(path.read_text(encoding="utf-8")).get(self.annotation_key(), ())
            for entry in items:
                color = pg.mkColor(entry["color"])
                color.setAlpha(85)
                region = pg.LinearRegionItem((entry["begin"], entry["end"]), brush=color, movable=False)
                line = pg.InfiniteLine(pos=entry["begin"], label=entry["text"], movable=False)
                for marker in (region, line):
                    self.plot.addItem(marker, ignoreBounds=True)
                    self.active_annotations.append(marker)
        except (OSError, ValueError, TypeError, KeyError):
            return

    def request_full_table(self):
        run = self.run.currentData()
        series = self.series.currentData()
        if run and series:
            self.full_table_requested.emit(run, series, self.cycle.currentData() or 1)

    def request_analysis(self):
        run = self.run.currentData()
        series = self.series.currentData()
        if run and series:
            self.analysis_requested.emit(run, series, self.cycle.currentData() or 1, self.compare.currentData())

    def request_statistics(self):
        run = self.run.currentData()
        series = self.series.currentData()
        if run and series:
            self.statistics_requested.emit(run, series, self.cycle.currentData() or 1)

    def set_available(self, enabled):
        for control in (self.refresh, self.browse, self.run):
            control.setEnabled(enabled)
        self.tools.setEnabled(enabled)
        for control in (self.compare, self.instrument, self.series, self.cycle, self.detail):
            control.setEnabled(enabled and self.has_run)
        selected = self.series.currentData()
        self.point_order.setEnabled(enabled and bool(selected) and not selected.trace)
        self.export.setEnabled(enabled and self.has_plot and not self.plot_pending)
        self.open_directory.setEnabled(enabled and self.has_run)
        self.associations.setEnabled(enabled and self.has_run)
        self.dataset_info.setEnabled(enabled and self.has_run)
        self.dataset_verify.setEnabled(enabled and self.has_run)
        self.catalog.setEnabled(enabled)
        self.full_table.setEnabled(enabled and self.has_run)
        self.analysis_button.setEnabled(enabled and self.has_run)
        self.stats_button.setEnabled(enabled and self.has_run)
        self.mark_button.setEnabled(enabled and self.has_plot and not self.plot_pending)
        self.jump_button.setEnabled(enabled and self.has_run)

    def show_series(self, run, series, baseline, comparison, other, note):
        self.last_baseline, self.last_other = baseline, other
        self.rendered_region = self.scope_region
        self.plot_pending = False
        self.zoom_enabled = bool(self.scope_region or any(
            data and data.numeric > len(data.x) for data in (baseline, other)))
        self.plot.clear()
        self.has_plot = bool(baseline.x or (other and other.x))
        self.current_axis = baseline.axis_x or series.axis_x
        self.plot.setLabel("bottom", self.current_axis)
        self.plot.setLabel("left", series.axis_y)
        if baseline.x:
            self.plot.plot(baseline.x, baseline.y, name="Прогон", pen=pg.mkPen("#65dec0", width=1.6),
                           symbol="o" if len(baseline.x) < 32 else None, symbolSize=5)
        linked = bool(other and other.x and self.axis_link != "Отдельные")
        self.tabs.setTabVisible(1, linked)
        self.linked_plot.clear()
        self.linked_plot.setXLink(self.plot if linked and self.axis_link in ("Ось X", "Оси X и Y") else None)
        self.linked_plot.setYLink(self.plot if linked and self.axis_link in ("Ось Y", "Оси X и Y") else None)
        if other and other.x:
            pen = pg.mkPen("#ffbc78", width=1.4, style=Qt.PenStyle.DashLine)
            target = self.linked_plot if linked else self.plot
            target.plot(other.x, other.y, name="Сравнение", pen=pen,
                        symbol="t" if len(other.x) < 32 else None, symbolSize=5)
            if linked:
                target.setLabel("bottom", self.current_axis)
                target.setLabel("left", series.axis_y)
        if self.scope_region:
            self.plot.setXRange(*self.scope_region, padding=0)
        else:
            self.plot.enableAutoRange()
        self.draw_annotations()
        self.table.setHorizontalHeaderLabels(("Время", "Цикл", "Измерение", baseline.axis_x or series.axis_x, series.axis_y))
        self.table.setRowCount(len(baseline.rows))
        for index, row in enumerate(baseline.rows):
            for column, value in enumerate(row):
                self.table.setItem(index, column, QTableWidgetItem(value))
        message = f"{run.status} · записей: {baseline.total}"
        if baseline.numeric:
            message += f"  ·  min {baseline.minimum:.6g}   среднее {baseline.mean:.6g}   max {baseline.maximum:.6g}"
        if baseline.total > len(baseline.rows):
            message += f"  ·  таблица: первые {len(baseline.rows)}"
        if baseline.numeric > len(baseline.x):
            message += f"  ·  график: {len(baseline.x)} точек"
        if comparison:
            message += f"  ·  {note or f'сравнение: {other.total} записей'}"
        if self.rendered_region:
            message += f"  ·  X: {self.rendered_region[0]:.6g} … {self.rendered_region[1]:.6g}"
        self.summary.setText(message)
        self.summary.setToolTip(message)

    def repeat_run(self):
        if self.visible_run:
            self.repeat_requested.emit(self.visible_run)

    def chosen_series(self):
        run, series, cycle = self.visible_run, self.series.currentData(), self.cycle.currentData()
        if not run or not series:
            raise ValueError("Выберите прогон и ряд")
        return run, series, cycle

    def choose_layers(self):
        try:
            run, series, cycle = self.chosen_series()
        except ValueError as error:
            QMessageBox.warning(self, "Многорядное сравнение", str(error))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Добавить прогоны слоями")
        layout = QVBoxLayout(dialog)
        listing = QListWidget()
        listing.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        choices = [item for item in self.runs if item != run]
        listing.addItems([item.caption for item in choices])
        layout.addWidget(listing)
        action = button("Наложить")
        action.clicked.connect(dialog.accept)
        layout.addWidget(action)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            selected = listing.selectedIndexes()
            if len(selected) >= MAX_LAYERS:
                QMessageBox.information(self, "Многорядное сравнение",
                                        tr("Выберите до {0} дополнительных прогонов.").format(MAX_LAYERS - 1))
                return
            self.layers_requested.emit(run, series, cycle, [choices[index.row()] for index in selected])

    def show_layers(self, run, series, layers):
        self.supersede_plot.emit()
        self.zoom_timer.stop()
        self.zoom_enabled = self.plot_pending = False
        self.last_baseline = layers[0][1] if layers else None
        self.last_other = None
        self.current_axis = series.axis_x
        self.rendered_region = None
        self.plot.clear()
        self.linked_plot.clear()
        self.tabs.setTabVisible(1, False)
        self.plot.setLabel("bottom", series.axis_x)
        self.plot.setLabel("left", series.axis_y)
        for index, (caption, data) in enumerate(layers):
            self.plot.plot(data.x, data.y, name=f"{index + 1} · {caption}", pen=pg.intColor(index, hues=12))
        self.has_plot = any(data.x for _, data in layers)
        self.plot.enableAutoRange()
        self.summary.setText(tr("Слоёв: {0} · на экране {1} точек").format(len(layers), sum(len(data.x) for _, data in layers)))
        self.draw_annotations()

    def save_reference(self):
        try:
            run, series, cycle = self.chosen_series()
            label, ok = QInputDialog.getText(self, "Закрепить эталон", "Имя эталона", text=run.title)
            if not ok:
                return
            tolerance, ok = QInputDialog.getDouble(self, "Закрепить эталон", "Абсолютный допуск", 0.1, 0, 1e12, 9)
            if not ok:
                return
            name, _ = QFileDialog.getSaveFileName(self, "Сохранить эталон", "reference.json", "JSON (*.json)")
            if not name:
                return
            self.reference_requested.emit("save", run, series, cycle, self.scope_region,
                                          bool(self.point_order.currentData()), name, (label, tolerance))
        except ValueError as error:
            QMessageBox.warning(self, "Эталонный ряд", str(error))

    def compare_reference(self):
        try:
            run, series, cycle = self.chosen_series()
            path, _ = QFileDialog.getOpenFileName(self, "Выбрать эталон", "", "JSON (*.json)")
            if not path:
                return
            self.reference_requested.emit("compare", run, series, cycle, self.scope_region,
                                          bool(self.point_order.currentData()), path, None)
        except ValueError as error:
            QMessageBox.warning(self, "Эталонный ряд", str(error))

    def show_reference_comparison(self, comparison):
        self.supersede_plot.emit()
        self.zoom_timer.stop()
        self.zoom_enabled = self.plot_pending = False
        self.last_other = None
        self.rendered_region = None
        self.linked_plot.clear()
        self.tabs.setTabVisible(1, False)
        self.reference_comparison = comparison
        values = comparison.plot_points()
        self.plot.clear()
        self.plot.setLabel("bottom", comparison.metadata["axis_x"])
        self.plot.setLabel("left", comparison.metadata["axis_y"])
        self.plot.plot(values[:, 0], values[:, 1], name=tr("Измерено"), pen="#65dec0")
        self.plot.plot(values[:, 0], values[:, 2], name=comparison.metadata["reference_label"], pen="#ffbc78")
        self.plot.plot(values[:, 0], values[:, 3], name=tr("Разность"), pen="#b59cf0")
        stats = comparison.metadata
        message = tr("Сопоставлено: {0} · вне допуска: {1} · вне диапазона: {2}").format(
            stats["compared"], stats["failed"], stats["outside"])
        if stats["reference_version"] == 1:
            message += " · " + tr("Для эталона v1 полнота исходных отсчётов неизвестна")
        self.summary.setText(message)
        self.draw_annotations()

    def export_reference_comparison(self):
        comparison = getattr(self, "reference_comparison", None)
        if comparison is None:
            QMessageBox.information(self, "Эталонный ряд", "Сначала выполните сравнение с эталоном")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт сравнения с эталоном", "reference-comparison.zip",
                                             "ZIP (*.zip)")
        if path:
            self.reference_requested.emit("export", None, None, 0, None, False, path, comparison)

    def save_replay(self):
        from .reproducibility import Replay
        try:
            run, series, cycle = self.chosen_series()
            text, accepted = QInputDialog.getMultiLineText(self, "Цепочка обработки",
                "Операции JSON: window, baseline, normalize.",
                '[{"kind":"baseline","bins":20,"quantile":0.1,"degree":2}]')
            if not accepted:
                return
            source = run.directory / "results.csv"
            chain = Replay(str(source), vars(series), cycle, file_digest(source), tuple(json.loads(text)),
                           region=self.scope_region, restore_order=bool(self.point_order.currentData()))
            x, y = chain.process(self.last_baseline.x, self.last_baseline.y)
            path, _ = QFileDialog.getSaveFileName(self, "Сохранить анализ", "analysis-chain.json", "JSON (*.json)")
            if path:
                chain.save(path)
            self.plot.plot(x, y, name="После обработки", pen="#d9a8ff")
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            QMessageBox.warning(self, "Цепочка обработки", str(error))

    def replay(self):
        from .reproducibility import Replay
        try:
            run, series, cycle = self.chosen_series()
            path, _ = QFileDialog.getOpenFileName(self, "Повторить анализ", "", "JSON (*.json)")
            if not path:
                return
            replay = Replay.load(path, run.directory / "results.csv", series, cycle)
            data = read_series(run.directory, series, cycle, replay.restore_order, replay.region)
            x, y = replay.process(data.x, data.y)
            self.plot.plot(x, y, name=f"Обработка v{replay.version}", pen="#d9a8ff")
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            QMessageBox.warning(self, "Повторить анализ", str(error))

    def fit_simulation(self):
        try:
            run, series, cycle = self.chosen_series()
            comparison = self.compare.currentData()
            if not comparison or not (run.demo or comparison.demo) or not series.trace or cycle is None:
                raise ValueError("Выберите два прогона, включая виртуальный, и один ряд с осью X")
            self.simulation_requested.emit(run, series, cycle, comparison, self.scope_region)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Сравнение симуляции", str(error))

    def compare_methods(self):
        from .methods import compare_methods
        try:
            run, first, cycle = self.chosen_series()
            comparison = self.compare.currentData()
            if not (first.trace and comparison and first.axis_x.strip().casefold() in {"частота, гц", "frequency, hz", "frequency (hz)"}):
                raise ValueError("Выберите два прогона и ряд с частотной осью")
            comparison_index = index_run(comparison.directory)
            choices = [item for item in comparison_index if item.trace and
                       (item.axis_x, item.axis_y) == (first.axis_x, first.axis_y)]
            if not choices:
                raise ValueError("Оси и единицы выбранных методик не совпадают")
            labels = [f"{i + 1} · {item.instrument} · {item.caption}" for i, item in enumerate(choices)]
            name, accepted = QInputDialog.getItem(self, "Сравнение методик", "Ряд второго прогона", labels, 0, False)
            if not accepted:
                return
            second = choices[labels.index(name)]
            cycles = [str(value) for value in comparison_index[second]]
            second_cycle, accepted = QInputDialog.getItem(self, "Сравнение методик", "Цикл второго прогона", cycles,
                                                          cycles.index(str(cycle)) if str(cycle) in cycles else 0, False)
            if not accepted:
                return
            indicators = {"Среднеквадратичное отклонение": "rmse", "Медиана разности": "median_delta",
                          "Максимальное абсолютное отклонение": "max_absolute_delta"}
            captions = {tr(title): key for title, key in indicators.items()}
            indicator, accepted = QInputDialog.getItem(self, "Сравнение методик", "Показатель", list(captions), 0, False)
            if not accepted:
                return
            tolerance, accepted = QInputDialog.getDouble(self, "Сравнение методик", "Относительный допуск оси X, %",
                                                          0.01, 0, 10, 5)
            if not accepted:
                return
            second_cycle = int(second_cycle)
            report = compare_methods(read_series(run.directory, first, cycle, exact_limit=250_000),
                                     read_series(comparison.directory, second, second_cycle, exact_limit=250_000),
                                     tolerance / 100, captions[indicator])
            sources = []
            for item, series, selected_cycle in ((run, first, cycle), (comparison, second, second_cycle)):
                recipe = item.directory / "recipe.json"
                document = json.loads(recipe.read_text(encoding="utf-8-sig")) if recipe.is_file() else {}
                steps = document.get("steps", ())
                number = int(series.step)
                step = steps[number - 1] if 1 <= number <= len(steps) else {}
                runtime = None
                journal = item.directory / "journal.jsonl"
                if journal.is_file():
                    with journal.open(encoding="utf-8-sig") as stream:
                        for line in stream:
                            event = json.loads(line)
                            if event.get("event") == "step" and (event.get("cycle"), event.get("step")) == (
                                selected_cycle, number
                            ):
                                runtime = event.get("args")
                                break
                sources.append({"run": item.title, "archive": item.directory.name, "cycle": selected_cycle,
                                "step": number, "revision": document.get("revision") or None,
                                "method_version": step.get("origin") or None,
                                "settings": runtime if runtime is not None else step.get("args"),
                                "recipe_sha256": file_digest(recipe) if recipe.is_file() else None,
                                "results_sha256": file_digest(item.directory / "results.csv")})
            report.update(x_axis=first.axis_x, y_axis=first.axis_y, sources=sources)
            path, _ = QFileDialog.getSaveFileName(self, "Сохранить сопоставление методик", "comparison.json", "JSON (*.json)")
            if path:
                atomic_json(Path(path), report)
                self.summary.setText(f"Методики · сопоставлено {report['matched']} точек · {indicator} {report['value']:.6g}")
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Сравнение методик", str(error))

    def open_report(self):
        if not self.visible_run:
            return
        from .report_dialog import ReportDialog
        figure = b""
        if self.has_plot:
            file = QBuffer()
            file.open(QIODevice.OpenModeFlag.WriteOnly)
            image = ImageExporter(self.plot.getPlotItem()).export(toBytes=True)
            if image is not None and image.save(file, "PNG"):
                figure = bytes(file.data())
        try:
            ReportDialog(self, self.visible_run, figure, self.report_templates).exec()
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Протокол", str(error))

    def bundle(self):
        from .reproducibility import ReviewSelection
        from .localization import tr
        try:
            run, series, cycle = self.chosen_series()
            choices = [item for item, cycles in self.active_index.items()
                       if item.axis_x == series.axis_x and item.trace == series.trace and
                       (not item.trace or cycle in cycles)]
            dialog = QDialog(self)
            dialog.setWindowTitle("Ряды для обзора")
            dialog.resize(625, 425)
            layout = QVBoxLayout(dialog)
            listing = QListWidget()
            listing.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
            listing.addItems([f"{item.instrument} · {tr(item.caption)}" for item in choices])
            listing.setCurrentRow(choices.index(series))
            layout.addWidget(listing)
            comparison = self.compare.currentData()
            include_comparison = QCheckBox("Добавить совместимые ряды второго прогона")
            include_comparison.setEnabled(comparison is not None)
            layout.addWidget(include_comparison)
            next_button = button("Далее")
            next_button.clicked.connect(dialog.accept)
            layout.addWidget(next_button)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            selected = [choices[item.row()] for item in listing.selectedIndexes()]
            add_other = comparison is not None and include_comparison.isChecked()
            if not 1 <= len(selected) * (2 if add_other else 1) <= 8:
                raise ValueError("Выберите от одного до восьми рядов")
            initial = "" if self.scope_region is None else " ".join(map(str, self.scope_region))
            region, accepted = QInputDialog.getText(self, "Собрать обзор",
                                                      "Общий диапазон X. Пустое поле сохраняет весь ряд.", text=initial)
            if not accepted:
                return
            limits = tuple(map(float, region.split()))
            if limits and (len(limits) != 2 or not all(isfinite(value) for value in limits) or limits[0] >= limits[1]):
                raise ValueError("Введите две возрастающие границы X")
            comment, accepted = QInputDialog.getMultiLineText(self, "Собрать обзор", "Комментарий к обзору")
            if not accepted:
                return
            path, _ = QFileDialog.getSaveFileName(self, "Сохранить обзор", "review.zip", "ZIP (*.zip)")
            if path:
                restore = bool(self.point_order.currentData())
                selections = tuple(ReviewSelection(item, cycle, limits or None, restore, other)
                                   for other in ((None, comparison) if add_other else (None,)) for item in selected)
                self.review_requested.emit(path, run, selections, comment)
        except ValueError as error:
            QMessageBox.warning(self, "Собрать обзор", str(error))

    def open_repeat_source(self):
        if not self.visible_run:
            return
        from .run_repeat import linked_run
        try:
            source = linked_run(self.visible_run.directory)
            if source is not None:
                self.folder_requested.emit(source)
            else:
                QMessageBox.information(self, "Исходный прогон", "Связь с исходным прогоном отсутствует")
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Исходный прогон", str(error))

    def open_run_directory(self):
        if self.visible_run:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.visible_run.directory)))

    def save_plot(self):
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт графика", "results.png", "PNG (*.png)")
        if path:
            try:
                exporter = ImageExporter(self.plot.getPlotItem())
                exporter.parameters()["width"] = 1600
                exporter.export(path)
            except Exception as error:
                QMessageBox.warning(self, "Экспорт графика", str(error))

    def export_current(self, format_name):
        if self.visible_run:
            self.export_one_requested.emit(self.visible_run, self.series.currentData(), self.cycle.currentData(), format_name)

    def save_vector(self):
        from .vector_plot import export_vector
        try:
            run, series, cycle = self.chosen_series()
            chosen, accepted = QInputDialog.getText(self, "Векторный график",
                "Ширина, высота, цвет фона и шрифт", text="1000 610 #ffffff Sans Serif")
            if not accepted:
                return
            fields = chosen.split(maxsplit=3)
            if len(fields) not in (3, 4):
                raise ValueError("Укажите ширину, высоту и цвет фона")
            width, height, background = fields[:3]
            font = fields[3] if len(fields) == 4 else "Sans Serif"
            path, selected = QFileDialog.getSaveFileName(self, "Векторный график", "plot.svg", "SVG (*.svg);;PDF (*.pdf)")
            if not path:
                return
            if not Path(path).suffix:
                path += ".pdf" if selected.startswith("PDF") else ".svg"
            annotations = run.directory / "annotations.json"
            notes = json.loads(annotations.read_text(encoding="utf-8")).get(self.annotation_key(), ()) if annotations.is_file() else ()
            from .localization import tr
            export_vector(path, self.last_baseline.x, self.last_baseline.y, (tr(self.current_axis), tr(series.axis_y)),
                          f"{run.title} · {tr(series.caption)}", width=int(width), height=int(height), font=font,
                          background=background, annotations=notes,
                          subtitle=f"{run.directory.name} · {tr('Цикл')} {cycle}" if series.trace else run.directory.name)
        except (OSError, ValueError, TypeError, AttributeError) as error:
            QMessageBox.warning(self, "Векторный график", str(error))
