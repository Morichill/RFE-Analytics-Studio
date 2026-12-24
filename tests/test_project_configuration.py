from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from studio.app import Studio
from studio.datasets import file_digest
from studio.experiment import Recipe, Step, run_recipe
from studio.project_dialogs import ProjectDialog, ProjectSettingsDialog
from studio.projects import (
    MANIFEST, SCHEMA, CopySelection, ViewDefaults, effective_view, load_project,
    migration, prepare_project, template_issues, update_project,
)
from studio.revisions import RevisionLibrary
from studio.simulator import Simulator
from studio.stands import Stand, StandStore
from studio.variables import Variable


class ProjectConfigurationTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def test_intermediate_migration_keeps_exact_backup_and_detects_conflict(self):
        old = self.root / "old"
        old.mkdir()
        manifest = old / MANIFEST
        data = {"version": 2, "title": "Старый", "archive": "history", "archive_path": "history",
                "state_path": "resources/metadata", "plans_path": "methods"}
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8-sig")
        manifest.write_bytes(raw)
        preview, changes = migration(old)
        self.assertTrue(changes)
        self.assertEqual(preview.archive, old / "history")
        self.assertNotEqual(preview.resources, old / "resources")
        with self.assertRaisesRegex(ValueError, "Манифест изменился"):
            load_project(old, migrate=True, expected="stale")
        backup = old / f"{MANIFEST}.v2.backup"
        backup.write_bytes(raw)
        project = load_project(old, migrate=True, expected=sha256(raw).hexdigest())
        self.assertEqual(backup.read_bytes(), raw)
        self.assertEqual(project, load_project(old))
        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8"))["version"], SCHEMA)
        manifest.write_text(json.dumps({**data, "archive_path": "wrong"}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "разные папки"):
            migration(old)

    def test_template_and_effective_settings(self):
        project = prepare_project(self.root / "bench", "Стенд", kind="electrical")
        self.assertEqual(len(template_issues("electrical", None, ())), 3)
        sim = Simulator(0)
        devices, _ = sim.discover([])
        self.assertEqual(template_issues("electrical", None, devices), [])
        stands, active = StandStore(project.state / "stands.json").load(Stand("default", "По умолчанию"))
        self.assertEqual(stands[0].id, active)
        state, _, _ = run_recipe(Recipe.load(project.plan), devices, sim, project.archive, Event(), lambda *_: None,
                                 stands[0])
        self.assertEqual(state, "completed")
        updated = update_project(project, "Новое название", ViewDefaults(125, True), project.default_plan)
        view, origin = effective_view(updated.view, {"contrast": False})
        self.assertEqual(view, ViewDefaults(125, False))
        self.assertEqual(origin, {"ui_scale": "Настройка проекта", "contrast": "Личная настройка"})
        with self.assertRaisesRegex(ValueError, "в другом окне"):
            update_project(project, "Конфликт", ViewDefaults(), project.default_plan)

    def test_copy_moves_internal_links_and_preserves_selected_archive_bytes(self):
        source = prepare_project(self.root / "reference", "Источник")
        asset = source.resources / "calibration.txt"
        asset.write_text("0 400\n1 401", encoding="utf-8")
        external = self.root / "external.json"
        external.write_text("{}", encoding="utf-8")
        recipe = Recipe("Файлы", 1, (
            Step("s100", "capture", {"calibration": str(asset), "dark_file": str(external)},
                 bindings={"calibration": "asset"}),), variables=(Variable("asset", "text", str(asset)),))
        recipe.save(source.plans / "assets.json")
        revision = RevisionLibrary(source.state / "revisions").create(recipe, "Первая")
        sim = Simulator(0)
        devices, _ = sim.discover([])
        baseline = Recipe("Архив", 1, (Step("gw", "measure", {}),))
        _, _, keep = run_recipe(baseline, devices, sim, source.archive / "demo", Event(), lambda *_: None)
        _, _, omit = run_recipe(baseline, devices, sim, source.archive / "demo", Event(), lambda *_: None)
        target = prepare_project(self.root / "copy", "Копия", source,
                                 selection=CopySelection(runs=(f"demo/{keep.name}",)))
        self.assertEqual(target.origin.title, "Источник")
        self.assertEqual(target.origin.manifest_sha256, file_digest(source.root / MANIFEST))
        self.assertFalse((target.archive / "demo" / omit.name).exists())
        self.assertEqual(file_digest(target.archive / "demo" / keep.name / "dataset.sqlite3"),
                         file_digest(keep / "dataset.sqlite3"))
        self.assertIn("project:/resources/calibration.txt", (target.plans / "assets.json").read_text(encoding="utf-8"))
        relocated = self.root / "relocated"
        target.root.rename(relocated)
        project = load_project(relocated)
        restored = Recipe.load(project.plans / "assets.json")
        self.assertEqual(Path(restored.steps[0].args["calibration"]), project.resources / asset.name)
        self.assertEqual(Path(restored.variables[0].value), project.resources / asset.name)
        self.assertEqual(Path(restored.steps[0].args["dark_file"]), external)
        [stored] = RevisionLibrary(project.state / "revisions", project.root).load()
        self.assertEqual(stored.id, revision.id)
        self.assertEqual(stored.recipe.steps[0].args["calibration"], str(project.resources / asset.name))
        with self.assertRaisesRegex(ValueError, "вне дерева"):
            prepare_project(source.root / "nested", "Вложенный", source)
        with self.assertRaises(ValueError):
            prepare_project(self.root / "broken", "Недоступный", source, selection=CopySelection(runs=("demo/missing",)))
        self.assertFalse((self.root / "broken").exists())

    def test_studio_opens_default_plan_and_offers_personal_overrides(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        project = prepare_project(self.root / "ui", "Интерфейс", kind="electrical")
        project = update_project(project, project.title, ViewDefaults(120, True), project.default_plan)
        settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        settings.setValue("contrast", False)
        with patch("studio.app.QSettings", return_value=settings):
            window = Studio(demo=True, initial_scan=False, project=project, ui_language="ru")
        self.addCleanup(window.close)
        self.assertEqual(len(window.steps), 3)
        self.assertEqual(window.view_scale.percent, 120)
        self.assertFalse(window.contrast_action.isChecked())
        dialog = ProjectSettingsDialog(window, project, window.personal_view())
        self.assertIn("Личная настройка", dialog.resolved.text())
        dialog.personal_theme.setCurrentIndex(0)
        self.assertNotIn("Личная настройка", dialog.resolved.text())
        self.assertIn("Высокая контрастность", dialog.resolved.text())
        new = ProjectDialog(window, project, (), False)
        new.template.setCurrentIndex(new.template.findData("electrical"))
        self.assertIn("подходящий экземпляр не обнаружен", new.preview.text())
        app.processEvents()
