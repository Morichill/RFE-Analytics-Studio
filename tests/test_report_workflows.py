from base64 import b64encode
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from studio.experiment import Recipe, Step, run_recipe
from studio.planning import Limit
from studio.report_printing import write_report_pdf
from studio.reports import (
    ReportOptions, build_report, history_signature, load_revision, load_templates, report_html, save_revision,
    save_template,
)
from studio.simulation_tools import Fault
from studio.simulator import Simulator


def example_archive(work):
    simulator = Simulator(0)
    devices, _ = simulator.discover(())
    identities = {"gw": "LCR-76100,REV TEST,TEST-GW", "rigol": "Rigol,DS1202Z-E,TEST-SCOPE"}
    devices = [replace(device, identity=identities[device.kind], transport="fixture")
               for device in devices if device.kind in identities]
    recipe = Recipe("Example", 1, (Step("gw", "measure", {}), Step("rigol", "measure", {})))
    state, detail, directory = run_recipe(recipe, devices, simulator, work, Event(), lambda *_: None)
    if state != "completed":
        raise AssertionError(detail)
    return directory


class ReportWorkflows(unittest.TestCase):
    def test_archived_model_and_serial_and_project_template_round_trip(self):
        with TemporaryDirectory() as work:
            source = build_report(example_archive(work), ReportOptions(), "Оператор")
        observed = {row["model"]: row["serial"] for row in source["machine"]["device_rows"]}
        self.assertIn("LCR-76100", observed)
        self.assertTrue(observed["LCR-76100"])
        self.assertTrue(observed["DS1202Z-E"])
        self.assertTrue(source["machine"]["checked_at"])
        with TemporaryDirectory() as work:
            path = Path(work) / "templates.json"
            options = ReportOptions(("status",), ("R",), True, 18, ("journal.jsonl",), "Custom", "Letter",
                                    True, False, False)
            save_template(path, options)
            self.assertEqual(load_templates(path)["Custom"], options)
            with self.assertRaisesRegex(ValueError, "обязателен"):
                save_template(path, replace(options, template="Broken", sections=("stand",)))
            with self.assertRaisesRegex(ValueError, "уже существует"):
                save_template(path, options)

    def test_reason_links_and_revision_conflict_for_simulated_failure(self):
        with TemporaryDirectory() as work:
            simulator = Simulator(0, fault=Fault("rigol", 1, "timeout"))
            devices, _ = simulator.discover(())
            recipe = Recipe("Diagnostics", 1, (Step("gw", "measure", {}, enabled=False),
                                               Step("gw", "measure", {}, limit=Limit("Параметр 1", minimum=1,
                                                                                        stop_on_fail=False)),
                                               Step("rigol", "measure", {})))
            state, _, directory = run_recipe(recipe, devices, simulator, work, Event(), lambda *_: None)
            self.assertEqual(state, "failed")
            report = build_report(directory, ReportOptions(), "Первый автор", "Заметка")
            reasons = report["machine"]["reasons"]
            self.assertEqual(reasons[0]["severity"], "error")
            failure = next(row for row in reasons if row["kind"] == "limit")
            self.assertEqual(failure["step"], 2)
            self.assertIn(f'href="report:journal/{failure["point_line"]}"', report_html(report))
            first = save_revision(directory, report, history_signature(directory))
            original = first.read_bytes()
            opened = history_signature(directory)
            edited = {**report, "author": "Второй автор", "manual_notes": "Другая запись"}
            second = save_revision(directory, edited, opened, parent=first.name)
            self.assertEqual(load_revision(second)["parent_sha256"], dict(opened)[first.name])
            self.assertEqual(first.read_bytes(), original)
            with self.assertRaisesRegex(ValueError, "новая редакция"):
                save_revision(directory, edited, opened)
            current = history_signature(directory)
            first.write_bytes(original + b"\n")
            with self.assertRaisesRegex(ValueError, "сохранённый файл"):
                save_revision(directory, edited, current)

    def test_a4_print_paginates_table_and_scaled_image(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        image = QImage(1500, 900, QImage.Format.Format_RGB32)
        image.fill(QColor("#c1ddde"))
        raw = QBuffer()
        raw.open(QIODevice.OpenModeFlag.WriteOnly)
        self.assertTrue(image.save(raw, "PNG"))
        with TemporaryDirectory() as work:
            report = build_report(example_archive(work), ReportOptions(margin_mm=20), "Оператор",
                                  figure=b64encode(bytes(raw.data())).decode("ascii"))
        report["machine"]["metrics"] = [
            {"name": f"Metric {index:03d} " + "x" * 60, "mean": index / 2, "n": index + 1, "unit": "V"}
            for index in range(90)
        ]
        with TemporaryDirectory() as work:
            pdf = Path(work) / "protocol.pdf"
            count = write_report_pdf(report, pdf)
            self.assertGreaterEqual(count, 3)
            self.assertTrue(pdf.read_bytes().startswith(b"%PDF-"))
        app.processEvents()
