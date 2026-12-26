import ast
from dataclasses import asdict
from pathlib import Path

from PySide6.QtGui import QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .file_io import atomic_json
from .lab_analysis import Analysis, SavedFunction, read_library, write_analysis_csv
from .lab_math import BUILTINS, CHANNEL_INPUTS, LabFunction, TEMPLATES, compile_source, input_bindings
from .localized_widgets import QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, PlotWidget
from .localization import tr
from .resource_lock import ResourceBusy, resource_lease
from .widgets import button


class LabDialog(QDialog):
    def __init__(self, path, source, parent, *, editor=False, archive_directory=None, channels=None):
        super().__init__(parent)
        title = "Многоканальный анализ" if channels else "Вычислительная лаборатория"
        self.setWindowTitle("Редактор пользовательских функций" if editor else title)
        self.resize(930, 760)
        self.path = Path(path)
        self.archive_directory = Path(archive_directory).resolve() if archive_directory else None
        self.x, self.y, self.provenance = source
        self.channels = channels or {}
        self.channel_names = ", ".join(self.channels)
        self.result = None
        self.library = self.read_library()
        layout = QVBoxLayout(self)
        description = QLabel(self.provenance["title"])
        description.setWordWrap(True)
        layout.addWidget(description)
        layout.addWidget(QLabel(f"{tr('Точек')} · {len(self.y):,}"))
        if self.channels:
            units = " · ".join(f"{key} [{item['formula_unit']}]" for key, item in self.provenance["channels"].items())
            hint = QLabel(f"{tr('Единицы в формуле')} · x [s] · {units}")
            hint.setWordWrap(True)
            layout.addWidget(hint)
            missed = self.provenance["alignment"]["unmatched_reference_points"]
            layout.addWidget(QLabel(tr("Точек ch1 без пары: {0}").format(missed)))
        chooser = QHBoxLayout()
        self.saved = QComboBox()
        chooser.addWidget(self.saved, 1)
        create = button("Новая функция")
        create.clicked.connect(self.new_function)
        chooser.addWidget(create)
        self.delete_button = button("Удалить функцию")
        self.delete_button.clicked.connect(self.delete_function)
        chooser.addWidget(self.delete_button)
        self.templates = QComboBox()
        self.templates.addItem("Примеры вычислений", None)
        for caption in TEMPLATES:
            self.templates.addItem(caption, caption)
        chooser.addWidget(self.templates, 1)
        layout.addLayout(chooser)
        form = QFormLayout()
        self.name = QLineEdit("my_analysis")
        self.arguments = QLineEdit(self.channel_names or "x, y")
        self.inputs = QLineEdit(self.channel_names)
        self.inputs.setPlaceholderText("x, y, 15")
        if self.channels:
            self.inputs.setToolTip("Укажите x, y, выбранный канал или конечное число для каждого аргумента.")
        else:
            self.inputs.setToolTip("Укажите x, y или число для каждого аргумента, в порядке объявления.")
        self.axis_label = QLineEdit()
        self.result_label = QLineEdit()
        form.addRow("Имя функции", self.name)
        form.addRow("Аргументы через запятую", self.arguments)
        form.addRow("Источники аргументов", self.inputs)
        form.addRow("Подпись оси X", self.axis_label)
        form.addRow("Подпись результата", self.result_label)
        layout.addLayout(form)
        self.code = QPlainTextEdit("out = ch1" if self.channels else TEMPLATES["Скользящее среднее и СКЗ"])
        self.code.setAccessibleName(tr("Редактор кода анализа"))
        self.code.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        layout.addWidget(self.code, 2)
        self.position = QLabel()
        layout.addWidget(self.position)
        self.code.cursorPositionChanged.connect(self.update_position)
        self.update_position()
        hint = QLabel("Запишите итог в out, новую ось в axis, скалярные метрики в metric_*." if self.channels else
                      "Запишите итог в out, новую ось в axis, скалярные метрики в metric_*. "
                      "Источники по умолчанию: y для одного аргумента, x и y для двух.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        actions = QHBoxLayout()
        for caption, handler in (("Выполнить анализ", self.run_analysis), ("Проверить синтаксис", self.check_syntax),
                                 ("Сохранить функцию", self.save_function),
                                 ("Доступные функции", self.help_functions), ("Экспорт анализа…", self.export)):
            control = button(caption)
            control.clicked.connect(handler)
            actions.addWidget(control)
        layout.addLayout(actions)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.plot = PlotWidget(background="#101721")
        self.plot.setMinimumHeight(210)
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.curve = self.plot.plot(pen="#6ce2c0")
        self.plot.getPlotItem().setDownsampling(auto=True)
        layout.addWidget(self.plot, 3)
        self.refresh_saved()
        self.saved.currentIndexChanged.connect(self.load_selected)
        self.templates.currentIndexChanged.connect(self.load_example)
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self.run_analysis)
        QShortcut(QKeySequence.StandardKey.Save, self, activated=self.save_function)
        for field in (self.name, self.arguments, self.inputs, self.axis_label, self.result_label, self.code):
            field.textChanged.connect(self.invalidate)

    def read_library(self):
        return read_library(self.path)

    def invalidate(self):
        if self.result is not None:
            self.result = None
            self.note.setText("Код изменён. Выполните анализ снова.")
            self.curve.clear()

    def update_position(self):
        cursor = self.code.textCursor()
        self.position.setText(tr("Строка {0} · столбец {1}").format(
            cursor.blockNumber() + 1, cursor.positionInBlock() + 1))

    def refresh_saved(self, selected=None):
        self.saved.blockSignals(True)
        self.saved.clear()
        self.saved.addItem("Функции проекта", None)
        for name in sorted(self.library):
            self.saved.addItem(name, name)
        self.saved.setCurrentIndex(max(0, self.saved.findData(selected)))
        self.saved.blockSignals(False)
        self.delete_button.setEnabled(selected in self.library)

    def load_selected(self):
        item = self.library.get(self.saved.currentData())
        self.delete_button.setEnabled(item is not None)
        if item:
            self.name.setText(item.function.name)
            self.arguments.setText(", ".join(item.function.arguments))
            self.inputs.setText(item.inputs)
            self.axis_label.setText(item.axis_label)
            self.result_label.setText(item.result_label)
            self.code.setPlainText(item.function.source)
            self.note.setText("")

    def new_function(self):
        self.saved.setCurrentIndex(0)
        self.templates.setCurrentIndex(0)
        self.name.clear()
        self.arguments.setText(self.channel_names or "x, y")
        self.inputs.setText(self.channel_names)
        for field in (self.axis_label, self.result_label):
            field.clear()
        self.code.setPlainText("out = ch1" if self.channels else "out = y")
        self.name.setFocus()

    def load_example(self):
        caption = self.templates.currentData()
        if caption:
            self.arguments.setText("x, y")
            self.inputs.clear()
            self.code.setPlainText(TEMPLATES[caption])
            self.axis_label.setText(tr("Частота, Гц") if caption == "Спектральная плотность Уэлча" else "")
            self.result_label.setText(tr("Спектральная плотность") if caption == "Спектральная плотность Уэлча" else "")

    def definition(self):
        return LabFunction(self.name.text().strip(), tuple(arg.strip() for arg in self.arguments.text().split(",")),
                           self.code.toPlainText()).normalized()

    def check_syntax(self):
        try:
            item = self.definition()
            if self.inputs.text().strip():
                input_bindings(self.inputs.text(), len(item.arguments), CHANNEL_INPUTS)
            self.note.setText("Синтаксис проверен. Выполните анализ для проверки вычислений.")
        except (ValueError, TypeError) as error:
            self.note.setText(tr(str(error)))

    def update_library(self, library):
        atomic_json(self.path, {"schema": 1, "functions": [fn.record() for fn in library.values()]})
        self.library = library

    def library_lease(self):
        return resource_lease(str(self.path.resolve()), "Библиотека функций", self.path.parent / "locks")

    def save_function(self):
        try:
            function = self.definition()
            item = SavedFunction.from_record(**asdict(function), inputs=self.inputs.text().strip(),
                                             axis_label=self.axis_label.text(), result_label=self.result_label.text())
            library = self.read_library()
            previous = library.get(function.name)
            if previous is not None and previous != item and QMessageBox.question(
                    self, "Сохранить функцию", "Заменить сохранённую редакцию функции?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No
            ) != QMessageBox.StandardButton.Yes:
                return
            with self.library_lease():
                library = self.read_library()
                if library.get(function.name) != previous:
                    raise ValueError("Функция изменилась в другом окне. Откройте редактор снова.")
                library[function.name] = item
                if len(library) > 64:
                    raise ValueError("В проекте допустимо до 64 пользовательских функций")
                self.update_library(library)
            self.refresh_saved(function.name)
            self.note.setText(f"{tr('Функция сохранена')} · {function.name}")
        except (OSError, ValueError, TypeError, ResourceBusy) as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))

    def delete_function(self):
        name = self.saved.currentData()
        if name is None or QMessageBox.question(
                self, "Удалить функцию", tr("Удалить сохранённую функцию {0}?").format(name),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            with self.library_lease():
                library = self.read_library()
                if library.get(name) != self.library[name]:
                    raise ValueError("Функция изменилась в другом окне. Откройте редактор снова.")
                dependents = [key for key, preset in library.items() if key != name and any(
                    isinstance(node, ast.Call) and node.func.id == name
                    for line in compile_source(preset.function.source) for node in ast.walk(line)
                )]
                if dependents:
                    raise ValueError(tr("Функцию используют: {0}").format(", ".join(sorted(dependents))))
                del library[name]
                self.update_library(library)
            self.refresh_saved()
            self.new_function()
        except (OSError, ValueError, TypeError, ResourceBusy) as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))

    def help_functions(self):
        catalog = ", ".join(sorted(BUILTINS))
        QMessageBox.information(self, "Доступные функции",
                                catalog + "\n\nmovmean(y, n), gradient(x, y), cumtrapz(x, y), detrend(x, y), "
                                "welch(x, y, n), freqaxis(x, n), corr(a, b)\n\n"
                                + tr("Сохранённые функции вызываются по имени. Например out = my_filter(y)."))

    def run_analysis(self):
        self.result = None
        self.curve.clear()
        try:
            preset = SavedFunction(self.definition(), self.inputs.text(), self.axis_label.text(), self.result_label.text())
            analysis = Analysis.prepare(preset, self.library.values(), channels=self.channels)
            axis, values, axis_caption, result_caption, metrics = analysis.evaluate(
                (self.x, self.y, self.provenance), channels=self.channels
            )
            metadata = {"schema": 1, **analysis.record(), "input": self.provenance, "metrics": metrics}
            self.result = axis, values, axis_caption, result_caption, metadata
            if axis is not None:
                self.plot.setLabel("bottom", axis_caption)
                self.plot.setLabel("left", result_caption)
                self.curve.setData(axis, values)
                self.plot.enableAutoRange()
            summary = [f"{result_caption} · {float(values):.8g}"] if not values.ndim else [f"{tr('Точек')} · {len(values)}"]
            self.note.setText(" · ".join([*summary, *(f"{name} = {value:.8g}" for name, value in metrics.items())]))
        except (ValueError, TypeError) as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))

    def export(self):
        if self.result is None:
            QMessageBox.information(self, self.windowTitle(), "Сначала выполните анализ")
            return
        target, _ = QFileDialog.getSaveFileName(self, "Экспорт анализа", "lab-analysis.csv", "CSV (*.csv)")
        if target:
            try:
                self.write_export(Path(target))
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, self.windowTitle(), str(error))

    def write_export(self, target):
        axis, values, xlabel, ylabel, metadata = self.result
        def rows():
            if axis is None:
                yield [ylabel]
                yield [float(values)]
            else:
                yield [xlabel, ylabel]
                yield from zip(axis, values, strict=True)

        write_analysis_csv(target, rows(), {**metadata, "x_label": xlabel, "y_label": ylabel},
                           (self.archive_directory,) if self.archive_directory else ())
