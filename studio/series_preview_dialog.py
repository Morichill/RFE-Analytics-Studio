from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QTableWidgetItem, QVBoxLayout

from .localization import tr
from .localized_widgets import QDialog, QTableWidget
from .widgets import button


class SeriesPreviewDialog(QDialog):
    def __init__(self, rows, archive_problems, parent, *, parameters=()):
        super().__init__(parent)
        self.setWindowTitle("Предпросмотр серии образцов")
        self.resize(1040, 575)
        layout = QVBoxLayout(self)
        known = [row.estimate for row in rows if row.estimate is not None]
        if known:
            total = tr("Оценка времени прогонов: {0:.1f} с · оценено {1} из {2}").format(sum(known), len(known), len(rows))
        else:
            total = tr("Для оценки времени нет сопоставимых завершённых прогонов")
        for caption in (total, tr("Оценка использует медиану до 100 последних сопоставимых прогонов. Смена образцов в неё не входит.")):
            text = QLabel(caption)
            text.setWordWrap(True)
            layout.addWidget(text)
        if parameters:
            layout.addWidget(QLabel(tr("Параметры серии")))
            self.parameters = QPlainTextEdit()
            self.parameters.setReadOnly(True)
            self.parameters.setMaximumHeight(94)
            lines = []
            for variable in parameters:
                line = f"{variable.name} = {variable.value}"
                if variable.minimum is not None or variable.maximum is not None:
                    line += f" · {variable.format_range(variable.minimum, variable.maximum)}"
                lines.append(line)
            self.parameters.setPlainText("\n".join(lines))
            layout.addWidget(self.parameters)
        headers = ("Позиция", "Образец", "Партия", "Повтор", "Оценка времени", "Основание оценки", "Ресурсы")
        self.table = QTableWidget(len(rows), len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for index, width in enumerate((75, 135, 110, 75, 145, 180, 240)):
            self.table.setColumnWidth(index, width)
        layout.addWidget(self.table, 1)
        problems = list(archive_problems)
        for index, row in enumerate(rows):
            prefix = tr("Этот образец") if row.sample_specific else tr("Все сопоставимые прогоны")
            basis = f"{prefix} · {row.observations}" if row.observations else "—"
            cells = (str(row.position), row.sample, row.lot or "—", str(row.repeat),
                     "—" if row.estimate is None else tr("{0:.1f} с").format(row.estimate),
                     basis, " · ".join(row.problems) or tr("Готово"))
            for column, value in enumerate(cells):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(index, column, item)
            problems.extend(f"{row.position} · {row.sample} · {error}" for error in row.problems)
        if problems:
            details = QPlainTextEdit()
            details.setReadOnly(True)
            details.setPlainText("\n".join(problems))
            details.setMaximumHeight(115)
            layout.addWidget(details)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.addStretch()
        self.enqueue = button("Поставить серию в очередь")
        self.enqueue.clicked.connect(self.accept)
        self.enqueue.setEnabled(not problems)
        actions.addWidget(self.enqueue)
        cancel = button("Отмена")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
