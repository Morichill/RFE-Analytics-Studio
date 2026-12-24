import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.experiment import Recipe, Step, run_recipe
from studio.flow import Retry
from studio.model import Cancelled
from studio.simulation_tools import Fault
from studio.simulator import Simulator


class SimulationFaultTests(unittest.TestCase):
    def test_selected_operation_and_consecutive_faults(self):
        simulator = Simulator(0, fault=Fault("gw", 2, "overload", action="measure", times=2))
        gw = next(device for device in simulator.discover(())[0] if device.kind == "gw")
        for action in ("profile", "measure", "profile"):
            self.assertTrue(list(simulator.execute(gw, action, {"profile": "LCR-76100"}, Event())))
        for index in (2, 3):
            with self.assertRaisesRegex(RuntimeError, "перегрузка") as failed:
                list(simulator.execute(gw, "measure", {}, Event()))
            self.assertEqual(failed.exception.simulation_event["occurrence"], index)
        self.assertIn("Параметр 1", next(simulator.execute(gw, "measure", {}, Event())).values)
        cancel = Event()
        cancel.set()
        with self.assertRaises(Cancelled):
            list(simulator.execute(gw, "measure", {}, cancel))
        self.assertEqual(simulator.fault_calls, 4)

    def test_connection_loss_is_logged_even_when_retry_recovers(self):
        simulator = Simulator(0, fault=Fault("gw", 1, "disconnect"))
        device = next(device for device in simulator.discover(())[0] if device.kind == "gw")
        recipe = Recipe("Recover", 1, (Step("gw", "measure", {}, retry=Retry(2, 0, "io")),))
        with TemporaryDirectory() as work:
            status, _, location = run_recipe(recipe, [device], simulator, work, Event(), lambda *_: None)
            self.assertEqual(status, "completed")
            events = [json.loads(row) for row in (location / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
            [issue] = [row for row in events if row["event"] == "simulation_issue"]
            self.assertEqual((issue["cycle"], issue["step"], issue["mode"], issue["source"]),
                             (1, 1, "disconnect", "fault"))
            self.assertTrue(any(row["event"] == "retry" and row.get("status") == "ok" for row in events))

    def test_fault_profile_rejects_bad_schema_and_unsupported_operation(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "fault.json"
            path.write_text('{"schema":1,"kind":"gw","after":2,"mode":"timeout","action":"measure","times":3}',
                            encoding="utf-8")
            self.assertEqual(Fault.load(path), Fault("gw", 2, "timeout", action="measure", times=3))
        for invalid in (Fault("gw", 1, "timeout", True), Fault("gw", 1, "timeout", action="memory"),
                        Fault("gw", 1, "timeout", times=0)):
            with self.assertRaises(ValueError):
                invalid.normalized()
