"""Signed parameter correlations and local separation of the shared clock offset."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QHeaderView, QHBoxLayout, QTableWidgetItem, QVBoxLayout

from .diffraction_dialog import action, table
from .localization import tr
from .localized_widgets import QDialog
from .widgets import label


class FitDiagnosticsDialog(QDialog):
    def __init__(self, parent, report):
        super().__init__(parent)
        self.setWindowTitle("Связи параметров")
        self.resize(820, 490)
        root = QVBoxLayout(self)
        self.names = [f"{parent.identify(e.variable)} · {parent.parameter_name(e.variable)}"
                      for e in report.estimates]
        self.matrix = report.correlations
        info = report.clock_information
        if info:
            summary = tr("Доля информации о Δt после учёта параметров слоёв  {0}").format(f"{info.fraction:.2%}")
            self.score = label(summary)
            self.score.setWordWrap(True)
            root.addWidget(self.score)
            if info.profiled_sigma_s is None:
                note = tr("Изменения профиля не позволяют отделить сдвиг часов. Добавьте сканы при другой скорости дрейфа.")
            else:
                note = tr("Для изменения χ² на единицу при фиксированных слоях нужно сместить часы на {0} с, "
                          "при свободных параметрах слоёв на {1} с. Это локальная чувствительность без погрешности эталона.").format(
                              f"{info.conditional_sigma_s:.4g}", f"{info.profiled_sigma_s:.4g}")
            description = label(note, "secondary")
            description.setWordWrap(True)
            root.addWidget(description)
        self.detail = label("")
        self.detail.setWordWrap(True)
        if self.matrix is None:
            self.detail.setText("Корреляции недоступны. Проверьте границы и зафиксируйте плохо определяемые параметры.")
        else:
            guide = label("Корреляция оценок от −1 до +1. Выберите ячейку, чтобы увидеть пару параметров.", "secondary")
            guide.setWordWrap(True)
            root.addWidget(guide)
            count = len(self.names)
            keys = [chr(65+i) if i < 26 else f"P{i+1}" for i in range(count)]
            self.grid = table(tuple(keys))
            self.grid.setStyleSheet("QTableCornerButton::section { background: #1b2b3d; border: 0; }")
            self.grid.setAccessibleName("Матрица корреляций параметров")
            header = self.grid.horizontalHeader()
            header.setMinimumSectionSize(82)
            header.setStretchLastSection(False)
            header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            self.grid.setRowCount(count)
            self.grid.setVerticalHeaderLabels([f"{key}    {name}" for key, name in zip(keys, self.names)])
            self.grid.verticalHeader().show()
            self.grid.verticalHeader().setDefaultSectionSize(42)
            self.grid.verticalHeader().setMaximumWidth(360)
            if count <= 6:
                self.grid.verticalHeader().setMinimumSectionSize(38)
                self.grid.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            self.grid.setSelectionBehavior(self.grid.SelectionBehavior.SelectItems)
            self.grid.setSelectionMode(self.grid.SelectionMode.SingleSelection)
            strongest = (0, 0)
            for i, name in enumerate(self.names):
                self.grid.horizontalHeaderItem(i).setToolTip(name)
                for j, r in enumerate(self.matrix[i]):
                    cell = QTableWidgetItem(f"{r:+.3f}" if i != j else "—")
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    cell.setToolTip(f"{name}\n{self.names[j]}\nr = {r:+.6f}")
                    if i != j:
                        # Keep a printed sign as well as color for accessibility.
                        base = (28, 121, 112) if r > 0 else (151, 77, 41)
                        cell.setBackground(QColor(*(int(a + (b-a)*abs(r)) for a, b in zip((22, 33, 47), base))))
                        cell.setForeground(QColor("#ffffff"))
                        if strongest == (0, 0) or abs(r) > abs(self.matrix[strongest]):
                            strongest = (i, j)
                    self.grid.setItem(i, j, cell)
            self.grid.currentCellChanged.connect(self.show_pair)
            root.addWidget(self.grid, 1)
            self.grid.setCurrentCell(*strongest)
        root.addWidget(self.detail)
        footer = QHBoxLayout()
        if self.matrix is not None:
            self.copy = action(footer, "Копировать матрицу", self.copy_matrix)
        footer.addStretch()
        action(footer, "Закрыть", self.accept)
        root.addLayout(footer)

    def show_pair(self, i, j):
        if i >= 0 and j >= 0:
            self.detail.setText(f"{self.names[i]}   ↔   {self.names[j]}     r = {self.matrix[i,j]:+.5f}")

    def copy_matrix(self):
        rows = [["", *self.names]]
        for name, row in zip(self.names, self.matrix):
            rows.append([name, *(f"{value:.9g}" for value in row)])
        QApplication.clipboard().setText("\n".join("\t".join(row) for row in rows))
        self.detail.setText("Матрица скопирована с названиями строк и столбцов.")
