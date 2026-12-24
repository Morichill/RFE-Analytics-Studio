import csv
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from studio.experiment import Recipe, Step, export_results
from studio.model import Result
from studio.performance import export_recording
from studio.recording import RecordingPlan, run_recording
from studio.reproducibility import archive_reference
from studio.results import describe_run, index_run, read_series
from studio.simulator import Simulator
from studio.stands import Stand


class OfflineExports(unittest.TestCase):
    def test_reference_comparison_uses_original_points_and_exports_provenance(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            runs = []
            for name in ("reference", "measured"):
                directory = root / name
                directory.mkdir()
                y = [float(index * (1 if name == "reference" else 2)) for index in range(20)]
                run_context = ("2026-01-01", 1, 1, "Instrument", "address", "Capture", 1)
                export_results(directory / "results.csv", [(run_context, Result(
                    x=list(range(20)), y=y, x_label="Hz", y_label="V"))])
                runs.append(describe_run(directory))
            reference, measured = runs
            series, = tuple(index_run(reference.directory))
            options = root / "ref.json"
            with patch("studio.results.PLOT_LIMIT", 8):
                chart = read_series(measured.directory, series, 1)
                self.assertLess(len(chart.x), 20)
                archive_reference("save", reference, series, 1, (2, 16), False, options, ("Reference", 5), lambda: None)
                check = archive_reference("compare", measured, series, 1, None, False, options, None, lambda: None)
            self.assertEqual(check.metadata["compared"], 15)
            self.assertEqual(check.metadata["failed"], 11)
            self.assertEqual(check.metadata["outside"], 5)
            output = root / "comparison.zip"
            check.export(output)
            with ZipFile(output) as package:
                record = json.loads(package.read("comparison.json"))
                rows = list(csv.DictReader(io.StringIO(package.read("difference.csv").decode("utf-8-sig")), delimiter=";"))
            self.assertEqual(record["reference_version"], 2)
            self.assertEqual(record["reference_cycle"], 1)
            self.assertEqual(len(record["reference_file_sha256"]), 64)
            self.assertEqual(len(rows), 15)
            self.assertEqual(rows[-1]["difference"], "16.0")

    def test_long_recording_export_range_and_atomic_failure(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            sim = Simulator(0)
            devices, _ = sim.discover(())
            plan = RecordingPlan(interval_s=0.05, count=4, rotate_mib=0.001)
            recipe = Recipe("Record", 1, (Step("gw", "measure", {}),))
            state, _, location = run_recording(recipe, plan, devices, sim, root, Event(), lambda *_: None,
                                              Stand("test", "Bench"))
            self.assertEqual(state, "completed")
            output, count = export_recording(location, root / "range.csv", 2, 3)
            before = output.read_bytes()
            rows = list(csv.DictReader(io.StringIO(before.decode("utf-8-sig")), delimiter=";"))
            self.assertEqual({row["index"] for row in rows}, {"2", "3"})
            self.assertEqual(len(rows), count)
            manifest = json.loads((location / "recording.json").read_text(encoding="utf-8"))
            part = next(part for part in manifest["parts"] if part["last"] >= 2)
            file = location / part["file"]
            file.write_bytes(file.read_bytes().replace(b"DEMO::GW", b"DEMO::XX"))
            with self.assertRaisesRegex(ValueError, "содержимое"):
                export_recording(location, output, 2, 3)
            self.assertEqual(output.read_bytes(), before)
