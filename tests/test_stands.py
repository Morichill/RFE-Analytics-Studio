import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.experiment import Recipe, Step, bind_recipe, run_recipe
from studio.model import Device
from studio.samples import Sample, SampleLibrary
from studio.simulator import Simulator
from studio.stands import Role, Route, Stand, StandStore


class BenchTests(unittest.TestCase):
    def test_switch_persists_connections_and_roles(self):
        stand = Stand("a", "Первый", ("COM3@115200",), "@py",
                      (Role("импеданс", "gw", "usb:gw:2184:testgwusb", "76100"),))
        other = Stand("b", "Второй", ("tcp://scope:5025",))
        with TemporaryDirectory() as work:
            store = StandStore(Path(work) / "stands.json")
            store.save((stand, other), "b")
            self.assertEqual(store.load(stand), ((stand.normalized(), other.normalized()), "b"))
        moved = Device("gw", "COM11", "LCR-76100,REV E8.12", "serial", stable_id="usb:gw:2184:testgwusb")
        recipe = Recipe("Проход", 1, (Step("gw", "measure", {}, "role:импеданс"),)).normalized()
        self.assertEqual(bind_recipe(recipe, [moved], stand), [moved])
        with self.assertRaisesRegex(ValueError, "роль отсутствует"):
            bind_recipe(recipe, [moved], other)

    def test_double_claim_and_missing_route_are_preflight_errors(self):
        first = Role("A", "rigol", "")
        second = Role("B", "rigol", "")
        stand = Stand("a", "Стенд", roles=(first, second),
                      routes=(Route("A:CH1", "B:CH2"),)).normalized()
        scope = Device("rigol", "DEMO::RIGOL", "DS1202Z-E", "demo")
        recipe = Recipe("A", 1, (Step("rigol", "measure", {}, "role:a"),)).normalized()
        with self.assertRaisesRegex(ValueError, "Один экземпляр назначен ролям"):
            bind_recipe(recipe, [scope], stand)
        with self.assertRaisesRegex(ValueError, "закольцован"):
            Stand("a", "Проба", roles=(first,), routes=(Route("A:CH1", "A:CH1"),)).normalized()

    def test_run_preserves_sample_snapshot_and_stand(self):
        sample = Sample("F-7", "Фольга", "Плоский образец", 25, 0.1)
        backend = Simulator(delay_scale=0)
        devices, _ = backend.discover([])
        stand = Stand("a", "Оптика", roles=(Role("свет", "s100", "DEMO::S100"),),
                      routes=(Route("свет:вход", "образец:оптика", "оптический"),)).normalized()
        recipe = Recipe("Спектр", 1, (Step("s100", "capture", {}, "role:свет"),), sample=sample).normalized()
        with TemporaryDirectory() as work:
            library = SampleLibrary(Path(work) / "library.json")
            library.save((sample,))
            self.assertEqual(library.load(), (sample.normalized(),))
            state, _, result = run_recipe(recipe, devices, backend, work, Event(), lambda *_: None, stand)
            self.assertEqual(state, "completed")
            self.assertEqual(Recipe.load(result / "recipe.json").sample, sample)
            start = json.loads((result / "journal.jsonl").read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(start["stand"]["name"], "Оптика")
            self.assertEqual(start["metadata"]["sample"], "F-7")
            self.assertAlmostEqual(start["sample"]["thickness_over_area_m_inv"], 4.0)
