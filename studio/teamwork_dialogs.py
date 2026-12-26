from difflib import unified_diff
import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QHeaderView, QTableWidgetItem, QVBoxLayout

from .localization import tr
from .localized_widgets import QComboBox, QDialog, QFormLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QTableWidget
from .resource_lock import ResourceBusy
from .teamwork import SHARED_LABELS, SharedTemplateConflict, operator_name, publish_template, team_state, template_key
from .widgets import button


def setting_text(key, value):
    if key == "ui_scale":
        return f"{value}%"
    if key == "contrast":
        return tr("Высокая контрастность" if value else "Стандартная")
    return str(value) if value is not None and value != "" else "—"


def table_with_rows(headers, rows, stretching):
    table = QTableWidget(len(rows), len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    for column in stretching:
        table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
    fill_rows(table, rows)
    return table


def fill_rows(table, rows):
    table.setRowCount(len(rows))
    for index, row in enumerate(rows):
        for column, value in enumerate(row):
            item = QTableWidgetItem(value)
            item.setToolTip(value)
            table.setItem(index, column, item)


class SharedSettingsConflictDialog(QDialog):
    def __init__(self, conflicts, parent):
        super().__init__(parent)
        self.setWindowTitle("Конфликт общих настроек")
        self.resize(870, 350)
        self.conflicts = conflicts
        self.resolutions = {}
        layout = QVBoxLayout(self)
        table = table_with_rows(("Параметр", "Исходное значение", "Общее значение", "Моё значение", "Решение"),
                                [(tr(SHARED_LABELS[item.key]), *(setting_text(item.key, value)
                                                              for value in (item.before, item.current, item.proposed)))
                                 for item in conflicts], (0, 1, 2, 3))
        self.choices = []
        for index, item in enumerate(conflicts):
            choice = QComboBox()
            choice.setAccessibleName(tr(SHARED_LABELS[item.key]))
            choice.addItem("Выберите значение", None)
            choice.addItem("Оставить общее", "shared")
            choice.addItem("Применить моё", "mine")
            choice.currentIndexChanged.connect(self.update_submit)
            table.setCellWidget(index, 4, choice)
            self.choices.append(choice)
        table.setColumnWidth(4, 179)
        layout.addWidget(table, 1)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = button("Отмена")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.submit = button("Применить решения", "primary")
        self.submit.clicked.connect(self.apply)
        actions.addWidget(self.submit)
        layout.addLayout(actions)
        self.update_submit()

    def update_submit(self):
        self.submit.setEnabled(all(choice.currentData() for choice in self.choices))

    def apply(self):
        self.resolutions = {item.key: (item.current, choice.currentData())
                            for item, choice in zip(self.conflicts, self.choices, strict=True)}
        self.accept()


class SharedTemplatesDialog(QDialog):
    def __init__(self, project, operator, current_recipe, parent):
        super().__init__(parent)
        self.setWindowTitle("Общие шаблоны сценариев")
        self.resize(800, 440)
        self.project, self.current_recipe = project, current_recipe
        self.loaded = None
        layout = QVBoxLayout(self)
        self.table = table_with_rows(("Название шаблона", "Редакция", "Оператор", "Дата изменения"), (), (0, 2))
        layout.addWidget(self.table, 1)
        form = QFormLayout()
        self.name = QLineEdit()
        self.actor = QLineEdit(operator)
        form.addRow("Название шаблона", self.name)
        form.addRow("Имя оператора", self.actor)
        layout.addLayout(form)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        refresh = button("Обновить список")
        refresh.clicked.connect(self.refresh)
        actions.addWidget(refresh)
        actions.addStretch()
        self.load_button = button("Открыть шаблон")
        self.load_button.clicked.connect(self.load_template)
        actions.addWidget(self.load_button)
        publish = button("Опубликовать текущий сценарий", "primary")
        publish.clicked.connect(self.publish)
        actions.addWidget(publish)
        close = button("Закрыть")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.table.currentCellChanged.connect(self.select)
        self.refresh()

    def refresh(self):
        try:
            self.entries = team_state(self.project).templates
        except (OSError, ValueError, ResourceBusy) as error:
            self.entries = {}
            self.status.setText(tr(str(error)))
        self.rows = tuple(sorted(self.entries.values(), key=lambda item: item.name.casefold()))
        fill_rows(self.table, [(item.name, str(item.revision), item.actor, item.time) for item in self.rows])
        self.table.setCurrentCell(-1, -1)
        self.load_button.setEnabled(False)

    def select(self, row, *_):
        self.load_button.setEnabled(row >= 0)
        if row >= 0:
            self.name.setText(self.rows[row].name)

    def load_template(self):
        row = self.table.currentRow()
        if row >= 0:
            try:
                self.loaded = self.rows[row].recipe(self.project)
            except (OSError, ValueError) as error:
                self.status.setText(tr(str(error)))
                return
            self.accept()

    def publish(self):
        try:
            name, actor = self.name.text().strip(), operator_name(self.actor.text())
            expected = self.entries.get(template_key(name))
            recipe = self.current_recipe()
            if expected and QMessageBox.question(
                    self, self.windowTitle(), tr("Опубликовать новую редакцию шаблона {0}?").format(name),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No
            ) != QMessageBox.StandardButton.Yes:
                return
            while True:
                try:
                    saved = publish_template(self.project, name, recipe, actor, expected)
                except SharedTemplateConflict as error:
                    choice = self.resolve_template(error)
                    if choice == "replace":
                        expected = error.current
                    elif choice == "copy":
                        name, ok = QInputDialog.getText(self, self.windowTitle(), "Название отдельного шаблона", text=name)
                        if not ok:
                            return
                        expected = None
                    else:
                        self.refresh()
                        return
                else:
                    self.refresh()
                    self.name.setText(saved.name)
                    self.actor.setText(actor)
                    self.status.setText(tr("Общий шаблон {0} · редакция {1}").format(saved.name, saved.revision))
                    return
        except (OSError, ValueError, ResourceBusy) as error:
            self.status.setText(tr(str(error)))

    def resolve_template(self, conflict):
        dialog = QMessageBox(QMessageBox.Icon.Question, tr("Конфликт общего шаблона"), tr(str(conflict)), parent=self)
        if conflict.current is not None:
            current = conflict.current
            dialog.setInformativeText(tr("Текущая редакция {0} · {1}").format(current.revision, current.actor))
            before, after = (json.dumps(item.plan, ensure_ascii=False, sort_keys=True, indent=2).splitlines()
                             for item in (current, conflict.proposed))
            dialog.setDetailedText("\n".join(unified_diff(before, after, tr("Общее значение"), tr("Моё значение"),
                                                        lineterm="")))
        keep = dialog.addButton(tr("Оставить общий шаблон"), QMessageBox.ButtonRole.RejectRole)
        copy = dialog.addButton(tr("Сохранить под другим именем"), QMessageBox.ButtonRole.ActionRole)
        replace = dialog.addButton(tr("Опубликовать мою версию"), QMessageBox.ButtonRole.AcceptRole)
        dialog.setDefaultButton(keep)
        dialog.exec()
        return "copy" if dialog.clickedButton() is copy else "replace" if dialog.clickedButton() is replace else "keep"


class SettingsJournalDialog(QDialog):
    def __init__(self, events, parent):
        super().__init__(parent)
        self.setWindowTitle("Журнал общих настроек")
        self.resize(790, 515)
        self.events = tuple(reversed(events))
        layout = QVBoxLayout(self)
        rows = [(item["time"], item["actor"], tr("Общий шаблон" if item["action"] == "template" else "Настройки проекта"),
                 item["target"]) for item in self.events]
        self.table = table_with_rows(("Дата изменения", "Оператор", "Объект", "Название"), rows, (0, 3))
        layout.addWidget(self.table, 2)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName(tr("Изменения настроек"))
        layout.addWidget(self.details, 1)
        self.table.currentCellChanged.connect(self.show_event)
        close = button("Закрыть")
        close.clicked.connect(self.accept)
        layout.addWidget(close)
        if rows:
            self.table.setCurrentCell(0, 0)
        else:
            self.details.setPlainText(tr("В журнале пока нет изменений"))

    def show_event(self, row, *_):
        if row < 0:
            return
        item = self.events[row]
        lines = []
        if item.get("status") == "interrupted":
            lines.append(tr("Запись прервана, результат подтверждён не полностью"))
        for key, values in item["changes"].items():
            label = tr(SHARED_LABELS.get(key, "Редакция"))
            before, after = (setting_text(key, values[kind]) for kind in ("before", "after"))
            lines.append(f"{label} · {before} → {after}")
            if key in item.get("observed", {}):
                lines.append(f"{tr('Общее значение')} · {setting_text(key, item['observed'][key])}")
        self.details.setPlainText("\n".join(lines))
