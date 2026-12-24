import csv
import json
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtWidgets import (
    QHBoxLayout, QTableWidgetItem, QVBoxLayout,
)
from .localized_widgets import PlotWidget
from .localized_widgets import (
    QComboBox, QDialog, QFileDialog, QLabel, QMessageBox,
    QPushButton, QPlainTextEdit, QTableWidget,
)

from . import analysis_tools as calc
from . import quality_analysis as quality
from .datasets import atomic_json
from .results import CYCLE, VALUE, X, Y, index_run, match_series, result_rows, row_series


OPERATIONS = {
    "Найти линии": ("spectrum", {"height": 0, "width": 0, "distance": 1}),
    "Вычесть базовую линию": ("spectrum", {"bins": 20, "quantile": 0.1, "degree": 2}),
    "Привести спектры к масштабу": ("spectrum", {"low": None, "high": None, "method": "peak"}),
    "Наложить несколько кадров": ("spectrum", {"limit": 6}),
    "Построить тренд λ": ("spectrum", {"center": None, "half_width": 5, "height": 0}),
    "Показать модуль и фазу": ("lcr", {}),
    "Показать комплексную траекторию": ("lcr", {}),
    "Подогнать эквивалентную цепь": ("lcr", {"topology": "series_RLC"}),
    "Найти резонанс": ("lcr", {"low": 0, "high": 10000000}),
    "Сравнить образцы": ("lcr", {}),
    "Открыть FFT": ("scope", {"window": "hann"}),
    "Найти фронты": ("scope", {"level": 0, "hysteresis": 0.01, "direction": "both"}),
    "Оценить разброс": ("scope", {"level": 0, "hysteresis": 0.01, "direction": "rising", "deviations": 4}),
    "Добавить математический канал": ("scope", {"operator": "subtract", "epsilon": 0.001}),
    "Свести кадры": ("scope", {"limit": 8, "level": None, "hysteresis": 0.01}),
}
QUALITY = {
    "Построить распределение": {"bins": 20},
    "Посчитать интервал": {"level": 0.95, "statistic": "mean", "method": "bootstrap", "trials": 1000, "seed": 1},
    "Построить контрольную карту": {"window": 10, "sigma": 3, "consecutive": 8, "method_changes": []},
    "Показать качество данных": {},
    "Сводка по образцам": {"group": "sample"},
}


def collect_traces(directory, series):
    frames, x, y = [], [], []
    current = None
    total = 0
    for row in result_rows(directory):
        if row_series(row) != series:
            continue
        try:
            a, b = float(row[X]), float(row[Y])
        except ValueError:
            continue
        cycle = int(row[CYCLE])
        if x and (cycle != current or a <= x[-1]):
            frames.append((current, x, y))
            x, y = [], []
        current = cycle
        x.append(a)
        y.append(b)
        total += 1
        if total > 2_000_000:
            raise ValueError("Для анализа выберите ряд объёмом до 2 млн отсчётов")
    if x:
        frames.append((current, x, y))
    return frames


def lcr_entries(directory, step):
    with (Path(directory) / "journal.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("event") == "result" and str(row.get("step")) == str(step):
                yield row


def prepare_analysis(run, series, cycle, comparison, statistics=False):
    if statistics:
        primary = [(run, quality_rows(run, series, cycle))]
        for candidate_run in comparison or ():
            candidate = match_series(series, index_run(candidate_run.directory))
            if candidate:
                primary.append((candidate_run, quality_rows(candidate_run, candidate, cycle)))
        return "stat", primary, [], 0
    kind = ("spectrum" if series.instrument == "S-100" and series.trace else
            "scope" if series.instrument.startswith("Rigol") and series.trace else
            "lcr" if series.instrument.startswith(("Е7-28", "GW Instek")) else "")
    if not kind:
        return "stat", [(run, quality_rows(run, series, cycle))], [], 0
    if kind == "lcr":
        rows, skipped = calc.impedance_points(lcr_entries(run.directory, series.step))
        reference = []
        if comparison:
            candidate = match_series(series, index_run(comparison.directory))
            if candidate:
                reference, _ = calc.impedance_points(lcr_entries(comparison.directory, candidate.step))
        return kind, rows, reference, skipped
    frames = collect_traces(run.directory, series)
    if not frames:
        raise ValueError("Архив не содержит отсчётов этого ряда")
    ordered = [frame for frame in frames if frame[0] == cycle] + [frame for frame in frames if frame[0] != cycle]
    companion = []
    if kind == "scope":
        sibling = next((candidate for candidate in index_run(run.directory)
                        if candidate.trace and candidate.step == series.step and candidate != series
                        and candidate.axis_x == series.axis_x), None)
        if sibling:
            companion = collect_traces(run.directory, sibling)
    if comparison and not companion:
        candidate = match_series(series, index_run(comparison.directory))
        if candidate:
            companion = collect_traces(comparison.directory, candidate)
    return kind, ordered, companion, 0


def quality_rows(run, series, cycle):
    source = []
    seen_cycles = set()
    for row in result_rows(run.directory):
        if row_series(row) != series or series.trace and str(cycle) != row[CYCLE]:
            continue
        raw = row[Y] if series.trace else row[VALUE]
        try:
            value = float(raw)
            if not np.isfinite(value):
                value = None
        except ValueError:
            value = None
        source.append((row[CYCLE], value, "Пригодно" if value is not None else "Нет числа"))
        seen_cycles.add(row[CYCLE])
        if len(source) > 2_000_000:
            raise ValueError("Для интерактивного расчёта выберите до 2 млн строк")
    journal = run.directory / "journal.jsonl"
    if journal.is_file() and not series.trace:
        from .experiment import Recipe
        try:
            total = Recipe.load(run.directory / "recipe.json").repeats
        except (OSError, ValueError):
            total = 0
        flags = {}
        with journal.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if str(row.get("step")) != series.step:
                    continue
                cycle_id = str(row.get("cycle"))
                if row.get("event") == "skipped":
                    flags[cycle_id] = "Шаг пропущен"
                elif row.get("event") == "step_interval" and row.get("status") in ("failed", "cancelled"):
                    flags[cycle_id] = "Сбой или остановка"
                elif row.get("event") == "result" and row.get("values", {}).get("Перегрузка") == "Да":
                    flags[cycle_id] = "Перегрузка"
        source = [(cycle_id, value, flags.get(cycle_id, state) if value is None else state)
                  for cycle_id, value, state in source]
        source.extend((str(cycle_id), None, flags.get(str(cycle_id), "Нет записи"))
                      for cycle_id in range(1, total + 1) if str(cycle_id) not in seen_cycles)
        source.sort(key=lambda row: int(row[0]))
    return source


def analyze_quality(inputs, name, p):
    primary = inputs[0][1]
    numbers = [row[1] for row in primary]
    if name == "Построить распределение":
        rows, note = quality.histogram(numbers, p["bins"])
        return calc.Analysis(("Начало", "Конец", "Частота", "Доля"), rows,
                             [("Частота", [(row[0] + row[1]) / 2 for row in rows], [row[2] for row in rows])],
                             "Значение", "Число отсчётов", note)
    if name == "Посчитать интервал":
        row, notes = quality.confidence(numbers, p["level"], p["statistic"], p["method"], p["trials"], p["seed"])
        return calc.Analysis(("Оценка", "Нижняя граница", "Верхняя граница"), [row], [], "", "", notes)
    if name == "Построить контрольную карту":
        rows = quality.stability(numbers, p["window"], p["sigma"], p["consecutive"], p["method_changes"])
        positions = [row[0] for row in rows]
        return calc.Analysis(("Отсчёт", "Значение", "Нижняя", "Среднее", "Верхняя", "Событие"), rows,
                             [(label, positions, [row[index] for row in rows])
                              for index, label in ((1, "Ряд"), (2, "Нижняя"), (4, "Верхняя"))], "Отсчёт", "Значение")
    if name == "Показать качество данных":
        return calc.Analysis(("Цикл", "Значение", "Качество"), primary, [], "", "",
                             f"Отсутствует: {sum(value is None for value in numbers)} из {len(numbers)}")
    if p["group"] not in ("sample", "run"):
        raise ValueError("Группировка должна быть sample или run")
    groups = {}
    seen = set()
    for run, rows in inputs:
        if run.directory in seen:
            continue
        seen.add(run.directory)
        key = (run.sample or "Без кода") if p["group"] == "sample" else run.title
        values, paths = groups.setdefault(key, ([], []))
        values.extend(value for _, value, _ in rows if value is not None)
        paths.append(str(run.directory))
    output = [(key, len(values), float(np.mean(values)) if values else None,
               float(np.std(values, ddof=1)) if len(values) > 1 else None, " | ".join(paths))
              for key, (values, paths) in groups.items()]
    return calc.Analysis(("Группа", "N", "Среднее", "СКО", "Прогоны-источники"), output, [], "", "")


def analyze(kind, primary, reference, skipped, name, p, series):
    if kind == "lcr":
        f, real, imaginary = map(np.asarray, zip(*(row[:3] for row in primary), strict=True))
        values = real + 1j * imaginary
        note = f"Пропущено недействительных точек: {skipped}"
        if name == "Показать модуль и фазу":
            angle = np.angle(values, deg=True)
            angle = np.where(np.abs(values) > 0, angle, np.nan)
            return calc.Analysis(("Гц", "Ом", "Фаза, °"), list(zip(f, np.abs(values), angle, strict=True)),
                                 [("Модуль", f, np.abs(values)), ("Фаза", f, angle)], "Частота, Гц", "Импеданс, Ом", note,
                                 {"bode": True})
        if name == "Показать комплексную траекторию":
            return calc.Analysis(("Гц", "Re Z, Ом", "Im Z, Ом"), list(zip(f, real, imaginary, strict=True)),
                                 [("По частоте", real, imaginary)], "Re Z, Ом", "Im Z, Ом", note, {"nyquist": True})
        if name == "Подогнать эквивалентную цепь":
            grid, observed, fitted, model = calc.impedance_fit(primary, p["topology"])
            return calc.Analysis(("Гц", "Измерено, Ом", "Модель, Ом", "|Остаток|, Ом"),
                                 list(zip(grid, np.abs(observed), np.abs(fitted), np.abs(observed - fitted), strict=True)),
                                 [("Измерено", grid, np.abs(observed)), ("Модель", grid, np.abs(fitted)),
                                  ("Остаток", grid, np.abs(observed - fitted))], "Частота, Гц", "Ом",
                                 " · ".join(f"{key} = {value:g}" for key, value in model.items()), model)
        if name == "Найти резонанс":
            rows = calc.resonance(primary, p["low"], p["high"])
            return calc.Analysis(("Пересечение, Гц", "Нижняя точка", "Верхняя точка", "Переход"), rows,
                                 [("Реактанс", f, imaginary)], "Частота, Гц", "Im Z, Ом", f"Пересечений: {len(rows)}")
        if not reference:
            raise ValueError("Выберите сравниваемый прогон в разделе результатов")
        grid, left, right, delta, interval = calc.compare_impedance(primary, reference)
        return calc.Analysis(("Гц", "Образец 1", "Образец 2", "Разница", "Полуширина интервала ≈95 %"),
                             list(zip(grid, left, right, delta, interval, strict=True)),
                             [("Образец 1", grid, left), ("Образец 2", grid, right), ("Разница", grid, delta)],
                             "Частота, Гц", "Ом", "Интервал рассчитывается по накопленным повторам")
    _, x, y = primary[0]
    axis, units = series.axis_x, series.axis_y
    if name == "Найти линии":
        rows, merged = calc.spectrum_peaks(x, y, p["height"], p["width"], p["distance"])
        return calc.Analysis((axis, "Высота", "Ширина"), rows, [("Спектр", x, y)], axis, units,
                             f"Линий: {len(rows)} · близких кандидатов объединено: {merged}")
    if name == "Вычесть базовую линию":
        trend, corrected, note = calc.baseline(x, y, p["bins"], p["quantile"], p["degree"])
        return calc.Analysis((axis, "Исходное", "Базовая линия", "Разность"), list(zip(x, y, trend, corrected, strict=True)),
                             [("Исходное", x, y), ("Фон", x, trend), ("Разность", x, corrected)], axis, units, note)
    if name == "Привести спектры к масштабу":
        low, high = x[0] if p["low"] is None else p["low"], x[-1] if p["high"] is None else p["high"]
        normalized, factor = calc.normalize(x, y, low, high, p["method"])
        return calc.Analysis((axis, "Нормированное значение"), list(zip(x, normalized, strict=True)),
                             [("Нормированный спектр", x, normalized)], axis, "Относительное значение",
                             f"Коэффициент: {factor:g}", {"normalization_factor": factor})
    if name == "Наложить несколько кадров":
        frames = (primary + reference)[:max(2, min(int(p["limit"]), 16))]
        grid, aligned = calc.intersection(frames)
        differences = [row - aligned[0] for row in aligned[1:]]
        labels = [f"Кадр {index}" for index in range(1, len(frames) + 1)]
        return calc.Analysis((axis, *labels, *(f"Разность {i}−1" for i in range(2, len(frames) + 1))),
                             list(zip(grid, *aligned, *differences, strict=True)),
                             [(label, grid, values) for label, values in zip(labels, aligned, strict=True)] +
                             [(f"Разность {i}−1", grid, values) for i, values in enumerate(differences, 2)],
                             axis, units, f"Общая область {grid[0]:g}…{grid[-1]:g}")
    if name == "Построить тренд λ":
        center = x[int(np.argmax(y))] if p["center"] is None else p["center"]
        rows = calc.track_line(sorted(primary, key=lambda row: row[0]), center, p["half_width"], p["height"])
        return calc.Analysis(("Цикл", axis, "Высота", "Статус"), rows,
                             [("Линия", [row[0] for row in rows], [row[1] for row in rows])], "Цикл", axis)
    if axis != "Время, с":
        raise ValueError("Для расчёта требуется шкала времени в секундах")
    if name == "Открыть FFT":
        frequency, values, rate = calc.fft_trace(x, y, p["window"])
        return calc.Analysis(("Гц", "Амплитуда"), list(zip(frequency, values, strict=True)),
                             [("FFT", frequency, values)], "Гц", units, f"Дискретизация: {rate:g} Гц")
    if name in ("Найти фронты", "Оценить разброс"):
        edges = calc.edge_times(x, y, p["level"], p["hysteresis"], p["direction"])
        if name == "Найти фронты":
            return calc.Analysis(("Время, с", "Направление"), edges, [("Сигнал", x, y)], axis, units,
                                 f"Фронтов: {len(edges)}")
        periods, valid, stats = calc.jitter(edges, p["direction"], p["deviations"])
        positions = list(range(1, len(periods) + 1))
        return calc.Analysis(("Интервал", "Период, с", "Пригоден"), list(zip(positions, periods, valid, strict=True)),
                             [("Период", positions, periods)], "Интервал", "с",
                             " · ".join(f"{key}: {value:g}" for key, value in stats.items()))
    if name == "Добавить математический канал":
        if not reference:
            raise ValueError("Нужен второй канал замороженного кадра или сравниваемого прогона")
        grid, (left, right) = calc.intersection([primary[0], reference[0]])
        operations = {"add": np.add, "subtract": np.subtract, "multiply": np.multiply}
        operator = p["operator"]
        if operator == "divide":
            if p["epsilon"] <= 0:
                raise ValueError("Порог знаменателя должен быть положительным")
            output = np.divide(left, right, out=np.full_like(left, np.nan), where=np.abs(right) >= p["epsilon"])
            output_unit = "Отношение"
        elif operator in operations:
            output = operations[operator](left, right)
            output_unit = "В²" if operator == "multiply" else units
        else:
            raise ValueError("Выберите add, subtract, multiply или divide")
        return calc.Analysis((axis, output_unit), list(zip(grid, output, strict=True)),
                             [("Математический канал", grid, output)], axis, output_unit,
                             f"Неопределённых точек: {np.count_nonzero(~np.isfinite(output))}")
    frames = primary[:max(2, min(int(p["limit"]), 32))]
    if p["level"] is not None:
        shifted = []
        for frame_cycle, times, voltage in frames:
            edges = calc.edge_times(times, voltage, p["level"], p["hysteresis"], "rising")
            if edges:
                shifted.append((frame_cycle, np.asarray(times) - edges[0][0], voltage))
        frames = shifted
    grid, aligned = calc.intersection(frames)
    output = np.mean(aligned, axis=0)
    return calc.Analysis((axis, units), list(zip(grid, output, strict=True)), [("Средний кадр", grid, output)],
                         axis, units, f"Использовано кадров: {len(aligned)}")


class AnalysisDialog(QDialog):
    def __init__(self, source, series, parent):
        super().__init__(parent)
        self.setWindowTitle("Анализ измерений")
        self.resize(920, 740)
        self.kind, self.primary, self.reference, self.skipped = source
        self.series = series
        self.analysis = None
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.choice = QComboBox()
        self.choice.addItems(list(QUALITY) if self.kind == "stat" else
                             [name for name, (kind, _) in OPERATIONS.items() if kind == self.kind])
        self.choice.currentTextChanged.connect(self.defaults)
        controls.addWidget(self.choice, 1)
        for title, action in (("Рассчитать", self.apply), ("Экспорт CSV…", self.export)):
            button = QPushButton(title)
            button.clicked.connect(action)
            controls.addWidget(button)
        layout.addLayout(controls)
        self.params = QPlainTextEdit()
        self.params.setMaximumHeight(110)
        layout.addWidget(self.params)
        self.note = QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.plot = PlotWidget(background="#101721")
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.legend = self.plot.addLegend()
        self.phase = PlotWidget(background="#101721")
        self.phase.setXLink(self.plot)
        self.phase.hide()
        layout.addWidget(self.plot, 3)
        layout.addWidget(self.phase, 2)
        self.plot.scene().sigMouseClicked.connect(self.pick_frequency)
        self.table = QTableWidget()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table, 1)
        self.defaults()

    def defaults(self):
        name = self.choice.sourceText()
        self.params.setPlainText(json.dumps(QUALITY[name] if self.kind == "stat" else OPERATIONS[name][1],
                                            ensure_ascii=False, indent=2))

    def apply(self):
        try:
            parameters = json.loads(self.params.toPlainText())
            name = self.choice.sourceText()
            output = (analyze_quality(self.primary, name, parameters) if self.kind == "stat" else
                      analyze(self.kind, self.primary, self.reference, self.skipped, name, parameters, self.series))
        except (ValueError, KeyError, TypeError, ArithmeticError, np.linalg.LinAlgError) as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
            return
        self.analysis = output
        self.analysis.settings.update({"operation": self.choice.sourceText(), "parameters": parameters})
        self.note.setText(output.note)
        self.plot.clear()
        self.phase.clear()
        self.legend.clear()
        bode = output.settings.get("bode", False)
        self.phase.setVisible(bode)
        self.plot.setLogMode(x=bode, y=False)
        self.phase.setLogMode(x=bode, y=False)
        self.plot.setLabel("bottom", output.x_label)
        self.plot.setLabel("left", output.y_label)
        self.phase.setLabel("left", "Фаза, °")
        for index, (name, x, y) in enumerate(output.curves):
            target = self.phase if bode and index == 1 else self.plot
            target.plot(x, np.asarray(y, dtype=float), name=name, pen=pg.intColor(index, hues=7), connect="finite")
        self.table.setColumnCount(len(output.columns))
        self.table.setHorizontalHeaderLabels(output.columns)
        self.table.setRowCount(min(250, len(output.rows)))
        for row, values in enumerate(output.rows[:250]):
            for col, value in enumerate(values):
                if isinstance(value, (float, np.floating)):
                    value = f"{value:.8g}" if np.isfinite(value) else "—"
                self.table.setItem(row, col, QTableWidgetItem(str(value) if value is not None else "—"))

    def pick_frequency(self, event):
        output = self.analysis
        if output is None or not output.settings.get("nyquist"):
            return
        position = self.plot.plotItem.vb.mapSceneToView(event.scenePos())
        ranked = sorted(output.rows, key=lambda row: (row[1] - position.x())**2 + (row[2] - position.y())**2)
        f, real, imaginary = ranked[0]
        duplicates = [row[0] for row in ranked if row[1:] == (real, imaginary)]
        self.note.setText("Частоты в точке: " + ", ".join(f"{value:g} Гц" for value in duplicates))

    def export(self):
        if self.analysis is None:
            return
        name, _ = QFileDialog.getSaveFileName(self, "Экспорт анализа", "analysis.csv", "CSV (*.csv)")
        if name:
            try:
                with Path(name).open("w", encoding="utf-8-sig", newline="") as stream:
                    writer = csv.writer(stream, delimiter=";")
                    writer.writerow(self.analysis.columns)
                    writer.writerows(self.analysis.rows)
                atomic_json(Path(name).with_suffix(".json"), self.analysis.settings)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, self.windowTitle(), str(error))
