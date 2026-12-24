from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from studio.exchange_replay import ExchangeRecorder, Replay
from studio.experiment import Recipe, Step, run_recipe
from studio.flow import Retry
from studio.model import Cancelled
from studio.run_repeat import check_simulation_repeat
from studio.simulation_tools import Fault
from studio.simulator import Simulator


class ExchangeReplayTests(unittest.TestCase):
    def test_legacy_recording_mismatch_preserves_frame_and_restart_restores_original(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "old.json"
            path.write_text(json.dumps({"schema": 1, "frames": [
                {"kind": "rigol", "action": "measure", "args": {"channel": 1}, "seconds": 0.4,
                 "result": {"values": {"Vpp": 0.75}, "units": {"Vpp": "В"}}}
            ]}), encoding="utf-8")
            replay = Replay(path, speed=2)
            backend = Simulator(0, replay=replay)
            scope = next(device for device in backend.discover(())[0] if device.kind == "rigol")
            with self.assertRaises(ValueError) as failed:
                list(backend.execute(scope, "measure", {"channel": 2}, Event()))
            self.assertEqual(failed.exception.simulation_event["expected"]["args"], {"channel": 1})
            self.assertEqual(failed.exception.simulation_event["code"], "replay_mismatch")
            self.assertEqual(replay.index, 0)
            with patch("studio.exchange_replay.pause") as wait:
                [result] = list(backend.execute(scope, "measure", {"channel": 1}, Event()))
            self.assertEqual([call.args[-1] for call in wait.call_args_list if len(call.args) == 2], [0.2, 0])
            self.assertEqual(result.values["Vpp"], 0.75)
            self.assertEqual(result.values["Запись обмена SHA256"], sha256(path.read_bytes()).hexdigest())
            result.values["Vpp"] = 100
            with self.assertRaises(ValueError) as ended:
                list(backend.execute(scope, "measure", {"channel": 1}, Event()))
            self.assertEqual(ended.exception.simulation_event["code"], "end_of_recording")
            replay.rewind()
            [original] = list(backend.execute(scope, "measure", {"channel": 1}, Event()))
            self.assertEqual(original.values["Vpp"], 0.75)

    def test_cancellation_and_invalid_axis_do_not_consume_a_frame(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "data.json"
            frame = {"kind": "rigol", "action": "measure", "args": {"channel": 1},
                     "responses": [{"seconds": 1, "result": {"x": [0], "y": []}}]}
            path.write_text(json.dumps({"schema": 2, "frames": [frame]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Кадр 1"):
                Replay(path)
            frame["responses"][0]["result"]["y"] = [7]
            path.write_text(json.dumps({"schema": 2, "frames": [frame]}), encoding="utf-8")
            replay = Replay(path)
            backend = Simulator(0, replay=replay)
            scope = next(device for device in backend.discover(())[0] if device.kind == "rigol")

            def cancel_during_wait(event, delay=0):
                if delay:
                    raise Cancelled("test")

            with patch("studio.exchange_replay.pause", side_effect=cancel_during_wait):
                with self.assertRaises(Cancelled):
                    list(backend.execute(scope, "measure", {"channel": 1}, Event()))
            self.assertEqual(replay.index, 0)
            replay.speed = 0
            self.assertEqual(list(backend.execute(scope, "measure", {"channel": 1}, Event()))[0].y, [7])

    def test_archive_with_legacy_replay_snapshot_accepts_same_file_at_from_recorded_speed(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "journal.jsonl"
            original = {"model": "model", "profile": {}, "fault": None, "replay": {"source": "digest", "index": 2}}
            path.write_text(json.dumps({"event": "start", "simulation": original}) + "\n", encoding="utf-8")
            recipe = SimpleNamespace(repeat_of=work)
            replay = {**original["replay"], "schema": 1, "speed": 1, "frames": 5}
            check_simulation_repeat(recipe, {**original, "replay": replay})
            for value in ({"speed": 2}, {"source": "different"}, {"index": 1}):
                with self.assertRaises(ValueError):
                    check_simulation_repeat(recipe, {**original, "replay": {**replay, **value}})

    def test_record_and_replay_retries_and_multiple_responses(self):
        recipe = Recipe("Exchange", 1, (
            Step("gw", "measure", {}, retry=Retry(2, 0, "io")),
            Step("rigol", "memory", {"channel": 2, "point_count": 130, "block_points": 50}),
        ))
        with TemporaryDirectory() as work:
            root = Path(work)
            original = Simulator(0, fault=Fault("gw", 1, "timeout"))
            devices, _ = original.discover(())
            path = root / "exchange.json"
            recorder = ExchangeRecorder(original, path)
            status, _, _ = run_recipe(recipe, devices, recorder, root, Event(), lambda *_: None)
            self.assertEqual((status, recorder.problem), ("completed", ""))
            self.assertEqual(recorder.save(), path)
            with self.assertRaises(FileExistsError):
                recorder.save()
            frames = json.loads(path.read_text(encoding="utf-8"))["frames"]
            self.assertEqual(frames[0]["error"]["mode"], "timeout")
            self.assertEqual([len(item["result"]["x"]) for item in frames[2]["responses"]], [50, 50, 30])
            replay = Replay(path, speed=0)
            status, _, run = run_recipe(recipe, devices, Simulator(0, replay=replay), root, Event(), lambda *_: None)
            self.assertEqual(status, "completed")
            rows = [json.loads(row) for row in (run / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertIn("recorded_error", [row.get("code") for row in rows if row["event"] == "simulation_issue"])
            self.assertEqual(rows[-1]["replay"]["index"], 3)
            self.assertIn("Запись обмена", (run / "results.csv").read_text(encoding="utf-8-sig"))
