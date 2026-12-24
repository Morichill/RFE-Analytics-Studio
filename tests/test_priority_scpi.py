import csv
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.experiment import Recipe, Step, run_recipe
from studio.instruments import identify_scpi, scpi_action
from studio.model import ACTIONS, Device
from studio.scpi_profiles import scpi_profile
from studio.simulator import Simulator


class BenchConnection:
    def __init__(self, replies, payload=b""):
        self.replies = replies
        self.writes = []
        self.payload = payload
        self.read_termination = "\n"

    def query(self, command):
        response = self.replies[command]
        return next(response) if not isinstance(response, str) else response

    def write(self, command):
        self.writes.append(command)

    def read_bytes(self, count):
        result, self.payload = self.payload[:count], self.payload[count:]
        return result


def execute(identity, action, settings, connection):
    kind = identify_scpi(identity)
    device = Device(kind, "TCPIP", identity, "visa")
    return scpi_action(connection, device, action, ACTIONS[kind][action].parse(settings))


class PriorityScpiTests(unittest.TestCase):
    def test_owon_multimeter_modes_and_unadorned_single_output_queries(self):
        for model in ("XDM1041", "XDM2041"):
            identity = f"OWON,{model},QA,V1"
            bus = BenchConnection({"MEAS1?": "2.4e-3", "FUNC1?": '"CURR AC"'})
            reading = execute(identity, "measure", {"mode": "IAC"}, bus)
            self.assertEqual((reading.values["I"], reading.units["I"]), (0.0024, "А"))
            self.assertEqual(bus.writes, ["CONF:CURR:AC"])
            self.assertEqual(execute(identity, "fetch", {}, bus).values["Отсчёт"], 0.0024)
            with self.assertRaisesRegex(ValueError, "не подтверждён"):
                execute(identity, "measure", {"mode": "VDC"}, bus)

        identity = "OWON,SPE3051,QA,V1"
        bus = BenchConnection({"MEAS:VOLT?": "5.0", "MEAS:CURR?": "0.2", "MEAS:POW?": "1.02", "OUTP?": "ON"})
        self.assertEqual(execute(identity, "measure", {}, bus).values["P"], 1.02)
        with self.assertRaisesRegex(ValueError, "доступно каналов: 1"):
            execute(identity, "measure", {"channel": 2}, bus)
        self.assertEqual(identify_scpi("OWON,ODP3063,QA,V3.9"), "owon")

    def test_scope_measurements_and_dho_display_waveform(self):
        owon = BenchConnection({":MEASU:CH2:PKPK?": "1.2V", ":MEASU:CH2:FREQ?": "1000Hz"})
        self.assertEqual(execute("OWON,SDS1102,QA,V1", "measure", {"channel": 2}, owon).values["f"], 1000)
        uni = BenchConnection({":MEAS:ITEM? VPP,CHAN4": "0.6", ":MEAS:ITEM? FREQ,CHAN4": "9.9e37"})
        self.assertIsNone(execute("UNI-T,UPO1154HD,QA,V1", "measure", {"channel": 4}, uni).values["f"])
        rigol = BenchConnection({":WAV:PRE?": "0,0,3,1,0.001,-0.001,0,0.1,2,128"},
                                b"#13" + bytes((130, 131, 129)) + b"\n")
        trace = execute("RIGOL,DHO814,QA,V1", "capture", {"channel": 3}, rigol)
        self.assertEqual(trace.x, [-0.001, 0.0, 0.001])
        self.assertEqual(trace.y, [0.0, 0.1, -0.1])
        self.assertEqual(rigol.writes, [":WAV:SOUR CHAN3", ":WAV:MODE NORM", ":WAV:FORM BYTE", ":WAV:DATA?"])

    def test_supply_and_multimeter_models(self):
        for identity in ("RIGOL,DP932E,QA,V1", "UNI-T Technologies,UDP3305S-E,QA,V1"):
            bus = BenchConnection({"MEAS:VOLT? CH2": "6.00", "MEAS:CURR? CH2": "0.5", "OUTP? CH2": "1"})
            readings = execute(identity, "measure", {"channel": 2}, bus).values
            self.assertEqual((readings["P"], readings["Выход"]), (3.0, "ВКЛ"))
        for identity in ("RIGOL,DM858E,QA,V1", "UNI-T,UT8805E,QA,V1"):
            readings = execute(identity, "measure", {"mode": "FRES"}, BenchConnection({"MEAS:FRES?": "100.25"}))
            self.assertEqual(readings.values["R"], 100.25)
        self.assertEqual(identify_scpi("OWON,Unlisted,QA,V1"), "scpi")
        self.assertEqual(scpi_profile("UNI-T,UTG900,QA,V1").kind, "generator")
        self.assertEqual(scpi_profile("RIGOL,DHO802,QA,V1").channels, 2)

    def test_generator_configuration_and_channel_restoration(self):
        uni = BenchConnection({":CHAN2:OUTP?": "0", ":CHAN2:BASE:WAV?": "SINE", ":CHAN2:BASE:FREQ?": "500",
                               ":CHAN2:BASE:AMPL?": "2", ":CHAN2:BASE:OFFS?": "0", ":CHAN2:AMPL:UNIT?": "VPP"})
        args = {"channel": 2, "frequency": 500, "vpp": 2}
        result = execute("UNI-T,UTG962E,QA,V1", "configure", args, uni)
        self.assertEqual((result.values["f"], result.values["Амплитуда"]), (500, 2))
        self.assertEqual(uni.writes, [":CHAN2:BASE:WAV SIN", ":CHAN2:BASE:FREQ 500", ":CHAN2:AMPL:UNIT VPP",
                                      ":CHAN2:BASE:AMPL 2", ":CHAN2:BASE:OFFS 0"])
        owon = BenchConnection({":CHAN:CH2?": "OFF", ":CHAN?": iter(("CH1", "CH2", "CH1")), ":FUNC?": "SQU",
                                ":FUNC:SQU:FREQ?": "500", ":FUNC:SQU:AMPL?": "2", ":FUNC:SQU:OFFS?": "0"})
        result = execute("OWON,AG2052F,QA,V1", "configure", {**args, "waveform": "square"}, owon)
        self.assertEqual(result.values["Выход"], "ВЫКЛ")
        self.assertEqual(owon.writes, [":CHAN CH2", ":FUNC SQU", ":FUNC:SQU:FREQ 500", ":FUNC:SQU:AMPL 2",
                                       ":FUNC:SQU:OFFS 0", ":CHAN CH1"])
        faulty = BenchConnection({":CHAN?": iter(("CH1", "CH2", "CH1"))})
        with self.assertRaises(KeyError):
            execute("OWON,AG2052F,QA,V1", "measure", {"channel": 2}, faulty)
        self.assertEqual(faulty.writes, [":CHAN CH2", ":CHAN CH1"])

    def test_mixed_brands_on_simulator(self):
        sim = Simulator(0)
        devices, _ = sim.discover([])
        identities = {"dmm": "OWON,XDM2041,QA,V1", "scope": "RIGOL,DHO814,QA,V1",
                      "supply": "UNI-T,UDP3305S,QA,V1", "generator": "UNI-T,UTG932E,QA,V1"}
        devices = [replace(device, identity=identities.get(device.kind, device.identity)) for device in devices]
        recipe = Recipe("OWON RIGOL UNI-T", 1, (Step("dmm", "measure", {"mode": "VAC"}),
                        Step("scope", "capture", {"channel": 4}), Step("supply", "measure", {"channel": 3}),
                        Step("generator", "configure", {"channel": 2, "frequency": 625.0})))
        with TemporaryDirectory() as work:
            status, detail, run = run_recipe(recipe, devices, sim, Path(work), Event(), lambda *_: None)
            self.assertEqual(status, "completed", detail)
            with (run / "results.csv").open(newline="", encoding="utf-8-sig") as file:
                self.assertEqual({row[4] for row in list(csv.reader(file, delimiter=";"))[1:]},
                                 {"DEMO::DMM", "DEMO::SCOPE", "DEMO::SUPPLY", "DEMO::GENERATOR"})
