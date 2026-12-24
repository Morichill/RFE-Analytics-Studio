import csv
from pathlib import Path
import socketserver
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

import numpy as np

from studio.experiment import Recipe, Step, run_recipe
from studio.instruments import Instruments, identify_scpi, scpi_action
from studio.lab_math import LabFunction, compute
from studio.model import ACTIONS, Device
from studio.scpi_profiles import DEMO_IDENTITIES, scpi_profile
from studio.simulator import Simulator


class BenchScpiTests(unittest.TestCase):
    def test_profile_dialects_and_units(self):
        examples = (
            ("Agilent Technologies,34401A,123,1.0", "dmm", {"mode": "VDC"},
             {"MEAS:VOLT:DC?": "2.5e-2"}, "U", 0.025, "В"),
            ("SIGLENT,SDS1104X-E,123,1.0", "scope", {"channel": 4},
             {"C4:PAVA? PKPK": "C4:PAVA PKPK,2.4V", "C4:PAVA? FREQ": "C4:PAVA FREQ,1000Hz"}, "f", 1000, "Гц"),
            ("Keysight Technologies,E36312A,123,1.0", "supply", {"channel": 2},
             {"MEAS:VOLT? CH2": "3.2", "MEAS:CURR? CH2": "0.5", "OUTP? (@2)": "1"}, "P", 1.6, "Вт"),
            ("RIGOL TECHNOLOGIES,DP832,123,1.0", "supply", {"channel": 2},
             {"MEAS:VOLT? CH2": "3.2", "MEAS:CURR? CH2": "0.5", "OUTP? CH2": "ON"}, "P", 1.6, "Вт"),
            ("SIGLENT,SDG1032X,123,1.0", "generator", {"channel": 2},
             {"C2:BSWV?": "C2:BSWV WVTP,SINE,FRQ,500HZ,AMP,2V,OFST,0V", "C2:OUTP?": "C2:OUTP OFF,LOAD,HZ"},
             "Амплитуда", 2, "Вpp"),
            ("RIGOL,DS1054Z,123,1.0", "scope", {"channel": 3},
             {":MEAS:ITEM? VPP,CHAN3": "2.0", ":MEAS:ITEM? FREQ,CHAN3": "9.9e37"}, "f", None, "Гц"),
        )
        for identity, kind, options, replies, key, value, unit in examples:
            with self.subTest(identity=identity):
                self.assertEqual(identify_scpi(identity), kind)
                device = Device(kind, "TCPIP", identity, "visa")
                result = scpi_action(type("Connection", (), {"query": staticmethod(replies.__getitem__), "write": None}),
                                     device, "measure", ACTIONS[kind]["measure"].parse(options))
                self.assertEqual(result.values[key], value)
                self.assertEqual(result.units[key], unit)
        self.assertEqual(identify_scpi("RIGOL,DS1202Z-E,123,1.0"), "rigol")
        self.assertEqual(scpi_profile("Keysight,33509B,123,1.0").channels, 1)
        self.assertEqual(scpi_profile("Keysight,33512B,123,1.0").channels, 2)
        self.assertIsNone(identify_scpi("OK"))
        with self.assertRaises(ValueError):
            Step("scpi", "query", {"request": "*RST;*IDN?"}).normalized()

    def test_generator_configuration_checks_output_and_reads_back(self):
        device = Device("generator", "LAN", "SIGLENT,SDG1032X,123,1.0", "visa")

        class Connection:
            active = True
            commands = []

            def query(self, command):
                if command == "C1:OUTP?":
                    return "C1:OUTP ON" if self.active else "C1:OUTP OFF"
                if command == "C1:BSWV?":
                    return "C1:BSWV WVTP,SQUARE,FRQ,500HZ,AMP,2V,OFST,0V"
                raise AssertionError(command)

            def write(self, command):
                self.commands.append(command)

        connection = Connection()
        args = ACTIONS["generator"]["configure"].parse({"waveform": "square", "frequency": 500, "vpp": 2})
        with self.assertRaisesRegex(ValueError, "Выключите выход"):
            scpi_action(connection, device, "configure", args)
        self.assertEqual(connection.commands, [])
        connection.active = False
        result = scpi_action(connection, device, "configure", args)
        self.assertEqual(result.values["Амплитуда"], 2)
        self.assertEqual(connection.commands, ["C1:BSWV WVTP,SQUARE", "C1:BSWV FRQ,500", "C1:BSWV AMP,2", "C1:BSWV OFST,0"])

    def test_local_socket_discovery_identity_and_read(self):
        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                for line in self.rfile:
                    command = line.strip()
                    self.wfile.write({b"*IDN?": DEMO_IDENTITIES["dmm"].encode("ascii"),
                                      b"MEAS:VOLT:DC?": b"3.125"}[command] + b"\n")

        with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler) as server:
            server.daemon_threads = True
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            backend = Instruments("@py")
            try:
                manager = backend.manager()
                with patch.object(manager, "list_resources", return_value=()), patch.object(
                    backend, "discover_spectrum", return_value=[]
                ), patch("studio.instruments.list_ports.comports", return_value=[]):
                    devices, notes = backend.discover([f"tcp://127.0.0.1:{server.server_address[1]}"])
                self.assertEqual(len(devices), 1, notes)
                device = devices[0]
                self.assertEqual(device.kind, "dmm")
                [reading] = backend.execute(device, "measure", {"mode": "VDC"}, Event())
                self.assertEqual(reading.values["U"], 3.125)
            finally:
                backend.close()
                server.shutdown()
                thread.join()

    def test_mixed_recipe_archives_all_instrument_families(self):
        with TemporaryDirectory() as work:
            sim = Simulator(0)
            devices, _ = sim.discover([])
            plan = Recipe("SCPI", 1, (Step("dmm", "measure", {"mode": "VAC"}),
                                     Step("scope", "capture", {"channel": 3}),
                                     Step("supply", "measure", {}),
                                     Step("generator", "configure", {"waveform": "square", "frequency": 160}),
                                     Step("generator", "measure", {}),
                                     Step("scpi", "query", {"request": "*IDN?"}),
                                     Step("gw", "measure", {})))
            state, detail, run = run_recipe(plan, devices, sim, Path(work), Event(), lambda *_: None)
            self.assertEqual(state, "completed", detail)
            with (run / "results.csv").open(newline="", encoding="utf-8-sig") as file:
                rows = list(csv.reader(file, delimiter=";"))[1:]
            self.assertEqual({row[4] for row in rows}, {f"DEMO::{step.kind.upper()}" for step in plan.steps})


class VectorFunctionTests(unittest.TestCase):
    def test_named_function_and_welch_integral(self):
        x = np.arange(1024) / 1024
        y = np.sin(2 * np.pi * 40 * x)
        filter_ = LabFunction("remove_dc", ("signal",), "out = signal - mean(signal)")
        root = LabFunction("measure", ("x", "y"), "v = remove_dc(y)\naxis = freqaxis(x, 256)\n"
                           "out = welch(x, v, 256)\nmetric_rms = rms(v)")
        out, axis, metrics = compute(root, [x, y + 3], [filter_])
        self.assertEqual(axis[np.argmax(out)], 40)
        self.assertAlmostEqual(metrics["rms"], 2**-0.5)
        self.assertAlmostEqual(np.sum(out) * (axis[1] - axis[0]), 0.5, places=4)
        derivative, _, _ = compute(LabFunction("calc", ("x", "y"), "out = gradient(x, y)"), [x, 2 * x])
        np.testing.assert_allclose(derivative, 2)

    def test_rejects_improper_inputs_and_executable_syntax(self):
        for source in ("import os\nout = y", "out = y.__class__", "out = abs(y, y)", "out = loop(y)", "out = y / 0"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                compute(LabFunction("loop", ("y",), source), [[1.0, 2.0]])
