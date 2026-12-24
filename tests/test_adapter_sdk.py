import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Timer
import unittest

from studio.adapters import AdapterFailure, AdapterRegistry, operate


SDK = Path(__file__).resolve().parents[1] / "examples" / "sdk"


class AdapterSdkTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.registry = AdapterRegistry(self.root / "registry.json")

    def test_api2_capabilities_profiles_and_operations(self):
        adapter = self.registry.register(SDK / "virtual-v2.json")
        restored = self.registry.load()[adapter.id]
        self.assertEqual(adapter, restored)
        capabilities = restored.capabilities("1.0")
        self.assertEqual(capabilities["api"], 2)
        self.assertEqual(capabilities["hidden_parameters"], ["offset"])
        self.assertEqual(set(capabilities["modes"]), {"ac", "dc"})
        self.assertEqual(Path(capabilities["manifest"]), SDK / "virtual-v2.json")
        with self.assertRaisesRegex(ValueError, "скрытый"):
            operate(adapter, "acquire", {"offset": 0.1}, firmware="1.0")
        value = operate(adapter, "acquire", {"mode": "ac"}, firmware="1.0")
        self.assertEqual(value["reading"]["Напряжение, В"], 1.0)
        self.assertTrue(operate(adapter, "configure", {"offset": 0.25}, firmware="2.0")["configured"])
        self.assertTrue(operate(adapter, "close", {})["closed"])
        with self.assertRaisesRegex(ValueError, "уже зарегистрирован"):
            self.registry.register(SDK / "virtual-v2.json")

    def fixture(self, source, api=2):
        script = self.root / "adapter.py"
        script.write_text(source, encoding="utf-8")
        manifest = self.root / "adapter.json"
        manifest.write_text(json.dumps({"api": api, "id": "test.module", "title": "Fixture", "permissions": "test",
                                        "entry": script.name, "parameters": {}}), encoding="utf-8")
        return manifest

    def test_registration_and_inspection_do_not_import(self):
        manifest = self.fixture("raise RuntimeError('execution marker')\n")
        adapter = self.registry.register(manifest)
        self.assertIn("identify", adapter.capabilities()["operations"])
        reports = self.root / "reports"
        with self.assertRaisesRegex(AdapterFailure, "execution marker"):
            operate(adapter, "identify", {}, diagnostics=reports)
        report = json.loads((reports / "test.module.json").read_text(encoding="utf-8"))
        self.assertEqual((report["code"], report["operation"]), ("adapter_error", "identify"))
        manifest = self.fixture("raise RuntimeError('execution marker')\n", api=8)
        with self.assertRaisesRegex(ValueError, "поддерживаются API 1 и 2"):
            self.registry.register(manifest)

    def test_timeout_and_cancel_stop_hung_close(self):
        manifest = self.fixture(
            "from time import sleep\nAPI_VERSION = 2\nclass Adapter:\n"
            "    def identify(self): return 'fixture'\n"
            "    def close(self): sleep(30)\n"
        )
        adapter = self.registry.register(manifest)
        reports = self.root / "reports"
        with self.assertRaises(AdapterFailure) as expired:
            operate(adapter, "close", {}, timeout=0.4, diagnostics=reports)
        self.assertEqual(expired.exception.code, "timeout")
        report = reports / "test.module.json"
        first = report.read_bytes()
        cancel = Event()
        timer = Timer(0.2, cancel.set)
        timer.start()
        try:
            with self.assertRaises(AdapterFailure) as stopped:
                operate(adapter, "close", {}, timeout=5, cancel=cancel, diagnostics=reports)
            self.assertEqual(stopped.exception.code, "cancelled")
        finally:
            timer.cancel()
        self.assertEqual(report.read_bytes(), first)
