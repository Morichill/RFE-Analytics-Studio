from dataclasses import asdict
import json
from pathlib import Path
from uuid import uuid4

from PySide6.QtWidgets import (
    QHBoxLayout, QVBoxLayout,
)
from .localized_widgets import (
    QDialog, QFileDialog, QLabel, QMessageBox, QPlainTextEdit,
    QPushButton,
)

from .metrology import Calibration, Uncertainty, optical_fit


class MetrologyDialog(QDialog):
    def __init__(self, calibrations, uncertainty, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Калибровка и контроль качества")
        self.resize(690, 540)
        self.calibrations, self.uncertainty = calibrations, uncertainty
        layout = QVBoxLayout(self)
        label = QLabel("Паспорта калибровки и бюджет неопределённости. Экземпляр задаётся адресом, устойчивым ID или ответом прибора.")
        label.setWordWrap(True)
        layout.addWidget(label)
        self.description = QPlainTextEdit(json.dumps({"calibrations": [asdict(item) for item in calibrations],
                                                        "uncertainty": asdict(uncertainty) if uncertainty else None},
                                                       ensure_ascii=False, indent=2))
        layout.addWidget(self.description)
        controls = QHBoxLayout()
        for caption, callback in (("Добавить пример паспорта", self.example), ("Опорные линии…", self.optical),
                                   ("Проверить и применить", self.apply)):
            control = QPushButton(caption)
            control.clicked.connect(callback)
            controls.addWidget(control)
        layout.addLayout(controls)

    def example(self):
        try:
            data = json.loads(self.description.toPlainText())
            data.setdefault("calibrations", []).append({"device": "COM3", "date": "2026-01-01",
                "expires": "2027-01-01", "reference": "Свидетельство № …", "parameter": "Cp", "unit": "нФ",
                "points": [{"observed": 9.99, "nominal": 10, "unit": "нФ"}], "drift_limit": 0.02})
            if not data.get("uncertainty"):
                data["uncertainty"] = {"name": "Cp", "unit": "нФ", "components": {"эталон": 0.01, "повторяемость": 0.02},
                                       "correlations": [], "coverage": 2}
            self.description.setPlainText(json.dumps(data, ensure_ascii=False, indent=2))
        except (ValueError, TypeError, AttributeError) as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))

    def apply(self):
        try:
            data = json.loads(self.description.toPlainText())
            self.calibrations = tuple(Calibration.from_data(item).normalized() for item in data["calibrations"])
            self.uncertainty = Uncertainty(**data["uncertainty"]) if data.get("uncertainty") else None
            if self.uncertainty:
                self.uncertainty.calculate()
        except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError) as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
            return
        self.accept()

    def optical(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Калибровка по опорным линиям")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("В первой строке: серийный номер, пикселей, степень. Далее пары пиксель / длина волны в нм."))
        text = QPlainTextEdit("SS1-181 3648 1\n300 400\n1700 600\n3000 800")
        layout.addWidget(text)
        button = QPushButton("Сохранить таблицу и паспорт…")
        layout.addWidget(button)

        def save():
            try:
                first, *rows = [line.strip() for line in text.toPlainText().splitlines() if line.strip()]
                serial, pixels, degree = first.split()
                lines = [tuple(map(float, row.split())) for row in rows]
                values, residuals = optical_fit(int(pixels), lines, int(degree))
                name, _ = QFileDialog.getSaveFileName(dialog, "Паспорт калибровки", "", "JSON (*.json)")
                if not name:
                    return
                path = Path(name)
                table = path.with_name(path.stem + "-" + uuid4().hex[:8] + ".txt")
                table.write_text("".join(f"{index}\t{value:.17g}\n" for index, value in enumerate(values)), encoding="utf-8")
                passport = {"version": 1, "serial": serial, "pixels": len(values), "table": table.name,
                            "range_nm": [values[0], values[-1]], "degree": int(degree),
                            "reference_lines": lines, "residuals_nm": residuals}
                temporary = path.with_suffix(f".{uuid4().hex}.tmp")
                try:
                    temporary.write_text(json.dumps(passport, ensure_ascii=False, indent=2), encoding="utf-8")
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
            except (OSError, ValueError, TypeError, ArithmeticError) as error:
                QMessageBox.warning(dialog, dialog.windowTitle(), str(error))
                return
            dialog.accept()

        button.clicked.connect(save)
        dialog.exec()
