from functools import lru_cache
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QMimeData, Qt, Signal
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QScrollArea, QSizePolicy,
    QTableView, QVBoxLayout, QWidget,
)
from .localized_widgets import PlotWidget
from .localization import tr
from .localized_widgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
    QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTableWidget,
)

from .experiment import Step
from .flow import READ_ONLY
from .formulas import Calculation, compile_formula, ordered_calculations
from .model import ACTIONS, NAMES
from .planning import Limit
from .reading_sources import ReadingSource


SUBTITLES = {
    "e7": "Иммитанс · USB / COM",
    "s100": "Спектрометр · USB / CCD SDK",
    "owon": "Источник питания · USB / RS-232 / LAN",
    "gw": "Измеритель импеданса · RS-232",
    "rigol": "Осциллограф · USB / LAN",
    "dmm": "Измерение напряжения, тока, сопротивления и частоты",
    "scope": "Каналы, скалярные измерения и осциллограммы по профилю",
    "supply": "Напряжение, ток, мощность и состояние выхода",
    "generator": "Форма, частота, амплитуда, смещение и состояние выхода",
    "scpi": "Идентификация и одиночный запрос SCPI",
}

GLYPHS = {"e7": "Ω", "s100": "λ", "owon": "⎓", "gw": "L", "rigol": "∿",
          "dmm": "V", "scope": "∿", "supply": "⎓", "generator": "f", "scpi": "↔"}
ACCENTS = {"e7": "#44d7b6", "s100": "#8fda73", "owon": "#ffbd73", "gw": "#73afff", "rigol": "#ffdc79",
           "dmm": "#8cd7ff", "scope": "#ffdc79", "supply": "#ffbd73", "generator": "#b2a7ff", "scpi": "#9ccad3"}


def label(text, style=""):
    widget = QLabel(text)
    if style:
        widget.setObjectName(style)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    return widget


def button(text, style="", parent=None):
    widget = QPushButton(text, parent)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if style:
        widget.setObjectName(style)
    return widget


def frame(style="card"):
    widget = QFrame()
    widget.setObjectName(style)
    return widget


def scroll(content):
    wrapper = QScrollArea()
    wrapper.setWidgetResizable(True)
    wrapper.setFrameShape(QFrame.Shape.NoFrame)
    wrapper.setWidget(content)
    return wrapper


def header(title, description):
    layout = QVBoxLayout()
    layout.setSpacing(3)
    layout.addWidget(label(title, "pageTitle"))
    layout.addWidget(label(description, "secondary"))
    return layout


class StepRows(QAbstractTableModel):
    HEADERS = ("Прибор", "Действие", "Подключение", "Настройки", "Состояние")

    def __init__(self, parent):
        super().__init__(parent)
        self.count = 0
        self.revision = 0
        self.pending = None
        self.render = None
        self.states = {}
        self.text = lru_cache(maxsize=256)(self.text_row)

    def reset_rows(self, count, render):
        self.beginResetModel()
        self.revision += 1
        self.pending = None
        self.count = count
        self.render = render
        self.states.clear()
        self.text.cache_clear()
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.count

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role):
        if role == Qt.ItemDataRole.DisplayRole:
            return tr(self.HEADERS[section]) if orientation == Qt.Orientation.Horizontal else section + 1

    def text_row(self, row):
        return self.render(row)

    def data(self, index, role):
        if not index.isValid():
            return None
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
            if index.column() == 4:
                row = index.row()
                if row in self.states:
                    return tr(self.states[row])
                if self.pending is not None:
                    return tr("Ожидает" if self.pending(row) else "Пропуск")
            return tr(self.text(index.row())[index.column()])

    def reset_status(self, pending):
        self.pending = pending
        self.states.clear()
        if self.count:
            self.dataChanged.emit(self.index(0, 4), self.index(self.count - 1, 4))

    def set_status(self, row, state):
        if 0 <= row < self.count:
            self.states[row] = state
            index = self.index(row, 4)
            self.dataChanged.emit(index, index)


class StepTable(QTableView):
    reordered = Signal(int, int, int)
    drag_rejected = Signal(str)
    mime = "application/x-rfe-step-row"

    def __init__(self):
        super().__init__()
        self.setModel(StepRows(self))
        self.drag_rows = None
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QTableWidget.DragDropMode.InternalMove)

    def currentRow(self):
        return self.currentIndex().row()

    def startDrag(self, supported_actions):
        rows = sorted(index.row() for index in self.selectionModel().selectedRows())
        if not rows:
            return
        if rows[-1] - rows[0] + 1 != len(rows):
            self.drag_rejected.emit("Для перетаскивания выделите соседние шаги.")
            return
        data = QMimeData()
        data.setData(self.mime, b"steps")
        drag = QDrag(self)
        drag.setMimeData(data)
        self.drag_rows = self.model().revision, rows[0], rows[-1] + 1
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self.drag_rows = None

    def dragEnterEvent(self, event):
        if event.source() is self and event.mimeData().hasFormat(self.mime):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if event.source() is self and event.mimeData().hasFormat(self.mime):
            event.acceptProposedAction()

    def dropEvent(self, event):
        if event.source() is not self or not event.mimeData().hasFormat(self.mime):
            return
        if self.drag_rows is None or self.drag_rows[0] != self.model().revision:
            self.drag_rejected.emit("Сценарий изменился во время перетаскивания. Выберите шаги снова.")
            event.ignore()
            return
        _, first, end = self.drag_rows
        y = event.position().toPoint().y()
        target = self.rowAt(y)
        if target < 0:
            target = self.model().rowCount()
        elif y > self.visualRect(self.model().index(target, 0)).center().y():
            target += 1
        if not first <= target <= end:
            self.reordered.emit(first, end, target)
        event.acceptProposedAction()


class Parameters(QWidget):
    def __init__(self):
        super().__init__()
        self.form = QFormLayout(self)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setSpacing(9)
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.fields = {}
        self.form_rows = {}

    def show_action(self, kind, action, values=None):
        self.fields.clear()
        self.form_rows.clear()
        while self.form.rowCount():
            self.form.removeRow(0)
        for parameter in ACTIONS[kind][action].parameters:
            value = (values or {}).get(parameter.key, parameter.default)
            if parameter.choices:
                editor = QComboBox()
                for choice in parameter.choices:
                    captions = {"log": "Логарифмическая", "linear": "Линейная",
                                "S": "Последовательная", "P": "Параллельная"}
                    if parameter.key == "range_mode":
                        captions = {"default": "По профилю", "auto": "Авто"}
                    if parameter.key == "correction":
                        captions = {"open": "OPEN", "short": "SHORT", "load": "LOAD · Studio"}
                    editor.addItem(captions.get(choice, str(choice)), choice)
                editor.setCurrentIndex(max(0, editor.findData(value)))
                field = editor
            else:
                editor = QLineEdit(str(value))
                if parameter.limits is not None and parameter.unit:
                    editor.setPlaceholderText(f"Число или значение с единицей · {parameter.unit}")
                    editor.setToolTip(f"Без суффикса используется {parameter.unit}. Можно указать совместимую единицу.")
                if parameter.key in ("calibration", "dark_file", "load_file"):
                    field = QWidget()
                    row = QHBoxLayout(field)
                    row.setContentsMargins(0, 0, 0, 0)
                    editor.setPlaceholderText({"calibration": "Таблица или паспорт JSON",
                                               "dark_file": "Эталонный фон JSON",
                                               "load_file": "Поправка LOAD (JSON)"}[parameter.key])
                    browse = button("…")
                    browse.clicked.connect(lambda checked=False, target=editor, key=parameter.key, active=action:
                                           self.select_file(target, key, active))
                    row.addWidget(editor)
                    row.addWidget(browse)
                else:
                    field = editor
            self.fields[parameter.key] = (parameter, editor)
            self.form.addRow(parameter.label, field)
            self.form_rows[parameter.key] = field
        if kind == "gw" and action == "correction":
            selector = self.fields["correction"][1]

            def show_load_settings():
                load = selector.currentData() == "load"
                for key, field in self.form_rows.items():
                    if key.startswith("load_"):
                        self.form.setRowVisible(field, load)
                    elif key == "trigger_timeout":
                        self.form.setRowVisible(field, not load)

            selector.currentIndexChanged.connect(show_load_settings)
            show_load_settings()

    @staticmethod
    def select_file(editor, key, action):
        ancestor = editor.parentWidget()
        directory = Path.cwd()
        while ancestor is not None:
            project = getattr(ancestor, "project", None)
            if project:
                directory = project.resources
                break
            ancestor = ancestor.parentWidget()
        if key == "load_file" and action == "correction":
            path, _ = QFileDialog.getSaveFileName(editor, "Новый файл поправки LOAD", str(directory), "JSON (*.json)")
        elif key == "load_file":
            path, _ = QFileDialog.getOpenFileName(editor, "Выбрать поправку LOAD", str(directory), "JSON (*.json)")
        elif key == "dark_file" and action == "background":
            path, _ = QFileDialog.getSaveFileName(editor, "Сохранить эталонный фон", str(directory), "Фон (*.json)")
        elif key == "dark_file":
            path, _ = QFileDialog.getOpenFileName(editor, "Выбрать эталонный фон", str(directory), "Фон (*.json)")
        else:
            path, _ = QFileDialog.getOpenFileName(editor, "Калибровка S-100", str(directory),
                                                  "Калибровка (*.txt *.json);;Все файлы (*)")
        if path:
            editor.setText(path)

    def values(self):
        result = {}
        for key, (parameter, editor) in self.fields.items():
            if isinstance(editor, QComboBox):
                result[key] = editor.currentData()
            else:
                value = editor.text()
                result[key] = value.replace(",", ".") if parameter.limits else value
        return result


class StepDialog(QDialog):
    def __init__(self, devices, parent, step=None, roles=(), variables=(), previous=()):
        super().__init__(parent)
        self.setWindowTitle("Настройки шага" if step else "Добавить шаг")
        self.setMinimumWidth(530)
        self.devices = devices
        self.roles = roles
        self.variables = variables
        self.bindings = {}
        self.previous = previous
        self.sources = {}
        self.formulas = {}
        self.calculations = ()
        self.monitor = None
        self.retry = None
        self.origin = step.origin if step else ""
        self.step_id = step.id if step else ""
        self.step = None
        self.kind = QComboBox()
        self.action = QComboBox()
        self.target = QComboBox()
        self.parameters = Parameters()
        self.enabled = QCheckBox("Выполнять шаг")
        self.enabled.setChecked(True if step is None else step.enabled)
        self.limit_enabled = QCheckBox("Проверить допуск")
        self.limit_parameter = QLineEdit()
        self.limit_parameter.setPlaceholderText("Имя из показаний, например |Z| или Vpp")
        self.limit_from = QLineEdit()
        self.limit_to = QLineEdit()
        self.limit_stop = QCheckBox("Остановить эксперимент при выходе за допуск")
        self.limit_stop.setChecked(True)
        self.limit_box = QWidget()
        limit_form = QFormLayout(self.limit_box)
        limit_form.setContentsMargins(0, 0, 0, 0)
        limit_form.addRow("Параметр", self.limit_parameter)
        limit_form.addRow("Минимум", self.limit_from)
        limit_form.addRow("Максимум", self.limit_to)
        limit_form.addRow(self.limit_stop)
        self.limit_box.hide()
        self.limit_enabled.toggled.connect(self.limit_box.setVisible)
        for kind, name in NAMES.items():
            self.kind.addItem(name, kind)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.setSpacing(13)
        layout.addLayout(header("Шаг эксперимента", "Выберите прибор, действие и его настройки"))
        row = QFormLayout()
        row.addRow("Прибор", self.kind)
        row.addRow("Действие", self.action)
        row.addRow("Подключение", self.target)
        layout.addLayout(row)
        layout.addWidget(self.parameters)
        variable_row = QHBoxLayout()
        self.variable_note = label("", "secondary")
        self.variable_note.setWordWrap(True)
        self.bind_button = button("Связать с переменной…")
        self.bind_button.clicked.connect(self.edit_binding)
        self.source_button = button("Подставить показание…")
        self.source_button.clicked.connect(self.edit_source)
        variable_row.addWidget(self.variable_note, 1)
        variable_row.addWidget(self.bind_button)
        variable_row.addWidget(self.source_button)
        layout.addLayout(variable_row)
        calculation_row = QHBoxLayout()
        self.formula_button = button("Редактор формулы…")
        self.formula_button.clicked.connect(self.edit_formula)
        self.columns_button = button("Вычисляемые значения…")
        self.columns_button.clicked.connect(self.edit_calculations)
        self.reaction_button = button("Реакция шага…")
        self.reaction_button.clicked.connect(self.edit_reaction)
        calculation_row.addWidget(self.formula_button)
        calculation_row.addWidget(self.columns_button)
        calculation_row.addWidget(self.reaction_button)
        calculation_row.addStretch()
        layout.addLayout(calculation_row)
        options = QHBoxLayout()
        options.addWidget(self.enabled)
        options.addWidget(self.limit_enabled)
        layout.addLayout(options)
        layout.addWidget(self.limit_box)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = button("Отмена")
        save = button("Сохранить шаг", "primary")
        actions.addWidget(cancel)
        actions.addWidget(save)
        layout.addLayout(actions)
        self.kind.currentIndexChanged.connect(self.update_kind)
        self.action.currentIndexChanged.connect(self.update_action)
        cancel.clicked.connect(self.reject)
        save.clicked.connect(self.accept_step)
        if step:
            self.kind.setCurrentIndex(self.kind.findData(step.kind))
        self.update_kind()
        if step:
            self.action.setCurrentIndex(self.action.findData(step.action))
            if step.target and self.target.findData(step.target) < 0:
                self.target.addItem(step.target, step.target)
            self.target.setCurrentIndex(max(0, self.target.findData(step.target)))
            self.parameters.show_action(step.kind, step.action, {**step.args, **step.unit_inputs})
            self.bindings = dict(step.bindings)
            self.sources = dict(step.sources)
            self.formulas = dict(step.formulas)
            self.calculations = step.calculations
            self.monitor, self.retry = step.monitor, step.retry
            self.refresh_bindings()
            if step.limit:
                self.limit_enabled.setChecked(True)
                self.limit_parameter.setText(step.limit.parameter)
                self.limit_from.setText("" if step.limit.minimum is None else str(step.limit.minimum))
                self.limit_to.setText("" if step.limit.maximum is None else str(step.limit.maximum))
                self.limit_stop.setChecked(step.limit.stop_on_fail)

    def update_kind(self):
        kind = self.kind.currentData()
        self.action.blockSignals(True)
        self.action.clear()
        for action, spec in ACTIONS[kind].items():
            self.action.addItem(spec.label, action)
        self.action.blockSignals(False)
        self.target.clear()
        self.target.addItem("Автовыбор", "")
        self.target.setEnabled(kind != "wait")
        self.limit_enabled.setEnabled(kind != "wait")
        if kind == "wait":
            self.limit_enabled.setChecked(False)
        for device in self.devices:
            if device.kind == kind:
                self.target.addItem(device.label, device.stable_id or device.address)
        for role in self.roles:
            if role.kind == kind:
                self.target.addItem(f"Роль · {role.name}", role.key)
        self.update_action()

    def update_action(self):
        self.bindings.clear()
        self.sources.clear()
        self.formulas.clear()
        self.calculations = ()
        self.monitor, self.retry = None, None
        self.parameters.show_action(self.kind.currentData(), self.action.currentData())
        self.refresh_bindings()

    def refresh_bindings(self):
        parameters = self.parameters.fields
        self.bind_button.setEnabled(bool(parameters) and bool(self.variables or self.bindings))
        self.source_button.setEnabled(any(parameter.limits is not None for parameter, _ in parameters.values())
                                      and bool(self.previous or self.sources))
        self.formula_button.setEnabled(any(parameter.limits is not None for parameter, _ in parameters.values()))
        self.columns_button.setEnabled(self.kind.currentData() != "wait")
        self.reaction_button.setEnabled((self.kind.currentData(), self.action.currentData()) in READ_ONLY)
        self.reaction_button.setText("Реакция шага настроена…" if self.monitor or self.retry else "Реакция шага…")
        self.columns_button.setText(f"Вычисляемые значения ({len(self.calculations)})…" if self.calculations
                                    else "Вычисляемые значения…")
        notes = [f"{parameters[key][0].label} ← {name}" for key, name in self.bindings.items()]
        notes.extend(f"{parameters[key][0].label} ← {source.parameter}" for key, source in self.sources.items())
        notes.extend(f"{parameters[key][0].label} = {expression}" for key, expression in self.formulas.items())
        self.variable_note.setText(" · ".join(notes))
        for key, (_, editor) in parameters.items():
            editor.setEnabled(key not in self.bindings and key not in self.sources and key not in self.formulas)

    def edit_binding(self):
        title = "Связать параметр с переменной"
        parameters = {parameter.label: key for key, (parameter, _) in self.parameters.fields.items()}
        text, accepted = QInputDialog.getItem(self, title, "Параметр", list(parameters), editable=False)
        if not accepted:
            return
        key = parameters[text]
        choices = {"Постоянное значение": "", **{
            f"{variable.name} · {variable.value}": variable.name for variable in self.variables
        }}
        entries = list(choices)
        current = next((index for index, name in enumerate(choices.values()) if name == self.bindings.get(key)), 0)
        text, accepted = QInputDialog.getItem(self, title, "Источник значения", entries, current, editable=False)
        if accepted:
            if choices[text]:
                self.bindings[key] = choices[text]
                self.sources.pop(key, None)
                self.formulas.pop(key, None)
            else:
                self.bindings.pop(key, None)
            self.refresh_bindings()

    def edit_source(self):
        title = "Подставить показание"
        parameters = {parameter.label: key for key, (parameter, _) in self.parameters.fields.items()
                      if parameter.limits is not None}
        label_text, accepted = QInputDialog.getItem(self, title, "Параметр", list(parameters), editable=False)
        if not accepted:
            return
        key = parameters[label_text]
        old = self.sources.get(key)
        choices = {"Постоянное значение": ""}
        choices.update({f"{index} · {NAMES[step.kind]} · {step.label}": step.id
                        for index, step in enumerate(self.previous, 1) if step.id and step.kind != "wait"})
        current = next((index for index, identity in enumerate(choices.values()) if old and identity == old.step_id), 0)
        text, accepted = QInputDialog.getItem(self, title, "Шаг-источник", list(choices), current, editable=False)
        if not accepted:
            return
        source_id = choices[text]
        if not source_id:
            self.sources.pop(key, None)
            self.refresh_bindings()
            return
        parameter, accepted = QInputDialog.getText(self, title, "Имя результата, например Vpp",
                                                   text=old.parameter if old else "")
        if not accepted:
            return
        unit, accepted = QInputDialog.getText(self, title, "Единица из результата (пусто для безразмерного)",
                                              text=old.unit if old else "")
        if accepted:
            try:
                self.sources[key] = ReadingSource(source_id, parameter, unit).normalized()
            except ValueError as error:
                QMessageBox.warning(self, title, str(error))
                return
            self.bindings.pop(key, None)
            self.refresh_bindings()

    def edit_formula(self):
        title = "Редактор формулы"
        parameters = {parameter.label: key for key, (parameter, _) in self.parameters.fields.items()
                      if parameter.limits is not None}
        name, accepted = QInputDialog.getItem(self, title, "Поле", list(parameters), editable=False)
        if not accepted:
            return
        key = parameters[name]
        text, accepted = QInputDialog.getText(
            self, title, 'Выражение (+, −, *, /, **, abs, sqrt, min, max). q(5, "мВ") задаёт единицу.\n'
                         'Доступны числовые переменные проекта и reading при связанном показании.\n'
                         'Пустое поле удаляет формулу.', text=self.formulas.get(key, ""),
        )
        if not accepted:
            return
        try:
            if text.strip():
                compile_formula(text)
                self.formulas[key] = text.strip()
                self.bindings.pop(key, None)
            else:
                self.formulas.pop(key, None)
        except ValueError as error:
            QMessageBox.warning(self, title, str(error))
        self.refresh_bindings()

    def edit_reaction(self):
        from .flow_dialog import ReactionDialog

        dialog = ReactionDialog(self.monitor, self.retry, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.monitor, self.retry = dialog.monitor, dialog.retry
            self.refresh_bindings()

    def edit_calculations(self):
        title = "Вычисляемые значения"
        options = ["Добавить производное значение", *(item.name for item in self.calculations)]
        selected, accepted = QInputDialog.getItem(self, title, "Значение", options, editable=False)
        if not accepted:
            return
        current = next((item for item in self.calculations if item.name == selected), None)
        name, accepted = QInputDialog.getText(self, title, "Имя столбца латиницей (пусто, чтобы удалить)",
                                               text=current.name if current else "")
        if not accepted:
            return
        entries = [item for item in self.calculations if item is not current]
        if not name.strip():
            self.calculations = tuple(entries)
            self.refresh_bindings()
            return
        expression, accepted = QInputDialog.getText(self, title, "Формула, например voltage * current",
                                                     text=current.expression if current else "")
        if not accepted:
            return
        unit, accepted = QInputDialog.getText(self, title, "Единица результата, например Вт",
                                               text=current.unit if current else "")
        if not accepted:
            return
        existing = "\n".join(f"{key}={value}" for key, value in current.columns.items()) if current else ""
        fields, accepted = QInputDialog.getMultiLineText(self, title,
                                                         "По одному соответствию на строку, например voltage=U", existing)
        if not accepted:
            return
        try:
            columns = {}
            for line in fields.splitlines():
                if not line.strip():
                    continue
                alias, separator, column = line.partition("=")
                if not separator or alias.strip() in columns:
                    raise ValueError(f"Некорректное соответствие «{line}»")
                columns[alias.strip()] = column.strip()
            entries.append(Calculation(name.strip(), expression, unit, columns))
            self.calculations = ordered_calculations(entries)
        except ValueError as error:
            QMessageBox.warning(self, title, str(error))
        self.refresh_bindings()

    def accept_step(self):
        try:
            limit = None
            if self.limit_enabled.isChecked():
                start = self.limit_from.text().strip().replace(",", ".")
                stop = self.limit_to.text().strip().replace(",", ".")
                limit = Limit(self.limit_parameter.text(), float(start) if start else None,
                              float(stop) if stop else None, self.limit_stop.isChecked())
            self.step = Step(self.kind.currentData(), self.action.currentData(),
                             self.parameters.values(), self.target.currentData(),
                             self.enabled.isChecked(), limit, self.origin, self.step_id,
                             self.bindings, self.sources, self.formulas, calculations=self.calculations,
                             monitor=self.monitor, retry=self.retry).normalized()
            if self.step.enabled:
                self.step.resolve(self.variables)
        except ValueError as error:
            QMessageBox.warning(self, "Настройки шага", str(error))
            return
        self.accept()


class InstrumentPanel(QWidget):
    run_requested = Signal(str)
    step_requested = Signal(str)
    export_requested = Signal(str)

    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        self.devices = []
        self.plot_x, self.plot_y = [], []
        self.chart_dirty = False
        self.plot_log = False
        self.last = None
        self.action_values = {}
        self.reactions = {}
        self.exposure_suggestion = None
        self.previous_action = None
        self.layouts(kind)

    def layouts(self, kind):
        page = QVBoxLayout(self)
        page.setSpacing(16)
        page.setContentsMargins(25, 23, 25, 23)
        page.addLayout(header(NAMES[kind], SUBTITLES[kind]))
        toolbar = QHBoxLayout()
        toolbar.setSpacing(9)
        self.target = QComboBox()
        self.target.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.action = QComboBox()
        for key, action in ACTIONS[kind].items():
            self.action.addItem(action.label, key)
        toolbar.addWidget(self.target, 2)
        toolbar.addWidget(self.action, 1)
        page.addLayout(toolbar)
        body = QHBoxLayout()
        body.setSpacing(14)
        controls = frame()
        controls.setMinimumWidth(250)
        controls.setMaximumWidth(375)
        control_layout = QVBoxLayout(controls)
        control_layout.setContentsMargins(16, 15, 16, 15)
        control_layout.setSpacing(12)
        control_layout.addWidget(label("Параметры измерения", "sectionTitle"))
        self.parameters = Parameters()
        control_layout.addWidget(self.parameters)
        self.live = QCheckBox("Непрерывная регистрация")
        if kind in ("s100", "rigol", "scope"):
            control_layout.addWidget(self.live)
        else:
            self.live.hide()
        self.auto_range = button("Автонастройка…")
        self.auto_range.clicked.connect(self.select_auto_range)
        control_layout.addWidget(self.auto_range)
        self.apply_exposure = button("Применить предложенную выдержку")
        self.apply_exposure.clicked.connect(self.use_exposure)
        self.apply_exposure.hide()
        control_layout.addWidget(self.apply_exposure)
        self.wait_settings = button("Ждущий режим…")
        self.wait_settings.clicked.connect(self.edit_wait)
        control_layout.addWidget(self.wait_settings)
        self.trigger_wait = button("Ожидание запуска…")
        self.trigger_wait.clicked.connect(self.select_trigger_wait)
        control_layout.addWidget(self.trigger_wait)
        self.run_button = button("Выполнить", "primary")
        self.add_button = button("Добавить в эксперимент")
        self.export_button = button("Экспорт CSV")
        self.export_button.setEnabled(False)
        control_layout.addWidget(self.run_button)
        control_layout.addWidget(self.add_button)
        control_layout.addWidget(self.export_button)
        control_layout.addStretch()
        body.addWidget(controls)
        self.readout = frame("readout")
        readout = QVBoxLayout(self.readout)
        readout.setContentsMargins(21, 17, 21, 18)
        readout.addWidget(label("Показания", "sectionTitle"))
        values = QGridLayout()
        self.cards = []
        for index in range(2):
            column = QVBoxLayout()
            key = label("Основной параметр" if index == 0 else "Доп. параметр", "secondary")
            value = label("—", "measurement")
            value.setStyleSheet(f"color: {ACCENTS[kind]};")
            column.addWidget(key)
            column.addWidget(value)
            values.addLayout(column, 0, index)
            self.cards.append((key, value))
        readout.addLayout(values)
        self.details = label("Ожидание измерения", "secondary")
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        readout.addWidget(self.details)
        right = QVBoxLayout()
        if kind == "s100":
            right.addWidget(self.plot_card(), 1)
            right.addWidget(self.readout)
        elif kind in ("e7", "rigol", "scope"):
            right.addWidget(self.readout)
            right.addWidget(self.plot_card(), 1)
        else:
            right.addWidget(self.readout)
            right.addStretch()
        body.addLayout(right, 1)
        page.addLayout(body, 1)
        self.action.currentIndexChanged.connect(self.change_action)
        self.target.currentIndexChanged.connect(self.update_modes)
        self.run_button.clicked.connect(lambda: self.run_requested.emit(kind))
        self.add_button.clicked.connect(lambda: self.step_requested.emit(kind))
        self.export_button.clicked.connect(lambda: self.export_requested.emit(kind))
        self.change_action()
        self.set_devices([])

    def plot_card(self):
        widget = frame()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(12, 9, 12, 10)
        actions = QHBoxLayout()
        plot_kind = "rigol" if self.kind == "scope" else self.kind
        heading = {"s100": "Спектр", "rigol": "Осциллограмма", "e7": "Частотная характеристика"}[plot_kind]
        actions.addWidget(label(heading, "sectionTitle"))
        actions.addStretch()
        fit = button("Автомасштаб")
        actions.addWidget(fit)
        layout.addLayout(actions)
        self.plot = PlotWidget(background="#0c120f" if self.kind == "s100" else "#101721")
        self.plot.setMinimumHeight(190)
        self.plot.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.plot.showGrid(x=True, y=True, alpha=0.28)
        for axis in ("bottom", "left"):
            self.plot.getAxis(axis).setPen("#52647a")
            self.plot.getAxis(axis).setTextPen("#a9bace")
        self.plot.getAxis("left").setWidth(62)
        self.trace = self.plot.plot(pen=pg.mkPen(ACCENTS[self.kind], width=1.6))
        if self.kind == "rigol":
            self.secondary_trace = self.plot.plot(pen=pg.mkPen("#ffb482", width=1.5))
            self.secondary_values = []
        self.plot.setLabel("bottom", {"e7": "Частота, Гц", "rigol": "Время, с", "s100": "λ, нм"}[plot_kind])
        self.plot.setLabel("left", {"e7": "|Z|, Ом", "rigol": "Напряжение, В", "s100": "Интенсивность, отсч."}[plot_kind])
        fit.clicked.connect(lambda: self.plot.enableAutoRange())
        if self.kind == "s100":
            self.marker_text = label("Маркер: —", "secondary")
            self.marker = pg.InfiniteLine(angle=90, pen=pg.mkPen("#ff7777", width=1), movable=True)
            self.plot.addItem(self.marker, ignoreBounds=True)
            self.marker.hide()
            self.marker.sigPositionChanged.connect(self.read_marker)
            self.plot.scene().sigMouseClicked.connect(self.set_marker)
            grid = QCheckBox("Сетка")
            grid.setChecked(True)
            grid.toggled.connect(lambda visible: self.plot.showGrid(x=visible, y=visible, alpha=0.28))
            actions.insertWidget(2, grid)
        if self.kind == "rigol":
            self.cursor_label = label("Курсоры A/B", "secondary")
            self.cursor_toggle = QCheckBox("A/B")
            self.cursor_toggle.setToolTip("Перетащите курсоры по осциллограмме для измерения ΔX и ΔY")
            self.cursors = []
            for name, color in (("A", "#80e5d1"), ("B", "#f7abec")):
                cursor = pg.InfiniteLine(angle=90, pen=pg.mkPen(color, width=1.5),
                                         movable=True, label=name, labelOpts={"color": color, "position": 0.94})
                self.plot.addItem(cursor, ignoreBounds=True)
                cursor.hide()
                cursor.sigPositionChanged.connect(self.read_scope_cursors)
                self.cursors.append(cursor)
            self.cursor_toggle.toggled.connect(self.place_scope_cursors)
            actions.insertWidget(2, self.cursor_toggle)
        layout.addWidget(self.plot, 1)
        if self.kind == "s100":
            layout.addWidget(self.marker_text)
        if self.kind == "rigol":
            layout.addWidget(self.cursor_label)
        return widget

    def place_scope_cursors(self, enabled):
        show = enabled and len(self.plot_x) > 1
        for index, cursor in enumerate(self.cursors, 1):
            if show:
                cursor.setValue(self.plot_x[len(self.plot_x) * index // 3])
            cursor.setVisible(show)
        self.read_scope_cursors()

    def read_scope_cursors(self):
        if not (self.cursor_toggle.isChecked() and len(self.plot_x) > 1):
            self.cursor_label.setText("Курсоры A/B")
            return
        indices = [int(np.argmin(np.abs(np.asarray(self.plot_x) - cursor.value()))) for cursor in self.cursors]
        left, right = indices
        dx = self.plot_x[right] - self.plot_x[left]
        dy = self.plot_y[right] - self.plot_y[left]
        time_axis = self.plot_axes[0] == "Время, с"
        x_caption = f"Δt {dx:.6g} с" if time_axis else f"ΔX {dx:.6g} отсч."
        y_caption = f"ΔU {dy:.6g} В" if time_axis else f"ΔY {dy:.6g} код"
        frequency = f"   ·   1/|Δt| {1 / abs(dx):.6g} Гц" if time_axis and dx else ""
        self.cursor_label.setText(f"{x_caption}   ·   {y_caption}{frequency}")

    def set_marker(self, event):
        area = self.plot.getViewBox()
        if self.plot_x and event.button() == Qt.MouseButton.LeftButton and area.sceneBoundingRect().contains(event.scenePos()):
            self.marker.setValue(area.mapSceneToView(event.scenePos()).x())
            self.marker.show()
            self.read_marker()

    def read_marker(self):
        if self.plot_x:
            point = int(np.argmin(np.abs(np.asarray(self.plot_x) - self.marker.value())))
            self.marker_text.setText(f"Маркер   ·   {self.plot_x[point]:.5g}   /   {self.plot_y[point]:.6g} отсч.")

    def set_devices(self, devices):
        selected = self.target.currentData()
        self.devices = [device for device in devices if device.kind == self.kind]
        self.target.clear()
        for device in self.devices:
            self.target.addItem(device.label, device.address)
        if not self.devices:
            self.target.addItem("Прибор не подключён", "")
        self.target.setCurrentIndex(max(0, self.target.findData(selected)))
        self.run_button.setEnabled(bool(self.devices))
        self.update_modes()

    def change_action(self):
        action = self.action.currentData()
        previous = self.parameters.values()
        if self.previous_action:
            self.action_values[self.previous_action] = previous
        self.parameters.show_action(self.kind, action, self.action_values.get(action, previous))
        self.previous_action = action
        self.run_button.setText(ACTIONS[self.kind][action].label)
        self.live.setVisible(self.kind in ("s100", "rigol", "scope") and action == "capture")
        if action != "capture":
            self.live.setChecked(False)
        self.update_modes()

    def get_step(self):
        action = self.action.currentData()
        monitor, retry = self.reactions.get(action, (None, None))
        return Step(self.kind, action, self.parameters.values(),
                    self.target.currentData() or "", monitor=monitor, retry=retry).normalized()

    def update_modes(self):
        from .scpi_profiles import EXPLICIT_AUTO_RANGE, scpi_profile

        action = self.action.currentData()
        selected = next((device for device in self.devices if device.address == self.target.currentData()), None)
        profile = scpi_profile(selected.identity) if selected else None
        supported = self.kind in {"e7", "s100"}
        supported |= self.kind == "dmm" and bool(profile and profile.model in EXPLICIT_AUTO_RANGE)
        rigol_z = self.kind == "rigol" and bool(selected and "DS1202Z-E" in selected.identity.upper())
        supported |= rigol_z or self.kind == "scope" and bool(profile and profile.dialect in {"rigol", "rigol_dho"})
        self.auto_range.setVisible(supported)
        self.trigger_wait.setVisible(self.kind == "s100" or rigol_z)
        self.wait_settings.setVisible((self.kind, action) in READ_ONLY)
        monitor, retry = self.reactions.get(action, (None, None))
        self.wait_settings.setText("До стабилизации…" if monitor and monitor.mode == "stable" else
                                   "До порога…" if monitor else "Повтор при ошибке…" if retry else "Ждущий режим…")
        self.apply_exposure.setVisible(bool(self.exposure_suggestion and self.exposure_suggestion[0] == self.target.currentData()))

    def select_auto_range(self):
        if self.kind == "s100":
            self.action.setCurrentIndex(self.action.findData("auto_exposure"))
        elif self.kind in {"rigol", "scope"}:
            self.action.setCurrentIndex(self.action.findData("auto_setup"))
        elif self.kind in {"e7", "dmm"}:
            key = "range" if self.kind == "e7" else "range_mode"
            if key not in self.parameters.fields:
                self.action.setCurrentIndex(self.action.findData("measure"))
            editor = self.parameters.fields[key][1]
            editor.setCurrentIndex(editor.findData("Авто" if self.kind == "e7" else "auto"))

    def use_exposure(self):
        if self.exposure_suggestion and self.exposure_suggestion[0] == self.target.currentData():
            self.action.setCurrentIndex(self.action.findData("capture"))
            self.parameters.fields["exposure_ms"][1].setText(str(self.exposure_suggestion[1]))

    def select_trigger_wait(self):
        self.action.setCurrentIndex(self.action.findData("arm" if self.kind == "s100" else "single_ready"))

    def edit_wait(self):
        from .flow_dialog import ReactionDialog

        action = self.action.currentData()
        dialog = ReactionDialog(*self.reactions.get(action, (None, None)), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.reactions[action] = dialog.monitor, dialog.retry
            self.update_modes()

    def reset_series(self):
        self.plot_x, self.plot_y = [], []
        self.chart_dirty = False
        if hasattr(self, "trace"):
            self.trace.clear()
            self.plot.enableAutoRange()
        if self.kind == "rigol":
            self.secondary_trace.clear()
            self.secondary_values = []
        if self.kind == "s100":
            self.marker.hide()
            self.marker_text.setText("Маркер: —")
        if self.kind == "rigol":
            self.place_scope_cursors(False)

    @staticmethod
    def format_reading(value, unit, precision=6):
        if value is None:
            return "—"
        if isinstance(value, (int, float)):
            if unit in ("Ф", "Гн", "Ом", "Гц", "В", "А") and value:
                for factor, prefix in ((1e9, "Г"), (1e6, "М"), (1e3, "к"), (1, ""),
                                       (1e-3, "м"), (1e-6, "мк"), (1e-9, "н"), (1e-12, "п")):
                    if abs(value) >= factor:
                        return f"{value / factor:.{precision}g} {prefix}{unit}"
            return f"{value:.{precision}g} {unit}".strip()
        return str(value)

    def update_result(self, action, measurement, result, address=""):
        if self.kind == "s100" and action == "auto_exposure":
            exposure = result.values.get("Рекомендуемая экспозиция")
            self.exposure_suggestion = (address, exposure) if exposure is not None else None
            self.update_modes()
        self.last = result
        readings = list(result.values.items())
        if self.kind == "rigol" and "Vpp" in result.values and action == "capture":
            readings.sort(key=lambda item: {"Vpp": 0, "Канал": 1}.get(item[0], 2))
        for index, (caption, display) in enumerate(self.cards):
            if index < len(readings):
                key, value = readings[index]
                text = self.format_reading(value, result.units.get(key, ""))
                caption.setText(key)
                display.setText(text if len(text) < 22 else text[:20] + "…")
                display.setToolTip(text)
            else:
                caption.setText("—")
                display.setText("—")
                display.setToolTip("")
        self.details.setText("    ·    ".join(
            f"{key}  {self.format_reading(value, result.units.get(key, ''))}"
            for key, value in readings[2:]
        ))
        if result.x and hasattr(self, "plot"):
            if action not in ("sweep", "segments") or measurement == 1:
                self.plot_x, self.plot_y = [], []
            self.plot_x.extend(result.x)
            self.plot_y.extend(result.y)
            self.plot_axes = result.x_label, result.y_label
            self.next_log = result.x_log
            if self.kind == "rigol":
                self.secondary_values = result.traces.get("CH2, В", [])
            self.chart_dirty = True

    def draw(self):
        if not self.chart_dirty:
            return
        self.plot.setLabel("bottom", self.plot_axes[0])
        self.plot.setLabel("left", self.plot_axes[1])
        if self.plot_log != self.next_log:
            self.plot.setLogMode(x=self.next_log, y=False)
            self.plot_log = self.next_log
        self.trace.setData(self.plot_x, np.asarray(self.plot_y, dtype=float), connect="finite")
        if self.kind == "rigol":
            if self.secondary_values:
                self.secondary_trace.setData(self.plot_x, self.secondary_values, connect="finite")
            else:
                self.secondary_trace.clear()
        if self.kind == "s100" and self.marker.isVisible():
            self.read_marker()
        if self.kind == "rigol" and self.cursor_toggle.isChecked():
            if any(not cursor.isVisible() or not self.plot_x[0] <= cursor.value() <= self.plot_x[-1]
                   for cursor in self.cursors):
                self.place_scope_cursors(True)
            else:
                self.read_scope_cursors()
        self.chart_dirty = False
