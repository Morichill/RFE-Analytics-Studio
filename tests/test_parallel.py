import json
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from datetime import datetime, timezone, timedelta
import unittest
from unittest.mock import patch

from studio.experiment import Recipe, Step, bind_recipe, run_recipe
from studio.parallel import ParallelGroup
from studio.simulator import Simulator
from studio.stands import Role, Stand
from studio.synchronization import RunClock, SyncSettings, associate
from studio.trigger_routes import TriggerPort, TriggerRoute


class ParallelTests(unittest.TestCase):
    def test_reads_overlap_and_timeline_records_actual_order(self):
        class Rendezvous(Simulator):
            def __init__(self):
                super().__init__(delay_scale=0)
                self.barrier = Barrier(2, timeout=1)

            def execute(self, device, action, args, cancel, register_output=None):
                self.barrier.wait()
                yield from super().execute(device, action, args, cancel, register_output)

        steps = Step.copy_steps((Step("owon", "measure", {"channel": 1}),
                                 Step("rigol", "measure", {"channel": 2})))
        recipe = Recipe("Параллель", 1, steps, parallel=(ParallelGroup(tuple(step.id for step in steps), staged=True),)).normalized()
        simulator = Rendezvous()
        devices, _ = simulator.discover([])
        with TemporaryDirectory() as work:
            status, detail, directory = run_recipe(recipe, devices, simulator, work, Event(), lambda *_: None)
            self.assertEqual(status, "completed", detail)
            self.assertEqual(Recipe.load(directory / "recipe.json"), recipe)
            rows = [json.loads(row) for row in (directory / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
            group = next(row for row in rows if row["event"] == "parallel_group")
            intervals = [row for row in rows if row["event"] == "step_interval"]
            phases = [row["phase"] for row in rows if row["event"] == "phase"]
            self.assertEqual(phases, ["arm", "arm", "trigger", "fetch", "fetch"])
            results = [row for row in rows if row["event"] == "result"]
            self.assertTrue(all(result["read_at"] and result["captured_at"] is None for result in results))
            self.assertEqual(set(group["start_order"]), {1, 2})
            self.assertLess(max(item["start_s"] for item in intervals), min(item["end_s"] for item in intervals))

    def test_same_resource_is_rejected_before_hardware(self):
        steps = Step.copy_steps((Step("rigol", "measure", {"channel": 1}),
                                 Step("rigol", "measure", {"channel": 2})))
        recipe = Recipe("Проверка", 1, steps, parallel=(ParallelGroup(tuple(step.id for step in steps)),)).normalized()
        with self.assertRaisesRegex(ValueError, "один ресурс"):
            bind_recipe(recipe, Simulator(delay_scale=0).discover([])[0])

    def test_records_unmatched_reads_and_validates_trigger_levels(self):
        readings, unmatched = associate((1, 2), {1: (1.0, 3.0), 2: (1.01, 1.02, 6.0)},
                                        SyncSettings(match="time", window_ms=50))
        self.assertEqual(readings[0]["readings"][1]["measurement"], 1)
        self.assertEqual(readings[1]["missing_steps"], [2])
        self.assertEqual([item["measurement"] for item in unmatched], [2, 3])
        roles = (Role("s", "rigol", ""), Role("c", "s100", ""))
        ports = (TriggerPort("role:s", "Trigger Out", "out", "TTL", 0, 5),
                 TriggerPort("role:c", "Sync In", "in", "TTL", -0.5, 3.3))
        with self.assertRaisesRegex(ValueError, "допустимое окно"):
            Stand("a", "Триггер", roles=roles, trigger_ports=ports,
                  triggers=(TriggerRoute("role:s:Trigger Out", "role:c:Sync In", "rising"),)).normalized()

    def test_detects_system_clock_jump(self):
        anchor = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with patch.object(RunClock, "utc_now", side_effect=(anchor, anchor + timedelta(seconds=5))):
            clock = RunClock(SyncSettings())
            _, stamp = clock.mark()
        self.assertEqual(stamp[:19], "2026-01-01T00:00:00")
        self.assertGreater(clock.drain()[0]["current_ms"], 4000)
