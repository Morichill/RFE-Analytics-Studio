from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QSplitter, QVBoxLayout, QWidget

from .barriers import FORMATS, analyze, example, read_rows, report_rows
from .diffraction_dialog import CalculationDialog, action, fill, table
from .file_io import atomic_csv, csv_text
from .localization import tr
from .localized_widgets import PlotWidget, QComboBox, QFileDialog, QLineEdit, QPlainTextEdit, QTabWidget
from .widgets import label, scroll


MODELS = {
    "iv": ("ВАХ · метод Чонга", "Выберите возрастающую прямую ветвь в области термоэлектронной эмиссии."),
    "cv": ("C–V · контакт n-типа", "Обратное смещение отрицательно. Для прямого контакта задайте толщину слоя 0."),
    "ivt": ("Серия ВАХ по температуре", "Минимум пять температур и пять точек прямой ветви для каждой температуры."),
    "richardson": ("Модифицированный график Ричардсона", "Введите токи насыщения минимум для пяти температур."),
    "gaussian": ("Неоднородность барьера Φ(T)", "Введите эффективную высоту барьера в эВ для каждой температуры."),
    "activation": ("Энергия активации σ(T)", "Выберите участок с одним механизмом проводимости."),
    "wells": ("Квантовые ямы · профиль слоёв", "Задайте слои слева направо, включая внешние барьеры. Нуль энергии общий."),
}

FIELDS = {
    "temperature": ("T, K", "300", ("iv", "cv")),
    "area": ("S, cm²", "0.0027", ("iv", "cv", "ivt", "richardson")),
    "richardson": ("A*, A/(cm² K²)", "112", ("iv", "ivt")),
    "eps_r": ("εr", "11.7", ("cv",)),
    "nc": ("Nc(T), cm⁻³", "2.8e19", ("cv",)),
    "thickness": ("d, nm", "0", ("cv",)),
    "eps_layer": ("εr (слой)", "9.7", ("cv",)),
    "field": ("F, kV/cm", "0", ("wells",)),
    "step": ("Δz, nm", "0.1", ("wells",)),
}


class BarrierDialog(CalculationDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Барьеры и гетероструктуры")
        self.resize(1150, 790)
        self.analysis = None
        self.mode = None
        self.drafts = {}
        root = QVBoxLayout(self)
        self.panel = QWidget()
        root.addWidget(self.panel)
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(0, 0, 0, 0)
        commands = QHBoxLayout()
        self.models = QComboBox()
        for key, (title, _) in MODELS.items():
            self.models.addItem(title, key)
        commands.addWidget(self.models, 1)
        action(commands, "Открыть таблицу…", self.open_file)
        action(commands, "Пример", self.demo)
        action(commands, "Рассчитать", self.calculate, "primary")
        self.export = action(commands, "Экспорт CSV…", self.save)
        layout.addLayout(commands)
        self.hint = label("")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        panes = QSplitter()
        layout.addWidget(panes, 1)
        controls = QWidget()
        side = QVBoxLayout(controls)
        self.source = label("", "secondary")
        self.source.setWordWrap(True)
        side.addWidget(self.source)
        self.columns = label("")
        side.addWidget(self.columns)
        self.data = QPlainTextEdit()
        self.data.setMinimumHeight(140)
        self.data.setPlaceholderText("Вставьте столбцы из таблицы или откройте CSV.")
        self.data.textChanged.connect(self.invalidate)
        side.addWidget(self.data, 1)
        grid = QGridLayout()
        self.fields = {}
        for row, (name, (caption, default, _)) in enumerate(FIELDS.items()):
            title = label(caption)
            edit = QLineEdit(default)
            title.setBuddy(edit)
            edit.textChanged.connect(self.invalidate)
            grid.addWidget(title, row, 0)
            grid.addWidget(edit, row, 1)
            self.fields[name] = title, edit
        side.addLayout(grid)
        self.interval = QWidget()
        bounds = QHBoxLayout(self.interval)
        bounds.setContentsMargins(0, 0, 0, 0)
        self.range_caption = label("")
        bounds.addWidget(self.range_caption)
        self.low, self.high = QLineEdit(), QLineEdit()
        for edit, text in ((self.low, "min"), (self.high, "max")):
            edit.setPlaceholderText(text)
            edit.textChanged.connect(self.invalidate)
            bounds.addWidget(edit)
        side.addWidget(self.interval)
        compare = QHBoxLayout()
        self.reference_label = label("")
        compare.addWidget(self.reference_label)
        self.reference = QLineEdit()
        self.reference_label.setBuddy(self.reference)
        self.reference.textChanged.connect(self.invalidate)
        compare.addWidget(self.reference)
        side.addLayout(compare)
        self.tabs = QTabWidget()
        self.metrics = table(("Параметр", "Значение"))
        self.series = table(("T, K",))
        self.tabs.addTab(self.metrics, "Параметры")
        self.tabs.addTab(self.series, "По температурам")
        self.tabs.setMinimumHeight(185)
        side.addWidget(self.tabs)
        panes.addWidget(scroll(controls))
        views = QSplitter(Qt.Orientation.Vertical)
        self.graphs = []
        for _ in range(2):
            graph = PlotWidget(background="#101d2b")
            graph.addLegend(offset=(-12, 12))
            views.addWidget(graph)
            self.graphs.append(graph)
        panes.addWidget(views)
        panes.setSizes([420, 680])
        self.status = label("", "secondary")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.models.currentIndexChanged.connect(self.switch)
        self.switch()

    def switch(self):
        if self.mode:
            self.drafts[self.mode] = (self.data.toPlainText(), self.source.text(), self.low.text(),
                                      self.high.text(), self.reference.text(),
                                      {name: edit.text() for name, (_, edit) in self.fields.items()})
        self.mode = self.models.currentData()
        self.hint.setText(MODELS[self.mode][1])
        self.columns.setText(FORMATS[self.mode])
        self.interval.setVisible(self.mode != "wells")
        self.range_caption.setText("V, V" if self.mode in ("iv", "ivt", "cv") else "T, K")
        self.tabs.setTabVisible(1, self.mode == "ivt")
        self.tabs.setCurrentIndex(0)
        metric = {"activation": "Ea, meV", "wells": "ΔEc, eV"}.get(self.mode, "Φ, eV")
        self.reference_label.setText(tr("Для сравнения · {0}").format(metric))
        data, source, low, high, reference, params = self.drafts.get(self.mode, ("", "", "", "", "", {}))
        self.data.setPlainText(data)
        self.source.setText(source)
        self.low.setText(low)
        self.high.setText(high)
        self.reference.setText(reference)
        for name, (title, edit) in self.fields.items():
            _, default, modes = FIELDS[name]
            title.setVisible(self.mode in modes)
            edit.setVisible(self.mode in modes)
            edit.setText(params.get(name, default))
        self.invalidate()

    def invalidate(self):
        self.analysis = None
        self.export.setEnabled(False)
        self.metrics.setRowCount(0)
        self.series.setRowCount(0)
        self.status.setText("Проверьте единицы, параметры материала и интервал расчёта.")
        for graph in self.graphs:
            graph.clear()

    def demo(self):
        for name, (_, edit) in self.fields.items():
            edit.setText("43.21" if name == "richardson" else FIELDS[name][1])
        self.low.clear()
        self.high.clear()
        self.reference.clear()
        if self.mode in ("gaussian", "ivt", "richardson"):
            self.reference.setText("0.82")
        self.data.setPlainText("\n".join("; ".join(f"{n:.13g}" for n in row) for row in example(self.mode)))
        self.source.setText("Симулятор · модельные данные")
        self.calculate()

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Открыть таблицу…", "", "CSV / TXT (*.csv *.txt *.tsv *.dat);;* (*)")
        if not path:
            return
        try:
            path = Path(path)
            if path.stat().st_size > 8 * 1024**2:
                raise ValueError("Размер таблицы превышает 8 МиБ.")
            text = path.read_text(encoding="utf-8-sig")
            read_rows(text, self.mode)
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        self.source.setText(path.name)
        self.data.setPlainText(text)
        self.low.clear()
        self.high.clear()

    def calculate(self):
        self.invalidate()
        text = self.data.toPlainText()
        mode = self.mode
        try:
            def number(edit):
                value = float(edit.text().strip().replace(",", "."))
                if not float("-inf") < value < float("inf"):
                    raise ValueError
                return value

            self.params = {key: number(edit) for key, (_, edit) in self.fields.items() if mode in FIELDS[key][2]}
            if mode != "wells" and (self.low.text() or self.high.text()):
                self.params["limits"] = number(self.low), number(self.high)
            self.target = number(self.reference) if self.reference.text().strip() else None
        except ValueError:
            self.status.setText("Проверьте числовые параметры и обе границы интервала.")
            return
        params = self.params
        self.start("Расчёт параметров структуры…", lambda: analyze(mode, read_rows(text, mode), **params), self.present)

    def present(self, result):
        self.analysis = result
        metrics = list(result.metrics.items())
        if self.target is not None:
            metrics += [(tr("Ориентир"), self.target), ("Δ " + metrics[0][0], metrics[0][1] - self.target)]
        fill(self.metrics, [(name, f"{value:.8g}") for name, value in metrics])
        if result.series:
            self.series.setColumnCount(len(result.series[0][1]) + 1)
            self.series.setHorizontalHeaderLabels(("T, K", *result.series[0][1].keys()))
            fill(self.series, [(f"{t:g}", *(f"{v:.6g}" for v in m.values())) for t, m in result.series])
        for graph, (axis, x, curves) in zip(self.graphs, result.plots):
            graph.setLabel("bottom", axis)
            graph.setLabel("left", next(iter(curves)))
            for (name, values), color in zip(curves.items(), ("#51d6c1", "#ffba62", "#90bcff", "#d4a0f7")):
                if "fit" in curves and name != "fit":
                    graph.plot(x, values, pen=None, symbol="o", symbolSize=5, symbolBrush=color, name=name)
                else:
                    graph.plot(x, values, pen=pg.mkPen(color, width=2),
                               name=tr("Аппроксимация") if name == "fit" else name)
            graph.enableAutoRange()
        self.status.setText("Сверьте аппроксимацию с точками и сравните соседние интервалы.")
        if self.mode == "wells":
            self.status.setText("Показано до 12 связанных уровней и до трёх плотностей вероятности.")
        self.export.setEnabled(True)

    def save(self):
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт CSV", "structure.csv", "CSV (*.csv)")
        if not path:
            return

        def rows():
            yield ("source", csv_text(self.source.text()))
            if self.target is not None:
                key, value = next(iter(self.analysis.metrics.items()))
                yield ("reference", key, self.target, "difference", value - self.target)
            yield from report_rows(self.mode, self.analysis, self.params)
            yield ()
            yield ("input", FORMATS[self.mode])
            yield from read_rows(self.data.toPlainText(), self.mode)

        try:
            atomic_csv(Path(path), rows())
            self.status.setText(tr("Сохранено · {0}").format(path))
        except OSError as error:
            self.status.setText(str(error))
