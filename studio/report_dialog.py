from base64 import b64encode
from dataclasses import replace
from itertools import islice
from pathlib import Path

from PySide6.QtPrintSupport import QAbstractPrintDialog, QPrintDialog, QPrintPreviewDialog
from PySide6.QtWidgets import QHBoxLayout, QTextBrowser, QVBoxLayout

from .datasets import file_digest
from .localization import tr
from .localized_widgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QInputDialog,
    QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox,
)
from .report_printing import paint_report, print_layout, report_document, report_printer, write_report_pdf
from .reports import (
    REQUIRED, SECTIONS, SOURCE_FILES, TEMPLATES, ReportOptions, build_report, history_signature,
    load_revision, load_templates, report_presets, save_revision, save_template,
)


class ReportDialog(QDialog):
    def __init__(self, parent, run, figure=b"", templates_path=None):
        super().__init__(parent)
        self.setWindowTitle("Протокол измерений")
        self.resize(960, 780)
        self.run = run
        self.original_figure = b64encode(figure).decode("ascii")
        self.figure = self.original_figure
        self.report = None
        self.templates_path = Path(templates_path) if templates_path is not None else None
        self.history = history_signature(run.directory)
        self.parent_revision = None
        self.templates = report_presets() | load_templates(self.templates_path)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)

        self.template = QComboBox()
        self.fill_templates("standard")
        template_row = QHBoxLayout()
        template_row.addWidget(self.template, 1)
        self.template_save = QPushButton("Сохранить шаблон…")
        self.template_save.clicked.connect(self.store_template)
        self.template_save.setEnabled(self.templates_path is not None)
        template_row.addWidget(self.template_save)
        form.addRow("Шаблон", template_row)

        self.author = QLineEdit(run.operator)
        self.notes = QPlainTextEdit()
        self.notes.setMaximumHeight(65)
        self.metrics = QLineEdit()
        self.metrics.setPlaceholderText("Все метрики, либо названия через точку с запятой")
        self.landscape = QCheckBox("Альбомная ориентация")
        self.paper = QComboBox()
        for paper in ("A4", "Letter"):
            self.paper.addItem(paper, paper)
        self.margin = QSpinBox()
        self.margin.setRange(5, 30)
        self.margin.setSuffix(" мм")
        self.header = QCheckBox("Верхний колонтитул")
        self.footer = QCheckBox("Номера страниц")
        self.include_figure = QCheckBox("Текущий график")
        form.addRow("Автор", self.author)
        form.addRow("Комментарий", self.notes)

        sections = QHBoxLayout()
        self.sections = {}
        for key, name in SECTIONS.items():
            check = QCheckBox(name)
            self.sections[key] = check
            sections.addWidget(check)
        sections.addWidget(self.include_figure)
        form.addRow("Разделы", sections)
        form.addRow("Метрики", self.metrics)

        sources = QHBoxLayout()
        self.sources = {}
        for name in SOURCE_FILES:
            checkbox = QCheckBox(name)
            self.sources[name] = checkbox
            sources.addWidget(checkbox)
        form.addRow("Источники", sources)

        print_options = QHBoxLayout()
        for widget in (self.paper, self.landscape, self.margin, self.header, self.footer):
            print_options.addWidget(widget)
        form.addRow("Печать", print_options)

        self.editor = QTextBrowser()
        self.editor.setOpenLinks(False)
        self.editor.anchorClicked.connect(self.show_source)
        layout.addWidget(self.editor, 1)
        history_row = QHBoxLayout()
        layout.addLayout(history_row)
        self.versions = QComboBox()
        self.versions.currentIndexChanged.connect(self.version_changed)
        history_row.addWidget(self.versions, 1)
        for title, action in (("Обновить историю", self.reload_history), ("Продолжить редакцию", self.fork_revision)):
            button = QPushButton(title)
            button.clicked.connect(action)
            history_row.addWidget(button)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.build_button = QPushButton("Собрать протокол")
        self.build_button.clicked.connect(self.compile)
        self.save_button = QPushButton("Сохранить редакцию")
        self.save_button.clicked.connect(self.save)
        for button in (self.build_button, self.save_button):
            controls.addWidget(button)
        for title, action in (("Просмотр печати", self.preview), ("Печать…", self.print_report), ("PDF…", self.pdf)):
            button = QPushButton(title)
            button.clicked.connect(action)
            controls.addWidget(button)
        self.template.currentIndexChanged.connect(self.apply_template)
        self.refresh_versions()
        self.fill_form(self.templates["standard"])

    def fill_templates(self, active):
        self.template.blockSignals(True)
        self.template.clear()
        for key in self.templates:
            self.template.addItem(TEMPLATES.get(key, key), key)
        self.template.setCurrentIndex(self.template.findData(active))
        self.template.blockSignals(False)

    def form_options(self):
        return ReportOptions(
            sections=tuple(key for key, check in self.sections.items() if check.isChecked()),
            metrics=tuple(name.strip() for name in self.metrics.text().split(";") if name.strip()),
            landscape=self.landscape.isChecked(), margin_mm=self.margin.value(),
            sources=tuple(name for name, check in self.sources.items() if check.isChecked()),
            template=self.template.currentData() or "standard", paper=self.paper.currentData(), header=self.header.isChecked(),
            footer=self.footer.isChecked(), include_figure=self.include_figure.isChecked())

    def fill_form(self, options):
        self.metrics.setText("; ".join(options.metrics))
        for key, check in self.sections.items():
            check.setChecked(key in options.sections)
        for key, check in self.sources.items():
            check.setChecked(key in options.sources)
        self.paper.setCurrentIndex(self.paper.findData(options.paper))
        self.landscape.setChecked(options.landscape)
        self.margin.setValue(options.margin_mm)
        self.header.setChecked(options.header)
        self.footer.setChecked(options.footer)
        self.include_figure.setChecked(bool(self.figure) and options.include_figure)
        self.set_editable(self.versions.currentData() is None)

    def set_editable(self, enabled):
        for widget in (self.template, self.author, self.notes, self.metrics, self.paper, self.landscape, self.margin,
                       self.header, self.footer, self.build_button, self.save_button, *self.sources.values()):
            widget.setEnabled(enabled)
        for key, check in self.sections.items():
            check.setEnabled(enabled and key not in REQUIRED)
        self.template_save.setEnabled(enabled and self.templates_path is not None)
        self.include_figure.setEnabled(enabled and bool(self.figure))

    def apply_template(self):
        key = self.template.currentData()
        if key in self.templates:
            self.fill_form(self.templates[key])

    def store_template(self):
        if self.templates_path is None:
            return
        name, accepted = QInputDialog.getText(self, "Сохранить шаблон", "Имя шаблона")
        if accepted:
            try:
                options = replace(self.form_options(), template=name).normalized()
                save_template(self.templates_path, options)
                self.templates[options.template] = options
                self.fill_templates(options.template)
            except (OSError, ValueError, RuntimeError) as error:
                QMessageBox.warning(self, "Шаблон", str(error))

    def revision_path(self, name):
        return self.run.directory / "reports" / name

    def refresh_versions(self, active=None):
        self.versions.blockSignals(True)
        self.versions.clear()
        self.versions.addItem("Новая редакция", None)
        for name, _ in reversed(self.history):
            caption = name.removesuffix(".json")
            try:
                record = load_revision(self.revision_path(name))
                caption += f" · {record['author']} · {record['created'][:16].replace('T', ' ')}"
            except (OSError, ValueError, KeyError, TypeError):
                caption += " · " + tr("Редакция недоступна")
            self.versions.addItem(caption, name)
        self.versions.setCurrentIndex(max(0, self.versions.findData(active)))
        self.versions.blockSignals(False)
        self.set_editable(self.versions.currentData() is None)

    def reload_history(self):
        try:
            self.history = history_signature(self.run.directory)
            active = self.versions.currentData()
            self.refresh_versions(active)
            if active is not None:
                self.version_changed()
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Редакция", str(error))

    def show_report(self):
        report_document(self.report, self.editor.document(), width=max(320, self.editor.viewport().width() - 18))

    def version_changed(self):
        name = self.versions.currentData()
        try:
            if name:
                self.report = load_revision(self.revision_path(name))
                self.show_report()
            else:
                self.report = None
                self.parent_revision = None
                self.figure = self.original_figure
                self.editor.clear()
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.report = None
            self.editor.clear()
            QMessageBox.warning(self, "Протокол", str(error))
        self.set_editable(name is None)

    def fork_revision(self):
        name = self.versions.currentData()
        if not name or not self.report:
            return
        saved = self.report
        options = ReportOptions(**saved["options"]).normalized()
        self.versions.setCurrentIndex(0)
        self.parent_revision = name
        self.figure = saved.get("figure_png") or ""
        if options.template not in self.templates:
            self.templates[options.template] = options
        self.fill_templates(options.template)
        self.fill_form(options)
        self.notes.setPlainText(saved["manual_notes"])
        self.set_editable(True)

    def compile(self):
        if self.versions.currentData() is not None:
            return
        try:
            self.report = build_report(self.run.directory, self.form_options(), self.author.text(),
                                       self.notes.toPlainText(), self.figure)
            self.show_report()
        except (OSError, ValueError) as error:
            self.report = None
            QMessageBox.warning(self, "Протокол", str(error))

    def save(self):
        if self.versions.currentData() is not None:
            return
        self.compile()
        if not self.report:
            return
        try:
            path = save_revision(self.run.directory, self.report, self.history, self.parent_revision)
            self.history = history_signature(self.run.directory)
            self.parent_revision = None
            self.refresh_versions(path.name)
            self.version_changed()
        except (OSError, ValueError, RuntimeError) as error:
            QMessageBox.warning(self, "Редакция", str(error))

    def show_source(self, link):
        if self.report is None or link.scheme() != "report":
            return
        action, _, value = link.path().partition("/")
        if action == "journal" and value.isdecimal() and 1 <= int(value):
            name, line = "journal.jsonl", int(value)
        elif action == "source" and value in SOURCE_FILES:
            name, line = value, None
        else:
            return
        expected = self.report["machine"]["sources"].get(name)
        path = self.run.directory / name
        try:
            if not expected or file_digest(path) != expected:
                raise ValueError("Источник изменился после сборки редакции")
            with path.open(encoding="utf-8-sig") as file:
                text = next(islice(file, line - 1, line), "") if line else "".join(islice(file, 120))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Источники", str(error))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"{name} · {tr('строка')} {line}" if line else name + " · " + tr("Первые 120 строк"))
        dialog.resize(780, 430)
        panel = QVBoxLayout(dialog)
        display = QPlainTextEdit(text)
        display.setReadOnly(True)
        panel.addWidget(display)
        dialog.exec()

    def ensure_report(self):
        if self.versions.currentData() is None:
            self.compile()
        return self.report

    def preview(self):
        if self.ensure_report() is None:
            return
        try:
            printer = report_printer(self.report)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Просмотр печати", str(error))
            return
        preview = QPrintPreviewDialog(printer, self)
        errors = []

        def render(device):
            try:
                paint_report(self.report, device)
            except (OSError, ValueError) as error:
                errors.append(str(error))

        preview.paintRequested.connect(render)
        preview.exec()
        if errors:
            QMessageBox.warning(self, "Просмотр печати", errors[-1])

    def print_report(self):
        if self.ensure_report() is None:
            return
        try:
            printer = report_printer(self.report)
            document, *_ = print_layout(self.report, printer)
            dialog = QPrintDialog(printer, self)
            dialog.setOption(QAbstractPrintDialog.PrintDialogOption.PrintPageRange)
            dialog.setMinMax(1, document.pageCount())
            if dialog.exec() == QDialog.DialogCode.Accepted:
                paint_report(self.report, printer)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Печать", str(error))

    def pdf(self):
        if self.ensure_report() is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить протокол", "protocol.pdf", "PDF (*.pdf)")
        if path:
            filename = Path(path)
            if not filename.suffix:
                filename = filename.with_suffix(".pdf")
            try:
                write_report_pdf(self.report, filename)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, "Протокол", str(error))

    def document(self, document=None):
        return report_document(self.report, document)

    def printer(self):
        return report_printer(self.report)

    def paint_pages(self, printer):
        return paint_report(self.report, printer)
