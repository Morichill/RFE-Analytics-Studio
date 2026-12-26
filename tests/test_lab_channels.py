import csv
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from studio.app import Studio
from studio.experiment import Recipe, Step, export_results, run_recipe
from studio.lab_analysis import Analysis, read_library
from studio.lab_channels import Channel, align_archive_channels, conversion
from studio.lab_channels_dialog import ChannelSelectionDialog
from studio.lab_dialog import LabDialog
from studio.localized_widgets import QMessageBox
from studio.model import Result
from studio.projects import prepare_project
from studio.results import describe_run, index_run
from studio.simulator import Simulator


class MultiChannelLabTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def test_alignment_drops_gaps_and_does_not_extrapolate(self):
        def scalar(name, milliseconds, value, unit, index):
            return (f"2026-03-01T10:00:{milliseconds // 1000:02}.{milliseconds % 1000:03}+00:00",
                    1, index, "Instrument", name, "Read", 1), Result({name: value}, {name: unit})

        reference = [(time, time / 1000) for time in (0, 1000, 2000, 3000, 6000, 7000)]
        other = [(time, time) for time in (0, 2000, 6000)]
        export_results(self.root / "results.csv", (
            *(scalar("A", time, value, "V", 1) for time, value in reference),
            *(scalar("B", time, value, "mV", 2) for time, value in other),
        ))
        run = describe_run(self.root)
        a, b = index_run(run.directory)
        channels = (Channel(a, "V", "V"), Channel(b, "mV", "V", 1000))
        (x, _, meta), grid = align_archive_channels(run, channels, method="linear", window_ms=1100)
        np.testing.assert_array_equal(x, [1, 2, 3, 7])
        np.testing.assert_array_equal(grid["ch2"], [0, 1, 2, 6])
        self.assertEqual(meta["alignment"]["unmatched_reference_points"], 2)
        self.assertEqual(meta["alignment"]["origin_utc"], "2026-03-01T10:00:00+00:00")
        (x_nearest, _, _), nearest = align_archive_channels(run, channels, method="nearest", window_ms=1100)
        np.testing.assert_array_equal(x_nearest, [1, 2, 3, 6, 7])
        np.testing.assert_array_equal(nearest["ch2"], [0, 0, 2, 6, 6])
        with self.assertRaises(ValueError):
            conversion(Channel(a, "V", "A"))
        with self.assertRaises(ValueError):
            conversion(Channel(b, "V", "V"))
        with self.assertRaises(ValueError):
            align_archive_channels(run, (channels[0], Channel(b, "mV", "V", 30000)))

    def test_desktop_formula_uses_two_simulated_instruments_and_exports_units(self):
        application = QApplication.instance() or QApplication([])
        project = prepare_project(self.root / "Lab", "Lab")
        settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        with patch("studio.app.QSettings", return_value=settings):
            studio = Studio(demo=True, initial_scan=False, project=project, ui_language="en")
        simulator = Simulator(0)
        devices, _ = simulator.discover([])
        recipe = Recipe("Two instruments", 5, (Step("scope", "measure", {"channel": 1}),
                                               Step("supply", "measure", {"channel": 1})))
        helpers = {}
        destination = self.root / "combined.csv"
        try:
            state, detail, directory = run_recipe(recipe, devices, simulator, project.archive / "demo", Event(), lambda *_: None)
            self.assertEqual(state, "completed", detail)
            run = describe_run(directory)
            index = index_run(directory)
            studio.results.visible_run = run
            studio.results.active_index = index

            def choose(dialog):
                for row, name in enumerate(("Vpp", "U")):
                    picker = dialog.rows[row][1]
                    selection = next(item for item in range(1, picker.count()) if picker.itemData(item).parameter == name)
                    picker.setCurrentIndex(selection)
                self.assertEqual(dialog.rows[0][2].text(), "В")
                dialog.rows[0][3].setText("mV")
                dialog.window.setValue(60000)
                dialog.confirm.click()
                return dialog.result()

            def calculate(dialog):
                helpers["channels"] = dialog.channels
                dialog.name.setText("two_channels")
                dialog.code.setPlainText("out = ch1 / 1000 + ch2\nmetric_average = mean(out)")
                dialog.result_label.setText("Sum, V")
                dialog.run_analysis()
                dialog.save_function()
                dialog.write_export(destination)
                dialog.accept()
                return 1

            with (patch.object(ChannelSelectionDialog, "exec", new=choose),
                  patch.object(LabDialog, "exec", new=calculate), patch.object(QMessageBox, "warning") as warn,
                  patch.object(studio, "present_error") as error):
                studio.open_lab_channels()
                deadline = monotonic() + 30
                while studio.busy and monotonic() < deadline:
                    application.processEvents()
                    sleep(0.01)
                self.assertFalse(studio.busy)
                self.assertFalse(error.called, error.call_args)
                self.assertFalse(warn.called, warn.call_args)
            grid = helpers["channels"]
            values = grid["ch1"] / 1000 + grid["ch2"]
            expected = (2 * simulator.profile.signal_peak_v * abs(simulator.profile.scope_transfer(1))
                        + simulator.profile.dc_reading(3.3, 0.1, True)[0])
            np.testing.assert_allclose(values, expected)
            with destination.open(encoding="utf-8-sig", newline="") as stream:
                header, *rows = csv.reader(stream, delimiter=";")
            self.assertEqual(header[-1], "Sum, V")
            np.testing.assert_allclose([float(row[1]) for row in rows], expected)
            metadata = json.loads(destination.with_suffix(".lab.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["input"]["channels"]["ch1"]["formula_unit"], "mV")
            self.assertEqual(metadata["input"]["channels"]["ch2"]["source_unit"], "В")
            self.assertAlmostEqual(metadata["metrics"]["average"], expected)
            library = read_library(project.state / "lab-functions.json")
            self.assertEqual(library["two_channels"].inputs, "ch1, ch2")
            with self.assertRaises(ValueError):
                Analysis.prepare(library["two_channels"], ())
        finally:
            studio.close()
            application.processEvents()

    def test_simulated_dual_trace_uses_frame_time_instead_of_read_time(self):
        simulator = Simulator(0)
        recipe = Recipe("Two scope channels", 2, (Step("rigol", "dual", {}),))
        state, detail, directory = run_recipe(recipe, simulator.discover([])[0], simulator, self.root,
                                              Event(), lambda *_: None)
        self.assertEqual(state, "completed", detail)
        run = describe_run(directory)
        first, second = [series for series in index_run(directory) if series.trace]
        channels = (Channel(first, "В", "V"), Channel(second, "В", "V"))
        (x, _, meta), vectors = align_archive_channels(run, channels, mode="trigger", cycle=2, measurement=1)
        self.assertEqual(len(x), 1200)
        self.assertLess(x[0], 0)
        self.assertEqual(meta["alignment"]["cycle"], 2)
        self.assertIsNone(meta["alignment"]["origin_utc"])
        np.testing.assert_allclose(vectors["ch1"], simulator.scope_signal(x, 1))
        np.testing.assert_allclose(vectors["ch2"], simulator.scope_signal(x, 2))
        with self.assertRaises(ValueError):
            align_archive_channels(run, channels)
