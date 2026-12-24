from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.experiment import Recipe, Step, run_recipe
from studio.instruments import gw_action
from studio.simulator import Simulator


IDENTITY = "LCR-76100,REV E8.12,TESTGW0001,Good Will Instrument Co., Ltd."


class ReadingOnlyConnection:
    def __init__(self):
        self.frequency = "1000"
        self.level = "1 V"
        self.open = "on"
        self.reading = "102,1,IN,OK"
        self.commands = []

    def query(self, command):
        self.commands.append(command)
        return {"FUNC?": "R-X", "FREQ?": self.frequency, "LEV:VOLT?": self.level,
                "TRIG:SOUR?": "INT", "CORR:OPEN:STAT?": self.open, "CORR:SHOR:STAT?": "on",
                "FETC?": self.reading}[command]


class LoadCorrectionTests(unittest.TestCase):
    def test_reference_apply_and_hardware_guards(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "load.json"
            args = {"profile": "LCR-76100", "load_file": str(path), "load_fixture": "Fixture #1"}
            reference = args | {"correction": "load", "load_nominal": "100 0", "load_reference": "R-100",
                                "load_repeats": 3, "load_spread": 1.0}
            port = ReadingOnlyConnection()
            port.open = "off"
            with self.assertRaisesRegex(ValueError, "OPEN"):
                gw_action(port, "correction", reference, Event(), IDENTITY)
            self.assertFalse(path.exists())
            port.open = "on"
            capture = gw_action(port, "correction", reference, Event(), IDENTITY)
            self.assertEqual(capture.values["Итог"], "PASS")
            self.assertNotIn("CORR:LOAD", port.commands)
            port.reading = "204,2,IN,OK"
            result = gw_action(port, "load_measure", args, Event(), IDENTITY)
            self.assertAlmostEqual(result.values["R"], 200)
            self.assertAlmostEqual(result.values["X"], 0)
            self.assertEqual(result.values["R исходное"], 204)
            with self.assertRaises(FileNotFoundError):
                gw_action(port, "load_measure", args | {"load_file": str(path.with_name("missing.json"))},
                          Event(), IDENTITY)
            port.reading = "204,2,OUT,AUX-OK,NG"
            with self.assertRaisesRegex(ValueError, "NG"):
                gw_action(port, "load_measure", args, Event(), IDENTITY)
            port.frequency = "1250"
            with self.assertRaisesRegex(ValueError, "Частота"):
                gw_action(port, "load_measure", args, Event(), IDENTITY)

    def test_full_simulated_recipe_writes_load_provenance(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            args = {"load_file": str(root / "load.json"), "load_fixture": "Demo fixture"}
            steps = (Step("gw", "configure", {"pair": "R-X"}),
                     Step("gw", "correction", args | {"correction": "load", "load_nominal": "100 0",
                                                     "load_reference": "Demo standard"}),
                     Step("gw", "load_measure", args))
            sim = Simulator(delay_scale=0)
            devices, _ = sim.discover([])
            state, detail, output = run_recipe(Recipe("LOAD", 1, steps), devices, sim, root,
                                               Event(), lambda *_: None)
            self.assertEqual((state, detail), ("completed", ""))
            self.assertIn("one-point-complex-ratio", (output / "journal.jsonl").read_text(encoding="utf-8"))
