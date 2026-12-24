import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.adapters import AdapterRegistry, operate
from studio.commissioning import migration_trial
from studio.experiment import Recipe, Step, run_recipe
from studio.lifecycle import BackupPlan, Retention, create_backup, locate_recording, move_recording, restore_backup, set_retention
from studio.methods import build_method
from studio.performance import read_recording_parts
from studio.projects import load_project, prepare_project
from studio.recording import RecordingPlan, run_recording
from studio.reports import ReportOptions, build_report, save_revision
from studio.simulator import Simulator
from studio.stands import Stand


ROOT = Path(__file__).resolve().parents[1]


class ProjectWorkflows(unittest.TestCase):
    def test_completed_run_report_and_restore(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            source = prepare_project(root / "Исходный", "Исходный")
            copy = prepare_project(root / "Копия", "Копия", source)
            self.assertEqual(copy, load_project(copy.root))
            sim = Simulator(0)
            devices, _ = sim.discover([])
            args = {"channel": 1}
            status, _, run = run_recipe(Recipe("Напряжение", 1, (Step("owon", "measure", args),)),
                                        devices, sim, source.archive, Event(), lambda *_: None)
            self.assertEqual(status, "completed")
            report = build_report(run, ReportOptions(), "Оператор", "Проверка")
            self.assertEqual({row["name"] for row in report["machine"]["metrics"]}, {"Канал", "U", "I", "U зад.", "I зад."})
            saved = save_revision(run, report, ())
            self.assertEqual(json.loads(saved.read_text(encoding="utf-8"))["version"], 1)
            with self.assertRaisesRegex(ValueError, "новая редакция"):
                save_revision(run, report, ())
            backup = create_backup(source.archive, BackupPlan(root / "Резерв"))
            self.assertEqual(restore_backup(backup, copy.archive)[0]["status"], "restored")
            self.assertEqual(restore_backup(backup, copy.archive)[0]["status"], "already_restored")
            self.assertEqual(migration_trial(copy.root, (), [copy.archive / run.name])["blocked"], 0)

    def test_rotated_recording_and_retention(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            data, cold = root / "runs", root / "cold"
            cold.mkdir()
            sim = Simulator(0)
            devices, _ = sim.discover([])
            plan = RecordingPlan(interval_s=0.05, count=5, rotate_mib=0.001)
            recipe = Recipe("Запись", 1, (Step("owon", "measure", {"channel": 1}),))
            state, _, location = run_recording(recipe, plan, devices, sim, data, Event(), lambda *_: None,
                                              Stand("test", "Стенд"))
            self.assertEqual(state, "completed")
            result = read_recording_parts(location)
            self.assertGreater(len(result["parts"]), 1)
            self.assertEqual(result["records"], 5)
            self.assertEqual(set_retention(location, Retention("2020-01-01", "Сохранить")), "overdue_protected")
            with self.assertRaisesRegex(ValueError, "удержание"):
                move_recording(location, cold, 0, "2099-12-31")
            set_retention(location, Retention("2099-12-31", "Тест завершён", False))
            destination = move_recording(location, cold, 0, "2099-12-31")
            self.assertEqual(locate_recording(location), destination)
            self.assertEqual(read_recording_parts(destination)["records"], 5)

    def test_external_adapter_and_transient_method(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            registry = AdapterRegistry(root / "adapters.json")
            adapter = registry.register(ROOT / "examples/sdk/virtual.json")
            result = operate(adapter, "acquire", {"zero": "1.25"})
            self.assertEqual(result["reading"]["Температура, °C"], 24.75)
            base = Recipe("База", 1, (Step("wait", "wait", {"seconds": 0}),))
            recipe = build_method("supply_transient", base, {"channel": 1, "current": 0.02, "volts": [1.0],
                                                             "scope_channel": 1, "trigger_v": 0.5})
            sim = Simulator(0)
            devices, _ = sim.discover([])
            status, reason, run = run_recipe(recipe, devices, sim, root, Event(), lambda *_: None)
            self.assertEqual((status, reason), ("completed", ""))
            self.assertFalse(any(sim.output))
            self.assertGreater((run / "traces.bin").stat().st_size, 0)
