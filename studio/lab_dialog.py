import csv
from dataclasses import asdict
import json
from pathlib import Path

import numpy as np
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .file_io import atomic_json
from .lab_math import BUILTINS, LabFunction, TEMPLATES, compute
from .localized_widgets import QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, PlotWidget
from .localization import tr
from .widgets import button


class LabDialog(QDialog):
    def __init__(self, path, source, parent):
        super().__init__(parent)
        self.setWindowTitle("Вычислительная лаборатория")
        self.resize(930, 760)
        self.path = Path(path)
        self.x, self.y, self.provenance = source
        self.result = None
        self.library = self.read_library()
        layout = QVBoxLayout(self)
        description = QLabel(self.provenance["title"])
        description.setWordWrap(True)
        layout.addWidget(description)
        chooser = QHBoxLayout()
        self.saved = QComboBox()
        chooser.addWidget(self.saved, 1)
        self.templates = QComboBox()
        self.templates.addItem("Примеры вычислений", None)
        for caption in TEMPLATES:
            self.templates.addItem(caption, caption)
        chooser.addWidget(self.templates, 1)
        layout.addLayout(chooser)
        form = QFormLayout()
        self.name = QLineEdit("my_analysis")
        self.arguments = QLineEdit("x, y")
        self.axis_label = QLineEdit()
        self.result_label = QLineEdit()
        form.addRow("Имя функции", self.name)
        form.addRow("Аргументы через запятую", self.arguments)
        form.addRow("Подпись оси X", self.axis_label)
        form.addRow("Подпись результата", self.result_label)
        layout.addLayout(form)
        self.code = QPlainTextEdit(TEMPLATES["Скользящее среднее и СКЗ"])
        self.code.setAccessibleName(tr("Редактор кода анализа"))
        layout.addWidget(self.code, 2)
        hint = QLabel("Запишите итог в out, новую ось в axis, скалярные метрики в metric_*. "
                      "Входы предпросмотра: y либо x, y. Дополнительные аргументы передавайте из другой функции.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        actions = QHBoxLayout()
        for caption, handler in (("Выполнить анализ", self.run_analysis), ("Сохранить функцию", self.save_function),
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
        for field in (self.name, self.arguments, self.axis_label, self.result_label, self.code):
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
            item = LabFunction(**row).normalized()
            if item.name in library:
                raise ValueError(f"Дублируется функция {item.name}")
            library[item.name] = item
        return library

    def invalidate(self):
        if self.result is not None:
            self.result = None
            self.note.setText("Код изменён. Выполните анализ снова.")
            self.curve.clear()

    def refresh_saved(self):
        self.saved.blockSignals(True)
        self.saved.clear()
        self.saved.addItem("Функции проекта", None)
        for name in sorted(self.library):
            self.saved.addItem(name, name)
        self.saved.blockSignals(False)

    def load_selected(self):
        item = self.library.get(self.saved.currentData())
        if item:
            self.name.setText(item.name)
            self.arguments.setText(", ".join(item.arguments))
            self.code.setPlainText(item.source)

    def load_example(self):
        caption = self.templates.currentData()
        if caption:
            self.arguments.setText("x, y")
            self.code.setPlainText(TEMPLATES[caption])
            self.axis_label.setText(tr("Частота, Гц") if caption == "Спектральная плотность Уэлча" else "")
            self.result_label.setText(tr("Спектральная плотность") if caption == "Спектральная плотность Уэлча" else "")

    def definition(self):
        return LabFunction(self.name.text().strip(), tuple(arg.strip() for arg in self.arguments.text().split(",")),
                           self.code.toPlainText()).normalized()

    def save_function(self):
        try:
            item = self.definition()
            library = self.read_library()
            if item.name in library and library[item.name] != item and QMessageBox.question(
                    self, "Сохранить функцию", "Заменить сохранённую редакцию функции?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No
            ) != QMessageBox.StandardButton.Yes:
                return
            library[item.name] = item
            if len(library) > 64:
                raise ValueError("В проекте допустимо до 64 пользовательских функций")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(self.path, {"schema": 1, "functions": [asdict(fn) for fn in library.values()]})
            self.library = library
            self.refresh_saved()
            self.note.setText(f"{tr('Функция сохранена')} · {item.name}")
        except (OSError, ValueError, TypeError) as error:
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
            if len(item.arguments) > 2:
                raise ValueError("Для предпросмотра вызовите эту функцию из выражения с входами x, y")
            values, axis, metrics = compute(item, [self.y] if len(item.arguments) == 1 else [self.x, self.y],
                                            self.library.values())
            if axis is None and values.ndim == 1:
                axis = np.asarray(self.x) if len(values) == len(self.x) else np.arange(len(values))
            if axis is not None and (axis.ndim != 1 or values.shape != axis.shape):
                raise ValueError("axis и out должны быть рядами одинаковой длины")
            metadata = {"schema": 1, "function": asdict(item), "functions": [asdict(fn) for fn in self.library.values()],
                        "input": self.provenance, "metrics": metrics}
            default_axis = self.provenance["x_label"] if axis is not None and np.array_equal(axis, self.x) else tr("Отсчёт")
            axis_caption = self.axis_label.text() or default_axis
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
            axis, values, xlabel, ylabel, metadata = self.result
            try:
                with Path(target).open("w", encoding="utf-8-sig", newline="") as stream:
                    writer = csv.writer(stream, delimiter=";")
                    if axis is None:
                        writer.writerow([ylabel])
                        writer.writerow([float(values)])
                    else:
                        writer.writerow([xlabel, ylabel])
                        writer.writerows(zip(axis, values, strict=True))
                atomic_json(Path(target).with_suffix(".lab.json"), {**metadata, "x_label": xlabel, "y_label": ylabel})
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, self.windowTitle(), str(error))
