from contextlib import contextmanager
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from studio.channel_profiles import ChannelProfile, ChannelProfiles, QuerySample, model_key, read_profile_json, single_query
from studio.localized_widgets import QFileDialog, QMessageBox
from studio.model import Device
from studio.profile_diagnostics import EXAMPLE_IDENTITIES, ReadProbe, live_identity, simulate_profile
from studio.profile_diagnostics_dialog import ProfileDiagnosticsDialog
from studio.projects import prepare_project
from studio.simulator import Simulator


ROOT = Path(__file__).resolve().parents[1]


class ProfileDiagnosticsTests(unittest.TestCase):
    def test_priority_dialects_are_checked_without_virtual_writes(self):
        baseline = Simulator(0)
        with patch.object(ReadProbe, "write", side_effect=AssertionError("unexpected configuration command")):
            reports = {identity.split(",")[1]: simulate_profile(identity, sample=baseline.profile)
                       for identity in EXAMPLE_IDENTITIES}
        self.assertTrue(all(not any(check.status == "failed" for check in report) for report in reports.values()))
        expected = {
            "XDM1041": {"MEAS1?"},
            "SDS1202": {":MEASU:CH2:PKPK?"},
            "DHO804": {":MEAS:ITEM? FREQ,CHAN4"},
            "UPO1084HD": {":MEAS:ITEM? VPP,CHAN4"},
            "UDP3305S": {"OUTP? CH3"},
            "SPE3051": {"MEAS:VOLT?", "MEAS:POW?"},
            "UTG962E": {":CHAN2:BASE:FREQ?"},
            "AG1022F": {":CHAN:CH2?"},
            "DS1202Z-E": {":MEAS:ITEM? VPP,CHAN2"},
            "LCR-76100": {"FUNC?", "FREQ?", "LEV:VOLT?"},
        }
        for model, commands in expected.items():
            with self.subTest(model=model):
                self.assertTrue(commands <= {check.command for check in reports[model]})
        self.assertTrue(any(check.channel == 2 and check.status == "skipped" for check in reports["AG1022F"]))

    def test_imported_sample_checks_and_project_copy(self):
        application = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "Lab", "Lab")
            store = ChannelProfiles(project.state / "scpi-channels.json")
            example = ROOT / "examples" / "scpi-channels.json"
            profile = ChannelProfile.from_record(read_profile_json(example))
            dialog = ProfileDiagnosticsDialog(store, (), Simulator(0).profile, None)
            try:
                with patch.object(QFileDialog, "getOpenFileName", return_value=(str(example), "")):
                    with patch.object(QMessageBox, "warning") as warn:
                        dialog.import_description()
                        warn.assert_not_called()
                self.assertEqual(dialog.channels.item(0, 1).text(), profile.channels[0].name)
                self.assertFalse(dialog.live.isEnabled())
                dialog.run_simulation()
                self.assertEqual(dialog.checks.rowCount(), 4)
                self.assertEqual(store.load()[model_key(profile.identity)], profile)
                simulated = simulate_profile(profile.identity, profile)
                self.assertEqual([check.status for check in simulated[-2:]], ["sample", "passed"])
                self.assertEqual(simulated[-1].reply, simulated[1].reply)

                copied = prepare_project(root / "Copy", "Copy", project)
                self.assertEqual(ChannelProfiles(copied.state / store.path.name).load(), store.load())
                with self.assertRaises(ValueError):
                    store.save(profile)
                samples = (QuerySample("MEAS1?", "9.9e37"), QuerySample("OUTP?", "INVALID", "state"))
                altered = replace(profile, channels=(replace(profile.channels[0], checks=samples),))
                checks = simulate_profile(profile.identity, altered)
                self.assertEqual(sum(check.status == "failed" for check in checks), 2)
                identity = "Studio,Unknown meter,1,1"
                with self.assertRaises(ValueError):
                    simulate_profile(identity, profile)
                generic = simulate_profile(identity, replace(profile, identity=identity))
                self.assertEqual([check.status for check in generic], ["passed", "sample", "sample"])
                for command in ("*RST", "*IDN?;*CLS", "*IDN?\n", "READ?\t", ":OUTP ON", "MEAS? ??"):
                    with self.subTest(command=command), self.assertRaises(ValueError):
                        single_query(command)
            finally:
                dialog.close()
                application.processEvents()

    def test_live_diagnostics_is_confined_to_one_identity_query(self):
        identity = "OWON,XDM1041,876,1.0"
        commands = []

        class FakeBackend:
            reply = identity

            @contextmanager
            def scpi(self, device, timeout):
                self.timeout = timeout
                yield self

            def query(self, command):
                commands.append(command)
                return self.reply

            def write(self, command):
                raise AssertionError("diagnostics invoked a state-changing command")

        backend = FakeBackend()
        device = Device("dmm", "LOCAL-TEST", identity, "visa", id_query="*IDN?;*RST")
        self.assertEqual(live_identity(backend, device, Event()).status, "passed")
        self.assertEqual(commands, ["*IDN?"])
        self.assertEqual(backend.timeout, 1.5)
        backend.reply = identity.replace("876", "879")
        self.assertEqual(live_identity(backend, replace(device, id_query="IDN?"), Event()).status, "failed")
        self.assertEqual(commands, ["*IDN?", "IDN?"])
        with self.assertRaises(ValueError):
            live_identity(backend, replace(device, transport="demo"), Event())
