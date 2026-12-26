from hashlib import sha256
from pathlib import Path
import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from .localized_widgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox,
)
from .localization import tr
from .projects import MANIFEST, CopySelection, TEMPLATES, ViewDefaults, decode_project, effective_view, load_project, template_issues
from .results import discover_runs
from .widgets import scroll


def open_project_folder(parent, folder):
    root = Path(folder).resolve()
    raw = (root / MANIFEST).read_bytes()
    project, changes = decode_project(root, raw)
    if not changes:
        return project
    message = [project.title, str(project.root), *map(tr, changes),
               f"{tr('Архив проекта')} · {project.archive_path}",
               f"{tr('Планы')} · {project.plans_path}",
               f"{tr('Ресурсы проекта')} · {project.resources_path}",
               tr("Исходный манифест будет сохранён рядом с проектом.")]
    answer = QMessageBox.question(parent, "Миграция проекта", "\n".join(message),
                                  QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                  QMessageBox.StandardButton.No)
    if answer == QMessageBox.StandardButton.Yes:
        return load_project(root, migrate=True, expected=sha256(raw).hexdigest())
    return None


class ProjectDialog(QDialog):
    def __init__(self, parent, source, devices, copying):
        super().__init__(parent)
        self.source, self.devices, self.copying = source, devices, copying
        self.setWindowTitle("Создать копию…" if copying else "Новый проект из шаблона…")
        layout = QVBoxLayout(self)
        body = QWidget()
        form = QFormLayout(body)
        self.title = QLineEdit()
        form.addRow("Название", self.title)
        self.parent_folder = QLineEdit(str(source.root.parent))
        pick = QPushButton("Обзор…")
        pick.clicked.connect(self.pick_folder)
        location = QHBoxLayout()
        location.addWidget(self.parent_folder, 1)
        location.addWidget(pick)
        form.addRow("Родительская папка нового проекта", location)
        self.folder_name = QLineEdit()
        self.folder_name.setPlaceholderText("По названию проекта")
        form.addRow("Имя папки", self.folder_name)
        self.template = QComboBox()
        for key, title in TEMPLATES.items():
            self.template.addItem(title, key)
        self.template.currentIndexChanged.connect(self.refresh_preview)
        self.plans = QCheckBox("Планы экспериментов")
        self.resources = QCheckBox("Файлы из папки ресурсов")
        self.revisions = QCheckBox("Редакции сценариев")
        for item in (self.plans, self.resources, self.revisions):
            item.setChecked(True)
        self.runs = QListWidget()
        self.runs.setAccessibleName(tr("История измерений для копии"))
        self.runs.setMinimumHeight(140)
        if copying:
            for item in (self.plans, self.resources, self.revisions):
                form.addRow(item)
            form.addRow("История измерений для копии", self.runs)
            for run in discover_runs(source.archive):
                if run.directory.is_relative_to(source.archive) and run.status != "Неизвестен":
                    self.add_run(run.directory, run.caption)
            for parent in (source.archive, source.archive / "demo"):
                if parent.is_dir():
                    for folder in sorted(parent.glob("recording-*")):
                        if folder.resolve().is_relative_to(source.archive) and (folder / "recording.json").is_file():
                            try:
                                meta = json.loads((folder / "recording.json").read_text(encoding="utf-8"))
                                if meta.get("status") in {"completed", "cancelled", "failed"}:
                                    self.add_run(folder, f"{tr('Длительная запись')} · {folder.name}")
                            except (OSError, ValueError, AttributeError):
                                continue
        else:
            form.addRow("Шаблон", self.template)
        self.preview = QLabel("")
        self.preview.setTextFormat(Qt.TextFormat.PlainText)
        self.preview.setWordWrap(True)
        form.addRow(self.preview)
        layout.addWidget(scroll(body))
        self.feedback = QLabel("")
        self.feedback.setWordWrap(True)
        layout.addWidget(self.feedback)
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        create = QPushButton("Создать")
        create.clicked.connect(self.confirm)
        row.addWidget(cancel)
        row.addWidget(create)
        layout.addLayout(row)
        self.refresh_preview()
        self.resize(690, 480)

    def add_run(self, directory, caption):
        item = QListWidgetItem(caption, self.runs)
        item.setData(Qt.ItemDataRole.UserRole, directory.relative_to(self.source.archive).as_posix())
        item.setCheckState(Qt.CheckState.Unchecked)

    def pick_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Родительская папка нового проекта", self.parent_folder.text())
        if path:
            self.parent_folder.setText(path)

    def refresh_preview(self):
        if self.copying:
            self.preview.setText("В копию входят стенды, образцы, блоки, профили приборов и шаблоны протоколов.")
            return
        mode = self.template.currentData()
        summaries = {"empty": "Папки проекта и пустой стенд.",
                     "bench": "Стенды, блоки, планы и файлы ресурсов текущего проекта.",
                     "electrical": "Три роли приборов и стартовый план чтения показаний."}
        try:
            issues = template_issues(mode, self.source, self.devices)
        except (OSError, ValueError) as error:
            issues = [str(error)]
        text = tr(summaries[mode])
        if issues:
            text += "\n" + tr("Проверьте подключения перед запуском:") + "\n" + "\n".join(issues)
        self.preview.setText(text)

    def confirm(self):
        self.project_title = self.title.text().strip()
        name = self.folder_name.text().strip() or self.project_title
        parent = self.parent_folder.text().strip()
        if (not self.project_title or not name or Path(name).name != name or name in {".", ".."}
                or any(char in name for char in '<>:"/\\|?*') or name.endswith((".", " "))
                or Path(name).is_reserved()):
            self.feedback.setText("Укажите название проекта и допустимое имя новой папки.")
            return
        if not parent or not Path(parent).is_absolute() or not Path(parent).is_dir():
            self.feedback.setText("Выберите существующую родительскую папку.")
            return
        self.target = Path(parent) / name
        self.kind = "copy" if self.copying else self.template.currentData()
        runs = tuple(self.runs.item(row).data(Qt.ItemDataRole.UserRole) for row in range(self.runs.count())
                     if self.runs.item(row).checkState() == Qt.CheckState.Checked)
        self.selection = CopySelection(self.plans.isChecked(), self.resources.isChecked(),
                                       self.revisions.isChecked(), runs)
        self.accept()


class ProjectSettingsDialog(QDialog):
    def __init__(self, parent, project, personal, operator=""):
        super().__init__(parent)
        self.setWindowTitle("Общие и личные настройки…")
        layout = QVBoxLayout(self)
        body = QWidget()
        form = QFormLayout(body)
        self.title = QLineEdit(project.title if project else "")
        self.title.setEnabled(project is not None)
        form.addRow("Название проекта", self.title)
        self.actor = QLineEdit(operator)
        if project:
            form.addRow("Имя оператора", self.actor)
            origin = tr(TEMPLATES.get(project.template, "Копия проекта"))
            if project.origin:
                origin += f" · {project.origin.title}"
            template = QLabel(origin)
            template.setTextFormat(Qt.TextFormat.PlainText)
            template.setWordWrap(True)
            form.addRow("Происхождение проекта", template)
        for label, path in (("Корень проекта", project.root if project else ""),
                            ("Архив проекта", project.archive if project else parent.archive_path),
                            ("Планы", project.plans if project else ""),
                            ("Ресурсы проекта", project.resources if project else parent.state_path)):
            field = QLineEdit(str(path))
            field.setReadOnly(True)
            form.addRow(label, field)
        self.default_plan = QComboBox()
        self.default_plan.addItem("Без стартового плана", "")
        if project:
            names = {path.relative_to(project.plans).as_posix() for path in project.plans.rglob("*.json")
                     if path.is_file() and path.resolve().is_relative_to(project.plans)}
            if project.default_plan:
                names.add(project.default_plan)
            for name in sorted(names):
                self.default_plan.addItem(name, name)
            self.default_plan.setCurrentIndex(self.default_plan.findData(project.default_plan))
        self.default_plan.setEnabled(project is not None)
        form.addRow("План при открытии", self.default_plan)
        defaults = project.view if project else ViewDefaults()
        self.shared_scale = self.scale_editor(defaults.ui_scale)
        self.shared_theme = self.theme_editor(defaults.contrast)
        for title, editor in (("Масштаб проекта", self.shared_scale), ("Тема проекта", self.shared_theme)):
            editor.setEnabled(project is not None)
            form.addRow(title, editor)
        self.override_scale = QCheckBox("Переопределить масштаб")
        self.override_scale.setChecked("ui_scale" in personal)
        self.personal_scale = self.scale_editor(personal.get("ui_scale", defaults.ui_scale))
        self.personal_scale.setEnabled(self.override_scale.isChecked())
        self.override_scale.toggled.connect(self.personal_scale.setEnabled)
        form.addRow(self.override_scale, self.personal_scale)
        self.personal_theme = self.theme_editor(personal.get("contrast"), inherit=True)
        form.addRow("Личная тема", self.personal_theme)
        self.resolved = QLabel("")
        self.resolved.setWordWrap(True)
        form.addRow("Действующие значения", self.resolved)
        for editor in (self.shared_scale, self.personal_scale):
            editor.valueChanged.connect(self.preview)
        for editor in (self.shared_theme, self.personal_theme):
            editor.currentIndexChanged.connect(self.preview)
        self.override_scale.toggled.connect(self.preview)
        self.preview()
        layout.addWidget(scroll(body))
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Сохранить")
        save.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(save)
        layout.addLayout(row)
        self.resize(700, 550)

    @staticmethod
    def scale_editor(value):
        editor = QSpinBox()
        editor.setRange(80, 160)
        editor.setSuffix("%")
        editor.setValue(value)
        return editor

    @staticmethod
    def theme_editor(value, inherit=False):
        editor = QComboBox()
        if inherit:
            editor.addItem("Как в проекте", None)
        editor.addItem("Стандартная", False)
        editor.addItem("Высокая контрастность", True)
        editor.setCurrentIndex(editor.findData(value))
        return editor

    def shared(self):
        return ViewDefaults(self.shared_scale.value(), self.shared_theme.currentData())

    def personal(self):
        personal = {"ui_scale": self.personal_scale.value()} if self.override_scale.isChecked() else {}
        if self.personal_theme.currentData() is not None:
            personal["contrast"] = self.personal_theme.currentData()
        return personal

    def preview(self):
        view, origins = effective_view(self.shared(), self.personal())
        theme = tr("Высокая контрастность" if view.contrast else "Стандартная")
        self.resolved.setText(f"{view.ui_scale}% · {tr(origins['ui_scale'])}\n"
                              f"{theme} · {tr(origins['contrast'])}")
