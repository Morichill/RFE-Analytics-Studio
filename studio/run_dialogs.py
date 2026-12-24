from collections import deque
import json
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QListWidget, QVBoxLayout,
)
from .localized_widgets import PlotWidget
from .localized_widgets import (
    QDialog, QLabel,
)

from .widgets import button


QUEUE_STATES = {"queued": "Ожидает", "running": "Идёт", "completed": "Готово", "failed": "Ошибка",
                "out_of_limit": "Вне допуска", "cancelled": "Отменено"}


class QueueDialog(QDialog):
    start_requested = Signal()
    stop_requested = Signal()
    move_requested = Signal(int, int)
    cancel_requested = Signal(int)

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Очередь прогонов")
        self.resize(690, 390)
        self.jobs = ()
        layout = QVBoxLayout(self)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.list = QListWidget()
        layout.addWidget(self.list)
        actions = QHBoxLayout()
        controls = (("↑", lambda: self.move(-1)), ("↓", lambda: self.move(1)), ("Отменить выбранное", self.cancel),
                    ("Способ остановки…", self.stop_requested.emit), ("Запустить очередь", self.start_requested.emit))
        for text, callback in controls:
            control = button(text)
            control.clicked.connect(callback)
            actions.addWidget(control)
        layout.addLayout(actions)

    def set_jobs(self, jobs, stand, demo):
        current = self.selected()
        self.jobs = jobs
        self.list.clear()
        queue = [job for job in jobs if job.state == "queued"]
        details = f"Стенд «{stand.name}» · ожидает заданий: {len(queue)}"
        if queue and (queue[0].stand_id != stand.id or bool(queue[0].demo) != demo):
            details += f" · первое задание ждёт стенд «{queue[0].stand_name}» и подходящий режим"
        self.status.setText(details)
        for row, job in enumerate(jobs):
            mode = " · демо" if job.demo else ""
            detail = f" · {job.reason}" if job.reason else ""
            self.list.addItem(f"#{job.id} · {QUEUE_STATES[job.state]} · {job.title} · {job.stand_name}{mode}{detail}")
            self.list.item(row).setToolTip(job.result or job.output)
            if current and current.id == job.id:
                self.list.setCurrentRow(row)

    def selected(self):
        row = self.list.currentRow()
        return self.jobs[row] if 0 <= row < len(self.jobs) else None

    def move(self, delta):
        job = self.selected()
        if job and job.state == "queued":
            self.move_requested.emit(job.id, delta)

    def cancel(self):
        job = self.selected()
        if job and job.state == "queued":
            self.cancel_requested.emit(job.id)


class TimelineDialog(QDialog):
    def __init__(self, directory, parent):
        super().__init__(parent)
        self.setWindowTitle("Диаграмма прогона")
        self.resize(780, 470)
        self.entries = deque(maxlen=500)
        self.directory = Path(directory) if directory else None
        layout = QVBoxLayout(self)
        self.info = QLabel()
        layout.addWidget(self.info)
        self.plot = PlotWidget(background="#101721")
        self.plot.setLabel("bottom", "Время с начала прогона, с")
        self.plot.showGrid(x=True, alpha=0.25)
        layout.addWidget(self.plot, 1)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self.draw)
        self.reload()

    def set_directory(self, directory):
        self.directory = Path(directory)
        self.reload()

    def reload(self):
        self.entries.clear()
        if self.directory:
            try:
                with (self.directory / "journal.jsonl").open(encoding="utf-8") as stream:
                    for line in stream:
                        try:
                            entry = json.loads(line)
                        except ValueError:
                            continue
                        if entry.get("event") == "step_interval":
                            self.entries.append(entry)
            except OSError:
                pass
        self.draw()

    def add(self, data):
        if data in self.entries:
            return
        self.entries.append(data)
        if not self.timer.isActive():
            self.timer.start()

    def draw(self):
        self.plot.clear()
        self.info.setText(f"Интервалов на диаграмме: {len(self.entries)} · последние 500" if self.entries
                          else "Интервалы появятся после завершения действий")
        lanes = {}
        ticks = []
        for entry in self.entries:
            key = entry["lane"], entry["step"]
            lane = lanes.setdefault(key, len(lanes))
            if lane == len(ticks):
                ticks.append((lane, f"{entry['step']} · {entry['action']}"))
            start, end = entry["start_s"], entry["end_s"]
            width = max(end - start, 0.00001)
            color = "#6edbc0" if entry["status"] == "completed" else "#ffad78"
            bar = pg.BarGraphItem(x0=start, width=width, y=lane, height=0.62, brush=color)
            bar.setToolTip(f"Цикл {entry['cycle']} · {entry['lane']}\n{start:g}–{end:g} с · {entry['status']}")
            self.plot.addItem(bar)
        self.plot.getAxis("left").setTicks([ticks])
