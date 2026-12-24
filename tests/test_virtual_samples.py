import json
from math import hypot, pi, tau
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.experiment import Recipe, Step, run_recipe
from studio.simulation_tools import MODEL_ID, PROFILES, VirtualSample
from studio.simulator import Simulator


class VirtualSampleTests(unittest.TestCase):
    def test_explicit_units_and_round_trip(self):
        data = {"name": "RC test", "capacitance_f": "47 нФ", "series_ohm": "0,18 кОм",
                "load_ohm": "1 kΩ", "spectrum_scale": "80 %", "signal_hz": "1 kHz",
                "signal_peak_v": "750 mV", "spectrum_peaks": [["540 nm", "8 nm", 4000]]}
        profile = VirtualSample.from_values(data)
        self.assertAlmostEqual(profile.capacitance_f, 47e-9)
        self.assertEqual((profile.series_ohm, profile.load_ohm, profile.signal_hz, profile.signal_peak_v),
                         (180, 1000, 1000, 0.75))
        self.assertAlmostEqual(profile.spectrum_peaks[0][0], 540)
        for value in ("47 В", "not a value", False, 0):
            with self.assertRaisesRegex(ValueError, "Ёмкость"):
                VirtualSample.from_values({**data, "capacitance_f": value})
        with TemporaryDirectory() as work:
            path = Path(work) / "sample.json"
            profile.save(path)
            self.assertEqual(VirtualSample.load(path), profile)

    def test_impedance_scope_supply_and_optical_profile(self):
        profile = PROFILES["RC 100 нФ"]
        sim = Simulator(0, profile)
        devices = {device.kind: device for device in sim.discover(())[0]}
        cancel = Event()

        def read(kind, action, **args):
            step = Step(kind, action, args).normalized()
            return next(sim.execute(devices[kind], action, step.args, cancel))

        frequency = 2500
        read("gw", "configure", frequency=frequency, pair="R-X")
        gw = read("gw", "measure")
        e7 = read("e7", "measure", frequency=frequency, pair="R–X", circuit="S")
        self.assertAlmostEqual(gw.values["R"], e7.values["Rs"], places=10)
        self.assertAlmostEqual(gw.values["X"], e7.values["Xs"], places=10)
        self.assertAlmostEqual(gw.values["X"], -1 / (tau * frequency * profile.capacitance_f))
        self.assertEqual(gw.values["Модель симуляции"], MODEL_ID)
        for pair in ("Cs-Rs", "Cp-Rp", "Ls-Q", "Lp-Rp", "Z-Thr", "Z-Thd", "Z-D", "Z-Q"):
            read("gw", "configure", frequency=frequency, pair=pair)
            self.assertIsNotNone(read("gw", "typed").values["Параметр 2"])

        scope = read("rigol", "measure", channel=2)
        attenuation = 1 / hypot(1, tau * profile.signal_hz * profile.time_constant)
        self.assertAlmostEqual(scope.values["Vpp"], 2 * profile.signal_peak_v * attenuation)
        self.assertEqual(scope.values["f"], profile.signal_hz)
        read("owon", "set", channel=1, volts=10, amps=0.001)
        supply = read("owon", "output_on", channel=1)
        trace = read("rigol", "capture", channel=1)
        self.assertAlmostEqual(supply.values["U"], 2.2)
        self.assertAlmostEqual(supply.values["I"], 0.001)
        self.assertEqual(trace.x[600], 0)
        self.assertAlmostEqual(trace.y[600], supply.values["U"])
        frame = read("s100", "capture", x_axis="нм")
        peak = frame.x[frame.y.index(max(frame.y))]
        self.assertLess(abs(peak - 560), 2)

    def test_run_has_reproducible_profile_in_archive(self):
        profile = PROFILES["RC 10 нФ"]
        sim = Simulator(0, profile)
        devices, _ = sim.discover(())
        recipe = Recipe("Virtual sample test", 1,
                        tuple(Step(kind, "measure", {}) for kind in ("gw", "owon", "rigol")))
        with TemporaryDirectory() as work:
            status, detail, location = run_recipe(recipe, devices, sim, work, Event(), lambda *_: None)
            self.assertEqual(status, "completed", detail)
            rows = [json.loads(row) for row in (location / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows[0]["simulation"], sim.repeat_context())
            output = (location / "results.csv").read_text(encoding="utf-8-sig")
            self.assertIn(MODEL_ID, output)
            self.assertIn(profile.name, output)
