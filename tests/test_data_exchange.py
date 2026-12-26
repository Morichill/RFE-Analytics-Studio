from hashlib import sha256
import json
import os
from pathlib import Path
import sysconfig
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

from studio.data_export import ExportSelection, batch_export, export_parquet, export_xlsx
from studio.experiment import Recipe, Step, run_recipe
from studio.legacy_import import LegacyOptions, import_legacy, read_legacy, save_legacy
from studio.results import index_run, result_rows
from studio.simulator import Simulator


def early_e7(root):
    source = root / "synthetic-e7.txt"
    rows = (f"2000-01-01 12:00:00 {index + 100} R {index + 1} Ом Последовательная" for index in range(138))
    source.write_text("\n".join(("Анализатор иммитанса Е7-28", *rows, "Всего измерений: 138")), encoding="utf-8")
    return source


class DataExchangeTests(unittest.TestCase):
    def test_import_preserves_early_e7_original_and_ccd_signal_and_background(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            original = early_e7(root)
            run = import_legacy(original, root, "auto")
            source = (run / "legacy-source.txt").read_bytes()
            self.assertEqual(source, original.read_bytes())
            info = json.loads((run / "import.json").read_text(encoding="utf-8"))
            self.assertEqual((info["records"], info["layouts"]), (138, ["e7-7"]))
            self.assertEqual(info["source_sha256"], sha256(source).hexdigest())
            self.assertNotIn("Исходный Re(Z)", {row[7] for row in result_rows(run)})
            self.assertTrue(any(row.axis_x == "Частота, Гц" for row in index_run(run)))
            table = root / "synthetic-ccd.txt"
            rows = (f"{index} {178.29 + index * 0.1:.2f} {index % 10} 1" for index in range(3648))
            table.write_text("\n".join(("channel wavelength(nm) current background", *rows)), encoding="utf-8")
            data = read_legacy(table)
            self.assertEqual(data.metadata["points"], 3648)
            self.assertAlmostEqual(data.rows[0][1].x[0], 178.29)
            self.assertEqual(len(data.rows[0][1].traces["Фон, отсч."]), 3648)
            ccd = save_legacy(data, root)
            manifest = json.loads((ccd / "manifest.json").read_text(encoding="utf-8"))
            self.assertIn("legacy-source.txt", manifest["assets"])

    def test_decimal_commas_mixed_at_byte_level_and_diagnostic_line(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "mixed.txt"
            prefix = "Анализатор иммитанса Е7-28\n2026-02-04 12:35:26 25 R -1,5 ".encode()
            path.write_bytes(prefix + "Ом Параллельная".encode("cp1251"))
            parsed = read_legacy(path)
            self.assertEqual(parsed.metadata["encoding"], "utf-8/cp1251")
            self.assertEqual(parsed.rows[0][1].values["R"], -1.5)
            self.assertEqual(parsed.rows[0][1].units["R"], "Ом")
            path.write_text("0;178,29\n1;178,56\n2;invalid", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Строка 3"):
                read_legacy(path, LegacyOptions("ccd_nm"))
            path.write_text("0,12.5\n1,13.1", encoding="utf-8")
            self.assertEqual(read_legacy(path, LegacyOptions("ccd_pixel", delimiter="comma")).rows[0][1].y, [12.5, 13.1])

    def test_excel_split_and_batch_collision_keep_previous_file(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            original = early_e7(root)
            run = import_legacy(original, root / "runs", "e7")
            series = next(row for row in index_run(run) if row.parameter == "R")
            result = export_xlsx(run, root / "selected.xlsx", limit=20, selection=ExportSelection(series))
            self.assertEqual((result["rows"], result["sheets"]), (138, 8))
            book = load_workbook(root / "selected.xlsx", read_only=True)
            try:
                sheet = list(book["Данные 1"].values)
                self.assertEqual(len(sheet), 20)
                self.assertIsInstance(sheet[1][8], (int, float))
                self.assertTrue(all(row[7] == "R" for row in sheet[1:]))
                self.assertIn("legacy_import", dict(book["Метаданные"].iter_rows(max_col=2, values_only=True)))
            finally:
                book.close()
            batch = root / "export"
            batch.mkdir()
            existing = batch / (original.stem + ".xlsx")
            existing.write_bytes(b"old")
            manifest = batch_export([run, root / "absent", run], batch, "xlsx", naming="title")
            entries = json.loads(manifest.read_text(encoding="utf-8"))["entries"]
            self.assertEqual(existing.read_bytes(), b"old")
            self.assertEqual(entries[0]["output"], original.stem + "-2.xlsx")
            self.assertTrue(entries[1]["error"])
            self.assertEqual(entries[2]["output"], original.stem + "-3.xlsx")

    def test_parquet_preserves_original_indices_and_vector_exports(self):
        from PySide6.QtSvg import QSvgRenderer
        from PySide6.QtWidgets import QApplication
        from studio.vector_plot import export_vector

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as work:
            root = Path(work)
            simulator = Simulator(0)
            devices, _ = simulator.discover(())
            recipe = Recipe("Capture", 2, (Step("rigol", "capture", {}),))
            state, detail, run = run_recipe(recipe, devices, simulator, root, Event(), lambda *_: None)
            self.assertEqual(state, "completed", detail)
            series = next(row for row in index_run(run) if row.trace)
            path = root / "scope.parquet"
            export_parquet(run, path, selection=ExportSelection(series, 2))
            if sysconfig.get_platform() == "win-arm64":
                import duckdb

                with duckdb.connect() as db:
                    rows = db.execute("SELECT cycle, row_index, x, y FROM read_parquet(?)", [str(path)]).fetchall()
                    metadata = dict(db.execute("SELECT key, value FROM parquet_kv_metadata(?)", [str(path)]).fetchall())
                cycles, indices, x, y = zip(*rows, strict=True)
                engine = "duckdb"
            else:
                import pyarrow.parquet as pq

                table = pq.read_table(path)
                metadata = table.schema.metadata
                cycles, indices, x, y = (table[name].to_pylist() for name in ("cycle", "row_index", "x", "y"))
                engine = "pyarrow"
            self.assertEqual(metadata[b"rfe_schema"], b"2")
            self.assertEqual(len(indices), 1200)
            self.assertEqual(set(cycles), {2})
            self.assertGreater(indices[0], 1200)
            svg, pdf = root / "scope.svg", root / "scope.pdf"
            axes = (list(x), list(y), ("Time", "Voltage"), "Capture")
            for output in (svg, pdf):
                export_vector(output, *axes, subtitle="Source run / cycle 2", font="Missing font")
            self.assertTrue(QSvgRenderer(str(svg)).isValid())
            self.assertIn(b"Source run / cycle 2", svg.read_bytes())
            self.assertTrue(pdf.read_bytes().startswith(b"%PDF-"))
            with patch.dict("sys.modules", {engine: None}):
                with self.assertRaisesRegex(RuntimeError, engine):
                    export_parquet(run, root / "unavailable.parquet")
            self.assertFalse((root / "unavailable.parquet").exists())
        app.processEvents()
