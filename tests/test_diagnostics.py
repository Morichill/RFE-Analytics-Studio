import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from PySide6.QtCore import QSettings
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from studio import services
from studio.app import Studio
from studio.environment_diagnostics import environment, library_details
from studio.experiment import Recipe, Step
from studio.firmware_diagnostics import firmware_status
from studio.model import Device
from studio.projects import prepare_project
from studio.protocol_trace import BINARY_LIMIT, ExchangeTrace
from studio.releases import VERSION
from studio.simulation_tools import Fault
from studio.simulator import Simulator
from studio.support_dialog import SupportDialog
from studio.support_package import SupportRequest, prepare_support, write_support


class DiagnosticTests(unittest.TestCase):
    def test_support_omits_unknown_fields_and_reports_skips_before_saving(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            diag = root / "diagnostics"
            diag.mkdir()
            (root / "last-error.json").write_text(json.dumps({
                "code": "TimeoutError", "detail": "private-user", "extra": "private-user",
            }), encoding="utf-8")
            (diag / "exchange.jsonl").write_text("x" * 10000, encoding="utf-8")
            request = SupportRequest("USB timeout", ("environment", "last-error", "exchange", "exchange.previous"))
            package = prepare_support(request, root, lambda: {
                "python": "3.12.4", "packages": {"PyVISA": "1.16.2"},
                "sdk": {"path": "private-user"}, "visa": {"native": ["private-user"]},
            }, max_bytes=2048)
            self.assertEqual(package.skipped, {"exchange": "too_large", "exchange.previous": "missing"})
            output = root / "support.zip"
            write_support(output, package, max_bytes=2048)
            with ZipFile(output) as archive:
                manifest = json.loads(archive.read("contents.json"))
                self.assertEqual(manifest, package.manifest())
                self.assertEqual(archive.namelist(), ["contents.json", "environment.json", "last-error.json"])
                public = b"".join(archive.read(entry) for entry in archive.namelist())
                self.assertIn(b"TimeoutError", public)
                self.assertNotIn(b"private-user", public)
            with self.assertRaises(ValueError):
                write_support(output, package, max_bytes=100)
            with ZipFile(output) as archive:
                self.assertIsNone(archive.testzip())

    def test_transport_trace_redacts_and_summarizes_binary_with_rotation(self):
        class Connection:
            def query(self, message):
                if message == "PRIVATE":
                    raise TimeoutError("private-device")
                return bytes(BINARY_LIMIT + 10)

        with TemporaryDirectory() as work:
            path = Path(work) / "exchange.jsonl"
            exchange = ExchangeTrace(path, limit=540)
            with patch.object(services, "exchange_trace", exchange):
                transport = services.ObservedConnection(Connection(), "private-device")
                reply = transport.query(message=":WAV:DATA? private-user")
                self.assertEqual(len(reply), BINARY_LIMIT + 10)
                with self.assertRaisesRegex(TimeoutError, "private-device"):
                    transport.query("PRIVATE")
                transport.query("*IDN?")
                transport.query("*IDN?")
            rows, unavailable, issue = exchange.snapshot()
            self.assertFalse(unavailable or issue)
            self.assertTrue(exchange.previous.is_file())
            self.assertTrue(all(source.stat().st_size <= 540 for source in (path, exchange.previous)))
            self.assertTrue(all(row["direction"] == "tx+rx" for row in rows))
            self.assertTrue(any(row["binary_summary"] and row["response_size"] == BINARY_LIMIT + 10 for row in rows))
            [failed] = [row for row in rows if row["status"] == "failed"]
            self.assertEqual(failed["command"], "[скрыто]")
            self.assertNotIn("private", json.dumps(rows).lower())
            with patch.object(Path, "open", side_effect=PermissionError):
                exchange.write({"operation": "read", "status": "completed"})
            self.assertTrue(exchange.snapshot()[2])

    def test_offline_runtime_reports_native_architecture_and_component_states(self):
        with TemporaryDirectory() as work:
            foreign = Path(work) / "visa.dll"
            header = bytearray(64)
            header[:2] = b"MZ"
            struct.pack_into("<I", header, 60, 64)
            foreign.write_bytes(header + b"PE\0\0" + struct.pack("<H", 0x8664))
            self.assertEqual(library_details(foreign, "arm64")["status"], "wrong_architecture")
            self.assertEqual(library_details(foreign, "x86_64")["status"], "compatible_architecture")
            with patch("studio.environment_diagnostics.visa_candidates", return_value=[]), patch(
                    "socket.create_connection", side_effect=AssertionError("network unavailable")):
                report = environment()
            self.assertEqual(report["network"], "offline")
            self.assertEqual(report["qt"]["status"], "available")
            self.assertEqual(report["visa"]["native_status"], "missing")
            self.assertEqual(report["visa"]["python_backend"], "available")
            if os.environ.get("RUNNER_ARCH") == "ARM64":
                self.assertEqual(report["runtime_architecture"], "arm64")

    def test_firmware_matching_with_minimal_id_and_unknown_revision(self):
        cases = [
            ("gw", "LCR-76100,REV E8.12,SERIAL, Good Will", "confirmed", "gw-e812"),
            ("rigol", "RIGOL TECHNOLOGIES,DS1202Z-E,SERIAL,00.06.03.SP2", "confirmed", "rigol-z-e-sp2"),
            ("owon", "OWON,ODP3063,SERIAL,FV:V3.9.0", "confirmed", "owon-3063-v390"),
            ("owon", "OWON,ODP3063,SERIAL,FV:V9.9.0", "unverified", None),
            ("rigol", "RIGOL,DS1202CA,SERIAL", "revision_missing", None),
        ]
        for kind, identity, status, profile in cases:
            with self.subTest(identity=identity):
                info = firmware_status(Device(kind, "test", identity, "visa"))
                self.assertEqual((info.status, info.profile), (status, profile))
                self.assertEqual(bool(info.warning), status != "confirmed")

    def test_desktop_diagnostics_with_simulated_failure_and_saved_bundle(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "bench", "Test bench")
            with patch("studio.app.QSettings", return_value=QSettings(str(root / "settings.ini"),
                                                                      QSettings.Format.IniFormat)):
                window = Studio(demo=True, initial_scan=False, project=project, ui_language="en")
            try:
                window.show()
                window.toggle_exchange_trace(True)
                simulator = Simulator(0, fault=Fault("gw", 1, "disconnect", times=2))
                window.simulation = simulator
                window.update_devices(simulator.discover(())[0])
                with patch.object(window, "show_json") as view:
                    window.show_firmware()
                    self.assertTrue(all(row["status"] == "virtual" for row in view.call_args.args[1]["devices"]))
                self.assertTrue((window.state_path / "diagnostics" / "firmware.json").is_file())
                recipe = Recipe("Diagnostics", 1, (Step("gw", "measure", {}),))
                window.apply_recipe(recipe)
                with patch("studio.app.show_error"):
                    for _ in range(2):
                        window.run_experiment()
                        for _ in range(250):
                            if not window.busy:
                                break
                            QTest.qWait(20)
                        self.assertFalse(window.busy)
                groups, unreadable = window.problems.snapshot()
                self.assertEqual(unreadable, 0)
                [group] = groups
                self.assertEqual((group["count"], group["version"], group["last_step"]), (2, VERSION, 1))
                self.assertEqual(group["exception"], "ConnectionError")
                rows = services.exchange_trace.snapshot()[0]
                self.assertEqual([row["status"] for row in rows if row["command"] == "gw.measure"], ["failed"] * 2)
                with patch("studio.problem_history.atomic_json", side_effect=PermissionError):
                    window.record_problem(RuntimeError("original problem"), "interface")
                self.assertEqual(window.problems.handler_failures, 1)
                dialog = SupportDialog(window, window.state_path, lambda: environment("@py"))
                dialog.note.setPlainText("Simulated interruption")
                dialog.logs["last-error"].setChecked(True)
                dialog.logs["exchange"].setChecked(True)
                dialog.inspect()
                self.assertTrue(dialog.save_button.isEnabled())
                self.assertIn("exchange.jsonl", dialog.preview.toPlainText())
                bundle = root / "demo-support.zip"
                with patch("studio.support_dialog.QFileDialog.getSaveFileName", return_value=(str(bundle), "")):
                    dialog.save()
                with ZipFile(bundle) as archive:
                    self.assertEqual(json.loads(archive.read("last-error.json"))["code"], "ConnectionError")
                    self.assertNotIn(b"DEMO::", archive.read("exchange.jsonl"))
                dialog.note.setPlainText("Edited")
                self.assertFalse(dialog.save_button.isEnabled())
            finally:
                window.close()
                app.processEvents()
