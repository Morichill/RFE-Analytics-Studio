import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from studio.file_io import atomic_json
from studio.project_format import MANIFEST
from studio.releases import LAUNCHERS, archive_build, build_id, check_update, install, inventory, read_pointer, rollback, verify_build


def bundle(root, version, architecture="win-amd64"):
    from studio.file_io import file_digest

    machine = {"win-amd64": 0x8664, "win-arm64": 0xAA64}[architecture]
    header = bytearray(64)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 60, 64)
    image = header + b"PE\0\0" + struct.pack("<H", machine)
    for name in ("runtime/python.exe", "runtime/pythonw.exe", "packages/PySide6/Qt6Core.dll"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(image)
    (root / "studio").mkdir()
    for name in ("studio/__main__.py", "runtime/python313._pth", "runtime/python313.zip",
                 "offline-components.json", *LAUNCHERS):
        (root / name).write_text("fixture", encoding="utf-8")
    data = {"schema": 2, "version": version, "platform": architecture, "project_schema": [3], "python": "3.13",
            "files": {name: file_digest(path) for name, path in inventory(root)}}
    data["build_id"] = build_id(data)
    atomic_json(root / "release.json", data)
    return root


class WindowsReleaseTests(unittest.TestCase):
    def test_incompatible_archived_run_keeps_current_version_and_data(self):
        from studio.archive_compatibility import FORMATS

        with TemporaryDirectory() as work, patch("studio.releases.native_platform", return_value="win-amd64"):
            root = Path(work)
            first = bundle(root / "first", "1.11.0")
            second = bundle(root / "second", "1.11.1")
            location = root / "installed"
            install(first, location)
            manifest = second / "release.json"
            build = json.loads(manifest.read_text(encoding="utf-8"))
            build["archive_formats"] = FORMATS
            build["build_id"] = build_id(build)
            atomic_json(manifest, build)
            archive = root / "selected output"
            run = archive / "demo" / "example"
            run.mkdir(parents=True)
            record = run / "manifest.json"
            atomic_json(record, {"schema_version": 999})
            pointer = location / "active.json"
            before = (pointer.read_bytes(), record.read_bytes())
            report = check_update(second, location, archive=archive)["archives"]
            self.assertFalse(report["compatible"])
            self.assertEqual(report["format_source"], "release")
            self.assertEqual(Path(report["issues"][0]["path"]), record.resolve())
            with self.assertRaisesRegex(ValueError, "manifest.json"):
                install(second, location, archive=archive)
            self.assertFalse((location / "versions" / "1.11.1").exists())
            self.assertEqual((pointer.read_bytes(), record.read_bytes()), before)

    def test_deterministic_zip_and_same_version_conflict(self):
        from studio.file_io import file_digest

        with TemporaryDirectory() as work, patch("studio.releases.native_platform", return_value="win-amd64"):
            root = Path(work)
            source = bundle(root / "source", "1.9.0")
            install(source, root / "installed")
            first = archive_build(source, root / "a.zip")
            (source / "offline-components.json").touch()
            second = archive_build(source, root / "b.zip")
            self.assertEqual(file_digest(first), file_digest(second))
            with ZipFile(second) as archive:
                archive.extractall(root / "expanded")
                self.assertEqual(archive.testzip(), None)
            original = verify_build(root / "expanded")
            self.assertEqual(check_update(root / "expanded", root / "installed")["change"], "same")

            changed = source / "offline-components.json"
            changed.write_text("changed build", encoding="utf-8")
            original["files"][changed.name] = file_digest(changed)
            original["build_id"] = build_id(original)
            atomic_json(source / "release.json", original)
            self.assertEqual(check_update(source, root / "installed")["change"], "conflict")
            with self.assertRaisesRegex(ValueError, "с другим составом"):
                install(source, root / "installed")

    def test_interruption_preserves_old_pointer_and_rollback_checks_project(self):
        with TemporaryDirectory() as work, patch("studio.releases.native_platform", return_value="win-amd64"):
            root = Path(work)
            first = bundle(root / "first", "1.8.0")
            second = bundle(root / "second", "1.8.1")
            location = root / "installed"
            pointer = location / "active.json"
            install(first, location)
            before = pointer.read_bytes()
            self.assertEqual(check_update(second, location)["change"], "update")

            def interrupted(source, target, _):
                target.mkdir()
                (target / "partial.dat").write_text("unfinished", encoding="utf-8")
                raise OSError("copy interrupted")

            with patch("studio.releases.copy_release", side_effect=interrupted), self.assertRaisesRegex(OSError, "interrupted"):
                install(second, location)
            self.assertEqual(pointer.read_bytes(), before)
            self.assertFalse((location / "versions" / "1.8.1").exists())
            self.assertFalse(list((location / "versions").glob(".rfe-stage-*")))
            install(second, location)
            install(second, location)
            self.assertEqual(read_pointer(pointer)["previous"], "1.8.0")
            data = location / "Data"
            data.mkdir()
            atomic_json(data / MANIFEST, {"version": 4})
            with self.assertRaisesRegex(ValueError, "несовместима"):
                rollback(location)
            self.assertEqual(read_pointer(pointer)["version"], "1.8.1")
            atomic_json(data / MANIFEST, {"version": 3})
            self.assertEqual(rollback(location), "1.8.0")
            events = [json.loads(row) for row in (location / "install-log.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([(row["action"], row["stage"]) for row in events if row["stage"] == "failed"],
                             [("install", "failed"), ("rollback", "failed")])

    def test_bundle_rejects_modified_binary_and_wrong_architecture(self):
        with TemporaryDirectory() as work, patch("studio.releases.native_platform", return_value="win-amd64"):
            root = bundle(Path(work) / "arm", "1.8.1", "win-arm64")
            with self.assertRaisesRegex(ValueError, "win-arm64"):
                verify_build(root)
            self.assertEqual(verify_build(root, copy_safe=True, check_host=False)["platform"], "win-arm64")
            (root / "packages/PySide6/Qt6Core.dll").write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError, "Qt6Core.dll"):
                verify_build(root, copy_safe=True, check_host=False)
