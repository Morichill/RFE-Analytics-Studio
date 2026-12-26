from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QProgressBar, QVBoxLayout

from .learning import LearningProgress, ROUTES
from .localization import tr
from .localized_widgets import QComboBox, QDialog, QLabel, QMessageBox, QPushButton


class LearningDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Учебные маршруты")
        self.studio = parent
        self.progress = LearningProgress(parent.settings)
        self.evidence = {key: set() for key in ROUTES}
        layout = QVBoxLayout(self)
        self.routes = QComboBox()
        self.routes.setAccessibleName("Учебные маршруты")
        for key, route in ROUTES.items():
            self.routes.addItem(route.title, key)
        self.routes.setCurrentIndex(self.routes.findData(self.progress.current))
        layout.addWidget(self.routes)
        self.bar = QProgressBar()
        self.bar.setAccessibleName(tr("Прогресс обучения"))
        self.bar.setStyleSheet("QProgressBar { max-height: 16px; }")
        layout.addWidget(self.bar)
        self.heading = QLabel("")
        self.heading.setObjectName("sectionTitle")
        self.goal = QLabel("")
        self.hint = QLabel("")
        self.feedback = QLabel("")
        for label in (self.heading, self.goal, self.hint, self.feedback):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(label)
        actions = QHBoxLayout()
        self.go = QPushButton("Открыть раздел задания")
        self.go.clicked.connect(self.open_section)
        self.check = QPushButton("Проверить задание")
        self.check.clicked.connect(self.advance)
        reset = QPushButton("Сбросить маршрут")
        reset.clicked.connect(self.reset)
        examples = QPushButton("Учебные примеры…")
        examples.clicked.connect(self.studio.open_learning_examples)
        for button in (self.go, self.check, reset, examples):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.routes.currentIndexChanged.connect(self.change_route)
        self.refresh(self.progress.issue)
        self.resize(620, 280)

    def refresh(self, message=""):
        lesson = self.progress.lesson
        total = len(ROUTES[self.progress.current].lessons)
        self.bar.setRange(0, total)
        self.bar.setValue(self.progress.count)
        self.heading.setText(f"{self.progress.count + 1}/{total} · {tr(lesson.title)}" if lesson
                             else tr("Все задания маршрута пройдены"))
        self.goal.setText(lesson.goal if lesson else "")
        self.hint.setText(lesson.hint if lesson else "")
        self.feedback.setText(message)
        self.go.setEnabled(lesson is not None)
        self.check.setEnabled(lesson is not None)

    def change_route(self):
        self.progress.select(self.routes.currentData())
        self.refresh()

    def note(self, key):
        lesson = self.progress.lesson
        remaining = ROUTES[self.progress.current].lessons[self.progress.count:]
        if any(item.key == key for item in remaining):
            self.evidence[self.progress.current].add(key)
        if lesson and lesson.key == key:
            self.feedback.setText("Цель достигнута. Проверьте задание, чтобы продолжить.")

    def open_section(self):
        if self.progress.lesson and self.studio.simulation_available():
            self.studio.switch_page(self.progress.lesson.page, focus=True)
            self.studio.raise_()
            self.studio.activateWindow()

    def advance(self):
        lesson = self.progress.lesson
        if not lesson or not self.studio.simulation_available():
            return
        evidence = self.evidence[self.progress.current]
        ready = lesson.key in evidence or (lesson.key == "devices"
                                            and any(device.transport == "demo" for device in self.studio.devices))
        if ready and self.progress.complete(lesson.key):
            evidence.discard(lesson.key)
            upcoming = self.progress.lesson
            self.refresh("Цель достигнута. Проверьте задание, чтобы продолжить."
                         if upcoming and upcoming.key in evidence else "Прогресс сохранён.")
        else:
            self.feedback.setText("Цель ещё не достигнута. Выполните действие из подсказки.")

    def reset(self):
        answer = QMessageBox.question(self, "Сбросить маршрут", "Начать выбранный маршрут с первого задания?",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self.progress.reset()
            self.evidence[self.progress.current].clear()
            self.refresh("Маршрут сброшен. Начните первое задание.")
