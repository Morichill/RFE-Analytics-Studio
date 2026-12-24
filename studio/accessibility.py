from dataclasses import dataclass, fields
import re

from PySide6.QtCore import QEvent, QLibraryInfo, QLocale, QObject, Qt, QTranslator
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QKeySequenceEdit, QListWidget, QScrollArea, QVBoxLayout, QWidget,
)
from .localized_widgets import (
    QDialog, QFormLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
)
from .localization import set_language, tr
from .model import NAMES
from .scpi_profiles import KINDS


PAGE_COMMANDS = {"bench": ("Рабочий стол", "Ctrl+1"), "devices": ("Подключения", "Ctrl+2"),
                 "recipe": ("Эксперимент", "Ctrl+3"), "results": ("Результаты", "Ctrl+4"),
                 **{kind: (NAMES[kind], f"Ctrl+{index}") for index, kind in
                    enumerate(("e7", "s100", "owon", "gw", "rigol"), 5)},
                 **{kind: (NAMES[kind], f"Ctrl+Alt+{index}") for index, kind in enumerate(KINDS, 1)}}
COMMANDS = PAGE_COMMANDS | {"commands": ("Показать команды…", "Ctrl+Shift+P")}
PORTABLE = QKeySequence.SequenceFormat.PortableText
FOCUS_GROUPS = ("Навигация", "Рабочая область", "Строка состояния")
FOCUS_KEYS = ("F6", "Shift+F6")


@dataclass(frozen=True)
class ColorRoles:
    canvas: str = "#080808"
    text: str = "#ffffff"
    boundary: str = "#bcbcbc"
    focus: str = "#fff69b"
    selected: str = "#333333"
    disabled: str = "#b4b4b4"
    first_series: str = "#7deaff"
    second_series: str = "#ffda8b"


HIGH_CONTRAST = ColorRoles()
CONTRAST = {"#101721": "#080808", "#a9bbcf": "#ffffff", "#e7eef8": "#ffffff", "#172230": "#161616",
            "#2a3a50": "#bcbcbc", "#b7c8da": "#ffffff", "#65dec0": "#fff69b", "#141d2a": "#0d0d0d",
            "#76899e": "#b4b4b4"}


@dataclass(frozen=True)
class ViewScale:
    percent: int

    def pixels(self, value):
        return round(value * min(160, max(80, self.percent)) / 100)

    def sidebar_width(self, available):
        return min(self.pixels(209), max(158, available // 3))


def contrast_ratio(foreground, background):
    def luminance(color):
        channels = [int(color[index:index + 2], 16) / 255 for index in (1, 3, 5)]
        linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
        return sum(weight * value for weight, value in zip((0.2126, 0.7152, 0.0722), linear))

    dark, light = sorted((luminance(foreground), luminance(background)))
    return (light + 0.05) / (dark + 0.05)


def ui_style(base, high_contrast, scale):
    base += (
        "QPushButton:focus, QPushButton#navigation:focus, QPushButton#primary:focus, QPushButton#stop:focus, "
        "QComboBox:focus, QLineEdit:focus, QAbstractSpinBox:focus, QAbstractItemView:focus, "
        "QPlainTextEdit:focus, QTextEdit:focus, QCheckBox:focus, QRadioButton:focus, QTabBar:focus {"
        " border: 2px solid #fff69b; }"
    )
    if high_contrast:
        for original, color in CONTRAST.items():
            base = base.replace(original, color)
        base += """
        QMenu, QMenuBar, QListView, QTableView, QTextEdit, QTreeView, QPlainTextEdit {
            background: #080808; color: #ffffff; selection-background-color: #333333; selection-color: #ffffff;
        }
        QMenu::item:selected, QMenuBar::item:selected { background: #333333; color: #ffffff; }
        QComboBox, QLineEdit, QAbstractSpinBox, QHeaderView::section { border-color: #bcbcbc; }
        QPushButton#navigation:checked, QTabBar::tab:selected {
            background: #333333; color: #ffffff; border: 1px solid #bcbcbc; font-weight: bold;
        }
        QPushButton#navigation:checked:focus, QTabBar::tab:selected:focus { border: 2px solid #fff69b; }
        QCheckBox::indicator, QRadioButton::indicator { width: 15px; height: 15px; }
        """
    return re.sub(r"((?:font-size|min-height|max-height):\s*)(\d+)px",
                  lambda match: f"{match[1]}{scale.pixels(int(match[2]))}px", base)


def keymap(raw):
    if not isinstance(raw, dict):
        raise ValueError("Настройки команд должны быть таблицей")
    if set(raw) - COMMANDS.keys():
        raise ValueError("Таблица содержит неизвестную команду")
    mapped = {}
    seen = set()
    reserved = {"Alt+F4", "Alt+Space", "Alt+Tab", "Alt+Shift+Tab", "Ctrl+Esc", "Ctrl+Shift+Esc",
                "Ctrl+Tab", "Ctrl+Shift+Tab", "F1", "Shift+F10", *FOCUS_KEYS}
    for action in (QKeySequence.StandardKey.Undo, QKeySequence.StandardKey.Redo,
                   QKeySequence.StandardKey.Find, QKeySequence.StandardKey.Copy,
                   QKeySequence.StandardKey.Paste, QKeySequence.StandardKey.Cut,
                   QKeySequence.StandardKey.SelectAll, QKeySequence.StandardKey.MoveToNextWord,
                   QKeySequence.StandardKey.MoveToPreviousWord, QKeySequence.StandardKey.DeleteEndOfWord,
                   QKeySequence.StandardKey.DeleteStartOfWord):
        reserved.update(seq.toString(PORTABLE) for seq in QKeySequence.keyBindings(action))
    for key, (title, default) in COMMANDS.items():
        value = raw.get(key, default)
        if not isinstance(value, str):
            raise ValueError(f"{tr(title)} · {tr('сочетание должно быть текстом')}")
        seq = QKeySequence.fromString(value, PORTABLE)
        name = seq.toString(PORTABLE)
        modifiers = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
        if (not name or seq.count() != 1 or seq[0].key() == Qt.Key.Key_unknown
                or not seq[0].keyboardModifiers() & modifiers
                or seq[0].keyboardModifiers() & Qt.KeyboardModifier.MetaModifier):
            raise ValueError(f"{tr(title)} · {tr('укажите сочетание с Ctrl или Alt')}")
        if name in seen or name in reserved:
            raise ValueError(f"{tr(title)} · {name} · {tr('сочетание уже используется')}")
        mapped[key] = name
        seen.add(name)
    return mapped


class NavigationKeys(QObject):
    def __init__(self, buttons):
        super().__init__(buttons[0])
        self.buttons = buttons
        for button in buttons:
            button.installEventFilter(self)

    def eventFilter(self, widget, event):
        if event.type() == QEvent.Type.KeyPress and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            visible = [button for button in self.buttons if button.isVisible() and button.isEnabled()]
            if widget not in visible:
                return super().eventFilter(widget, event)
            index = visible.index(widget)
            targets = {Qt.Key.Key_Up: index - 1, Qt.Key.Key_Down: index + 1,
                       Qt.Key.Key_Home: 0, Qt.Key.Key_End: len(visible) - 1}
            if event.key() in targets:
                visible[targets[event.key()] % len(visible)].setFocus()
                return True
        return super().eventFilter(widget, event)


def focus_first(container):
    widget = container.nextInFocusChain()
    while widget is not container:
        if (container.isAncestorOf(widget) and widget.isVisible() and widget.isEnabled()
                and widget.focusPolicy() & Qt.FocusPolicy.TabFocus):
            widget.setFocus(Qt.FocusReason.ShortcutFocusReason)
            return True
        widget = widget.nextInFocusChain()
    return False


class ShortcutDialog(QDialog):
    def __init__(self, parent, keys):
        super().__init__(parent)
        self.setWindowTitle("Настроить клавиши…")
        layout = QVBoxLayout(self)
        content = QWidget()
        form = QFormLayout(content)
        self.editors = {}
        self.keys = keys
        for key, (title, _) in COMMANDS.items():
            editor = QKeySequenceEdit(QKeySequence.fromString(keys[key], PORTABLE), self)
            editor.setMaximumSequenceLength(1)
            editor.setAccessibleName(tr(title))
            form.addRow(title, editor)
            self.editors[key] = editor
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(content)
        layout.addWidget(area)
        self.resize(490, min(600, parent.height()))
        self.feedback = QLabel("")
        self.feedback.setWordWrap(True)
        layout.addWidget(self.feedback)
        row = QHBoxLayout()
        reset = QPushButton("По умолчанию")
        reset.clicked.connect(self.reset)
        row.addWidget(reset)
        row.addStretch()
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        save = QPushButton("Сохранить")
        save.clicked.connect(self.apply)
        row.addWidget(save)
        layout.addLayout(row)

    def reset(self):
        for key, editor in self.editors.items():
            editor.setKeySequence(QKeySequence.fromString(COMMANDS[key][1], PORTABLE))
        self.feedback.clear()

    def apply(self):
        try:
            self.keys = keymap({key: editor.keySequence().toString(PORTABLE)
                                for key, editor in self.editors.items()})
        except ValueError as error:
            self.feedback.setText(str(error))
            return
        self.accept()


class CommandDialog(QDialog):
    def __init__(self, parent, actions):
        super().__init__(parent)
        self.setWindowTitle("Показать команды…")
        self.actions = tuple(action for action in actions if action.isEnabled())
        self.chosen = None
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск команды")
        self.search.setAccessibleName(tr("Поиск команды"))
        self.search.textChanged.connect(self.filter)
        self.search.returnPressed.connect(self.choose)
        self.search.installEventFilter(self)
        layout.addWidget(self.search)
        self.results = QListWidget()
        self.results.setAccessibleName(tr("Команды"))
        self.results.itemActivated.connect(lambda item: self.choose())
        layout.addWidget(self.results)
        self.filter("")
        self.search.setFocus()
        self.resize(450, 365)

    def filter(self, text):
        self.results.clear()
        self.filtered = []
        for action in self.actions:
            caption = action.text().replace("&", "")
            shortcut = action.shortcut().toString()
            display = f"{caption}    {shortcut}".rstrip()
            if all(word in display.casefold() for word in text.casefold().split()):
                self.filtered.append(action)
                self.results.addItem(display)
        self.results.setCurrentRow(0)

    def eventFilter(self, widget, event):
        if widget is self.search and event.type() == QEvent.Type.KeyPress:
            if event.key() in {Qt.Key.Key_Down, Qt.Key.Key_Up} and self.results.count():
                offset = 1 if event.key() == Qt.Key.Key_Down else -1
                self.results.setCurrentRow((self.results.currentRow() + offset) % self.results.count())
                return True
        return super().eventFilter(widget, event)

    def choose(self):
        if self.results.currentRow() >= 0:
            self.chosen = self.filtered[self.results.currentRow()]
            self.accept()


def show_contrast(parent):
    roles = HIGH_CONTRAST
    labels = {"text": "Текст", "boundary": "Границы", "focus": "Фокус", "disabled": "Неактивный текст",
              "first_series": "График · сплошная линия", "second_series": "График · штриховая линия"}
    dialog = QDialog(parent)
    dialog.setWindowTitle("Таблица контраста")
    form = QFormLayout(dialog)
    for field in fields(roles):
        if field.name in labels:
            color = getattr(roles, field.name)
            form.addRow(labels[field.name], QLabel(f"{color} · {contrast_ratio(color, roles.canvas):.2f}:1"))
    close = QPushButton("Закрыть")
    close.clicked.connect(dialog.accept)
    form.addRow(close)
    dialog.exec()


def set_locale(name, regional=None):
    languages = {"ru": QLocale.Language.Russian, "en": QLocale.Language.English}
    set_language(name)
    QLocale.setDefault(QLocale(languages[regional or name]))
    app = QApplication.instance()
    if app is None:
        return
    old = getattr(app, "studio_translator", None)
    if old is not None:
        app.removeTranslator(old)
    translation = QTranslator(app)
    if name == "ru" and translation.load("qtbase_ru", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translation)
    app.studio_translator = translation


def show_error(parent, details):
    dialog = QDialog(parent)
    dialog.setWindowTitle(details.title)
    layout = QVBoxLayout(dialog)
    form = QFormLayout()
    rows = (("Операция", details.operation), ("Ресурс", details.resource),
            ("Код", details.code), ("Действие", details.action))
    for title, value in rows:
        if not value:
            continue
        text = QLabel(tr(value) if title in {"Действие", "Операция"} else "")
        if title in {"Ресурс", "Код"}:
            from PySide6.QtWidgets import QLabel as RawLabel
            RawLabel.setText(text, value)
        text.setWordWrap(True)
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow(title, text)
    layout.addLayout(form)
    technical = QPlainTextEdit()
    technical.setAccessibleName(tr("Техническое сообщение"))
    technical.setReadOnly(True)
    from PySide6.QtWidgets import QPlainTextEdit as RawTextEdit
    RawTextEdit.setPlainText(technical, details.detail)
    layout.addWidget(technical)
    buttons = QHBoxLayout()
    buttons.addStretch()
    copy = QPushButton("Копировать детали")
    copy.clicked.connect(lambda: QApplication.clipboard().setText(
        "\n".join([tr(details.title), *(f"{tr(title)} · {tr(value) if title in {'Действие', 'Операция'} else value}"
                                       for title, value in rows if value), details.detail])))
    buttons.addWidget(copy)
    button = QPushButton("Закрыть")
    button.clicked.connect(dialog.accept)
    buttons.addWidget(button)
    layout.addLayout(buttons)
    dialog.resize(560, 340)
    dialog.exec()
