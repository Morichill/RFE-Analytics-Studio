from pathlib import Path
import re


SECTIONS = {
    "start": ("Первый запуск", "Getting started"),
    "bench": ("Рабочий стол", "Workbench"),
    "devices": ("Подключения", "Connections"),
    "recipe": ("Эксперимент", "Experiment"),
    "results": ("Результаты", "Results"),
    "instrument": ("Прибор", "Instrument"),
    "diagnostics": ("Диагностика", "Diagnostics"),
    "release": ("Квалификация и ввод в эксплуатацию", "Qualification and commissioning"),
    "projects": ("Проекты", "Projects"),
    "analysis": ("Дополнительные приборы и анализ", "Additional instruments and analysis"),
    "keyboard": ("Клавиатура и оформление", "Keyboard and appearance"),
    "backups": ("Резервные копии и перенос данных", "Backups and archive relocation"),
}


def operator_section(root, locale, screen, role, app_version):
    english = locale == "en"
    path = Path(root) / ("OPERATOR.en.md" if english else "OPERATOR.md")
    text = path.read_text(encoding="utf-8-sig")
    marker = re.search(r"(?m)^(?:Версия|Version) (\d+\.\d+\.\d+)\.", text)
    if marker is None:
        raise ValueError("В руководстве отсутствует номер версии")
    version = marker[1]
    key = screen if screen in SECTIONS else "instrument"
    if role == "maintenance":
        key = "release" if key in {"recipe", "results"} else "diagnostics"
    heading = SECTIONS[key][english]
    contents = re.split(r"(?m)^## ", text)
    for section in contents[1:]:
        title, _, body = section.partition("\n")
        if title.strip() == heading:
            return {"title": heading, "text": body.strip(), "version": version,
                    "stale": app_version.split("-", 1)[0] != version, "path": path}
    raise ValueError(f"В руководстве отсутствует раздел «{heading}»")


def program_guide(root, version, parent):
    from PySide6.QtGui import QTextCursor
    from PySide6.QtWidgets import QHBoxLayout, QListWidget, QTextBrowser, QVBoxLayout

    from .localization import language, tr
    from .localized_widgets import QDialog, QPushButton

    dialog = QDialog(parent)
    dialog.setObjectName("programGuide")
    dialog.setWindowTitle("Гид по программе…")
    dialog.resize(780, 560)
    layout = QVBoxLayout(dialog)
    topics = QListWidget()
    topics.setObjectName("guideTopics")
    topics.setAccessibleName(tr("Разделы гида"))
    layout.addWidget(topics)
    topics.setMaximumHeight(155)
    document = QTextBrowser()
    document.setObjectName("guideDocument")
    layout.addWidget(document, 1)
    actions = QHBoxLayout()
    layout.addLayout(actions)
    actions.addStretch()
    go = QPushButton("Перейти к разделу")
    go.setObjectName("guideOpenPage")
    go.clicked.connect(dialog.accept)
    actions.addWidget(go)
    close = QPushButton("Закрыть")
    close.clicked.connect(dialog.reject)
    actions.addWidget(close)
    entries = (
        ("start", "bench"), ("bench", "bench"), ("devices", "devices"),
        ("recipe", "recipe"), ("results", "results"), ("analysis", None),
        ("projects", None), ("backups", None), ("keyboard", None), ("diagnostics", None),
    )
    locale = language()
    topics.addItems([SECTIONS[key][locale == "en"] for key, _ in entries])

    def display(index):
        if index < 0:
            return
        key, dialog.page = entries[index]
        go.setEnabled(dialog.page is not None)
        try:
            section = operator_section(root, locale, key, "operator", version)
            document.setMarkdown(f"# {section['title']}\n\n{section['text']}")
            document.moveCursor(QTextCursor.MoveOperation.Start)
        except (OSError, ValueError):
            document.setPlainText(tr("Справка недоступна"))

    topics.currentRowChanged.connect(display)
    topics.setCurrentRow(0)
    topics.setFocus()
    return dialog
