import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from PySide6.QtCore import QRect, QSettings, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pyvisa.constants import StatusCode
from pyvisa.errors import VisaIOError
from serial import SerialException

from studio.accessibility import HIGH_CONTRAST, CommandDialog, ShortcutDialog, contrast_ratio, keymap
from studio.app import Studio
from studio.error_details import describe_error
from studio.experiment import Recipe, Step, run_recipe
from studio.localized_widgets import PlotWidget
from studio.projects import prepare_project
from studio.simulation_tools import Fault
from studio.simulator import Simulator


class AccessibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")

    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def studio(self, language="ru"):
        settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        project_dir = self.root / "project"
        project = prepare_project(project_dir, "Accessibility") if not project_dir.exists() else self.project
        self.project = project
        with patch("studio.app.QSettings", return_value=settings):
            window = Studio(demo=True, initial_scan=False, project=project, ui_language=language)
        self.addCleanup(window.close)
        window.show()
        window.activateWindow()
        self.app.processEvents()
        return window

    def test_shortcut_focus_groups_and_instrument_pages(self):
        window = self.studio()
        QTest.keyClick(window, Qt.Key.Key_9, Qt.KeyboardModifier.ControlModifier)
        self.app.processEvents()
        self.assertTrue(window.navigation["rigol"].isChecked())
        self.assertTrue(window.panels["rigol"].isAncestorOf(self.app.focusWidget()))
        QTest.keyClick(window, Qt.Key.Key_F6)
        self.assertTrue(window.footer_scroll.isAncestorOf(self.app.focusWidget()))
        QTest.keyClick(window, Qt.Key.Key_F6)
        self.assertIs(self.app.focusWidget(), window.navigation["rigol"])
        QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Home)
        self.assertIs(self.app.focusWidget(), window.navigation["bench"])
        QTest.keyClick(window, Qt.Key.Key_F6, Qt.KeyboardModifier.ShiftModifier)
        self.assertTrue(window.footer_scroll.isAncestorOf(self.app.focusWidget()))

    def test_command_search_and_conflict_feedback(self):
        window = self.studio()
        palette = CommandDialog(window, window.page_shortcuts.values())
        palette.search.setText("Rigol")
        self.assertEqual(palette.results.count(), 1)
        QTest.keyClick(palette.search, Qt.Key.Key_Return)
        self.assertIs(palette.chosen, window.page_shortcuts["rigol"])
        editor = ShortcutDialog(window, keymap({}))
        editor.editors["bench"].setKeySequence(QKeySequence("Ctrl+2"))
        editor.apply()
        self.assertIn("Ctrl+2", editor.feedback.text())
        with self.assertRaises(ValueError):
            keymap({"bench": "Ctrl+C"})
        with self.assertRaises(ValueError):
            keymap({"bench": "Alt+Tab"})
        editor.editors["bench"].setKeySequence(QKeySequence("Ctrl+B"))
        editor.apply()
        self.assertEqual(editor.keys["bench"], "Ctrl+B")

    def test_theme_and_scale_persist_in_compact_layout(self):
        window = self.studio()
        axes = window.panels["s100"].plot.getAxis("left")
        original_pen = axes.pen()
        window.settings.setValue("ui_scale", 160)
        window.contrast_action.setChecked(True)
        window.fit_screen(QRect(0, 0, 1024, 700))
        window.resize(800, 640)
        self.app.processEvents()
        self.assertEqual(window.view_scale.percent, 160)
        self.assertLess(window.sidebar_scroll.width(), 1024 // 3)
        self.assertGreater(window.footer_scroll.horizontalScrollBar().maximum(), 0)
        self.assertEqual(axes.textPen().color().name(), HIGH_CONTRAST.text)
        plot = PlotWidget(background="#101721", parent=window)
        plot.show()
        first = plot.plot([0, 1], [1, 2], pen="#001100")
        second = plot.plot([0, 1], [2, 1], pen="#002200")
        self.assertEqual(first.opts["pen"].style(), Qt.PenStyle.SolidLine)
        self.assertEqual(second.opts["pen"].style(), Qt.PenStyle.DashLine)
        self.assertGreaterEqual(contrast_ratio(HIGH_CONTRAST.text, HIGH_CONTRAST.canvas), 7)
        self.assertGreaterEqual(contrast_ratio(HIGH_CONTRAST.focus, HIGH_CONTRAST.selected), 3)
        window.contrast_action.setChecked(False)
        self.assertEqual(axes.pen(), original_pen)
        self.assertEqual(first.curve.opts["pen"].color().name(), "#001100")
        window.contrast_action.setChecked(True)
        restored = self.studio()
        self.assertTrue(restored.contrast_action.isChecked())
        self.assertEqual(restored.view_scale.percent, 160)

    def test_localized_windows_and_visa_codes_survive_reopen(self):
        window = self.studio(language="en")
        terminal_error = OSError("Указанное устройство не подключено.")
        terminal_error.winerror = 1167
        wrapper = RuntimeError("Сбой открытия последовательного порта")
        wrapper.__cause__ = terminal_error
        details = describe_error(wrapper, "GW Instek", "COM3")
        self.assertEqual(details.code, "WIN32_1167")
        # pySerial includes the Windows-specific repr in the message, even when the fixture runs on Linux.
        serial_error = SerialException("ClearCommError failed (OSError(0, 'Указанное устройство не подключено.', None, 1167))")
        self.assertEqual(describe_error(serial_error, "GW Instek", "COM3").code, "WIN32_1167")
        self.assertEqual(describe_error(VisaIOError(StatusCode.error_timeout), "Rigol").code, "VI_ERROR_TMO")
        window.present_error(details, popup=False)
        self.assertEqual(json.loads(window.error_path.read_text(encoding="utf-8"))["resource"], "COM3")
        restored = self.studio(language="en")
        self.assertTrue(restored.error_action.isEnabled())
        self.assertEqual(restored.details, details)

    def test_simulator_failure_reports_instrument_and_writes_journal(self):
        simulation = Simulator(0, fault=Fault("gw", 1, "timeout"))
        devices, _ = simulation.discover([])
        recipe = Recipe("Timeout", 1, (Step("gw", "measure", {}),))
        events = []
        state, _, path = run_recipe(recipe, devices, simulation, self.root, Event(),
                                    lambda event, data: events.append((event, data)))
        self.assertEqual(state, "failed")
        details = dict(events)["failure_details"]
        self.assertEqual(details["code"], "TimeoutError")
        self.assertEqual(details["resource"], next(item.address for item in devices if item.kind == "gw"))
        journal = [json.loads(row) for row in (path / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertIn("TimeoutError", [entry.get("code") for entry in journal])
