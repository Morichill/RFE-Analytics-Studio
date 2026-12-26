from contextlib import redirect_stdout
import csv
from io import StringIO
import json
from pathlib import Path
import sysconfig
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from studio.cli import main
from studio.data_export import ExportSelection, export_csv, export_parquet, export_provenance
from studio.experiment import Recipe, Step, run_recipe
from studio.file_io import file_digest
from studio.results import index_run
from studio.run_provenance import import_external_metadata
from studio.simulator import Simulator


def parquet_details(path):
    if sysconfig.get_platform() == "win-arm64":
        import duckdb

        with duckdb.connect() as db:
            result = db.execute("SELECT * FROM read_parquet(?)", [str(path)])
            names = tuple(field[0] for field in result.description)
            rows = result.fetchall()
            keys = dict(db.execute("SELECT key, value FROM parquet_kv_metadata(?)", [str(path)]).fetchall())
        return names, rows, keys

    import pyarrow.parquet as pq

    table = pq.read_table(path)
    names = tuple(table.column_names)
    return names, [tuple(row[name] for name in names) for row in table.to_pylist()], table.schema.metadata


class TabularProvenanceTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        sim = Simulator(0)
        recipe = Recipe("Data exchange", 2, (Step("scope", "capture", {}), Step("gw", "measure", {})))
        status, detail, self.run = run_recipe(recipe, sim.discover([])[0], sim, self.root / "archive" / "demo",
                                              Event(), lambda *_: None)
        self.assertEqual(status, "completed", detail)
        self.source = self.run / "results.csv"

    def cli(self, *args):
        stdout = StringIO()
        with redirect_stdout(stdout):
            code = main(list(map(str, args)))
        return code, json.loads(stdout.getvalue())

    def test_table_schema_provenance_and_external_metadata_match(self):
        external = self.root / "external's notes.json"
        external.write_text(json.dumps({"external_id": "Опыт №4", "conditions": {"temperature_C": 24.5},
                                        "labels": ["bench", "sample"], "note": "a;b\nquoted 'value'"},
                                       ensure_ascii=False), encoding="utf-8-sig")
        raw_hash = file_digest(self.source)
        code, first = self.cli("import-metadata", self.run, external)
        self.assertEqual(code, 0)
        self.assertTrue(first["added"])
        code, again = self.cli("import-metadata", self.run, external)
        self.assertEqual(code, 0)
        self.assertFalse(again["added"])
        self.assertEqual(first["results_sha256"], raw_hash)
        self.assertEqual(file_digest(external), first["source_sha256"])
        self.assertEqual(file_digest(self.source), raw_hash)

        destination = self.root / "export's files"
        code, batch = self.cli("export", self.run, "--output", destination,
                               "--kind", "csv", "--kind", "parquet", "--kind", "provenance")
        self.assertEqual(code, 0, batch)
        self.assertEqual(len(batch["provenance_files"]), 3)
        files = {entry["kind"]: destination / entry["output"] for entry in batch["entries"]}
        with files["csv"].open(encoding="utf-8-sig", newline="") as stream:
            header, *csv_rows = csv.reader(stream, delimiter=";")
        names, parquet_rows, footer = parquet_details(files["parquet"])
        self.assertEqual(tuple(header), names)
        self.assertEqual(csv_rows, [["" if cell is None else str(cell) for cell in row] for row in parquet_rows])
        self.assertTrue(any(row[names.index("value_number")] is not None for row in parquet_rows))
        self.assertTrue(any(row[names.index("x")] is not None for row in parquet_rows))
        self.assertEqual(footer[b"rfe_schema"], b"2")

        cargo = json.loads(footer[b"rfe_metadata"])
        for kind in ("csv", "parquet"):
            path = files[kind]
            provenance = json.loads(path.with_name(path.name + ".provenance.json").read_text(encoding="utf-8"))
            self.assertEqual([field["name"] for field in provenance["measurement_schema"]["columns"]], header)
            self.assertEqual(provenance["assets"]["results.csv"]["sha256"], raw_hash)
            self.assertEqual(provenance["assets"]["results.csv"]["status"], "verified")
            self.assertTrue(any(device["transport"] == "demo" for device in provenance["origin"]["devices"]))
            [attachment] = provenance["external_metadata"]
            self.assertEqual(attachment["source_sha256"], first["source_sha256"])
            self.assertEqual(attachment["fields"]["note"], "a;b\nquoted 'value'")
            self.assertTrue(attachment["matches_results"])
            self.assertEqual(provenance["export"]["sha256"], file_digest(path))
            self.assertEqual(cargo["provenance"]["origin"], provenance["origin"])
        standalone = json.loads(files["provenance"].read_text(encoding="utf-8"))
        self.assertEqual(standalone["kind"], "rfe_provenance")
        self.assertEqual(standalone["external_metadata"], cargo["provenance"]["external_metadata"])

    def test_rejects_bad_metadata_and_preserves_existing_exports(self):
        source = self.root / "invalid.json"
        for bad in ('{"id":"a","id":"b"}', '{"value":NaN}', '["not an object"]'):
            source.write_text(bad, encoding="utf-8")
            with self.assertRaises(ValueError):
                import_external_metadata(self.run, source)
        self.assertFalse((self.run / "external-metadata.json").exists())
        selector = ExportSelection(next(series for series in index_run(self.run) if series.trace), 2)
        output = self.root / "filtered.csv"
        export_csv(self.run, output, selection=selector)
        provenance = output.with_name(output.name + ".provenance.json")
        before = output.read_bytes(), provenance.read_bytes()
        with output.open(encoding="utf-8-sig", newline="") as stream:
            records = list(csv.DictReader(stream, delimiter=";"))
        self.assertEqual({row["cycle"] for row in records}, {"2"})
        self.assertGreater(int(records[0]["row_index"]), 1200)
        with self.assertRaises(ValueError):
            export_csv(self.run, self.source)
        with self.assertRaises(ValueError):
            export_csv(self.run, output, selection=ExportSelection(selector.series, 1000))
        self.assertEqual((output.read_bytes(), provenance.read_bytes()), before)

        # If publishing the data fails after replacing its sidecar, the previous sidecar is restored.
        original_replace = Path.replace

        def fail_payload(path, destination):
            if Path(destination) == output:
                raise PermissionError("test publication failure")
            return original_replace(path, destination)

        with patch.object(Path, "replace", new=fail_payload), self.assertRaises(PermissionError):
            export_csv(self.run, output)
        self.assertEqual((output.read_bytes(), provenance.read_bytes()), before)

        source.write_text('{"external_id":"unchanged evidence"}', encoding="utf-8")
        import_external_metadata(self.run, source)
        with self.source.open("ab") as stream:
            stream.write(b"\r\n")
        lineage = self.root / "changed.json"
        export_provenance(self.run, lineage)
        data = json.loads(lineage.read_text(encoding="utf-8"))
        self.assertEqual(data["assets"]["results.csv"]["status"], "changed")
        self.assertFalse(data["external_metadata"][0]["matches_results"])
