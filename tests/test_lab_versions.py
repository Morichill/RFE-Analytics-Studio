from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtWidgets import QApplication

from studio.experiment import Recipe, Step, run_recipe
from studio.lab_analysis import Analysis, ComparisonLimits, analyze_batch, archive_source, compare_to_reference
from studio.lab_dialog import LabDialog
from studio.lab_functions import FunctionLibrary, SavedFunction
from studio.lab_math import FunctionSnapshot
from studio.lab_templates import BatchTemplate, save_batch_template
from studio.lab_version_dialog import DependencyPinsDialog, FunctionHistoryDialog
from studio.localized_widgets import QMessageBox
from studio.results import describe_run, index_run
from studio.simulator import Simulator


class LabVersionTests(unittest.TestCase):
    def test_scoped_dependencies_history_and_archived_simulation(self):
        application = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as work:
            root = Path(work)
            library = root / "lab-functions.json"
            sim = Simulator(0)
            recipe = Recipe("Scope", 1, (Step("scope", "capture", {}),))
            status, details, directory = run_recipe(recipe,
                                                   sim.discover([])[0], sim, root / "archive",
                                                   Event(), lambda *_: None)
            self.assertEqual(status, "completed", details)
            run = describe_run(directory)
            series = next(row for row in index_run(directory) if row.trace)
            source = archive_source(run, series, 1, None, False, lambda: None)
            dialog = LabDialog(library, source, None, archive_directory=directory)

            def save(name, code):
                dialog.new_function()
                dialog.name.setText(name)
                dialog.arguments.setText("y")
                dialog.code.setPlainText(code)
                dialog.save_function()
                return dialog.loaded_revision

            def evaluate(preset):
                return Analysis.prepare(preset, ()).evaluate(source)[1]

            try:
                with (patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
                      patch.object(QMessageBox, "warning") as warn):
                    h1 = save("gain", "out = y + 1")
                    l1 = save("left", "out = gain(y)")
                    h2 = save("gain", "out = y + 2")
                    r1 = save("right", "out = gain(y)")
                    total = save("total", "out = left(y) + right(y)")
                    warn.assert_not_called()
                    state = FunctionLibrary.read(library)
                    self.assertEqual(state.revisions[l1].pins, {"gain": h1})
                    self.assertEqual(state.revisions[r1].pins, {"gain": h2})
                    self.assertEqual(state.revisions[total].pins, {"left": l1, "right": r1})
                    expected = 2 * np.asarray(source[1]) + 3
                    np.testing.assert_allclose(evaluate(state.activate(total)), expected)
                    dialog.run_analysis()
                    export = root / "versioned.csv"
                    dialog.write_export(export)
                    exported = json.loads(export.with_suffix(".lab.json").read_text(encoding="utf-8"))
                    self.assertEqual(exported["function_graph"]["entry"], total)
                    self.assertEqual({row["id"] for row in exported["function_graph"]["versions"]}, {h1, h2, l1, r1})

                    pinned = Analysis.prepare(state.activate(total), ())
                    status, details, second = run_recipe(recipe, sim.discover([])[0], sim, root / "archive",
                                                         Event(), lambda *_: None)
                    self.assertEqual(status, "completed", details)
                    batch = analyze_batch(pinned, [run, describe_run(second)], series, 1, None, False, check_cancel=lambda: None,
                                          progress=lambda *_: None)
                    template = root / "versioned-template.json"
                    save_batch_template(template, batch, compare_to_reference(batch, 0), ComparisonLimits(0.01, 0.02))

                    h3 = save("gain", "out = y + 3")
                    dialog.saved.setCurrentIndex(dialog.saved.findData("left"))

                    def pin(dialog):
                        combo = dialog.choices["gain"]
                        self.assertEqual(combo.currentData(), h1)
                        combo.setCurrentIndex(combo.findData(h3))
                        dialog.apply()
                        return dialog.result()

                    with patch.object(DependencyPinsDialog, "exec", new=pin):
                        dialog.select_dependencies()
                    dialog.save_function()
                    current = FunctionLibrary.read(library)
                    left = current.heads["left"]
                    self.assertNotEqual(left, l1)
                    self.assertEqual(current.revisions[left].parent, l1)
                    self.assertEqual(current.revisions[left].pins, {"gain": h3})
                    np.testing.assert_allclose(evaluate(current.activate(left)), np.asarray(source[1]) + 3)
                    np.testing.assert_allclose(evaluate(current.activate(total)), expected)

                    def history(dialog):
                        dialog.functions.setCurrentIndex(dialog.functions.findData("gain"))
                        dialog.before.setCurrentIndex(dialog.before.findData(h3))
                        dialog.after.setCurrentIndex(dialog.after.findData(h1))
                        self.assertIn("-out = y + 3", dialog.diff.toPlainText())
                        self.assertIn("+out = y + 1", dialog.diff.toPlainText())
                        dialog.load_version()
                        return dialog.result()

                    with patch.object(FunctionHistoryDialog, "exec", new=history):
                        dialog.show_history()
                    self.assertEqual(dialog.loaded_revision, h1)
                    dialog.run_analysis()
                    np.testing.assert_allclose(dialog.result[1], np.asarray(source[1]) + 1)
                    self.assertEqual(FunctionLibrary.read(library).heads["gain"], h3)
                    warn.assert_not_called()

                library.unlink()
                np.testing.assert_allclose(BatchTemplate.load(template).analysis.evaluate(source)[1], expected)
                archived = SavedFunction.from_record(**exported["function"])
                snapshot = FunctionSnapshot.from_record(exported["function_graph"], archived.function)
                np.testing.assert_allclose(evaluate(replace(archived, snapshot=snapshot)), expected)
            finally:
                dialog.close()
                application.processEvents()

    def test_migration_and_link_validation(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "lab-functions.json"
            path.write_text(json.dumps({"schema": 1, "functions": [
                {"name": "helper", "arguments": ["y"], "source": "out = y * 2"},
                {"name": "outer", "arguments": ["y"], "source": "out = helper(y)"},
            ]}), encoding="utf-8")
            library = FunctionLibrary.read(path)
            original = library.heads.copy()
            self.assertEqual(FunctionLibrary.read(path).heads, original)
            library.write()
            self.assertEqual(FunctionLibrary.read(path).heads, original)
            outer = library.activate(original["outer"])
            graph = outer.snapshot.record()
            graph["pins"]["helper"] = "0" * 32
            with self.assertRaises(ValueError):
                FunctionSnapshot.from_record(graph, outer.function)
