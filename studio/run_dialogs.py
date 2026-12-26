from collections import deque
import json
from pathlib import Path
from threading import Lock

import pyqtgraph as pg
from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QListWidget, QPlainTextEdit, QVBoxLayout,
)
from .localized_widgets import PlotWidget
from .localized_widgets import (
    QCheckBox, QDialog, QDoubleSpinBox, QLabel,
)

from .widgets import button
from .localization import tr


QUEUE_STATES = {"queued": "Ожидает", "running": "Идёт", "completed": "Готово", "failed": "Ошибка",
                "out_of_limit": "Вне допуска", "cancelled": "Отменено", "interrupted": "Прервано", "skipped": "Пропущено"}


EVENT_LABELS = {
    "start": "Начало прогона", "cycle": "Цикл", "step": "Шаг", "step_interval": "Итог шага",
    "skipped": "Шаг пропущен", "pause": "Пауза", "resume": "Продолжение", "operator_wait": "Ожидание оператора",
    "operator_decision": "Решение оператора", "simulation_issue": "Событие симуляции",
    "failure_details": "Ошибка", "analysis_check": "Проверка по шаблону анализа", "finish": "Итог прогона",
}


class RunEventDialog(QDialog):
    replay_requested = Signal(float)
    stop_requested = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("События прогона")
        self.resize(760, 420)
        self.lock = Lock()
        self.pending = deque(maxlen=500)
        layout = QVBoxLayout(self)
        self.status = QLabel("Ожидание прогона")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(self.pending.maxlen)
        layout.addWidget(self.log)
        tools = QHBoxLayout()
        speed_label = QLabel("Скорость повтора")
        self.speed = QDoubleSpinBox()
        self.speed.setRange(0, 10)
        self.speed.setDecimals(1)
        self.speed.setSingleStep(0.5)
        self.speed.setToolTip(tr("Ноль — без задержек"))
        speed_label.setBuddy(self.speed)
        self.replay = button("Повторить журнал…")
        self.replay.clicked.connect(lambda: self.replay_requested.emit(self.speed.value()))
        self.stop = button("Остановить повтор")
        self.stop.clicked.connect(self.stop_requested.emit)
        for control in (speed_label, self.speed, self.replay, self.stop):
            tools.addWidget(control)
        tools.addStretch()
        layout.addLayout(tools)
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self.flush)
        self.timer.start()

    def reset(self, message):
        with self.lock:
            self.pending.clear()
        self.log.clear()
        self.status.setText(message)

    def set_actions(self, can_replay, replaying):
        self.replay.setEnabled(can_replay)
        self.speed.setEnabled(can_replay)
        self.stop.setEnabled(replaying)

    def record(self, record):
        with self.lock:
            self.pending.append(record)

    def flush(self):
        with self.lock:
            records = tuple(self.pending)
            self.pending.clear()
        lines = []
        for record in records:
            text = tr(EVENT_LABELS[record["event"]])
            if cycle := record.get("cycle"):
                text += f" · {tr('Цикл')} {cycle}"
            if step := record.get("step"):
                text += f" · {tr('Шаг')} {step}"
            if status := record.get("status", record.get("decision")):
                text += f" · {tr(QUEUE_STATES.get(status, status))}"
            if detail := record.get("detail", record.get("action")):
                text += f" · {' '.join(str(detail).splitlines())}"
            stamp = record.get("time", record.get("finish", ""))
            lines.append(f"#{record['seq']} · {stamp} · {text}")
        if lines:
            self.log.appendPlainText("\n".join(lines))
            self.status.setText(f"{records[-1]['run_id']} · {text}")


class QueueDialog(QDialog):
    start_requested = Signal()
    stop_requested = Signal()
    move_requested = Signal(int, int)
    cancel_requested = Signal(int)
    independent_requested = Signal()
    requeue_requested = Signal(int)
    archive_requested = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Очередь прогонов")
        self.resize(690, 390)
        self.jobs = ()
        layout = QVBoxLayout(self)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.only_recovery = QCheckBox("Только прерванные и пропущенные")
        self.only_recovery.toggled.connect(self.populate)
        layout.addWidget(self.only_recovery)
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
        recovery = QHBoxLayout()
        for caption, handler in (("Запустить независимые задания", self.independent_requested.emit),
                                 ("Вернуть пропущенное в очередь", self.requeue),
                                 ("Открыть архив задания", self.open_archive)):
            control = button(caption)
            control.clicked.connect(handler)
            recovery.addWidget(control)
        layout.addLayout(recovery)

    def set_jobs(self, jobs, stand, demo):
        self.jobs = jobs
        queue = [job for job in jobs if job.state == "queued"]
        details = f"Стенд «{stand.name}» · ожидает заданий: {len(queue)}"
        if queue and (queue[0].stand_id != stand.id or bool(queue[0].demo) != demo):
            details += f" · первое задание ждёт стенд «{queue[0].stand_name}» и подходящий режим"
        self.status.setText(details)
        self.populate()

    def populate(self):
        current = self.selected()
        self.list.clear()
        self.visible = tuple(job for job in self.jobs
                             if not self.only_recovery.isChecked() or job.state in {"interrupted", "skipped"})
        for row, job in enumerate(self.visible):
            mode = " · демо" if job.demo else ""
            detail = f" · {tr(job.reason)}" if job.reason else ""
            self.list.addItem(f"#{job.id} · {tr(QUEUE_STATES[job.state])} · {job.title} · {job.stand_name}{mode}{detail}")
            self.list.item(row).setToolTip(job.result or job.output)
            if current and current.id == job.id:
                self.list.setCurrentRow(row)

    def selected(self):
        row = self.list.currentRow()
        visible = getattr(self, "visible", ())
        return visible[row] if 0 <= row < len(visible) else None

    def requeue(self):
        job = self.selected()
        if job and job.state == "skipped":
            self.requeue_requested.emit(job.id)

    def open_archive(self):
        job = self.selected()
        if job and job.result:
            self.archive_requested.emit(job.result)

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
