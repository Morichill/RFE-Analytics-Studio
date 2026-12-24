import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.experiment import Recipe, Step, run_recipe
from studio.load_estimate import estimate_load
from studio.run_queue import RunControl, RunQueue
from studio.simulator import Simulator
from studio.stands import Stand


class QueueTests(unittest.TestCase):
    def test_persistent_fifo_claim_snapshot_and_cancel_pending(self):
        recipe = Recipe("Первый", 1, (Step("wait", "wait", {"seconds": 0}),))
        stand = Stand("a", "Первый стенд")
        with TemporaryDirectory() as work:
            path = Path(work) / "queue.sqlite3"
            queue = RunQueue(path)
            first = queue.add(recipe, stand, True, work)
            second = queue.add(recipe, stand, True, work)
            third = queue.add(recipe, stand, True, work)
            queue.move(second, -1)
            reopened = RunQueue(path)
            queued = reopened.jobs()
            self.assertEqual([job.id for job in queued], [second, first, third])
            self.assertEqual(reopened.load(queued[0]), (recipe.normalized(), stand))
            self.assertTrue(reopened.claim(second))
            self.assertFalse(queue.claim(first))
            self.assertEqual(queue.cancel_pending("Остановка очереди"), 2)
            queue.finish(second, "completed", result=work)
            statuses = {job.id: (job.state, job.reason) for job in reopened.jobs()}
            self.assertEqual(statuses[first], ("cancelled", "Остановка очереди"))
            self.assertEqual(statuses[second], ("completed", ""))

    def test_pause_between_actions_and_persisted_intervals(self):
        recipe = Recipe("Пауза", 1, (Step("wait", "wait", {"seconds": 0.05}),
                                    Step("wait", "wait", {"seconds": 0.01})))
        control = RunControl()

        def events(event, detail):
            if event == "step" and detail[1] == 1:
                control.paused.set()
            if event == "pause":
                control.paused.clear()

        with TemporaryDirectory() as work:
            state, detail, directory = run_recipe(recipe, (), Simulator(delay_scale=0), work, Event(), events,
                                                  control=control)
            self.assertEqual(state, "completed", detail)
            journal = [json.loads(row) for row in (directory / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([row["event"] for row in journal],
                             ["start", "step", "step_interval", "pause", "resume", "step", "step_interval", "finish"])
            self.assertGreaterEqual(journal[2]["end_s"], journal[2]["start_s"])
        self.assertAlmostEqual(estimate_load(recipe).programmed_seconds, 0.06)
