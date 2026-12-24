import json
from pathlib import Path
import platform
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from studio.commissioning import build_registry, migration_trial, readiness
from studio.experiment import Recipe, Step, run_recipe
from studio.file_io import file_digest
from studio.live_check import Check, qualification_evidence
from studio.inventory import Inventory
from studio.model import Device
from studio.operator_help import operator_section
from studio.project_format import MANIFEST, SCHEMA
from studio.projects import prepare_project
from studio.releases import VERSION
from studio.simulator import Simulator


ROOT = Path(__file__).resolve().parents[1]


class CommissioningTests(unittest.TestCase):
    def test_partial_qualification_and_critical_failure(self):
        source = Device("owon", "USB::OWON", "OWON,ODP3063,123,V3.9.0", "visa")
        meter = Device("gw", "COM3", "GW INSTEK,LCR-76100,123,REV E8.12", "serial")
        virtual = Device("rigol", "DEMO::RIGOL", "DS1202Z-E", "demo")
        inventory = Inventory("2026-01-01", [], [source, meter, virtual], [])
        evidence = qualification_evidence(inventory, [
            Check("OWON", source.address, source.identity, "read", {"U": 0.0}, {"U": "В"}),
            Check("GW", "COM8", meter.identity, "read", {"R": 1100}, {"R": "Ом"}),
        ])
        registry = build_registry(evidence, [source, meter, virtual])
        states = {row["kind"]: row for row in registry["devices"]}
        self.assertEqual(registry["coverage"], "partial")
        self.assertEqual(states["owon"]["operating_system"], platform.platform())
        self.assertEqual(states["owon"]["model"], "ODP3063")
        self.assertEqual(states["gw"]["status"], "identified")
        self.assertEqual(states["rigol"]["status"], "unavailable")

        report = readiness(ROOT / "ROADMAP-1000.md", registry, [source, meter, virtual])
        self.assertEqual(report["status"], "critical_unavailable")
        self.assertEqual({row["kind"]: row["status"] for row in report["criteria"]},
                         {"owon": "read", "gw": "unqualified", "rigol": "unavailable"})
        self.assertEqual(report["changes"][-1]["last"], 1000)
        self.assertIn(311, [row["first"] for row in report["limitations"]])
        self.assertEqual(readiness(ROOT / "ROADMAP-1000.md", registry, [source], ["owon"])["status"], "pilot")
        registry["studio_version"] = "1.0.0"
        self.assertEqual(readiness(ROOT / "ROADMAP-1000.md", registry, [source], ["owon"])["status"], "critical_unavailable")

    def test_trial_migration_is_read_only_and_verifies_archives(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            project = prepare_project(root / "Lab", "Lab")
            sim = Simulator(0)
            devices, _ = sim.discover([])
            recipe = Recipe("Read", 1, (Step("gw", "measure", {}),))
            plan = project.plans / "known.json"
            recipe.save(plan)
            unknown = project.plans / "unknown.json"
            unknown.write_text(json.dumps({"steps": [{"kind": "unregistered_device"}]}), encoding="utf-8")
            _, _, run = run_recipe(recipe, devices, sim, project.archive, Event(), lambda *_: None)
            protected = (project.root / MANIFEST, plan, unknown, run / "results.csv", run / "manifest.json")
            before = {path: file_digest(path) for path in protected}
            result = migration_trial(project.root, [plan, unknown], [run])
            self.assertEqual(result["target_project_schema"], SCHEMA)
            self.assertEqual(result["target_version"], VERSION)
            self.assertEqual(result["blocked"], 1)
            project_row, known, invalid, archive = result["findings"]
            self.assertEqual(project_row["status"], "compatible")
            self.assertEqual(known["status"], "compatible")
            self.assertEqual(invalid["code"], "adapter_unavailable")
            self.assertGreater(archive["verified_assets"], 2)
            self.assertEqual({path: file_digest(path) for path in protected}, before)
            (run / "journal.jsonl").write_text("{}", encoding="utf-8")
            self.assertEqual(migration_trial(archives=[run])["blocked"], 1)

    def test_context_guide_role_version_and_stale_warning(self):
        self.assertEqual(operator_section(ROOT, "ru", "results", "operator", VERSION)["title"], "Результаты")
        guide = operator_section(ROOT, "en", "recipe", "maintenance", "0.0.0")
        self.assertEqual(guide["title"], "Qualification and commissioning")
        self.assertTrue(guide["stale"])
        self.assertEqual(guide["version"], VERSION)
