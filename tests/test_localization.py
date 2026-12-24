import os
import unittest

from PySide6.QtWidgets import QApplication

from studio.experiment import Step
from studio.localization import set_language, translate_filter, tr
from studio.localized_widgets import QComboBox, QMenuBar
from studio.workbench import Workbench


class LocalizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        set_language("ru")

    def test_english_display_preserves_source_values(self):
        set_language("en")
        box = QComboBox()
        box.addItem("Не подключён", "unavailable")
        box.addItem("Синхронизация", "sync")
        self.assertEqual(box.currentText(), "Not connected")
        self.assertEqual(box.sourceText(), "Не подключён")
        self.assertEqual(box.currentData(), "unavailable")
        self.assertEqual(box.findText("Синхронизация"), 1)
        action = Step("gw", "trigger_setup", {"trigger_source": "INT"}).normalized()
        self.assertEqual(action.args["trigger_source"], "INT")
        bar = QMenuBar()
        item = bar.addMenu("Проект").addAction("Собрать протокол")
        self.assertEqual(item.text(), "Build report")
        self.assertEqual(tr("Активных шагов: 7 из 9"), "Enabled steps: 7 of 9")
        self.assertIn("(*.json)", translate_filter("Калибровка (*.json);;Все файлы (*)"))

    def test_russian_default_retains_captions(self):
        set_language("ru")
        self.assertEqual(tr("Язык интерфейса…"), "Язык интерфейса…")

    def test_workbench_can_be_recreated_after_locale_change(self):
        for language in ("ru", "en"):
            set_language(language)
            bench = Workbench()
            bench.show()
            self.app.processEvents()
            self.assertTrue(callable(bench.cards["gw"].metric))
            bench.close()
