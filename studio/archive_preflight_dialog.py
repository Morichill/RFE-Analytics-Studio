import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .archive_compatibility import can_repair_recording
from .localization import tr
from .localized_widgets import QComboBox, QDialog, QFileDialog, QLabel, QLineEdit, QPlainTextEdit, QPushButton


class ArchivePreflightDialog(QDialog):
    def __init__(self, title, result, report, parent=None, *, attempt=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(820, 560)
        self.selection = None
        self.batch_folder = None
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
        if attempt:
            if "search" in attempt:
                search = attempt["search"]
                outcome = tr("Пакетный поиск завершён. Сохранено путей · {0} из {1}.").format(
                    search["saved"], search["total"])
            elif attempt.get("batch"):
                outcome = "Пакетный поиск не завершён."
            else:
                outcome = "Новый путь сохранён." if attempt["saved"] else "Новый путь не сохранён."
            layout.addWidget(QLabel(outcome))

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
            batch = QPushButton("Найти и сохранить пути…")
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
