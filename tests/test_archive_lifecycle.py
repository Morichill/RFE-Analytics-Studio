import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from studio.archive_backup import BACKUP, load_backup
from studio.archive_catalog import ArchiveCatalog
from studio.archive_compatibility import FORMATS, check_archives, repair_recording_path
from studio.archive_links import REGISTRY, link_key
from studio.experiment import Recipe, Step, run_recipe
from studio.file_io import atomic_json
from studio.lifecycle import (BackupPlan, Retention, create_backup, locate_recording, move_recording, read_pointer,
                              restore_backup, restore_project, set_retention, stored_retention)
from studio.model import Cancelled
from studio.performance import read_recording_parts
from studio.projects import load_project, prepare_project
from studio.recording import RecordingPlan, run_recording
from studio.recording_path_history import recording_path_history, undo_chain
from studio.report_redaction import RedactionPlan, anonymize_report
from studio.reports import ReportOptions, build_report, report_html
from studio.simulator import Simulator
from studio.stands import Stand


class ArchiveLifecycleTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.project = prepare_project(self.root / "Проект источник", "Проект источник")
        self.sim = Simulator(0)
        self.devices, _ = self.sim.discover(())
        self.recipe = Recipe("Проект с ID CASE-091", 1, (Step("gw", "measure", {}),))

    def run_archive(self):
        state, _, location = run_recipe(self.recipe, self.devices, self.sim, self.project.archive / "demo",
                                        Event(), lambda *_: None)
        self.assertEqual(state, "completed")
        return location

    def recording(self):
        state, _, location = run_recording(self.recipe, RecordingPlan(interval_s=0.05, count=3, rotate_mib=0.001),
                                          self.devices, self.sim, self.project.archive, Event(), lambda *_: None,
                                          Stand("source", "Стенд"))
        self.assertEqual(state, "completed")
        return location

    def test_update_preflight_verifies_external_recording_and_reports_unavailable_files(self):
        recording = self.recording()
        medium = self.root / "Внешнее хранилище"
        medium.mkdir()
        target = move_recording(recording, medium, 0, "2099-12-31")
        pointer_path = recording / "recording-location.json"
        pointer_bytes = pointer_path.read_bytes()

        def preflight():
            return check_archives(projects=(self.project.root,))

        result = preflight()
        self.assertTrue(result["compatible"], result)
        [verified] = result["external_recordings"]
        self.assertEqual(verified["verified"], ["manifest", "parts", "tree"])
        self.assertEqual(verified["resolved_path"], str(target))
        parts = sorted(target.glob("part-*.jsonl"))
        self.assertEqual(verified["parts_checked"], len(parts))

        manifest_path = target / "recording.json"
        manifest_bytes = manifest_path.read_bytes()
        atomic_json(manifest_path, {**json.loads(manifest_bytes), "version": 999})
        result = preflight()
        self.assertFalse(result["compatible"])
        self.assertIn("999", result["issues"][0]["message"])
        manifest_path.write_bytes(manifest_bytes + b"\n")
        self.assertIn("SHA-256", preflight()["issues"][0]["message"])
        manifest_path.write_bytes(manifest_bytes)

        part = parts[0]
        payload = part.read_bytes()
        part.write_bytes(bytes((payload[0] ^ 1,)) + payload[1:])
        result = preflight()
        self.assertFalse(result["compatible"])
        self.assertEqual(result["issues"][0]["path"], str(part))
        self.assertIn("SHA-256", result["issues"][0]["message"])
        part.write_bytes(payload)

        extra = target / "unexpected.json"
        atomic_json(extra, {"changed": True})
        result = preflight()
        self.assertFalse(result["compatible"])
        self.assertIn("дерева", result["issues"][0]["message"])
        extra.unlink()

        part.unlink()
        result = preflight()
        self.assertFalse(result["compatible"])
        self.assertEqual(result["unavailable_paths"], [str(part)])
        self.assertEqual(result["external_recordings"][0]["status"], "unavailable")
        part.write_bytes(payload)

        relocated = self.project.archive / "cold-storage" / recording.name
        relocated.parent.mkdir()
        target.rename(relocated)
        result = preflight()
        self.assertFalse(result["compatible"])
        self.assertEqual(result["unavailable_paths"], [str(target)])
        atomic_json(self.project.archive / REGISTRY, {"schema": 1, "links": {
            link_key(str(target)): relocated.relative_to(self.project.archive).as_posix()
        }})
        result = preflight()
        self.assertTrue(result["compatible"], result)
        self.assertEqual(result["unavailable_paths"], [])
        self.assertEqual(result["external_recordings"][0]["resolved_path"], str(relocated))
        self.assertEqual(pointer_path.read_bytes(), pointer_bytes)

        legacy = json.loads(pointer_bytes)
        legacy["schema"] = 1
        legacy.pop("tree_sha256")
        atomic_json(pointer_path, legacy)
        result = preflight()
        self.assertTrue(result["compatible"], result)
        self.assertEqual(result["external_recordings"][0]["verified"], ["manifest", "parts"])
        self.assertEqual(result["warnings"][0]["path"], str(relocated))

    def test_update_report_relinks_only_a_verified_external_recording(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication

        from studio.app import Studio
        from studio.archive_preflight_dialog import ArchivePreflightDialog
        from studio.localized_widgets import QPlainTextEdit, QPushButton

        recording = self.recording()
        medium = self.root / "Old drive"
        medium.mkdir()
        old = move_recording(recording, medium, 0, "2099-12-31")
        new = self.root.resolve() / "Новое расположение"
        old.rename(new)
        bad = shutil.copytree(new, new.with_name("Damaged copy"))
        part = next(bad.glob("part-*.jsonl"))
        part.write_bytes(part.read_bytes() + b"\n")
        pointer = recording / "recording-location.json"
        original = json.loads(pointer.read_bytes())

        app = QApplication.instance() or QApplication([])
        settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        with patch("studio.app.QSettings", return_value=settings):
            window = Studio(demo=True, initial_scan=False, project=self.project, ui_language="ru")
        checks, views = [], []

        def preflight():
            checks.append("candidate")
            return {"available": "1.11.1", "archive_formats": FORMATS,
                    "archives": check_archives(projects=(self.project.root,))}

        def work_dialog(dialog):
            view = json.loads(dialog.findChild(QPlainTextEdit).toPlainText())
            views.append((view, json.loads(pointer.read_bytes())))
            if len(views) == 1:
                next(button for button in dialog.findChildren(QPushButton)
                     if button.text() == "Повторить проверку").click()
            elif len(views) in (2, 3):
                dialog.path.setText(str(bad if len(views) == 2 else new))
                next(button for button in dialog.findChildren(QPushButton)
                     if button.text() == "Проверить и сохранить путь").click()
            return dialog.result()

        try:
            with patch.object(ArchivePreflightDialog, "exec", new=work_dialog):
                window.start_archive_preflight("release_update_check", preflight)
                until = monotonic() + 20
                while len(views) < 4 and monotonic() < until:
                    app.processEvents()
            self.assertEqual(len(views), 4, views)
            self.assertEqual(checks, ["candidate"] * 3)
            initial = views[0][0]["archives"]
            self.assertEqual(initial["unavailable_paths"], [str(old)])
            failed = views[2][0]["path_check"]
            self.assertFalse(failed["saved"])
            self.assertEqual(failed["issues"][0]["path"], str(part))
            self.assertEqual(views[2][1], original)
            final = views[3][0]
            self.assertTrue(final["path_check"]["saved"])
            self.assertEqual(final["report"]["available"], "1.11.1")
            self.assertTrue(final["report"]["archives"]["compatible"])
            self.assertEqual(final["report"]["archives"]["unavailable_paths"], [])
            self.assertEqual(json.loads(pointer.read_bytes()), {**original, "target": str(new)})
            self.assertEqual(locate_recording(recording), new)
            with recording_path_history(self.project.archive) as history:
                report = history.report()
            self.assertIsNone(report["undo_batch"])
            [single] = report["operations"]
            self.assertEqual(single["kind"], "single")
            self.assertEqual(single["entries"][0]["old_path"], str(old))
            self.assertEqual(single["entries"][0]["new_path"], str(new))
            with self.assertRaisesRegex(ValueError, "Указатель записи изменился"):
                repair_recording_path(initial["external_recordings"][0], new)
        finally:
            window.close()
            app.processEvents()

    def test_update_report_batch_preview_saves_only_chosen_copies_after_recheck(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings, Qt
        from PySide6.QtWidgets import QApplication

        from studio.app import Studio
        from studio.archive_preflight_dialog import (ArchivePreflightDialog, RecordingPathConfirmation,
                                                     RecordingPathHistoryDialog, RecordingPathRestoreConfirmation,
                                                     RecordingPathRetryConfirmation,
                                                     RecordingPathUndoChainDialog, RecordingPathUndoDialog,
                                                     RecordingPathUndoResultDialog)
        from studio.localized_widgets import (QCheckBox, QComboBox, QFileDialog, QLabel, QPlainTextEdit,
                                              QPushButton, QTableWidget)

        base = self.root.resolve()
        medium = base / "Old drive"
        medium.mkdir()
        search = base / "Восстановленные копии"
        nested = search / "2024" / "January"
        nested.mkdir(parents=True)
        recordings = {name: self.recording() for name in ("unique", "ambiguous", "damaged", "missing", "skip", "stay")}
        originals, targets = {}, {}
        for name, recording in recordings.items():
            path = move_recording(recording, medium, 0, "2099-12-31")
            originals[name] = (recording / "recording-location.json").read_bytes()
            targets[name] = path.rename(base / name if name == "missing" else nested / name)
        duplicate = shutil.copytree(targets["ambiguous"], search / "duplicate")
        bad_copy = shutil.copytree(targets["unique"], search / "damaged replica")
        for folder in (bad_copy, targets["damaged"]):
            part = next(folder.glob("part-*.jsonl"))
            part.write_bytes(part.read_bytes() + b"\n")

        app = QApplication.instance() or QApplication([])
        settings = QSettings(str(base / "settings.ini"), QSettings.Format.IniFormat)
        with patch("studio.app.QSettings", return_value=settings):
            window = Studio(demo=True, initial_scan=False, project=self.project, ui_language="ru")
        views = []
        confirmations = []

        def preflight():
            return {"available": "1.11.1", "archive_formats": FORMATS,
                    "archives": check_archives(projects=(self.project.root,))}

        def confirm_paths(dialog):
            table = dialog.findChild(QTableWidget)
            actual = {tuple(table.item(row, column).text() for column in range(3))
                      for row in range(table.rowCount())}
            self.assertEqual(actual, {
                (recordings[name].name, json.loads(originals[name])["target"], str(target))
                for name, target in (("unique", targets["unique"]), ("ambiguous", duplicate),
                                     ("skip", targets["skip"]), ("stay", targets["stay"]))
            })
            cancel, confirm = (next(button for button in dialog.findChildren(QPushButton) if button.text() == label)
                               for label in ("Отменить сохранение", "Подтвердить сохранение"))
            self.assertTrue(cancel.isDefault())
            confirmations.append(actual)
            (cancel if len(confirmations) == 1 else confirm).click()
            return dialog.result()

        def work_dialog(dialog):
            views.append(json.loads(dialog.findChild(QPlainTextEdit).toPlainText()))
            if len(views) == 1:
                next(button for button in dialog.findChildren(QPushButton)
                     if button.text() == "Предпросмотр поиска…").click()
            elif len(views) == 2:
                for name, recording in recordings.items():
                    self.assertEqual((recording / "recording-location.json").read_bytes(), originals[name])
                table = dialog.findChild(QTableWidget)
                save = next(button for button in dialog.findChildren(QPushButton)
                            if button.text() == "Проверить и сохранить выбранные пути")
                self.assertFalse(save.isEnabled())
                indices = {table.item(i, 0).text(): i for i in range(table.rowCount())}
                rows = {name: indices[json.loads(raw)["target"]] for name, raw in originals.items()}
                status_filter = next(box for box in dialog.findChildren(QComboBox)
                                     if box.accessibleName() == "Фильтр по статусу")
                bulk = next(button for button in dialog.findChildren(QPushButton)
                            if button.text() == "Выбрать все однозначные совпадения")
                clear = next(button for button in dialog.findChildren(QPushButton)
                             if button.text() == "Снять весь выбор")
                selected_only = next(box for box in dialog.findChildren(QCheckBox)
                                     if box.text() == "Только выбранные")
                count = next(label for label in dialog.findChildren(QLabel)
                             if label.text() == "Выбрано записей · 0")
                self.assertFalse(clear.isEnabled())
                for status, visible in (("ambiguous", {"ambiguous"}), ("not_found", {"missing"}),
                                        ("unverified", {"damaged"}), ("verified", {"unique", "skip", "stay"})):
                    status_filter.setCurrentIndex(status_filter.findData(status))
                    self.assertEqual({name for name, i in rows.items() if not table.isRowHidden(i)}, visible)
                status_filter.setCurrentIndex(status_filter.findData("ambiguous"))
                bulk.click()
                ambiguous = table.cellWidget(rows["ambiguous"], 2)
                self.assertIsNone(ambiguous.currentData())
                self.assertEqual(dialog.batch_choices, {
                    str(recordings[name] / "recording-location.json"): str(targets[name])
                    for name in ("unique", "skip", "stay")
                })
                ambiguous.setCurrentIndex(ambiguous.findData(str(duplicate)))
                bulk.click()
                self.assertEqual(count.text(), "Выбрано записей · 4")
                selected_only.setChecked(True)
                self.assertEqual({name for name, i in rows.items() if not table.isRowHidden(i)}, {"ambiguous"})
                status_filter.setCurrentIndex(0)
                self.assertEqual({name for name, i in rows.items() if not table.isRowHidden(i)},
                                 {"unique", "ambiguous", "skip", "stay"})
                skip = table.cellWidget(rows["skip"], 2)
                skip.setCurrentIndex(0)
                self.assertTrue(table.isRowHidden(rows["skip"]))
                self.assertEqual(count.text(), "Выбрано записей · 3")
                status_filter.setCurrentIndex(status_filter.findData("ambiguous"))
                clear.click()
                self.assertEqual(count.text(), "Выбрано записей · 0")
                self.assertEqual(dialog.batch_choices, {})
                self.assertTrue(all(table.isRowHidden(i) for i in rows.values()))
                self.assertFalse(clear.isEnabled())
                self.assertFalse(save.isEnabled())
                self.assertIsNone(table.cellWidget(rows["unique"], 2).currentData())
                self.assertIsNone(ambiguous.currentData())
                selected_only.setChecked(False)
                status_filter.setCurrentIndex(0)
                self.assertFalse(any(table.isRowHidden(i) for i in rows.values()))
                ambiguous.setCurrentIndex(ambiguous.findData(str(duplicate)))
                bulk.click()
                status_filter.setCurrentIndex(status_filter.findData("ambiguous"))
                save.click()
                self.assertEqual(len(confirmations), 1)
                self.assertIsNone(dialog.batch_selection)
                self.assertEqual(count.text(), "Выбрано записей · 4")
                self.assertTrue(table.isRowHidden(rows["unique"]))
                self.assertEqual(ambiguous.currentData(), str(duplicate))
                for name, recording in recordings.items():
                    self.assertEqual((recording / "recording-location.json").read_bytes(), originals[name])
                part = next(targets["unique"].glob("part-*.jsonl"))
                part.write_bytes(part.read_bytes() + b"\n")
                save.click()
            return dialog.result()

        try:
            with (patch.object(ArchivePreflightDialog, "exec", new=work_dialog),
                  patch.object(RecordingPathConfirmation, "exec", new=confirm_paths),
                  patch.object(QFileDialog, "getExistingDirectory", return_value=str(search))):
                window.start_archive_preflight("release_update_check", preflight)
                until = monotonic() + 25
                while len(views) < 3 and monotonic() < until:
                    app.processEvents()
            self.assertEqual(len(views), 3)
            self.assertEqual(len(confirmations), 2)
            preview = views[1]["path_check"]["preview"]
            by_pointer = {Path(row["pointer"]).parent: row for row in preview["recordings"]}
            self.assertEqual(by_pointer[recordings["unique"]]["status"], "verified")
            self.assertEqual(by_pointer[recordings["unique"]]["rejected_paths"][0]["path"], str(bad_copy))
            multiple = by_pointer[recordings["ambiguous"]]
            self.assertEqual(multiple["status"], "ambiguous")
            self.assertEqual(set(multiple["verified_paths"]), {str(targets["ambiguous"]), str(duplicate)})
            self.assertEqual(by_pointer[recordings["damaged"]]["status"], "unverified")
            self.assertEqual(by_pointer[recordings["missing"]]["status"], "not_found")
            final = views[2]
            result = final["path_check"]["batch_result"]
            self.assertEqual((result["saved"], result["total"]), (3, 4))
            failed = next(row for row in result["recordings"] if not row["saved"])
            self.assertEqual(Path(failed["pointer"]).parent, recordings["unique"])
            self.assertEqual(locate_recording(recordings["ambiguous"]), duplicate)
            for name in ("unique", "damaged", "missing"):
                self.assertEqual((recordings[name] / "recording-location.json").read_bytes(), originals[name])
            self.assertEqual(final["report"]["available"], "1.11.1")
            self.assertFalse(final["report"]["archives"]["compatible"])
            self.assertEqual(len(final["report"]["archives"]["unavailable_paths"]), 3)
            pointer = recordings["ambiguous"] / "recording-location.json"
            skip_pointer = recordings["skip"] / "recording-location.json"
            stay_pointer = recordings["stay"] / "recording-location.json"
            saved = json.loads(pointer.read_bytes())
            stay_saved = json.loads(stay_pointer.read_bytes())
            stay_changed = {**stay_saved, "target": str(self.root / "Moved after preview")}
            with recording_path_history(self.project.archive) as history:
                report = history.report()
                batch_id = report["undo_batch"]
                self.assertEqual(report["undo_count"], 3)
                self.assertIn({
                    "pointer": str(pointer), "old_path": json.loads(originals["ambiguous"])["target"],
                    "new_path": str(duplicate), "status": "saved",
                }, report["operations"][0]["entries"])
                pointer.unlink()
                unavailable = next(row for row in history.preview_undo(batch_id)["rows"] if row["pointer"] == str(pointer))
                self.assertIsNone(unavailable["current_path"])
                self.assertTrue(unavailable["conflict"])
                changed = {**saved, "target": str(targets["ambiguous"])}
                atomic_json(pointer, changed)

            undo_buttons = []
            previews = []
            restore_confirmations = []
            undo_results = []
            chains = []

            def open_history(dialog):
                button = next(button for button in dialog.findChildren(QPushButton)
                              if button.text() == "Предпросмотр отмены пакетного сохранения…")
                undo_buttons.append(button.isEnabled())
                if len(undo_buttons) == 1:
                    button.click()
                else:
                    table = dialog.findChild(QTableWidget)
                    selected = table.selectedItems()
                    self.assertTrue(selected)
                    focused = selected[0].row()
                    self.assertEqual(table.item(focused, 1).text(), "Повторная попытка отмены")
                    self.assertEqual(table.item(focused, 2).text(), recordings["stay"].name)
                    status = "Конфликт" if len(undo_buttons) == 2 else "Восстановлено"
                    self.assertEqual(table.item(focused, 5).text(), status)
                    chain_button = next(button for button in dialog.findChildren(QPushButton)
                                        if button.text() == "Открыть цепочку отмены")
                    self.assertTrue(chain_button.isEnabled())
                    if len(undo_buttons) == 2:
                        original = next(i for i in range(table.rowCount())
                                        if table.item(i, 1).text() == "Отмена сохранения")
                        table.setCurrentCell(original, 0)
                        chain_button.click()
                return dialog.result()

            def open_chain(dialog):
                summary, attempts = dialog.findChildren(QTableWidget)
                self.assertEqual(summary.rowCount(), 2)
                recovered = len(chains) == 2
                self.assertEqual({summary.item(i, 1).text(): (summary.item(i, 2).text(), summary.item(i, 3).text())
                                  for i in range(summary.rowCount())}, {
                    recordings[name].name: (json.loads(originals[name])["target"],
                                            "Восстановлено" if name == "skip" or recovered else "Конфликт")
                    for name in ("skip", "stay")
                })
                sequence = [(attempts.item(i, 0).text(), attempts.item(i, 3).text())
                            for i in range(attempts.rowCount())]
                expected = [("1", "Восстановлено"), ("1", "Конфликт"), ("2", "Конфликт"),
                            ("3", "Конфликт"), ("4", "Восстановлено")]
                self.assertCountEqual(sequence, expected[:3 + len(chains)])
                self.assertEqual([number for number, _ in sequence], sorted(number for number, _ in sequence))
                chains.append(sequence)
                retry = next(button for button in dialog.findChildren(QPushButton)
                             if button.text() == "Повторить для оставшихся конфликтов")
                retry_selected = next(button for button in dialog.findChildren(QPushButton)
                                      if button.text() == "Повторить для выбранных")
                conflicts_only = next(box for box in dialog.findChildren(QCheckBox)
                                      if box.text() == "Только оставшиеся конфликты")
                self.assertFalse(retry_selected.isEnabled())
                conflicts_only.setChecked(True)
                self.assertEqual({summary.item(i, 1).text() for i in range(summary.rowCount())
                                  if not summary.isRowHidden(i)}, set() if recovered else {recordings["stay"].name})
                self.assertEqual(retry.isEnabled(), not recovered)
                if not recovered:
                    self.assertEqual(json.loads(stay_pointer.read_bytes()), stay_changed)
                    if len(chains) == 2:
                        atomic_json(stay_pointer, stay_saved)
                        row = next(i for i in range(summary.rowCount())
                                   if summary.item(i, 1).text() == recordings["stay"].name)
                        summary.item(row, 0).setCheckState(Qt.CheckState.Checked)
                        conflicts_only.setChecked(False)
                        self.assertTrue(retry_selected.isEnabled())
                        retry_selected.click()
                    else:
                        retry.click()
                return dialog.result()

            def confirm_restore(dialog):
                table = dialog.findChild(QTableWidget)
                self.assertEqual(table.horizontalHeaderItem(1).text(), "Текущий путь")
                self.assertEqual(table.horizontalHeaderItem(2).text(), "Восстанавливаемый путь")
                names = ("skip", "stay")
                actual = {tuple(table.item(row, column).text() for column in range(3))
                          for row in range(table.rowCount())}
                self.assertEqual(actual, {
                    (recordings[name].name, str(targets[name]), json.loads(originals[name])["target"])
                    for name in names
                })
                buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
                self.assertTrue(buttons["Отменить восстановление"].isDefault())
                button = "Отменить восстановление" if not restore_confirmations else "Подтвердить восстановление"
                restore_confirmations.append(actual)
                buttons[button].click()
                if len(restore_confirmations) == 2:
                    atomic_json(stay_pointer, stay_changed)
                return dialog.result()

            def open_undo_preview(dialog):
                table = dialog.findChild(QTableWidget)
                self.assertEqual(table.rowCount(), 3)
                rows = {table.item(i, 1).text(): i for i in range(table.rowCount())}
                conflict = rows[recordings["ambiguous"].name]
                self.assertEqual(table.item(conflict, 3).text(), json.loads(originals["ambiguous"])["target"])
                buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
                confirm = buttons["Восстановить выбранные пути"]
                self.assertFalse(confirm.isEnabled())
                self.assertEqual(table.item(conflict, 2).text(), changed["target"])
                self.assertEqual(table.item(conflict, 4).text(), "Конфликт")
                self.assertFalse(table.item(conflict, 0).flags() & Qt.ItemFlag.ItemIsUserCheckable)
                conflicts_only = next(box for box in dialog.findChildren(QCheckBox)
                                      if box.text() == "Только конфликты")
                selected_only = next(box for box in dialog.findChildren(QCheckBox)
                                     if box.text() == "Только выбранные")
                count = next(label for label in dialog.findChildren(QLabel)
                             if label.text() == "Выбрано записей · 0")
                clear = buttons["Снять весь выбор"]
                self.assertFalse(clear.isEnabled())
                conflicts_only.setChecked(True)
                self.assertEqual([i for i in range(table.rowCount()) if not table.isRowHidden(i)], [conflict])
                buttons["Выбрать все записи без конфликтов"].click()
                self.assertCountEqual(dialog.selected_pointers(), [str(skip_pointer), str(stay_pointer)])
                self.assertTrue(confirm.isEnabled())
                self.assertEqual(count.text(), "Выбрано записей · 2")
                selected_only.setChecked(True)
                self.assertTrue(all(table.isRowHidden(i) for i in range(table.rowCount())))
                confirm.click()
                self.assertEqual(dialog.result(), RecordingPathUndoDialog.DialogCode.Rejected)
                self.assertEqual(len(restore_confirmations), 1)
                self.assertTrue(conflicts_only.isChecked())
                self.assertTrue(selected_only.isChecked())
                self.assertCountEqual(dialog.selected_pointers(), [str(skip_pointer), str(stay_pointer)])
                self.assertEqual(locate_recording(recordings["skip"]), targets["skip"])
                self.assertEqual(locate_recording(recordings["stay"]), targets["stay"])
                conflicts_only.setChecked(False)
                self.assertTrue(table.isRowHidden(conflict))
                self.assertFalse(table.isRowHidden(rows[recordings["stay"].name]))
                self.assertCountEqual(dialog.selected_pointers(), [str(skip_pointer), str(stay_pointer)])
                conflicts_only.setChecked(True)
                clear.click()
                self.assertFalse(confirm.isEnabled())
                self.assertFalse(clear.isEnabled())
                self.assertEqual(count.text(), "Выбрано записей · 0")
                self.assertEqual(dialog.selected_pointers(), ())
                conflicts_only.setChecked(False)
                buttons["Выбрать все записи без конфликтов"].click()
                self.assertEqual(count.text(), "Выбрано записей · 2")
                self.assertTrue(confirm.isEnabled())
                previews.append(dialog.selected_pointers())
                confirm.click()
                return dialog.result()

            def open_undo_result(dialog):
                table = dialog.findChild(QTableWidget)
                rows = {table.item(i, 0).text(): i for i in range(table.rowCount())}
                buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
                retry = buttons["Повторить для пропущенных"]
                if not undo_results:
                    self.assertEqual(table.rowCount(), 2)
                    restored = rows[recordings["skip"].name]
                    self.assertEqual(table.item(restored, 1).text(), json.loads(originals["skip"])["target"])
                    self.assertEqual(table.item(restored, 2).text(), "Восстановлено")
                else:
                    self.assertEqual(set(rows), {recordings["stay"].name})
                retried = rows[recordings["stay"].name]
                self.assertEqual(table.item(retried, 1).text(), json.loads(originals["stay"])["target"])
                if len(undo_results) < 2:
                    self.assertTrue(retry.isEnabled())
                    self.assertEqual(table.item(retried, 2).text(), "Пропущено из-за конфликта")
                    self.assertIn("Указатель записи изменился после сохранения", table.item(retried, 3).text())
                    self.assertEqual(json.loads(stay_pointer.read_bytes()), stay_changed)
                    with recording_path_history(self.project.archive) as history:
                        operations = history.report()["operations"]
                        _, outcomes = undo_chain(operations, operations[0]["id"])
                    conflicts = [row for row in outcomes if row["status"] == "conflict"]
                    self.assertEqual([row["pointer"] for row in conflicts], [str(stay_pointer)])
                    self.assertTrue(conflicts[0]["message"])
                    if not undo_results:
                        retry.click()
                    else:
                        buttons["Открыть операцию в журнале"].click()
                undo_results.append(rows)
                return dialog.result()

            with (patch.object(RecordingPathHistoryDialog, "exec", new=open_history),
                  patch.object(RecordingPathUndoDialog, "exec", new=open_undo_preview),
                  patch.object(RecordingPathRestoreConfirmation, "exec", new=confirm_restore),
                  patch.object(RecordingPathUndoChainDialog, "exec", new=open_chain),
                  patch.object(RecordingPathRetryConfirmation, "exec",
                               return_value=RecordingPathRetryConfirmation.DialogCode.Accepted),
                  patch.object(RecordingPathUndoResultDialog, "exec", new=open_undo_result)):
                window.open_recording_path_history()
                until = monotonic() + 25
                while len(undo_buttons) < 3 and monotonic() < until:
                    app.processEvents()
            self.assertEqual(len(previews), 1)
            self.assertCountEqual(previews[0], [str(skip_pointer), str(stay_pointer)])
            self.assertEqual(len(restore_confirmations), 2)
            self.assertEqual(len(undo_results), 2)
            self.assertEqual(len(chains), 3)
            self.assertEqual(undo_buttons, [True, True, True])
            self.assertEqual(json.loads(skip_pointer.read_bytes()), json.loads(originals["skip"]))
            self.assertEqual(json.loads(stay_pointer.read_bytes()), json.loads(originals["stay"]))
            with recording_path_history(self.project.archive) as history:
                ready = history.preview_undo(batch_id)
                self.assertEqual([row["pointer"] for row in ready["rows"]], [str(pointer)])
                self.assertTrue(ready["rows"][0]["conflict"])
                report = history.report()
                with self.assertRaisesRegex(ValueError, "нет оставшихся конфликтов"):
                    history.retry_undo_chain(report["operations"][3]["id"])
            self.assertEqual(report["undo_count"], 1)
            undo, chain_retry, conflict_retry, partial, batch = report["operations"]
            self.assertEqual(undo["retry_of"], chain_retry["id"])
            self.assertEqual(chain_retry["retry_of"], conflict_retry["id"])
            self.assertEqual(conflict_retry["retry_of"], partial["id"])
            self.assertEqual((undo["kind"], undo["undo_of"]), ("undo", batch["id"]))
            self.assertEqual({row["pointer"]: row["status"] for row in undo["entries"]},
                             {str(stay_pointer): "saved"})
            self.assertEqual({row["pointer"]: row["status"] for row in conflict_retry["entries"]},
                             {str(stay_pointer): "conflict"})
            self.assertEqual({row["pointer"]: row["status"] for row in chain_retry["entries"]},
                             {str(stay_pointer): "conflict"})
            self.assertEqual({row["pointer"]: row["status"] for row in partial["entries"]},
                             {str(skip_pointer): "saved", str(stay_pointer): "conflict"})
            self.assertEqual(json.loads(pointer.read_bytes()), changed)
            self.assertEqual(json.loads(stay_pointer.read_bytes()), json.loads(originals["stay"]))
            self.assertFalse(check_archives(projects=(self.project.root,))["compatible"])
        finally:
            window.close()
            app.processEvents()

    def test_retry_skipped_previews_live_paths_and_can_cancel(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from studio.archive_preflight_dialog import RecordingPathRetryConfirmation, RecordingPathUndoResultDialog
        from studio.localized_widgets import QPushButton, QTableWidget

        app = QApplication.instance() or QApplication([])
        rows = [{"pointer": str(self.root / name / "recording-location.json"),
                 "status": status, "new_path": str(self.root / "restore" / name)}
                for name, status in (("saved", "saved"), ("missing", "conflict"), ("changed", "conflict"))]
        dialog = RecordingPathUndoResultDialog({"entries": rows}, None)
        self.addCleanup(dialog.close)
        pointer = Path(rows[-1]["pointer"])
        pointer.parent.mkdir()
        current = {"schema": 1, "target": str(self.root / "current"), "manifest_sha256": "0" * 64}
        atomic_json(pointer, current)
        observed = []

        def cancel(confirmation):
            table = confirmation.findChild(QTableWidget)
            observed.extend(tuple(table.item(i, j).text() for j in range(3)) for i in range(table.rowCount()))
            buttons = {button.text(): button for button in confirmation.findChildren(QPushButton)}
            buttons["Отменить повторную проверку"].click()
            return confirmation.result()

        dialog.show()
        retry = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Повторить для пропущенных")
        with patch.object(RecordingPathRetryConfirmation, "exec", new=cancel):
            retry.click()
        self.assertEqual(observed, [("missing", "Указатель недоступен", rows[1]["new_path"]),
                                    ("changed", current["target"], rows[2]["new_path"])])
        self.assertTrue(dialog.isVisible())
        self.assertEqual(json.loads(pointer.read_bytes()), current)
        with patch.object(RecordingPathRetryConfirmation, "exec", return_value=dialog.DialogCode.Accepted):
            retry.click()
        self.assertEqual(dialog.result(), dialog.RETRY)
        app.processEvents()

    def test_chain_retry_restores_only_selected_conflicts(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        from studio.archive_preflight_dialog import RecordingPathRetryConfirmation, RecordingPathUndoChainDialog
        from studio.localized_widgets import QCheckBox, QLabel, QPushButton, QTableWidget

        medium = self.root / "External storage"
        medium.mkdir()
        recordings = [self.recording(), self.recording()]
        pointers, before, saved = [], [], []
        with recording_path_history(self.project.archive) as history:
            batch_write = history.operation("batch")
            for recording in recordings:
                target = move_recording(recording, medium, 0, "2099-12-31")
                pointer = recording / "recording-location.json"
                original = json.loads(pointer.read_bytes())
                updated = {**original, "target": str(target.rename(target.with_name(target.name + "-moved")))}
                batch = batch_write(pointer, original, updated)
                atomic_json(pointer, {**updated, "target": str(target)})
                pointers.append(pointer)
                before.append(original)
                saved.append(updated)
            operation = history.undo(batch, list(map(str, pointers)))
            for pointer, updated in zip(pointers, saved):
                atomic_json(pointer, updated)
            attempts, outcomes = undo_chain(history.report()["operations"], operation)
            app = QApplication.instance() or QApplication([])
            dialog = RecordingPathUndoChainDialog(attempts, outcomes, None, can_retry=True)
            self.addCleanup(dialog.close)
            buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
            select_all = buttons["Выбрать все оставшиеся конфликты"]
            clear = buttons["Снять весь выбор"]
            retry = buttons["Повторить для выбранных"]
            retry_all = buttons["Повторить для оставшихся конфликтов"]
            count = next(label for label in dialog.findChildren(QLabel) if label.text() == "Выбрано записей · 0")
            self.assertFalse(clear.isEnabled())
            self.assertFalse(retry.isEnabled())
            dialog.findChild(QCheckBox).setChecked(True)
            select_all.click()
            self.assertEqual(count.text(), "Выбрано записей · 2")
            self.assertTrue(retry.isEnabled())
            clear.click()
            self.assertEqual(count.text(), "Выбрано записей · 0")
            self.assertFalse(retry.isEnabled())
            select_all.click()
            summary = dialog.findChild(QTableWidget)
            summary.item(1, 0).setCheckState(Qt.CheckState.Unchecked)
            pointers[1].unlink()
            confirmations = []

            def confirm_paths(confirmation):
                table = confirmation.findChild(QTableWidget)
                self.assertEqual(table.horizontalHeaderItem(1).text(), "Текущий путь")
                self.assertEqual(table.horizontalHeaderItem(2).text(), "Восстанавливаемый путь")
                actual = {tuple(table.item(row, column).text() for column in range(3))
                          for row in range(table.rowCount())}
                expected = {(recordings[0].name, saved[0]["target"], before[0]["target"])}
                if not confirmations:
                    expected.add((recordings[1].name, "Указатель недоступен", before[1]["target"]))
                self.assertEqual(actual, expected)
                buttons = {button.text(): button for button in confirmation.findChildren(QPushButton)}
                self.assertTrue(buttons["Отменить повторную проверку"].isDefault())
                button = "Подтвердить повторную проверку" if confirmations else "Отменить повторную проверку"
                confirmations.append(actual)
                buttons[button].click()
                return confirmation.result()

            with patch.object(RecordingPathRetryConfirmation, "exec", new=confirm_paths):
                retry_all.click()
                self.assertIsNone(dialog.retry_pointers)
                self.assertEqual(dialog.result(), dialog.DialogCode.Rejected)
                self.assertEqual(count.text(), "Выбрано записей · 1")
                self.assertTrue(dialog.findChild(QCheckBox).isChecked())
                self.assertEqual(json.loads(pointers[0].read_bytes()), saved[0])
                self.assertFalse(pointers[1].exists())
                atomic_json(pointers[1], saved[1])
                retry.click()
            self.assertEqual(len(confirmations), 2)
            self.assertEqual(dialog.retry_pointers, (str(pointers[0]),))
            history.retry_undo_chain(operation, dialog.retry_pointers)
            app.processEvents()
            report = history.report()
            _, outcomes = undo_chain(report["operations"], operation)
        self.assertEqual([row["status"] for row in outcomes], ["saved", "conflict"])
        self.assertEqual(json.loads(pointers[0].read_bytes()), before[0])
        self.assertEqual(json.loads(pointers[1].read_bytes()), saved[1])

    def test_project_backup_restores_index_and_preserves_conflicting_archive(self):
        source = self.run_archive()
        self.recipe.save(self.project.plans / "plan.json")
        (self.project.resources / "calibration.txt").write_text("calibration", encoding="utf-8")
        bad = self.run_archive()
        (bad / "results.csv").write_text("damaged", encoding="utf-8")
        destination = self.root / "Резерв"
        with patch("studio.archive_backup.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(OSError, "недостаточно"):
                create_backup(self.project.archive, BackupPlan(destination))
        self.assertFalse(list(destination.iterdir()))
        backup = create_backup(self.project.archive, BackupPlan(destination, project=self.project.root))
        snapshot = json.loads((backup / BACKUP).read_text(encoding="utf-8"))
        [skipped] = snapshot["skipped"]
        self.assertEqual(Path(skipped["path"]).name, bad.name)
        self.assertGreater(snapshot["bytes"], 0)
        new_project = self.root / "Восстановлен"
        self.assertEqual(restore_project(backup, new_project)[0]["status"], "restored")
        restored = load_project(new_project)
        self.assertTrue((restored.plans / "plan.json").is_file())
        self.assertTrue((restored.resources / "calibration.txt").is_file())
        [indexed] = ArchiveCatalog(restored.archive).query()
        self.assertFalse(indexed.error or indexed.missing)
        altered = restored.archive / "demo" / source.name / "results.csv"
        altered.write_text("do not overwrite", encoding="utf-8")
        self.assertEqual(restore_backup(backup, restored.archive)[0]["status"], "conflict")
        [copy] = restore_backup(backup, restored.archive, keep_both=True)
        self.assertEqual(copy["status"], "restored")
        self.assertEqual(altered.read_text(encoding="utf-8"), "do not overwrite")
        self.assertEqual(restore_backup(backup, restored.archive, keep_both=True)[0]["status"], "already_restored")
        self.assertTrue((restored.archive / copy["destination"] / "results.csv").is_file())
        snapshot["schema"] = 1
        snapshot.pop("project")
        atomic_json(backup / BACKUP, snapshot)
        self.assertEqual(restore_backup(backup, self.root / "legacy")[0]["status"], "restored")

    def test_unavailable_medium_and_interrupted_pointer_swap(self):
        recording = self.recording()
        target = self.root / "Носитель"
        target.mkdir()
        expires = "2099-12-31"
        set_retention(recording, Retention("2020-01-01", "Protocol requirement"))
        with self.assertRaisesRegex(ValueError, "overdue_protected"):
            move_recording(recording, target, 0, expires)
        set_retention(recording, Retention(expires, "Released", False))
        rename = Path.rename

        def interrupted(path, destination):
            if Path(destination) == recording:
                raise OSError("pointer publication interrupted")
            return rename(path, destination)

        with patch.object(Path, "rename", interrupted):
            with self.assertRaisesRegex(OSError, "interrupted"):
                move_recording(recording, target, 0, expires)
        self.assertEqual(read_recording_parts(locate_recording(recording))["records"], 3)
        moved = move_recording(recording, target, 0, expires)
        self.assertEqual(read_pointer(recording)["target"], str(moved))
        self.assertEqual(read_recording_parts(locate_recording(recording))["records"], 3)
        set_retention(recording, Retention("2020-01-01", "Original and derived files"))
        self.assertEqual(stored_retention(moved).state, "overdue_protected")
        detached = target.rename(self.root / "Носитель отключён")
        with self.assertRaisesRegex(ValueError, "недоступно"):
            locate_recording(recording)
        self.assertEqual(stored_retention(recording).state, "overdue_protected")
        detached.rename(target)
        backup = create_backup(self.project.archive, BackupPlan(self.root / "Резерв", with_runs=False))
        [row] = restore_backup(backup, self.root / "Restored")
        self.assertEqual(row["status"], "restored")
        self.assertEqual(read_recording_parts(self.root / "Restored" / row["destination"])["records"], 3)

    def test_bad_path_and_cancellation_leave_no_published_copy(self):
        self.run_archive()
        target = self.root / "Резерв"

        def cancel():
            raise Cancelled

        with self.assertRaises(Cancelled):
            create_backup(self.project.archive, BackupPlan(target), check=cancel)
        self.assertFalse(list(target.iterdir()))
        backup = create_backup(self.project.archive, BackupPlan(target))
        data = json.loads((backup / BACKUP).read_text(encoding="utf-8"))
        data["runs"][0]["path"] = "demo/../outside"
        atomic_json(backup / BACKUP, data)
        with self.assertRaises(ValueError):
            load_backup(backup)

    def test_report_export_drops_free_text_and_preserves_numeric_summary(self):
        source = self.run_archive()
        report = build_report(source, ReportOptions(), "CASE-091", "Спрятан код CASE-091 внутри заметки")
        report["machine"]["extra"] = "CASE-091"
        report["machine"]["metrics"][0]["name"] = "CASE-091"
        report["machine"]["metrics"][0]["unit"] = "CASE-091"
        original = json.dumps(report, ensure_ascii=False)
        public = anonymize_report(report, RedactionPlan("Hidden", private_codes=("CASE-091",)))
        self.assertEqual(json.dumps(report, ensure_ascii=False), original)
        self.assertNotIn("CASE-091", json.dumps(public, ensure_ascii=False))
        self.assertNotIn("CASE-091", report_html(public))
        self.assertTrue(public["machine"]["metrics"])
