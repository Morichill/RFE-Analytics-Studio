import json
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.experiment import Recipe, Step, bind_recipe, run_recipe
from studio.power import ChannelRule, PowerLimits, stop_managed_outputs
from studio.samples import Sample
from studio.simulator import Simulator
from studio.stands import Stand


class PowerTests(unittest.TestCase):
    def test_limit_combines_sample_and_stand_and_checks_power(self):
        simulator = Simulator(delay_scale=0)
        devices, _ = simulator.discover([])
        stand = Stand("a", "Место A", power_limits=PowerLimits(volts=5, amps=1, watts=5))
        recipe = Recipe("Предел", 1, (Step("owon", "set", {"channel": 1, "volts": 4, "amps": 0.75}),),
                        sample=Sample("S-1", power_limits=PowerLimits(watts=2))).normalized()
        with self.assertRaisesRegex(ValueError, "3 Вт превышает предел 2 Вт"):
            bind_recipe(recipe, devices, stand)
        self.assertEqual(simulator.volts, [0, 0, 0])

    def test_initial_output_snapshot_blocks_changes(self):
        simulator = Simulator(delay_scale=0)
        simulator.output[1] = True
        devices, _ = simulator.discover([])
        stand = Stand("a", "Место A", power_start="off")
        recipe = Recipe("Предел", 1, (Step("owon", "set", {"channel": 1, "volts": 4, "amps": 0.75}),))
        with TemporaryDirectory() as work:
            status, detail, directory = run_recipe(recipe, devices, simulator, work, Event(), lambda *_: None, stand)
            journal = [json.loads(row) for row in (directory / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(journal[1]["channels"], [False, True, False])
        self.assertEqual(status, "failed")
        self.assertIn("CH2", detail)
        self.assertEqual(simulator.volts[0], 0)

    def test_change_requires_confirmed_load_and_archives_actual_device(self):
        simulator = Simulator(delay_scale=0)
        devices, _ = simulator.discover([])
        supply = next(device for device in devices if device.kind == "owon")
        rule = ChannelRule(supply.address, 1, "Нагрузка A", max_on_seconds=5)
        stand = Stand("a", "Место A", channel_rules=(rule,))
        recipe = Recipe("Разрешение", 1, (Step("owon", "output_on", {"channel": 1}),
                                         Step("owon", "output_off", {"channel": 1})))
        with TemporaryDirectory() as work:
            state, detail, directory = run_recipe(recipe, devices, simulator, work, Event(), lambda *_: None, stand,
                                                  ask_operator=lambda *_: True)
            self.assertEqual(state, "completed", detail)
            journal = [json.loads(row) for row in (directory / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
            approval = next(row for row in journal if row["event"] == "power_approval")
            self.assertEqual((approval["identity"], approval["load"], approval["approved"]),
                             (supply.identity, "Нагрузка A", True))
            state, detail, _ = run_recipe(recipe, devices, simulator, work, Event(), lambda *_: None, stand,
                                          ask_operator=lambda *_: False)
            self.assertEqual(state, "failed")
            self.assertIn("требует подтверждения", detail)
            self.assertFalse(any(simulator.output))

    def test_emergency_stop_reports_unconfirmed_channels(self):
        class LostLink(Simulator):
            def disable_output(self, device, channel):
                raise TimeoutError("USB недоступен")

        simulator = LostLink(delay_scale=0)
        supply = next(device for device in simulator.discover([])[0] if device.kind == "owon")
        self.assertEqual(stop_managed_outputs(simulator, [(supply, 2)]),
                         [(supply, 2, False, "USB недоступен")])
