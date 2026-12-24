import json
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.experiment import Recipe, Step, run_recipe
from studio.flow import FlowBlock, Monitor, Retry, Threshold
from studio.simulator import Simulator


class FirstReadTimeout(Simulator):
    def __init__(self):
        super().__init__(delay_scale=0)
        self.started = False

    def execute(self, device, action, args, cancel, register_output=None):
        if not self.started:
            self.started = True
            raise TimeoutError("Нет ответа")
        yield from super().execute(device, action, args, cancel, register_output)


class FlowTests(unittest.TestCase):
    def test_branch_loop_monitor_retry_and_manual_confirmation(self):
        monitor = Monitor(Threshold("U", "<=", 0, "В"), 0.05, 0.5, 2)
        actions = (Step("owon", "measure", {"channel": 1}, monitor=monitor, retry=Retry(2, 0)),
                   Step("wait", "wait", {"seconds": 0}), Step("wait", "wait", {"seconds": 0}),
                   Step("wait", "wait", {"seconds": 0}), Step("wait", "operator", {"message": "Смените образец"}))
        steps = Step.copy_steps(actions)
        condition = FlowBlock(steps[1].id, steps[3].id, source=steps[0].id,
                              condition=Threshold("U", "==", 0, "В"), otherwise=steps[3].id)
        loop = FlowBlock(steps[1].id, steps[2].id, count=2)
        recipe = Recipe("Управление", 1, steps, flow=(loop, condition)).normalized()
        simulator = FirstReadTimeout()
        devices, _ = simulator.discover([])
        prompts = []

        def answer(message, cancel):
            prompts.append(message)
            return True

        with TemporaryDirectory() as work:
            status, detail, directory = run_recipe(recipe, devices, simulator, work, Event(), lambda *_: None,
                                                   ask_operator=answer)
            self.assertEqual(status, "completed", detail)
            self.assertEqual(Recipe.load(directory / "recipe.json"), recipe)
            journal = [json.loads(row) for row in (directory / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
            executed = [row for row in journal if row["event"] == "step"]
            self.assertEqual([row["step"] for row in executed], [1, 2, 3, 2, 3, 5])
            self.assertEqual(executed[3]["path"][-1]["iteration"], 2)
            self.assertIn("истина", [row.get("branch") for row in journal])
            self.assertEqual([row.get("attempt") for row in journal if row["event"] == "retry"], [1, 2])
            self.assertIn("accepted", [row.get("decision") for row in journal])
            self.assertEqual(prompts, ["Смените образец"])

    def test_rejects_retry_of_output_change_and_cancels_on_operator_refusal(self):
        with self.assertRaisesRegex(ValueError, "операций чтения"):
            Step("owon", "output_on", {"channel": 1}, retry=Retry(2)).normalized()
        simulator = Simulator(delay_scale=0)
        recipe = Recipe("Оператор", 1, (Step("wait", "operator", {"message": "Продолжить?"}),))
        with TemporaryDirectory() as work:
            state, _, _ = run_recipe(recipe, (), simulator, work, Event(), lambda *_: None,
                                     ask_operator=lambda *_: False)
        self.assertEqual(state, "cancelled")
