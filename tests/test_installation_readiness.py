import csv
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch

from studio.archive_compatibility import LEGACY_CSV_HEADER, check_archives
from studio.file_io import atomic_json
from studio.installation_diagnostics import diagnose_installation
from studio.learning_examples import EXAMPLES, run_example
from studio.projects import prepare_project
from studio.results import CYCLE, ADDRESS, result_rows


class InstallationReadinessTests(unittest.TestCase):
    def test_examples_are_repeatable_archived_simulator_runs(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication

        from studio.app import Studio
        from studio.localized_widgets import QMessageBox

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "project", "Training")
            for key, example in EXAMPLES.items():
                with self.subTest(key=key):
                    one = run_example(example, project.archive)
                    two = run_example(example, project.archive)
                    rows = list(result_rows(one, strict=True))
                    self.assertNotEqual(one, two)
                    self.assertEqual({int(row[CYCLE]) for row in rows}, set(range(1, example.repeats + 1)))
                    self.assertEqual({row[ADDRESS] for row in rows}, {step.target for step in example.recipe().steps})
                    self.assertEqual([row[1:] for row in rows],
                                     [row[1:] for row in result_rows(two, strict=True)])
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            with patch("studio.app.QSettings", return_value=settings):
                window = Studio(demo=True, initial_scan=False, project=project, ui_language="ru")
            try:
                title = EXAMPLES["scope"].title
                with patch("studio.app.QInputDialog.getItem", return_value=(title, True)), (
                    patch("studio.app.QMessageBox.question", return_value=QMessageBox.StandardButton.Ok)
                ), patch.object(window, "open_archive_folder", wraps=window.open_archive_folder) as opened:
                    window.open_learning_examples()
                    until = monotonic() + 15
                    while (window.busy or not opened.called) and monotonic() < until:
                        app.processEvents()
                    opened.assert_called_once()
                    self.assertTrue(opened.call_args.kwargs["show_results"])
                    self.assertTrue(window.navigation["results"].isChecked())
            finally:
                window.close()
                app.processEvents()

    def test_archive_preview_reads_old_and_current_formats_without_writing(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "project", "Archive")
            current = run_example(EXAMPLES["bench"], project.archive)
            old = project.archive / "legacy"
            old.mkdir()
            with (old / "results.csv").open("w", encoding="utf-8-sig", newline="") as stream:
                csv.writer(stream, delimiter=";").writerow(LEGACY_CSV_HEADER)
            (old / "journal.jsonl").write_text('{"event":"start"}\n', encoding="utf-8")
            revision = project.archive / "series-reports" / "series" / "revisions" / "second"
            revision.mkdir(parents=True)
            atomic_json(revision / "series.json", {"schema": 2})
            evidence = current / "manifest.json"
            before = evidence.read_bytes()
            result = check_archives(projects=(project.root,), roots=(project.archive,))
            self.assertTrue(result["compatible"], result)
            self.assertEqual(result["checked"]["results.csv"], 2)
            self.assertEqual(result["checked"]["journal.jsonl"], 2)
            self.assertEqual(result["checked"]["series.json"], 1)
            self.assertEqual(evidence.read_bytes(), before)
            atomic_json(revision / "series.json", {"schema": 999})
            result = subprocess.run([sys.executable, "-B", "-m", "studio", "check-archive-update",
                                     "--project", str(project.root)], capture_output=True, check=False)
            self.assertEqual(result.returncode, 2, result.stderr)
            report = json.loads(result.stdout)
            self.assertFalse(report["compatible"])
            self.assertEqual(report["issues"][0]["path"], str(revision / "series.json"))

    def test_diagnostics_detect_missing_files_and_missing_dependencies(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            data = root / "new-project"
            report = diagnose_installation(data=data)
            self.assertTrue(report["ok"], report)
            self.assertFalse(data.exists())
            with patch("studio.installation_diagnostics.import_module", side_effect=ImportError("package fixture")):
                report = diagnose_installation(data=data, root=root)
            failures = {row["check"]: row["detail"] for row in report["checks"] if row["status"] == "error"}
            self.assertFalse(report["ok"])
            self.assertIn("studio", failures["program_files"])
            self.assertEqual(failures["PySide6.QtWidgets"], "package fixture")
