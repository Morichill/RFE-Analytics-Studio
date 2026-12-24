from dataclasses import replace
import csv
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from zipfile import ZipFile

from PySide6.QtWidgets import QApplication

from studio.experiment import Recipe, Step, run_recipe
from studio.reproducibility import ReviewSelection, report_bundle
from studio.results import describe_run, index_run
from studio.run_repeat import linked_run, start_record
from studio.simulation_tools import PROFILES
from studio.simulator import Simulator


class RepeatReviewTests(unittest.TestCase):
    def test_repeat_rechecks_every_binding_profile_and_firmware_at_launch(self):
        with TemporaryDirectory() as work:
            path = Path(work)
            backend = Simulator(0)
            devices, _ = backend.discover(())
            gw = next(device for device in devices if device.kind == "gw")
            first = replace(gw, address="DEMO::GW-A", stable_id="gw-a")
            second = replace(gw, address="DEMO::GW-B", stable_id="gw-b")
            original = Recipe("Repeat", 1, (Step("gw", "measure", {}, target=first.address),
                                            Step("gw", "measure", {}, target=second.address)))
            state, detail, source = run_recipe(original, (first, second), backend, path, Event(), lambda *_: None)
            self.assertEqual(state, "completed", detail)
            self.assertEqual(start_record(source)["bindings"], [0, 1])
            repeated = replace(original, repeat_of=str(source))
            state, detail, child = run_recipe(repeated, (first, second), backend, path, Event(), lambda *_: None)
            self.assertEqual(state, "completed", detail)
            self.assertEqual(linked_run(child), source)
            count = len(tuple(path.iterdir()))
            with self.assertRaisesRegex(ValueError, "Шаг 1.*экземпляр"):
                run_recipe(replace(repeated, steps=tuple(reversed(repeated.steps))), (first, second),
                           backend, path, Event(), lambda *_: None)
            with self.assertRaisesRegex(ValueError, "Шаг 1.*прошивка"):
                run_recipe(repeated, (replace(first, identity="Changed firmware"), second), backend,
                           path, Event(), lambda *_: None)
            with self.assertRaisesRegex(ValueError, "Профиль симуляции"):
                run_recipe(repeated, (first, second), Simulator(0, profile=PROFILES["RC 100 нФ"]),
                           path, Event(), lambda *_: None)
            self.assertEqual(len(tuple(path.iterdir())), count)

    def test_review_includes_only_selected_interval_and_keeps_source_per_chart(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as work:
            root = Path(work)
            sim = Simulator(0)
            devices, _ = sim.discover(())
            recipe = Recipe("Scope", 1, (Step("rigol", "dual", {}),))
            state, detail, source = run_recipe(recipe, devices, sim, root, Event(), lambda *_: None)
            self.assertEqual(state, "completed", detail)
            run = describe_run(source)
            series = [item for item in index_run(source) if item.trace]
            self.assertEqual(len(series), 2)
            window = (-0.001, 0.001)
            selections = [ReviewSelection(item, 1, window) for item in series]
            absent = replace(run, title="Missing archive", directory=root / "missing")
            selections.append(ReviewSelection(series[0], 1, window, comparison=absent))
            path, included, skipped = report_bundle(root / "review.zip", run, selections, "Lab")
            self.assertEqual((included, skipped), (2, 1))
            with ZipFile(path) as package:
                report = json.loads(package.read("review.json"))
                for item in report["included"]:
                    self.assertEqual(len(item["source_sha256"]), 64)
                    self.assertIn(b"<svg", package.read(item["illustration"]))
                    rows = list(csv.DictReader(io.StringIO(package.read(item["data"]).decode("utf-8-sig")), delimiter=";"))
                    self.assertTrue(all(window[0] <= float(row["x"]) <= window[1] for row in rows))
                    self.assertEqual(len(rows), item["points"])
                self.assertEqual(report["skipped"][0]["run"], "Missing archive")
            app.processEvents()
