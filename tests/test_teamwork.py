from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from studio.app import Studio
from studio.experiment import Recipe, Step, run_recipe
from studio.localized_widgets import QInputDialog, QMessageBox
from studio.project_dialogs import ProjectSettingsDialog
from studio.projects import ViewDefaults, load_project, prepare_project, update_project
from studio.simulator import Simulator
from studio.teamwork import TEAM_STATE, SharedSettingsConflict, SharedTemplateConflict, TeamState, publish_template, team_state
from studio.teamwork_dialogs import SettingsJournalDialog, SharedSettingsConflictDialog, SharedTemplatesDialog


ROOT = Path(__file__).resolve().parents[1]


class TeamworkTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.project = prepare_project(self.root / "shared", "Baseline")

    def test_merge_conflicting_settings_and_recheck_after_second_edit(self):
        project = self.project
        code = """
import sys
from studio.projects import load_project, update_project
project = load_project(sys.argv[1])
update_project(project, "Shift A", project.view, project.default_plan, actor="Alice")
"""
        child = subprocess.run([sys.executable, "-c", code, str(project.root)], cwd=ROOT, timeout=30,
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(child.returncode, 0, child.stderr)
        updated = update_project(project, project.title, ViewDefaults(125), "", actor="Bob")
        self.assertEqual((updated.title, updated.view.ui_scale), ("Shift A", 125))
        with self.assertRaises(SharedSettingsConflict) as first:
            update_project(project, "Shift B", ViewDefaults(), "", actor="Bob")
        [field] = first.exception.conflicts
        self.assertEqual((field.key, field.before, field.current, field.proposed),
                         ("title", "Baseline", "Shift A", "Shift B"))

        updated = update_project(updated, "Shift C", updated.view, "", actor="Carol")
        with self.assertRaises(SharedSettingsConflict) as second:
            update_project(project, "Shift B", ViewDefaults(), "", actor="Bob",
                           resolutions={"title": ("Shift A", "mine")})
        self.assertEqual(second.exception.conflicts[0].current, "Shift C")
        updated = update_project(project, "Shift B", ViewDefaults(100, True), "", actor="Bob",
                                 resolutions={"title": ("Shift C", "shared")})
        self.assertEqual((updated.title, updated.view), ("Shift C", ViewDefaults(125, True)))
        events = team_state(project).events
        self.assertEqual([item["actor"] for item in events], ["Alice", "Bob", "Carol", "Bob"])
        self.assertEqual(events[1]["changes"], {"ui_scale": {"before": 100, "after": 125}})
        self.assertEqual(events[-1]["changes"], {"contrast": {"before": False, "after": True}})

    def test_settings_journal_recovers_a_completed_manifest_write_once(self):
        project = self.project
        original = TeamState.write

        def stop_before_journal(state, path):
            if state.pending is None:
                raise OSError("test interrupted journal commit")
            return original(state, path)

        with patch.object(TeamState, "write", new=stop_before_journal), self.assertRaises(OSError):
            update_project(project, "After the crash", project.view, "", actor="Ira")
        self.assertEqual(load_project(project.root).title, "After the crash")
        path = project.state / TEAM_STATE
        self.assertIsNotNone(TeamState.read(path).pending)
        journal = team_state(project)
        [saved] = journal.events
        self.assertEqual(saved["actor"], "Ira")
        self.assertEqual(saved["changes"]["title"], {"before": "Baseline", "after": "After the crash"})
        self.assertEqual(team_state(project).events, [saved])
        self.assertIsNone(TeamState.read(path).pending)

    def test_shared_template_conflict_copy_and_simulated_run(self):
        project = self.project
        calibration = project.resources / "calibration.txt"
        calibration.write_text("\n".join(f"{i} {400 + i}" for i in range(64)), encoding="utf-8")
        first = Recipe("Spectra", 1, (Step("s100", "capture", {"calibration": str(calibration)}),))
        original = publish_template(project, "Spectra", first, "Alice")
        self.assertEqual(original.plan["steps"][0]["args"]["calibration"], "project:/resources/calibration.txt")
        changed = publish_template(project, "Spectra", replace(first, repeats=2), "Bob", original)
        with self.assertRaises(SharedTemplateConflict) as stale:
            publish_template(project, "Spectra", replace(first, repeats=3), "Alice", original)
        self.assertEqual(stale.exception.current, changed)
        separate = publish_template(project, "Spectra 3", replace(first, repeats=3), "Alice")
        self.assertEqual((changed.revision, separate.revision), (2, 1))
        self.assertEqual(len(team_state(project).events), 3)
        clone = prepare_project(self.root / "clone", "Cloned bench", project)
        selected = team_state(clone).templates["spectra"].recipe(clone)
        self.assertEqual(Path(selected.steps[0].args["calibration"]), clone.resources / calibration.name)
        sim = Simulator(0)
        status, detail, archive = run_recipe(selected, sim.discover([])[0], sim, clone.archive / "demo",
                                              Event(), lambda *_: None)
        self.assertEqual(status, "completed", detail)
        self.assertTrue((archive / "results.csv").is_file())
        self.assertEqual(Recipe.load(archive / "recipe.json").repeats, 2)

    def test_desktop_chooses_conflict_value_and_preserves_both_templates(self):
        application = QApplication.instance() or QApplication([])
        settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        with patch("studio.app.QSettings", return_value=settings):
            studio = Studio(demo=True, initial_scan=False, project=self.project, ui_language="en")

        def edit(dialog):
            update_project(self.project, "Other operator", ViewDefaults(), "", actor="Alice")
            dialog.title.setText("My title")
            dialog.actor.setText("Bob")
            dialog.shared_scale.setValue(115)
            dialog.accept()
            return dialog.result()

        def resolve(dialog):
            self.assertEqual(dialog.conflicts[0].key, "title")
            self.assertFalse(dialog.submit.isEnabled())
            dialog.choices[0].setCurrentIndex(dialog.choices[0].findData("mine"))
            dialog.submit.click()
            return dialog.result()

        try:
            with (patch.object(ProjectSettingsDialog, "exec", new=edit),
                  patch.object(SharedSettingsConflictDialog, "exec", new=resolve),
                  patch.object(QMessageBox, "warning") as warn):
                studio.project_parameters()
                warn.assert_not_called()
            self.assertEqual(studio.project.title, "My title")
            self.assertEqual(studio.project.view.ui_scale, 115)
            self.assertEqual(settings.value("team_operator"), "Bob")
            recipe = Recipe("Measure", 1, (Step("scope", "measure", {}),))
            first = publish_template(self.project, "Measure", recipe, "Alice")
            dialog = SharedTemplatesDialog(studio.project, "Bob", lambda: replace(recipe, repeats=3), studio)
            dialog.table.selectRow(0)
            dialog.name.setText(first.name)
            remote = publish_template(self.project, first.name, replace(recipe, repeats=2), "Alice", first)
            with (patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
                  patch.object(dialog, "resolve_template", return_value="copy"),
                  patch.object(QInputDialog, "getText", return_value=("Measure trial", True))):
                dialog.publish()
            state = team_state(self.project)
            self.assertEqual(state.templates["measure"], remote)
            self.assertEqual(state.templates["measure trial"].recipe(self.project).repeats, 3)
            journal = SettingsJournalDialog(state.events, studio)
            journal.table.selectRow(0)
            journal.show_event(0)
            self.assertIn("Revision", journal.details.toPlainText())
            dialog.close()
            journal.close()
        finally:
            studio.close()
            application.processEvents()
