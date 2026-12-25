"""Verify the installed desktop application and its demo workflow."""

import json
import os
from pathlib import Path
import sys
import sysconfig
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication, QListWidget, QPushButton, QTextBrowser

from studio import app
from studio.experiment import Recipe, Step
from studio.flow import Monitor, Threshold


def until(condition, message):
    deadline = monotonic() + 30
    while not condition():
        if monotonic() > deadline:
            raise AssertionError(message)
        QApplication.processEvents()
        sleep(0.01)


def check_window(window):
    assert window.isVisible() and not window.windowIcon().isNull()
    until(lambda: window.devices and not window.busy, "Simulator discovery did not finish")
    assert window.demo and all(device.transport == "demo" for device in window.devices)
    window.nav_filter.setText("Rigol")
    assert not window.navigation["rigol"].isHidden() and window.navigation["s100"].isHidden()
    window.nav_filter.clear()

    def navigate_guide():
        dialog = QApplication.activeModalWidget()
        try:
            assert dialog.objectName() == "programGuide"
            topics = dialog.findChild(QListWidget, "guideTopics")
            document = dialog.findChild(QTextBrowser, "guideDocument")
            assert "Getting started" in document.toPlainText()
            topics.setCurrentRow(3)
            assert "Experiment" in document.toPlainText()
            dialog.findChild(QPushButton, "guideOpenPage").click()
        except Exception as error:
            guide_errors.append(error)
            if dialog is not None:
                dialog.reject()

    guide_errors = []
    help_menu = next(action.menu() for action in window.menuBar().actions() if action.text() == "Help")
    QTimer.singleShot(0, navigate_guide)
    help_menu.actions()[0].trigger()
    if guide_errors:
        raise guide_errors[0]
    assert window.navigation["recipe"].isChecked()

    scope = window.panels["rigol"]
    scope.select_auto_range()
    wait = Monitor(Threshold("U", "<=", 0.05, "В"), interval=0.05,
                   timeout=3, confirmations=2, mode="stable")
    window.apply_recipe(Recipe("Installed simulator", 1, (
        scope.get_step(),
        Step("owon", "measure", {"channel": 1}, monitor=wait),
        Step("s100", "capture", {}),
    )))
    window.run_experiment()
    try:
        until(lambda: not window.busy, "Demo experiment did not finish")
    except AssertionError as error:
        raise AssertionError(f"{error}\n{window.status.text()}\n{window.log.toPlainText()}") from error
    assert window.last_directory, "Demo experiment did not create an archive"
    journal = Path(window.last_directory, "journal.jsonl").read_text(encoding="utf-8")
    events = [json.loads(line) for line in journal.splitlines()]
    assert any(event.get("event") == "finish" and event.get("status") == "completed" for event in events)
    window.switch_page("results")
    assert window.navigation["results"].isChecked()


def main(expected_arch):
    target = sysconfig.get_platform().lower()
    suffixes = {"arm64": ("arm64", "aarch64"), "x64": ("amd64", "x86_64")}
    assert target.endswith(suffixes[expected_arch]), target
    assert app.ROOT == Path.cwd().resolve(), app.ROOT
    errors = []

    class CheckedStudio(app.Studio):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.preview_on_scan = False
            QTimer.singleShot(0, self.check)

        def check(self):
            try:
                check_window(self)
            except Exception as error:
                errors.append(error)
                self.cancel.set()
            finally:
                self.close()

    with TemporaryDirectory() as work:
        settings = QSettings(str(Path(work, "test.ini")), QSettings.Format.IniFormat)
        with patch.object(app, "Studio", CheckedStudio), patch.object(app, "QSettings", return_value=settings):
            with patch.dict(os.environ, {"STUDIO_DATA": str(Path(work, "Project"))}):
                result = app.main(["--demo", "--language", "en"])
        settings.sync()
    if errors:
        raise errors[0]
    assert result == 0
    print(f"Installed desktop smoke passed on {target}")


if __name__ == "__main__":
    main(sys.argv[-1])
