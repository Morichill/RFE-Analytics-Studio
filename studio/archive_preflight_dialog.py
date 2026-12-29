import json
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QHBoxLayout, QStyle, QTableWidgetItem, QVBoxLayout

from .archive_compatibility import can_repair_recording
from .localization import tr
from .localized_widgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QLabel, QLineEdit,
                                QPlainTextEdit, QPushButton, QTableWidget)
from .recording_path_history import read_pointer, undo_chain


SEARCH_STATUS = {"verified": "Копия проверена", "ambiguous": "Несколько копий", "not_found": "Совпадений нет",
                 "unverified": "Проверка не пройдена", "error": "Ошибка чтения"}
PATH_ACTIONS = {"single": "Одиночное сохранение", "batch": "Пакетное сохранение", "undo": "Отмена сохранения"}
PATH_STATUS = {"saved": "Сохранено", "not_applied": "Без изменений", "conflict": "Конфликт"}


def path_table(row_count, headers, widths, *, stretch_last=False):
    table = QTableWidget(row_count, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.horizontalHeader().setStretchLastSection(stretch_last)
    for column, width in enumerate(widths):
        table.setColumnWidth(column, width)
    return table


class RecordingPathHistoryDialog(QDialog):
    def __init__(self, report, parent, *, focus_operation=None):
        super().__init__(parent)
        self.report = report
        self.retry_chain_request = None
        self.setWindowTitle("Журнал путей внешних записей")
        self.resize(1050, 480)
        layout = QVBoxLayout(self)
        rows = [(operation, row) for operation in report["operations"] for row in operation["entries"]]
        if not rows:
            layout.addWidget(QLabel("В журнале путей пока нет изменений."))
        table = path_table(len(rows), ("Время", "Операция", "Запись архива", "Старый путь", "Новый путь", "Статус"),
                           (165, 165, 140, 230, 230, 110))
        for index, (operation, row) in enumerate(rows):
            pointer = row["pointer"]
            status = "Восстановлено" if operation["kind"] == "undo" and row["status"] == "saved" else (
                PATH_STATUS[row["status"]])
            action = "Повторная попытка отмены" if operation.get("retry_of") else PATH_ACTIONS[operation["kind"]]
            values = (operation["time"], tr(action), Path(pointer).parent.name,
                      row["old_path"], row["new_path"], tr(status))
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                tooltip = value
                if column == 2:
                    tooltip = pointer
                elif column == 5:
                    tooltip = row.get("message", value)
                item.setToolTip(tooltip)
                table.setItem(index, column, item)
        layout.addWidget(table)
        if focus_operation is not None:
            index = next(i for i, (operation, _) in enumerate(rows) if operation["id"] == focus_operation)
            table.setCurrentCell(index, 0)
            table.selectRow(index)
            table.scrollToItem(table.item(index, 0))
            table.setFocus()
        actions = QHBoxLayout()
        actions.addStretch()
        chain = QPushButton("Открыть цепочку отмены")

        def update_chain_button():
            index = table.currentRow()
            chain.setEnabled(index >= 0 and rows[index][0]["kind"] == "undo")

        def open_selected_chain():
            operation = rows[table.currentRow()][0]
            if self.open_chain(operation["id"]):
                self.accept()

        table.currentCellChanged.connect(update_chain_button)
        chain.clicked.connect(open_selected_chain)
        update_chain_button()
        actions.addWidget(chain)
        undo = QPushButton("Предпросмотр отмены пакетного сохранения…")
        undo.setEnabled(bool(report["undo_batch"]))
        undo.clicked.connect(self.accept)
        actions.addWidget(undo)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)

    def open_chain(self, operation_id):
        attempts, outcomes = undo_chain(self.report["operations"], operation_id)
        can_retry = attempts[-1]["undo_of"] == self.report["undo_batch"]
        dialog = RecordingPathUndoChainDialog(attempts, outcomes, self, can_retry=can_retry)
        retry = dialog.exec() == dialog.DialogCode.Accepted
        if retry:
            self.retry_chain_request = (attempts[-1]["id"], dialog.retry_pointers)
        dialog.deleteLater()
        return retry


def undo_path_status(row):
    return tr("Восстановлено" if row["status"] == "saved" else PATH_STATUS[row["status"]])


class RecordingPathUndoChainDialog(QDialog):
    def __init__(self, attempts, outcomes, parent, *, can_retry):
        super().__init__(parent)
        self.retry_pointers = None
        self.setWindowTitle("Цепочка отмены")
        self.resize(1050, 620)
        layout = QVBoxLayout(self)
        restored = sum(row["status"] == "saved" for row in outcomes)
        conflicts = sum(row["status"] == "conflict" for row in outcomes)
        layout.addWidget(QLabel(tr("Восстановлено · {0}   Оставшиеся конфликты · {1}").format(restored, conflicts)))
        selection_tools = QHBoxLayout()
        conflicts_only = QCheckBox("Только оставшиеся конфликты")
        selection_tools.addWidget(conflicts_only)
        count = QLabel("")
        selection_tools.addWidget(count)
        selection_tools.addStretch()
        select_all = QPushButton("Выбрать все оставшиеся конфликты")
        clear = QPushButton("Снять весь выбор")
        selection_tools.addWidget(select_all)
        selection_tools.addWidget(clear)
        layout.addLayout(selection_tools)
        summary = path_table(len(outcomes), ("Выбрать", "Запись архива", "Путь для восстановления", "Статус", "Причина"),
                             (70, 145, 315, 150), stretch_last=True)
        choices = {}
        for index, row in enumerate(outcomes):
            choice = QTableWidgetItem()
            if can_retry and row["status"] == "conflict":
                choice.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
                choice.setCheckState(Qt.CheckState.Unchecked)
                choices[row["pointer"]] = choice
            else:
                choice.setFlags(Qt.ItemFlag.NoItemFlags)
            summary.setItem(index, 0, choice)
            values = (Path(row["pointer"]).parent.name, row["new_path"], undo_path_status(row), row.get("message", ""))
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(row["pointer"] if column == 0 else value)
                summary.setItem(index, column + 1, item)

        def filter_conflicts(checked):
            for index, row in enumerate(outcomes):
                summary.setRowHidden(index, checked and row["status"] != "conflict")

        conflicts_only.toggled.connect(filter_conflicts)
        layout.addWidget(summary)
        layout.addWidget(QLabel("История попыток"))
        entries = [(number, attempt, row) for number, attempt in enumerate(attempts, 1) for row in attempt["entries"]]
        history = path_table(len(entries), ("Попытка", "Время", "Запись архива", "Статус", "Причина"),
                             (85, 200, 145, 150), stretch_last=True)
        for index, (number, attempt, row) in enumerate(entries):
            values = (str(number), attempt["time"], Path(row["pointer"]).parent.name,
                      undo_path_status(row), row.get("message", ""))
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(row["pointer"] if column == 2 else value)
                history.setItem(index, column, item)
        layout.addWidget(history)
        actions = QHBoxLayout()
        actions.addStretch()
        retry = QPushButton("Повторить для оставшихся конфликтов")
        retry.setEnabled(can_retry and conflicts > 0)
        actions.addWidget(retry)
        retry_selected = QPushButton("Повторить для выбранных")

        def selected_pointers():
            return tuple(pointer for pointer, item in choices.items() if item.checkState() == Qt.CheckState.Checked)

        def update_selection():
            selected = len(selected_pointers())
            count.setText(tr("Выбрано записей · {0}").format(selected))
            clear.setEnabled(selected > 0)
            retry_selected.setEnabled(selected > 0)

        def set_choices(check_state):
            with QSignalBlocker(summary):
                for item in choices.values():
                    item.setCheckState(check_state)
            update_selection()

        def confirm_retry(pointers):
            selected = set(pointers)
            rows = (row for row in outcomes if row["pointer"] in selected)
            if confirm_recording_retry(rows, self):
                self.retry_pointers = pointers
                self.accept()

        summary.itemChanged.connect(update_selection)
        select_all.setEnabled(bool(choices))
        select_all.clicked.connect(lambda: set_choices(Qt.CheckState.Checked))
        clear.clicked.connect(lambda: set_choices(Qt.CheckState.Unchecked))
        retry.clicked.connect(lambda: confirm_retry(tuple(choices)))
        retry_selected.clicked.connect(lambda: confirm_retry(selected_pointers()))
        actions.addWidget(retry_selected)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)
        update_selection()


class RecordingPathUndoResultDialog(QDialog):
    RETRY = 2

    def __init__(self, operation, parent):
        super().__init__(parent)
        self.setWindowTitle("Итог частичной отмены")
        self.resize(940, 440)
        layout = QVBoxLayout(self)
        rows = operation["entries"]
        restored = sum(row["status"] == "saved" for row in rows)
        conflicts = sum(row["status"] == "conflict" for row in rows)
        layout.addWidget(QLabel(tr("Восстановлено · {0}   Пропущено из-за конфликтов · {1}").format(
            restored, conflicts)))
        table = path_table(len(rows), ("Запись архива", "Путь для восстановления", "Статус", "Причина"),
                           (150, 300, 180), stretch_last=True)
        for index, row in enumerate(rows):
            values = (Path(row["pointer"]).parent.name, row["new_path"],
                      tr("Восстановлено" if row["status"] == "saved" else "Пропущено из-за конфликта"),
                      row.get("message", ""))
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(row["pointer"] if column == 0 else value)
                table.setItem(index, column, item)
        table.resizeRowsToContents()
        layout.addWidget(table)
        actions = QHBoxLayout()
        actions.addStretch()
        retry = QPushButton("Повторить для пропущенных")
        retry.setEnabled(conflicts > 0)
        def retry_skipped():
            if confirm_recording_retry(rows, self):
                self.done(self.RETRY)

        retry.clicked.connect(retry_skipped)
        actions.addWidget(retry)
        journal = QPushButton("Открыть операцию в журнале")
        journal.clicked.connect(self.accept)
        actions.addWidget(journal)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)


class RecordingPathUndoDialog(QDialog):
    def __init__(self, preview, parent):
        super().__init__(parent)
        self.setWindowTitle("Предпросмотр отмены пакетного сохранения")
        self.resize(940, 440)
        layout = QVBoxLayout(self)
        rows = preview["rows"]
        layout.addWidget(QLabel("Выберите записи для восстановления. Конфликтные записи пропускаются."))
        filters = QHBoxLayout()
        conflicts_only = QCheckBox("Только конфликты")
        filters.addWidget(conflicts_only)
        selected_only = QCheckBox("Только выбранные")
        filters.addWidget(selected_only)
        filters.addStretch()
        select_all = QPushButton("Выбрать все записи без конфликтов")
        filters.addWidget(select_all)
        layout.addLayout(filters)
        self.choices = {}
        table = path_table(len(rows), ("Выбрать", "Запись архива", "Текущий путь", "Восстанавливаемый путь", "Статус"),
                           (70, 145, 280, 280, 140))
        warning = self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning)
        for index, row in enumerate(rows):
            conflict = row["conflict"]
            choice = QTableWidgetItem()
            if not conflict:
                choice.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
                choice.setCheckState(Qt.CheckState.Unchecked)
                self.choices[row["pointer"]] = choice
            else:
                choice.setFlags(Qt.ItemFlag.NoItemFlags)
            table.setItem(index, 0, choice)
            values = (Path(row["pointer"]).parent.name, row["current_path"] or tr("Указатель недоступен"),
                      row["restore_path"], tr("Конфликт" if conflict else "Готово к восстановлению"))
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip((conflict or value) if column == 3 else value)
                if conflict and column == 3:
                    item.setIcon(warning)
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                table.setItem(index, column + 1, item)
        layout.addWidget(table)
        actions = QHBoxLayout()
        count = QLabel("")
        actions.addWidget(count)
        actions.addStretch()
        clear = QPushButton("Снять весь выбор")
        back = QPushButton("Назад к журналу")
        back.clicked.connect(self.reject)
        back.setDefault(True)
        confirm = QPushButton("Восстановить выбранные пути")
        confirm.setAutoDefault(False)
        confirm.clicked.connect(lambda: self.confirm_restore(rows))

        def filter_rows():
            selected = set(self.selected_pointers()) if selected_only.isChecked() else None
            for index, row in enumerate(rows):
                conflict_matches = not conflicts_only.isChecked() or bool(row["conflict"])
                selection_matches = selected is None or row["pointer"] in selected
                table.setRowHidden(index, not (conflict_matches and selection_matches))

        def update_selection():
            selected = len(self.selected_pointers())
            count.setText(tr("Выбрано записей · {0}").format(selected))
            clear.setEnabled(selected > 0)
            confirm.setEnabled(selected > 0)
            if selected_only.isChecked():
                filter_rows()

        def set_choices(check_state):
            with QSignalBlocker(table):
                for item in self.choices.values():
                    item.setCheckState(check_state)
            update_selection()

        conflicts_only.toggled.connect(filter_rows)
        selected_only.toggled.connect(filter_rows)
        table.itemChanged.connect(update_selection)
        select_all.setEnabled(bool(self.choices))
        select_all.clicked.connect(lambda: set_choices(Qt.CheckState.Checked))
        clear.clicked.connect(lambda: set_choices(Qt.CheckState.Unchecked))
        actions.addWidget(clear)
        actions.addWidget(back)
        actions.addWidget(confirm)
        layout.addLayout(actions)
        update_selection()
        back.setFocus()

    def selected_pointers(self):
        return tuple(pointer for pointer, item in self.choices.items() if item.checkState() == Qt.CheckState.Checked)

    def confirm_restore(self, rows):
        selected = set(self.selected_pointers())
        if not selected:
            return
        changes = [(row["pointer"], row["current_path"], row["restore_path"])
                   for row in rows if row["pointer"] in selected]
        if RecordingPathRestoreConfirmation(changes, self).confirmed():
            self.accept()


class RecordingPathConfirmation(QDialog):
    title = "Подтверждение сохранения путей"
    notice = "После подтверждения Studio повторно проверит контрольные суммы выбранных копий."
    path_headers = ("Старый путь", "Новый путь")
    cancel_text = "Отменить сохранение"
    confirm_text = "Подтвердить сохранение"

    def __init__(self, changes, parent):
        super().__init__(parent)
        self.setWindowTitle(self.title)
        self.resize(820, 420)
        layout = QVBoxLayout(self)
        notice = QLabel(self.notice)
        notice.setWordWrap(True)
        layout.addWidget(notice)
        table = path_table(len(changes), ("Запись архива", *self.path_headers), (170, 295),
                           stretch_last=True)
        for index, (pointer, current_path, new_path) in enumerate(changes):
            values = (Path(pointer).parent.name, current_path, new_path)
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(pointer if column == 0 else value)
                table.setItem(index, column, item)
        layout.addWidget(table)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = QPushButton(self.cancel_text)
        cancel.clicked.connect(self.reject)
        cancel.setDefault(True)
        confirm = QPushButton(self.confirm_text)
        confirm.setAutoDefault(False)
        confirm.clicked.connect(self.accept)
        actions.addWidget(cancel)
        actions.addWidget(confirm)
        layout.addLayout(actions)
        cancel.setFocus()

    def confirmed(self):
        accepted = self.exec() == QDialog.DialogCode.Accepted
        self.deleteLater()
        return accepted


class RecordingPathRestoreConfirmation(RecordingPathConfirmation):
    title = "Подтверждение восстановления путей"
    notice = "Studio повторно проверит выбранные указатели перед восстановлением путей."
    path_headers = ("Текущий путь", "Восстанавливаемый путь")
    cancel_text = "Отменить восстановление"
    confirm_text = "Подтвердить восстановление"


class RecordingPathRetryConfirmation(RecordingPathRestoreConfirmation):
    title = "Подтверждение повторной проверки"
    cancel_text = "Отменить повторную проверку"
    confirm_text = "Подтвердить повторную проверку"


def confirm_recording_retry(rows, parent):
    changes = []
    for row in rows:
        if row["status"] != "conflict":
            continue
        pointer = row["pointer"]
        try:
            current = read_pointer(Path(pointer))["target"]
        except (OSError, ValueError):
            current = tr("Указатель недоступен")
        changes.append((pointer, current, row["new_path"]))
    return bool(changes) and RecordingPathRetryConfirmation(changes, parent).confirmed()


class ArchivePreflightDialog(QDialog):
    def __init__(self, title, result, report, parent=None, *, attempt=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(820, 560)
        self.selection = None
        self.batch_folder = None
        self.batch_choices = {}
        self.batch_selection = None
        layout = QVBoxLayout(self)
        count = len(report["unavailable_paths"])
        if count:
            notice = "Недоступных путей · {0}. Список приведён в отчёте."
        elif report["compatible"]:
            notice = "Архив совместим с выбранной сборкой."
        else:
            notice = "Обновление заблокировано: архив несовместим с выбранной сборкой."
        summary = QLabel(tr(notice).format(count))
        summary.setWordWrap(True)
        layout.addWidget(summary)
        preview = attempt.get("preview") if attempt else None
        if attempt:
            if preview is not None:
                outcome = "Выберите копии, пути к которым нужно сохранить."
            elif "batch_result" in attempt:
                batch = attempt["batch_result"]
                outcome = tr("Сохранено выбранных путей · {0} из {1}.").format(batch["saved"], batch["total"])
            elif attempt.get("batch"):
                outcome = "Пакетный поиск не завершён."
            else:
                outcome = "Новый путь сохранён." if attempt["saved"] else "Новый путь не сохранён."
            layout.addWidget(QLabel(outcome))
        if preview is not None:
            self.add_batch_preview(layout, preview)

        text = QPlainTextEdit(json.dumps({"path_check": attempt, "report": result} if attempt else result,
                                         ensure_ascii=False, indent=2))
        text.setReadOnly(True)
        text.setAccessibleName("Отчёт проверки архива")
        layout.addWidget(text)

        self.recording = QComboBox()
        self.path = QLineEdit()
        candidates = [row for row in report["external_recordings"] if can_repair_recording(row)]
        if candidates:
            self.recording.setAccessibleName("Недоступная запись")
            self.recording.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            for row in candidates:
                caption = row["resolved_path"] or row["stored_path"]
                self.recording.addItem(f"{caption}  ·  {row['pointer']}", row)
                self.recording.setItemData(self.recording.count() - 1, caption, Qt.ItemDataRole.ToolTipRole)
            layout.addWidget(self.recording)
            self.path.setAccessibleName("Новая папка длительной записи")
            self.path.setPlaceholderText("Новая папка длительной записи")
            browse = QPushButton("Обзор…")
            browse.clicked.connect(self.browse)
            path_row = QHBoxLayout()
            path_row.addWidget(self.path)
            path_row.addWidget(browse)
            layout.addLayout(path_row)

        actions = QHBoxLayout()
        if candidates:
            apply = QPushButton("Проверить и сохранить путь")
            apply.setEnabled(False)
            apply.clicked.connect(self.verify_path)
            self.path.textChanged.connect(lambda value: apply.setEnabled(bool(value.strip())))
            self.recording.currentIndexChanged.connect(self.path.clear)
            actions.addWidget(apply)
            batch = QPushButton("Предпросмотр поиска…")
            batch.setToolTip("Искать недоступные записи в папке и её подпапках")
            batch.clicked.connect(self.search_folder)
            actions.addWidget(batch)
        retry = QPushButton("Повторить проверку")
        retry.clicked.connect(self.accept)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        actions.addStretch()
        actions.addWidget(retry)
        actions.addWidget(close)
        layout.addLayout(actions)

    def add_batch_preview(self, layout, preview):
        rows = preview["recordings"]
        filters = QHBoxLayout()
        status_filter = QComboBox()
        status_filter.setAccessibleName("Фильтр по статусу")
        status_filter.addItem("Все статусы")
        for status, label in SEARCH_STATUS.items():
            status_filter.addItem(label, status)
        filters.addWidget(status_filter)
        selected_only = QCheckBox("Только выбранные")
        filters.addWidget(selected_only)
        select_unique = QPushButton("Выбрать все однозначные совпадения")
        select_unique.setToolTip("Выбирает единственные проверенные копии во всём предпросмотре")
        filters.addWidget(select_unique)
        layout.addLayout(filters)

        table = path_table(len(rows), ("Недоступная запись", "Статус", "Копия для сохранения"), (250, 150),
                           stretch_last=True)
        layout.addWidget(table)
        actions = QHBoxLayout()
        count = QLabel("")
        clear = QPushButton("Снять весь выбор")
        save = QPushButton("Проверить и сохранить выбранные пути")
        save.clicked.connect(lambda: self.save_batch(rows))
        actions.addWidget(count)
        actions.addStretch()
        actions.addWidget(clear)
        actions.addWidget(save)
        layout.addLayout(actions)
        copy_choices = []
        unique_choices = []

        def update_selection():
            selected = len(self.batch_choices)
            count.setText(tr("Выбрано записей · {0}").format(selected))
            clear.setEnabled(selected > 0)
            save.setEnabled(selected > 0)

        def update_visibility(index, row):
            status = status_filter.currentData()
            status_matches = status is None or row["status"] == status
            selection_matches = not selected_only.isChecked() or row["pointer"] in self.batch_choices
            table.setRowHidden(index, not (status_matches and selection_matches))

        def choose_copy(index, row, path):
            if path is None:
                self.batch_choices.pop(row["pointer"], None)
            else:
                self.batch_choices[row["pointer"]] = path
            update_selection()
            if selected_only.isChecked():
                update_visibility(index, row)

        for index, row in enumerate(rows):
            original = QTableWidgetItem(row["stored_path"])
            original.setToolTip(row["pointer"])
            table.setItem(index, 0, original)
            table.setItem(index, 1, QTableWidgetItem(tr(SEARCH_STATUS[row["status"]])))
            if not row["verified_paths"]:
                continue
            choices = QComboBox()
            choices.setAccessibleName("Копия для сохранения")
            choices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            choices.addItem("Пропустить")
            for path in row["verified_paths"]:
                choices.addItem(path, path)
                choices.setItemData(choices.count() - 1, path, Qt.ItemDataRole.ToolTipRole)
            choices.currentIndexChanged.connect(
                lambda _, i=index, entry=row, box=choices: choose_copy(i, entry, box.currentData()))
            table.setCellWidget(index, 2, choices)
            copy_choices.append(choices)
            if len(row["verified_paths"]) == 1:
                unique_choices.append(choices)

        def filter_rows():
            for index, row in enumerate(rows):
                update_visibility(index, row)

        def select_unique_paths():
            for choices in unique_choices:
                choices.setCurrentIndex(1)

        def clear_choices():
            for choices in copy_choices:
                choices.setCurrentIndex(0)

        status_filter.currentIndexChanged.connect(filter_rows)
        selected_only.toggled.connect(filter_rows)
        select_unique.setEnabled(bool(unique_choices))
        select_unique.clicked.connect(select_unique_paths)
        clear.clicked.connect(clear_choices)
        update_selection()

    def save_batch(self, rows):
        choices = dict(self.batch_choices)
        if not choices:
            return
        changes = [(row["pointer"], row["stored_path"], choices[row["pointer"]])
                   for row in rows if row["pointer"] in choices]
        if RecordingPathConfirmation(changes, self).confirmed():
            self.batch_selection = choices
            self.accept()

    def browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Новая папка длительной записи", self.path.text())
        if folder:
            self.path.setText(folder)

    def verify_path(self):
        if self.path.text().strip() and self.recording.currentData():
            self.selection = (self.recording.currentData(), self.path.text())
            self.accept()

    def search_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Папка поиска длительных записей")
        if folder:
            self.batch_folder = folder
            self.accept()
