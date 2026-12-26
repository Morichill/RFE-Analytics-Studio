from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from studio.app import Studio
from studio.cli import main
from studio.experiment import Recipe, Step
from studio.model import Cancelled
from studio.projects import prepare_project
from studio.run_events import STATUS_EVENTS, RunEvents
from studio.simulator import Simulator


class RunEventTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.recipe = Recipe("Event stream", 2, (Step("scope", "measure", {}),))

    def cli(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            code = main(list(map(str, args)))
        return code, [json.loads(line) for line in output.getvalue().splitlines()]

    def test_cli_subscription_matches_archive_and_simulator_replay(self):
        plan = self.root / "plan.json"
        self.recipe.save(plan)
        code, terminal = self.cli("run", plan, "--demo", "--subscribe", "all", "--format", "events",
                                  "--output", self.root / "runs")
        self.assertEqual(code, 0)
        archive = Path(terminal[-1]["archive"])
        journal = [json.loads(line) for line in (archive / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
        live = [row["record"] for row in terminal if row["event"] == "run_event"]
        self.assertEqual(live, journal)
        self.assertEqual([row["seq"] for row in live], list(range(1, len(live) + 1)))
        self.assertEqual({(row["schema"], row["run_id"]) for row in live}, {(1, archive.name)})
        self.assertEqual([row["cycle"] for row in live if row["event"] == "cycle"], [1, 2])
        self.assertTrue(any(row["event"] == "result" and row["values"] for row in live))
        code, playback = self.cli("replay-journal", archive, "--subscribe", "status")
        self.assertEqual(code, 0)
        self.assertEqual([row["record"] for row in playback[:-1]],
                         [row for row in live if row["event"] in STATUS_EVENTS])
        self.assertEqual((playback[-1]["source_schema"], playback[-1]["run_status"]), (1, "completed"))
        code, rejected = self.cli("run", plan, "--demo", "--subscribe", "status")
        self.assertEqual((code, rejected[-1]["code"]), (2, "subscription_requires_events"))

    def test_legacy_partial_replay_validation_and_cancellation(self):
        source = self.root / "journal.jsonl"
        records = [{"event": "start", "time": "2025-01-01T00:00:00+00:00"},
                   {"event": "step", "time": "2025-01-01T00:10:00+00:00", "cycle": 1, "step": 1}]
        original = "".join(json.dumps(row) + "\n" for row in records)
        source.write_text(original, encoding="utf-8")
        events = RunEvents()
        history = []
        with events.subscribe(history.append, status_only=True):
            summary = Simulator.replay_journal(source, Event(), events)
        self.assertEqual([row["offset_s"] for row in history], [0, 600])
        self.assertEqual((summary["source_schema"], summary["run_status"]), (0, "interrupted"))
        self.assertEqual(source.read_text(encoding="utf-8"), original)
        cancel = Event()
        with events.subscribe(lambda _: cancel.set()):
            with self.assertRaises(Cancelled):
                Simulator.replay_journal(source, cancel, events, speed=1)
        self.assertEqual(len(history), 2)
        source.write_text(original + '{"event":"finish"', encoding="utf-8")
        code, partial = self.cli("replay-journal", source, "--format", "json")
        self.assertEqual((code, partial[-1]["run_status"], partial[-1]["records"]), (0, "interrupted", 2))
        source.write_text(original + '{"event":"finish","schema":42}\n', encoding="utf-8")
        code, rejected = self.cli("replay-journal", source, "--format", "json")
        self.assertEqual((code, rejected[-1]["code"]), (2, "journal_invalid"))
        self.assertIn("journal.jsonl:3", rejected[-1]["diagnostics"][0]["message"])

    def test_desktop_shows_same_status_events_live_and_in_playback(self):
        application = QApplication.instance() or QApplication([])
        project = prepare_project(self.root / "Lab", "Lab")
        settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        with patch("studio.app.QSettings", return_value=settings):
            studio = Studio(demo=True, initial_scan=False, project=project, ui_language="en")

        def finish_job():
            deadline = monotonic() + 20
            while studio.busy and monotonic() < deadline:
                application.processEvents()
                sleep(0.01)
            self.assertFalse(studio.busy)

        try:
            studio.simulation = Simulator(0)
            studio.update_devices(studio.simulation.discover([])[0])
            studio.open_run_events()
            studio.launch_recipe(self.recipe, project.archive, studio.active_stand)
            finish_job()
            dialog = studio.run_event_dialog
            live = dialog.log.toPlainText()
            self.assertIn("Run outcome", live)
            journal = Path(studio.last_directory) / "journal.jsonl"
            original = journal.read_bytes()
            with patch.object(Simulator, "execute", side_effect=AssertionError("journal must not execute a command")):
                studio.play_run_journal(journal, 0)
                finish_job()
            self.assertEqual(dialog.log.toPlainText(), live)
            self.assertEqual(journal.read_bytes(), original)
        finally:
            studio.close()
            application.processEvents()
