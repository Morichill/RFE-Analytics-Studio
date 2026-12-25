import ast
import csv
from dataclasses import asdict, dataclass
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from PySide6.QtGui import QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .file_io import atomic_json, file_digest
from .lab_math import BUILTINS, LabFunction, TEMPLATES, compile_source, compute, input_bindings
from .localized_widgets import QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, PlotWidget
from .localization import tr
from .resource_lock import ResourceBusy, resource_lease
from .widgets import button


@dataclass(frozen=True)
class SavedFunction:
    function: LabFunction
    inputs: str = ""
    axis_label: str = ""
    result_label: str = ""

    @classmethod
    def from_record(cls, name, arguments, source, inputs="", axis_label="", result_label=""):
        function = LabFunction(name, arguments, source).normalized()
        if not all(isinstance(value, str) for value in (inputs, axis_label, result_label)):
            raise ValueError("Неверные настройки сохранённой функции")
        if inputs:
            input_bindings(inputs, len(function.arguments))
        return cls(function, inputs, axis_label, result_label)

    def record(self):
        return {**asdict(self.function), "inputs": self.inputs,
                "axis_label": self.axis_label, "result_label": self.result_label}


class LabDialog(QDialog):
    def __init__(self, path, source, parent, *, editor=False, archive_directory=None):
        super().__init__(parent)
        self.setWindowTitle("Редактор пользовательских функций" if editor else "Вычислительная лаборатория")
        self.resize(930, 760)
        self.path = Path(path)
        self.archive_directory = Path(archive_directory).resolve() if archive_directory else None
        self.x, self.y, self.provenance = source
        self.result = None
        self.library = self.read_library()
        layout = QVBoxLayout(self)
        description = QLabel(self.provenance["title"])
        description.setWordWrap(True)
        layout.addWidget(description)
        layout.addWidget(QLabel(f"{tr('Точек')} · {len(self.y):,}"))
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
        self.arguments = QLineEdit("x, y")
        self.inputs = QLineEdit()
        self.inputs.setPlaceholderText("x, y, 15")
        self.inputs.setToolTip("Укажите x, y или число для каждого аргумента, в порядке объявления.")
        self.axis_label = QLineEdit()
        self.result_label = QLineEdit()
        form.addRow("Имя функции", self.name)
        form.addRow("Аргументы через запятую", self.arguments)
        form.addRow("Источники аргументов", self.inputs)
        form.addRow("Подпись оси X", self.axis_label)
        form.addRow("Подпись результата", self.result_label)
        layout.addLayout(form)
        self.code = QPlainTextEdit(TEMPLATES["Скользящее среднее и СКЗ"])
        self.code.setAccessibleName(tr("Редактор кода анализа"))
        self.code.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        layout.addWidget(self.code, 2)
        self.position = QLabel()
        layout.addWidget(self.position)
        self.code.cursorPositionChanged.connect(self.update_position)
        self.update_position()
        hint = QLabel("Запишите итог в out, новую ось в axis, скалярные метрики в metric_*. "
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
        if not self.path.is_file():
            return {}
        data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        if (not isinstance(data, dict) or data.get("schema") != 1
                or not isinstance(data.get("functions"), list) or len(data["functions"]) > 64):
            raise ValueError("Неизвестный формат библиотеки функций")
        library = {}
        for row in data["functions"]:
            item = SavedFunction.from_record(**row)
            name = item.function.name
            if name in library:
                raise ValueError(f"Дублируется функция {name}")
            library[name] = item
        return library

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
        self.arguments.setText("x, y")
        for field in (self.inputs, self.axis_label, self.result_label):
            field.clear()
        self.code.setPlainText("out = y")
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
                input_bindings(self.inputs.text(), len(item.arguments))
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
            item = self.definition()
            sources = input_bindings(self.inputs.text(), len(item.arguments))
            series = {"x": self.x, "y": self.y}
            values, axis, metrics = compute(item, [series.get(source, source) for source in sources],
                                            (fn.function for fn in self.library.values()))
            if axis is None and values.ndim == 1:
                axis = np.asarray(self.x) if len(values) == len(self.x) else np.arange(len(values))
            if axis is not None and (axis.ndim != 1 or values.shape != axis.shape):
                raise ValueError("axis и out должны быть рядами одинаковой длины")
            metadata = {"schema": 1, "function": asdict(item),
                        "functions": [asdict(fn.function) for fn in self.library.values() if fn.function.name != item.name],
                        "input": self.provenance, "bindings": dict(zip(item.arguments, sources, strict=True)),
                        "metrics": metrics}
            default_axis = self.provenance["x_label"] if axis is not None and np.array_equal(axis, self.x) else ""
            axis_caption = self.axis_label.text() or default_axis or tr("Отсчёт")
            result_caption = self.result_label.text() or tr("Результат")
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
        if target.suffix.lower() != ".csv":
            target = target.with_suffix(".csv")
        sidecar = target.with_suffix(".lab.json")
        if self.archive_directory and any(path.resolve().is_relative_to(self.archive_directory)
                                          for path in (target, sidecar)):
            raise ValueError("Выберите папку вне исходного прогона")
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="", delete=False,
                                     dir=target.parent, suffix=".tmp") as stream:
                temporary = Path(stream.name)
                writer = csv.writer(stream, delimiter=";")
                if axis is None:
                    writer.writerow([ylabel])
                    writer.writerow([float(values)])
                else:
                    writer.writerow([xlabel, ylabel])
                    writer.writerows(zip(axis, values, strict=True))
            atomic_json(sidecar, {**metadata, "x_label": xlabel, "y_label": ylabel,
                                  "export_sha256": file_digest(temporary)})
            temporary.replace(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
