import json
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from studio.experiment import Recipe, Step, run_recipe
from studio.recovery import Checkpoint, DiskGuard
from studio.services import ServiceMonitor, ServiceSettings
from studio.simulator import Simulator
from studio.spectrum import SpectrumBridge
from studio.telemetry import Telemetry, TelemetrySettings


class RecoveryTests(unittest.TestCase):
    def test_completed_step_is_saved_and_resume_writes_to_new_directory(self):
        steps = (Step("wait", "wait", {"seconds": 0}), Step("wait", "wait", {"seconds": 0}))
        recipe = Recipe("Возобновление", 1, steps)
        stop = Event()

        def stop_after_first(event, detail):
            if event == "step_done" and detail[1] == 1:
                stop.set()

        with TemporaryDirectory() as work:
            simulator = Simulator(delay_scale=0)
            state, _, source = run_recipe(recipe, (), simulator, work, stop, stop_after_first)
            self.assertEqual(state, "cancelled")
            checkpoint = Checkpoint.load(source)
            self.assertEqual((checkpoint.cycle, checkpoint.step, checkpoint.args), (1, 1, {"seconds": 0.0}))
            before = (source / "journal.jsonl").read_bytes()
            state, detail, target = run_recipe(recipe, (), simulator, work, Event(), lambda *_: None,
                                               resume=(checkpoint, source))
            self.assertEqual(state, "completed", detail)
            self.assertNotEqual(source, target)
            self.assertEqual((source / "journal.jsonl").read_bytes(), before)
            entries = [json.loads(row) for row in (target / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(entries[0]["resumed_from"]["step"], 2)
            self.assertEqual([row["step"] for row in entries if row["event"] == "step"], [2])
            (source / "checkpoint.json").write_text("broken", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "повреждена"):
                Checkpoint.load(source)

    def test_disk_reserve_limits_remaining_space(self):
        with TemporaryDirectory() as work:
            guard = DiskGuard(Path(work) / "new", 1)
            with patch.object(guard, "free_bytes", return_value=1024 * 1024 + 39):
                with self.assertRaisesRegex(OSError, "Недостаточно места"):
                    guard.check(Path(work), projected=40)

    def test_telemetry_drop_does_not_change_other_events(self):
        buffer = Telemetry(TelemetrySettings(16, 20))
        for value in range(20):
            buffer.put("step", value)
        self.assertEqual(buffer.take(2), (("step", 4), ("step", 5)))
        self.assertEqual(buffer.dropped, 4)
        self.assertEqual(buffer.delivered, 2)

    def test_camera_service_timeout_kills_bridge_and_reports_stack(self):
        bridge = SpectrumBridge()
        bridge.process = Mock()
        bridge.process.poll.return_value = None
        process = bridge.process
        bridge.lines = Queue()
        monitor = ServiceMonitor(ServiceSettings())
        with monitor.activated(), self.assertRaises(TimeoutError):
            bridge.call("capture", timeout=0.01, device="test")
        self.assertIsNone(bridge.process)
        process.kill.assert_called_once()
        (diagnostic,) = monitor.drain()
        self.assertEqual(diagnostic["resource"], "CCD::test")
        self.assertEqual(diagnostic["operation"], "capture")
        self.assertTrue(diagnostic["stack"])
