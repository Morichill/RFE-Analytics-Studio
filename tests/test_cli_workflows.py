from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from studio.cli import main
from studio.experiment import Recipe, Step
from studio.planning import Limit
from studio.projects import prepare_project
from studio.variables import Variable


ROOT = Path(__file__).resolve().parents[1]


class CliWorkflowTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def cli(self, *args):
        stdout = StringIO()
        with redirect_stdout(stdout):
            code = main(list(map(str, args)))
        return code, [json.loads(row) for row in stdout.getvalue().splitlines()]

    def plan(self, *steps, variables=()):
        recipe = self.root / "plan.json"
        Recipe("Проверка CLI", 1, steps, variables=variables).save(recipe)
        return recipe

    def test_validate_modes_json_and_missing_device(self):
        plan = self.plan(Step("gw", "measure", {}, target="DEMO::MISSING"))
        code, [offline] = self.cli("validate", plan)
        self.assertEqual((code, offline["status"], offline["mode"]), (0, "completed", "offline"))
        self.assertFalse(offline["devices_checked"])
        code, [error] = self.cli("validate", plan, "--demo", "--format", "events")
        self.assertEqual((code, error["exit_code"], error["seq"]), (2, 2, 1))
        self.assertEqual(error["code"], "missing_device")
        self.assertEqual(error["diagnostics"][0]["step"], 1)
        self.assertEqual(error["diagnostics"][0]["target"], "DEMO::MISSING")
        self.assertTrue(any(device["kind"] == "gw" for device in error["inventory"]))
        code, [bad_args] = self.cli("run", plan)
        self.assertEqual((code, bad_args["code"]), (2, "usage_error"))
        code, [bad_args] = self.cli("run", plan, "--stand=")
        self.assertEqual((code, bad_args["exit_code"], bad_args["code"]), (2, 2, "usage_error"))

    def test_terminal_validation_without_desktop_module(self):
        from studio.__main__ import main as entrypoint

        plan = self.plan(Step("wait", "wait", {"seconds": 0.}))
        stdout = StringIO()
        with patch.dict(sys.modules, {"studio.app": None}), redirect_stdout(stdout):
            code = entrypoint(["validate", str(plan), "--demo"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["status"], "completed")

    def test_parameter_precedence_and_journal_provenance(self):
        project = prepare_project(self.root / "stand", "Лаборатория", kind="electrical")
        original = Recipe.load(project.plan)
        first = original.steps[0]
        steps = (Step(first.kind, first.action, first.args, first.target, bindings={"channel": "ch"}),
                 *original.steps[1:])
        Recipe(original.name, 1, steps, variables=(Variable("ch", "integer", 1),)).save(project.plan)
        params = self.root / "params.json"
        params.write_text('{"ch":2}', encoding="utf-8")
        code, events = self.cli("run", project.plan, "--demo", "--params", params, "--set", "ch=3",
                                "--format", "events")
        self.assertEqual(code, 0)
        self.assertEqual(events[0]["event"], "preflight")
        self.assertEqual(events[-1]["event"], "finish")
        self.assertEqual(events[-1]["exit_code"], 0)
        self.assertEqual([row["seq"] for row in events], list(range(1, len(events) + 1)))
        self.assertEqual(next(row["cycle"] for row in events if row["event"] == "cycle"), 1)
        self.assertEqual(next(row["step"] for row in events if row["event"] == "step_done"), 1)
        archive = Path(events[-1]["archive"])
        invocation = json.loads((archive / "invocation.json").read_text(encoding="utf-8"))
        journal = [json.loads(line) for line in (archive / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(invocation["overrides"]["ch"]["value"], 3)
        self.assertEqual(invocation["override_sources"], {"ch": "command_line"})
        self.assertEqual(journal[0]["invocation"], invocation)
        self.assertEqual(next(item["args"]["channel"] for item in journal if item["event"] == "step"), 3)
        code, [error] = self.cli("validate", project.plan, "--set", "other=4")
        self.assertEqual((code, error["code"]), (2, "unknown_parameter"))
        params.write_text('{"ch":2,"ch":3}', encoding="utf-8")
        code, [error] = self.cli("validate", project.plan, "--params", params)
        self.assertEqual((code, error["code"]), (2, "duplicate_parameter"))

    def test_real_changes_require_permission_before_inventory_or_output(self):
        plan = self.plan(Step("rigol", "capture", {}))
        with patch("studio.cli.Instruments") as instruments:
            code, [error] = self.cli("run", plan, "--stand", "default", "--output", self.root / "new")
        self.assertEqual((code, error["code"]), (2, "changes_not_allowed"))
        self.assertEqual(error["diagnostics"][0]["operations"][0]["action"], "capture")
        self.assertFalse((self.root / "new").exists())
        instruments.assert_not_called()

    def test_inventory_diagnostics_and_file_preflight(self):
        project = prepare_project(self.root / "project", "Тестовый стенд")
        plan = self.plan(Step("gw", "measure", {}))
        missing = SimpleNamespace(kind="gw", model="LCR-76100", state="driver_missing", endpoint="", hint="Driver missing")
        inventory = SimpleNamespace(ready=[], notes=[], usb=[missing])
        with patch("studio.cli.Instruments") as instruments, patch("studio.cli.scan_inventory", return_value=inventory):
            code, [error] = self.cli("validate", plan, "--project", project.root, "--stand", "default")
        self.assertEqual((code, error["code"]), (2, "missing_device"))
        self.assertEqual(error["unavailable_devices"][0]["state"], "driver_missing")
        instruments.return_value.close.assert_called_once()

        dark = str(self.root / "dark.json")
        capture = Step("s100", "capture", {"dark_file": dark, "subtract": "Вкл"})
        plan = self.plan(capture)
        code, [error] = self.cli("validate", plan, "--demo")
        self.assertEqual((code, error["code"]), (2, "resource_missing"))
        plan = self.plan(Step("s100", "background", {"dark_file": dark}), capture)
        code, [result] = self.cli("validate", plan, "--demo")
        self.assertEqual((code, result["status"]), (0, "completed"))

    def test_failed_out_of_limit_and_partial_export_have_distinct_status(self):
        plan = self.plan(Step("rigol", "measure", {}, limit=Limit("Vpp", maximum=0)))
        code, [limit] = self.cli("run", plan, "--demo", "--output", self.root / "runs")
        self.assertEqual((code, limit["status"], limit["code"]), (3, "out_of_limit", "tolerance_exceeded"))
        plan = self.plan(Step("rigol", "measure", {}, limit=Limit("missing metric", maximum=0)))
        code, [error] = self.cli("run", plan, "--demo", "--output", self.root / "runs")
        self.assertEqual((code, error["status"], error["code"]), (1, "failed", "execution_failed"))
        self.assertEqual(error["technical"]["resource"], "DEMO::RIGOL")
        code, [result] = self.cli("export", limit["archive"], self.root / "missing", "--output", self.root / "export",
                                  "--kind", "xlsx", "--kind", "parquet")
        self.assertEqual((code, result["code"]), (1, "export_failed"))
        self.assertEqual(len(result["manifests"]), 2)
        self.assertEqual({Path(path).suffix for path in result["files"]}, {".xlsx", ".parquet"})
        self.assertTrue(all(Path(path).is_file() for path in result["files"]))
        self.assertEqual({row["kind"] for row in result["diagnostics"]}, {"xlsx", "parquet"})

    def child(self, plan, output, **kwargs):
        return subprocess.Popen([sys.executable, "-B", "-m", "studio", "run", str(plan), "--demo",
                                 "--format", "events", "--output", str(output)],
                                cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)

    def test_paused_or_closed_subscriber_does_not_stop_experiment(self):
        plan = self.plan(*(Step("wait", "wait", {"seconds": 0}) for _ in range(500)))
        for close in (False, True):
            output = self.root / ("closed" if close else "unread")
            with self.child(plan, output) as process:
                try:
                    if close:
                        process.stdout.close()
                    # Checkpoint fsync and atomic replacement can take over
                    # 20 seconds for 500 steps on a busy Windows disk.
                    self.assertEqual(process.wait(timeout=90), 0)
                    self.assertEqual(process.stderr.read(), b"")
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)
            [archive] = list((output / "demo").iterdir())
            manifest = json.loads((archive / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "completed")
            journal = [json.loads(line) for line in (archive / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(sum(row["event"] == "step" for row in journal), 500)

    def test_interrupt_saves_cancelled_archive(self):
        plan = self.plan(Step("wait", "wait", {"seconds": 6}))
        options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        with self.child(plan, self.root / "cancelled", **options) as process:
            try:
                for line in process.stdout:
                    if json.loads(line)["event"] == "step":
                        break
                else:
                    self.fail("Child exited before the wait step")
                process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
                out, err = process.communicate(timeout=10)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
        self.assertEqual(err, b"")
        self.assertEqual(process.returncode, 130)
        events = [json.loads(line) for line in out.splitlines()]
        self.assertNotIn("step_done", {row["event"] for row in events})
        final = events[-1]
        self.assertEqual((final["event"], final["status"], final["exit_code"]), ("finish", "cancelled", 130))
        archive = Path(final["archive"])
        self.assertEqual(json.loads((archive / "manifest.json").read_text(encoding="utf-8"))["status"], "cancelled")
