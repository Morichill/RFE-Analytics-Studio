import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import sqlite3
import sys
from threading import Event

from PySide6.QtCore import QItemSelection, QItemSelectionModel, QObject, QProcess, QSettings, QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QActionGroup, QDesktopServices, QFont, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QGridLayout, QHBoxLayout, QHeaderView, QProgressBar,
    QSizePolicy, QStackedWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
from .localized_widgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QInputDialog,
    QLineEdit, QMainWindow, QMenu, QMenuBar, QMessageBox, QPlainTextEdit, QSpinBox,
    QTableWidget, PlotWidget,
)

from .blocks import BlockLibrary
from .archive_catalog import ArchiveCatalog, TraceTable
from .archive_dialog import BigTableDialog, CatalogDialog
from .analysis_dialog import AnalysisDialog, prepare_analysis
from .accessibility import (
    COMMANDS, FOCUS_GROUPS, FOCUS_KEYS, PAGE_COMMANDS, CommandDialog, NavigationKeys,
    ShortcutDialog, ViewScale, focus_first, keymap, set_locale, show_contrast, show_error, ui_style,
)
from .error_details import ErrorDetails, describe_error
from .localization import LANGUAGES, language, tr
from .connection_dialog import ConnectionDialog
from .edit_history import EditHistory, EditState
from .experiment import MAX_RECIPE_STEPS, Recipe, Step, bind_recipe, export_results, json_line, run_recipe, timestamp
from .datasets import atomic_json, inspect_dataset
from .data_export import ExportSelection, batch_export, export_provenance, export_run
from .legacy_import import LegacyOptions, read_legacy, save_legacy
from .flow import compile_flow
from .instruments import Instruments
from .inventory import Inventory, scan_inventory, targeted_scan
from .inventory_dialog import DeviceHistoryDialog, InventoryDialog
from .live_check import save_checks, verify_live
from .load_estimate import estimate_load
from .model import ACTIONS, Cancelled, NAMES, pause
from .plan_dialog import PlanOptions
from .planning import RunMetadata, parse_column
from .power import POWER_CHANGES, channel_rule, confirm_channel, enforce_limits, stop_managed_outputs
from .power_program import ramp, sequence
from .qualification import stress_recipe
from .plot_reader import PlotReader, PlotRequest
from .profiles import DeviceProfiles
from .project_dialogs import ProjectDialog, ProjectSettingsDialog, open_project_folder
from .projects import Project, ViewDefaults, effective_view, prepare_project, update_project
from .resource_lock import ResourceBusy
from .recovery import Checkpoint, DiskGuard, resume_position, verify_checkpoint
from .problem_history import ProblemHistory
from .recording import RecordingPlan, run_recording, verify_recording
from .revisions import RevisionLibrary, describe_changes
from .services import ServiceMonitor, ServiceSettings
from .run_dialogs import QueueDialog, RunEventDialog, TimelineDialog
from .run_events import RunEvents
from .run_queue import RunControl, RunQueue
from .stands import Stand, StandStore
from .synchronization import SyncSettings
from .telemetry import DISPLAY_EVENTS, Telemetry, TelemetrySettings
from .teamwork import SharedSettingsConflict, operator_name, team_state
from .teamwork_dialogs import SettingsJournalDialog, SharedSettingsConflictDialog, SharedTemplatesDialog
from .stand_dialog import StandDialog
from .sample_dialog import LotDialog, SampleDialog
from .samples import SampleLibrary
from .results import LAYER_POINT_BUDGET, MAX_LAYERS, ResultsPage, describe_associations, describe_run, discover_runs, index_run, match_series
from .simulator import Simulator
from .simulation_tools import VirtualSample
from .variable_dialog import VariableDialog
from .widgets import (
    ACCENTS, GLYPHS, SUBTITLES, InstrumentPanel, StepDialog, StepTable, button, frame, header, label, scroll,
)
from .workbench import Workbench


ROOT = Path(__file__).resolve().parents[1]
MASCOT = Path(__file__).with_name("assets") / "rook.png"
STYLE = """
QWidget { color: #e7eef8; font-size: 13px; font-family: "Segoe UI"; }
QMainWindow, QStackedWidget, QDialog, QScrollArea, QWidget#workspacePage { background: #101721; }
QWidget#sidebar { background: #141d2a; border-right: 1px solid #253448; }
QWidget#navigationList, QWidget#footerControls, QScrollArea#navigationScroll, QScrollArea#footerScroll {
    background: #141d2a;
}
QFrame#card, QFrame#readout, QFrame#summary {
    background: #172230; border: 1px solid #2a3a50; border-radius: 12px;
}
QFrame#readout { background: #111c28; }
QFrame#summary { background: #182b36; border-color: #30515b; }
QFrame#footer { background: #141d2a; border-top: 1px solid #253448; }
QLabel#brand { font-size: 21px; font-weight: 750; color: #f3f8ff; }
QLabel#brandDetail { color: #6bd8bc; font-size: 11px; font-weight: 700; }
QLabel#navGroup { color: #a9bbcf; font-size: 12px; font-weight: 700; padding-top: 8px; }
QLabel#navLocation { color: #f3f8ff; font-size: 15px; font-weight: 650; }
QFrame#workspaceBar { background: #141d2a; border-bottom: 1px solid #253448; }
QLabel#pageTitle { font-size: 30px; font-weight: 750; color: #f3f8ff; }
QLabel#sectionTitle { font-size: 15px; font-weight: 650; color: #eaf3ff; }
QLabel#secondary { color: #a9bbcf; }
QLabel#deviceIcon { font-size: 24px; font-weight: 700; }
QLabel#connection { font-size: 12px; color: #a9bbcf; }
QLabel#mode { color: #79e1c4; font-weight: 700; }
QLabel#measurement { font-size: 32px; font-family: Consolas; font-weight: 650; }
QLabel#benchValue { font-size: 16px; font-family: Consolas; font-weight: 650; }
QPushButton, QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {
    padding: 6px 10px; min-height: 20px; border-radius: 6px;
    background: #1d2b3c; border: 1px solid #354960; color: #e7eef8;
}
QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox { background: #121b28; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus { border-color: #51cbae; }
QPushButton:hover { background: #283d52; border-color: #546f89; }
QPushButton:pressed { background: #111c28; }
QPushButton#primary {
    background: #65dec0; color: #0c2622; border-color: #65dec0; font-weight: 700;
}
QPushButton#primary:hover { background: #96ecd6; border-color: #96ecd6; }
QPushButton#stop { color: #ffc0c5; background: #392733; border-color: #653e52; }
QPushButton#stop:hover { background: #583246; }
QPushButton#subtle { background: transparent; padding: 2px 9px; color: #b7c8da; }
QPushButton#subtle:hover { background: #283d52; color: #f3f8ff; }
QPushButton:disabled, QPushButton#primary:disabled, QPushButton#stop:disabled {
    background: #1a2533; border-color: #29394b; color: #76899e;
}
QPushButton#navigation {
    text-align: left; padding-left: 12px; border: 1px solid transparent;
    background: transparent; color: #b7c8da;
}
QPushButton#navigation:hover { background: #1e2d3e; }
QPushButton#navigation:checked { color: #8ae8cd; background: #213940; border-color: #365761; }
QMenuBar, QMenu { background: #141d2a; color: #e7eef8; }
QMenuBar::item:selected, QMenu::item:selected { background: #263a4d; color: #f3f8ff; }
QScrollBar:vertical { width: 10px; background: #141d2a; }
QScrollBar:horizontal { height: 10px; background: #141d2a; }
QScrollBar::handle { background: #52647a; border-radius: 4px; min-height: 22px; min-width: 22px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0px; height: 0px; }
QComboBox QAbstractItemView { background: #172230; color: #e7eef8; selection-background-color: #2a4b59; }
QPlainTextEdit, QTableWidget {
    background: #101721; border: 1px solid #2a3a50; border-radius: 8px; gridline-color: #2a3a50;
    alternate-background-color: #172230; selection-background-color: #264852;
}
QHeaderView::section {
    background: #1a293a; color: #ccd9e9; padding: 7px; border: none; border-bottom: 1px solid #344962;
}
QProgressBar { background: #24354a; border: none; border-radius: 3px; max-height: 5px; }
QProgressBar::chunk { background: #65dec0; border-radius: 3px; }
QToolTip { color: #e7eef8; background: #213345; border: 1px solid #45617a; }
QTabWidget::pane { border: 1px solid #2a3a50; border-radius: 7px; background: #101721; }
QTabBar::tab { background: #172230; color: #afc0d3; padding: 8px 18px; border: 1px solid #2a3a50; }
QTabBar::tab:selected { background: #213940; color: #8ae8cd; }
"""


class JobSignals(QObject):
    event = Signal(str, object)
    finished = Signal(str, object, object)
    plot_ready = Signal(int, object, object)


class Studio(QMainWindow):
    def __init__(self, demo=False, initial_scan=True, project=None, ui_language=None):
        super().__init__()
        self.settings = QSettings("RFE", "Analytics Studio")
        selected = ui_language or self.settings.value("ui_language", "ru", type=str)
        regional = self.settings.value("locale", selected, type=str)
        set_locale(selected if selected in LANGUAGES else "ru", regional if regional in LANGUAGES else None)
        self.project = project
        self.state_path = project.state if project else ROOT / ".studio-state"
        self.archive_path = project.archive if project else ROOT / "runs"
        self.setWindowTitle(f"{project.title} · RFE Analytics Studio" if project else "RFE Analytics Studio")
        self.setWindowIcon(QIcon(str(MASCOT)))
        self.resize(1240, 850)
        self.setMinimumSize(560, 440)
        self.demo = demo
        self.devices = []
        self.inventory = None
        self.usb_dialog = None
        self.profiles = DeviceProfiles(self.state_path / "devices.sqlite3")
        self.steps = []
        self.edits = EditHistory()
        self.saved_draft = None
        self.revision = ""
        self.variables = ()
        self.plan_metadata = RunMetadata()
        self.sample = None
        self.sample_library = SampleLibrary(self.state_path / "samples.json")
        self.block_library = BlockLibrary(self.state_path / "blocks.json")
        self.revision_library = RevisionLibrary(self.state_path / "revisions", project.root if project else None)
        self.cycle_table = ()
        self.sweep_plan = None
        self.flow = ()
        self.parallel = ()
        self.sync_settings = SyncSettings()
        self.calibrations, self.uncertainty = (), None
        self.storage_mode = "both"
        self.repeat_of = ""
        self.analysis_template = ""
        self.catalog_search = ""
        self.disk_reserve_mib = 64
        self.telemetry_settings = TelemetrySettings()
        self.service_settings = ServiceSettings()
        self.service_monitor = None
        self.last_service_diagnostic = None
        self.telemetry = None
        self.telemetry_dialog = None
        self.run_foreign = False
        self.pending_operator = None
        self.run_queue = RunQueue(self.state_path / "run-queue.sqlite3")
        self.queue_dialog = None
        self.timeline_dialog = None
        self.run_event_dialog = None
        self.run_events = RunEvents()
        self.queue_active = False
        self.queue_recovery = False
        self.queue_lease = None
        self.active_queue_job = None
        self.run_control = None
        self.manual_power = RunControl()
        self.emergency_running = False
        self.records = {}
        self.snapshot_records = []
        self.external_runs = {}
        self.preview_on_scan = demo
        self.busy = ""
        self.closed_requested = False
        self.cancel = Event()
        self.error_path = self.state_path / "last-error.json"
        self.problems = ProblemHistory(self.state_path / "diagnostics")
        try:
            saved_error = json.loads(self.error_path.read_text(encoding="utf-8"))
            self.details = ErrorDetails(**{key: value for key, value in saved_error.items() if key != "time"})
            if not all(isinstance(value, str) for value in asdict(self.details).values()):
                self.details = None
        except (OSError, ValueError, TypeError, AttributeError):
            self.details = None
        self.job_operation = ""
        self.job_resource = ""
        self.job_failure = None
        self.manual = [] if project else self.settings.value("addresses", [], type=list) or []
        self.visa_backend = "auto" if project else self.settings.value("visa_backend", "auto", type=str)
        default = Stand("default", "Основной стенд", tuple(self.manual), self.visa_backend)
        self.stand_store = StandStore(self.state_path / "stands.json")
        self.stand_error = ""
        try:
            self.stands, self.stand_id = self.stand_store.load(default)
        except (OSError, ValueError) as error:
            self.stand_error = str(error)
            self.stands, self.stand_id = (default,), default.id
        self.active_stand = next(stand for stand in self.stands if stand.id == self.stand_id)
        self.manual, self.visa_backend = list(self.active_stand.addresses), self.active_stand.visa_backend
        self.last_directory = ""
        self.lot_drift_alert = ""
        self.drift_archive = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="RFE")
        self.plot_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="RFE-plot")
        self.plot_reader = PlotReader()
        self.logged_cache_pressure = 0
        self.plot_revision = 0
        self.plot_task = None
        self.emergency_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="RFE-power")
        self.signals = JobSignals(self)
        self.signals.event.connect(self.on_event)
        self.signals.finished.connect(self.finished)
        self.signals.plot_ready.connect(self.show_archive_series)
        self.hardware = Instruments()
        self.virtual_sample_path = self.state_path / "virtual-sample.json"
        self.virtual_sample_error = ""
        try:
            profile = VirtualSample.load(self.virtual_sample_path) if self.virtual_sample_path.exists() else None
        except (OSError, ValueError) as error:
            profile = None
            self.virtual_sample_error = str(error)
        self.simulation = Simulator(profile=profile)
        self.learning_dialog = None
        self.panels = {}
        self.navigation = {}
        self.cards = {}
        self.build()
        self.build_preferences()
        self.telemetry_timer = QTimer(self)
        self.telemetry_timer.timeout.connect(self.show_pending_telemetry)
        self.saved_draft = self.draft_signature()
        self.refresh_plan_info()
        self.switch_page("bench")
        self.update_devices([])
        if self.demo and self.virtual_sample_error:
            self.status.setText(f"{tr('Не удалось открыть виртуальный образец')} · {self.virtual_sample_error}")
        if project and project.plan:
            try:
                self.apply_recipe(Recipe.load(project.plan))
            except (OSError, ValueError) as error:
                self.status.setText(f"{tr('Не удалось открыть стартовый план')} · {error}")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.draw)
        self.timer.start(80)
        self.scan_timer = QTimer(self)
        self.scan_timer.timeout.connect(self.periodic_scan)
        self.scan_timer.start(30000)
        self.backup_timer = QTimer(self)
        self.backup_timer.timeout.connect(self.check_backup_schedule)
        self.backup_timer.start(60000)
        if initial_scan:
            QTimer.singleShot(100, self.detect)

    @property
    def instruments(self):
        return self.simulation if self.demo else self.hardware

    def build(self):
        root = QWidget()
        self.setCentralWidget(root)
        arrangement = QHBoxLayout(root)
        arrangement.setContentsMargins(0, 0, 0, 0)
        arrangement.setSpacing(0)
        self.sidebar_rail = QWidget()
        self.sidebar_rail.setObjectName("sidebar")
        self.screen_layout = None
        rail = QVBoxLayout(self.sidebar_rail)
        rail.setContentsMargins(0, 0, 0, 0)
        rail.setSpacing(0)
        rail_header = QVBoxLayout()
        rail_header.setContentsMargins(13, 14, 13, 4)
        rail_header.setSpacing(7)
        rail.addLayout(rail_header)
        sidebar = QWidget()
        sidebar.setObjectName("navigationList")
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(13, 2, 10, 4)
        side.setSpacing(5)
        self.mascot = label("")
        self.mascot.setAccessibleName("Грач с осциллографом")
        identity = QHBoxLayout()
        identity.addWidget(self.mascot)
        brand = QVBoxLayout()
        brand.setSpacing(0)
        brand.addWidget(label("RFE Analytics", "brand"))
        brand.addWidget(label("STUDIO", "brandDetail"))
        identity.addLayout(brand, 1)
        rail_header.addLayout(identity)
        self.nav_filter = QLineEdit()
        self.nav_filter.setPlaceholderText("Раздел, модель, адрес")
        self.nav_filter.setAccessibleName(tr("Найти раздел или прибор"))
        self.nav_filter.setClearButtonEnabled(True)
        rail_header.addWidget(self.nav_filter)
        self.nav_empty = label("Разделы не найдены", "secondary")
        self.nav_empty.setWordWrap(True)
        self.nav_empty.hide()
        side.addWidget(self.nav_empty)
        self.nav_groups = {}
        self.nav_history = []
        self.nav_position = -1
        self.nav_titles = {}
        self.nav_sections = {}
        self.pages = QStackedWidget()
        for key, title in (("bench", "Рабочий стол"), ("devices", "Подключения"),
                           ("recipe", "Эксперимент"), ("results", "Результаты"),
                           *((kind, NAMES[kind]) for kind in SUBTITLES)):
            if key in {"bench", "e7", "dmm"}:
                group = {"bench": "Рабочая область", "e7": "Приборы стенда", "dmm": "Профили SCPI"}[key]
                heading = label(group, "navGroup")
                side.addWidget(heading)
                self.nav_groups[group] = heading, []
            nav = button(title, "navigation")
            nav.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            nav.setToolTip(title)
            nav.setCheckable(True)
            nav.clicked.connect(lambda checked=False, page=key: self.switch_page(page))
            self.navigation[key] = nav
            self.nav_titles[key] = nav.text()
            self.nav_sections[key] = group
            self.nav_groups[group][1].append(key)
            side.addWidget(nav)
            if key == "bench":
                self.bench = page = Workbench(self.state_path / "workbench.json")
                page.panel_requested.connect(self.switch_page)
                page.sample_requested.connect(self.snapshot)
                page.demo_recipe_requested.connect(self.demo_recipe)
                page.demo_stress_requested.connect(self.demo_stress)
                page.export_requested.connect(self.export_snapshot)
            elif key == "devices":
                page = self.overview()
            elif key == "recipe":
                page = self.recipe_page()
            elif key == "results":
                self.results = page = ResultsPage()
                page.report_templates = self.state_path / "report-templates.json"
                page.refresh_requested.connect(self.refresh_archive)
                page.folder_requested.connect(self.open_archive_folder)
                page.index_requested.connect(self.load_archive_index)
                page.series_requested.connect(self.load_archive_series)
                page.supersede_plot.connect(self.cancel_plot)
                page.associations_requested.connect(self.load_associations)
                page.dataset_requested.connect(self.load_dataset)
                page.catalog_requested.connect(self.open_catalog)
                page.full_table_requested.connect(self.open_full_table)
                page.analysis_requested.connect(self.open_analysis)
                page.lab_requested.connect(self.open_lab)
                page.lab_channels_requested.connect(self.open_lab_channels)
                page.lab_batch_requested.connect(self.open_lab_batch)
                page.lab_template_requested.connect(self.open_lab_template)
                page.lab_check_requested.connect(self.show_lab_check)
                page.lab_history_requested.connect(self.open_lab_history)
                page.simulation_requested.connect(self.prepare_simulation_comparison)
                page.statistics_requested.connect(self.open_statistics)
                page.layers_requested.connect(self.load_layers)
                page.repeat_requested.connect(self.repeat_configuration)
                page.legacy_requested.connect(self.open_legacy)
                page.export_runs_requested.connect(self.export_runs)
                page.export_one_requested.connect(self.export_one_run)
                page.external_metadata_requested.connect(self.import_external_metadata)
                page.provenance_requested.connect(self.export_run_provenance)
                page.reference_requested.connect(self.reference_job)
                page.review_requested.connect(self.review_job)
            else:
                page = InstrumentPanel(key)
                self.panels[key] = page
                page.run_requested.connect(self.run_manual)
                page.step_requested.connect(self.add_current)
                page.export_requested.connect(self.export_manual)
            page.setObjectName("workspacePage")
            self.pages.addWidget(scroll(page))
        side.addStretch()
        self.sidebar_scroll = scroll(sidebar)
        self.sidebar_scroll.setObjectName("navigationScroll")
        self.sidebar_scroll.setAccessibleName(tr(FOCUS_GROUPS[0]))
        self.sidebar_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        rail.addWidget(self.sidebar_scroll, 1)
        rail_footer = QVBoxLayout()
        rail_footer.setContentsMargins(13, 6, 13, 12)
        rail_footer.setSpacing(4)
        rail.addLayout(rail_footer)
        self.stand_button = button(self.active_stand.name, "navigation")
        self.stand_button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.stand_button.setToolTip("Выбрать лабораторный стенд и назначить роли приборов")
        self.stand_button.clicked.connect(self.open_stands)
        rail_footer.addWidget(self.stand_button)
        self.mode = label("", "mode")
        rail_footer.addWidget(self.mode)
        self.toggle = button("Демо-режим" if not self.demo else "Реальные приборы")
        self.toggle.clicked.connect(self.toggle_demo)
        rail_footer.addWidget(self.toggle)
        arrangement.addWidget(self.sidebar_rail)
        self.navigation_keys = NavigationKeys(list(self.navigation.values()))
        self.nav_filter.textChanged.connect(self.filter_navigation)
        self.nav_filter.returnPressed.connect(self.open_filtered_page)
        self.pages.setAccessibleName(tr(FOCUS_GROUPS[1]))
        workspace = QVBoxLayout()
        workspace.setContentsMargins(0, 0, 0, 0)
        workspace.setSpacing(0)
        arrangement.addLayout(workspace, 1)
        workspace_bar = frame("workspaceBar")
        bar = QHBoxLayout(workspace_bar)
        bar.setContentsMargins(18, 7, 18, 7)
        self.nav_back = button("‹")
        self.nav_forward = button("›")
        for control, name, delta in ((self.nav_back, "Назад", -1), (self.nav_forward, "Вперёд", 1)):
            control.setAccessibleName(tr(name))
            control.setToolTip(name)
            control.setEnabled(False)
            control.clicked.connect(lambda checked=False, move=delta: self.move_navigation(move))
            bar.addWidget(control)
        self.nav_location = label("Рабочий стол", "navLocation")
        bar.addWidget(self.nav_location, 1)
        commands = button("Поиск команд…")
        commands.clicked.connect(self.show_commands)
        bar.addWidget(commands)
        workspace.addWidget(workspace_bar)
        workspace.addWidget(self.pages, 1)
        footer = frame("footer")
        footer_row = QHBoxLayout(footer)
        footer_row.setContentsMargins(23, 8, 24, 8)
        self.status = label("Готово", "secondary")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        footer_row.addWidget(self.status)
        controls = QWidget()
        controls.setObjectName("footerControls")
        controls_row = QHBoxLayout(controls)
        controls_row.setContentsMargins(0, 0, 0, 0)
        self.stop = button("Остановить", "stop")
        self.stop.setEnabled(False)
        self.stop.clicked.connect(self.stop_job)
        self.pause_run = button("Пауза после действия")
        self.pause_run.setEnabled(False)
        self.pause_run.clicked.connect(self.toggle_run_pause)
        controls_row.addWidget(self.pause_run)
        self.recording_pause = button("Приостановить монитор")
        self.recording_pause.setEnabled(False)
        self.recording_pause.clicked.connect(lambda: self.stop_job(reason="Монитор приостановлен"))
        controls_row.addWidget(self.recording_pause)
        self.power_stop_button = button("Остановить управляемые выходы", "stop")
        self.power_stop_button.clicked.connect(self.stop_power_outputs)
        controls_row.addWidget(self.power_stop_button)
        controls_row.addWidget(self.stop)
        self.drift_notice = button("Дрейф партии…")
        self.drift_notice.clicked.connect(lambda: self.open_lab_history(quality=True, folder=self.drift_archive))
        self.drift_notice.hide()
        controls_row.addWidget(self.drift_notice)
        self.footer_scroll = scroll(controls)
        self.footer_scroll.setObjectName("footerScroll")
        self.footer_scroll.setAccessibleName(tr(FOCUS_GROUPS[2]))
        self.footer_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        footer_row.addWidget(self.footer_scroll, 3)
        workspace.addWidget(footer)
        QApplication.instance().focusChanged.connect(self.reveal_focus)

    def reveal_focus(self, previous, current):
        if current is None or not self.isAncestorOf(current):
            return
        for area in (self.sidebar_scroll, self.pages.currentWidget(), self.footer_scroll):
            if area.isAncestorOf(current):
                area.ensureWidgetVisible(current, 8, 8)

    def showEvent(self, event):
        super().showEvent(event)
        if self.screen_layout is None:
            handle = self.windowHandle()
            handle.screenChanged.connect(self.use_screen)
            self.use_screen(handle.screen())

    def use_screen(self, screen):
        if screen is None:
            return
        if self.screen_layout is not None:
            try:
                self.screen_layout.availableGeometryChanged.disconnect(self.fit_screen)
            except (RuntimeError, TypeError):
                pass
        self.screen_layout = screen
        screen.availableGeometryChanged.connect(self.fit_screen)
        self.fit_screen(screen.availableGeometry())

    def fit_screen(self, available):
        self.setMinimumSize(min(560, available.width()), min(440, available.height()))
        self.sidebar_rail.setFixedWidth(self.view_scale.sidebar_width(available.width()))
        if not (self.isFullScreen() or self.isMaximized()):
            frame = self.frameGeometry().size() - self.size()
            self.resize(min(self.width(), available.width() - max(0, frame.width())),
                        min(self.height(), available.height() - max(0, frame.height())))

    def overview(self):
        widget = QWidget()
        page = QVBoxLayout(widget)
        page.setContentsMargins(25, 23, 25, 23)
        page.setSpacing(15)
        page.addLayout(header("Подключения", "Поиск приборов и доступ к панелям управления"))
        summary = frame("summary")
        bar = QVBoxLayout(summary)
        bar.setContentsMargins(17, 11, 17, 11)
        bar.setSpacing(8)
        overview_text = QHBoxLayout()
        self.device_count = label("Приборы не обнаружены", "sectionTitle")
        self.scan_label = label("Готово к опросу", "secondary")
        overview_text.addWidget(self.device_count, 1)
        overview_text.addWidget(self.scan_label)
        bar.addLayout(overview_text)
        self.auto = QCheckBox("Автоопрос")
        self.auto.setToolTip("Обновлять подключения каждые 30 секунд, пока приложение свободно")
        self.addresses = button("Связь…")
        self.addresses.clicked.connect(self.change_addresses)
        self.usb_details = button("USB-диагностика…")
        self.usb_details.clicked.connect(self.open_usb_details)
        self.usb_details.setEnabled(False)
        self.power_state_button = button("Исходное питание…")
        self.power_state_button.clicked.connect(self.show_power_state)
        self.scan = button("Опросить приборы", "primary")
        self.scan.clicked.connect(self.detect)
        controls = QHBoxLayout()
        controls.addWidget(self.auto)
        controls.addStretch()
        for control in (self.addresses, self.usb_details, self.power_state_button, self.scan):
            controls.addWidget(control)
        bar.addLayout(controls)
        page.addWidget(summary)
        cards = QGridLayout()
        cards.setSpacing(11)
        for index, (kind, subtitle) in enumerate(SUBTITLES.items()):
            card = frame()
            line = QHBoxLayout(card)
            line.setContentsMargins(14, 14, 14, 14)
            line.setSpacing(14)
            icon = label(GLYPHS[kind], "deviceIcon")
            icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            icon.setFixedSize(44, 44)
            icon.setStyleSheet(f"background: #223247; border-radius: 9px; color: {ACCENTS[kind]};")
            line.addWidget(icon)
            text = QVBoxLayout()
            text.setSpacing(3)
            text.addWidget(label(NAMES[kind], "sectionTitle"))
            interface = label(subtitle, "secondary")
            interface.setWordWrap(True)
            interface.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            text.addWidget(interface)
            state = label("Не подключён", "connection")
            state.setWordWrap(True)
            state.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            text.addWidget(state)
            line.addLayout(text, 1)
            open_panel = button("Открыть")
            open_panel.clicked.connect(lambda checked=False, page=kind: self.switch_page(page))
            line.addWidget(open_panel)
            cards.addWidget(card, index // 2, index % 2)
            self.cards[kind] = state
        page.addLayout(cards)
        page.addWidget(label("Диагностика подключения", "sectionTitle"))
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setPlaceholderText("Результаты опроса появятся здесь")
        self.diagnostics.setMinimumHeight(105)
        page.addWidget(self.diagnostics, 1)
        return widget

    def recipe_page(self):
        widget = QWidget()
        page = QVBoxLayout(widget)
        page.setContentsMargins(25, 23, 25, 23)
        page.setSpacing(13)
        page.addLayout(header("Эксперимент", "Соберите последовательность действий для одного или нескольких приборов"))
        setup = QHBoxLayout()
        self.recipe_name = QLineEdit("Новый эксперимент")
        self.recipe_name.setPlaceholderText("Название")
        self.repeats = QSpinBox()
        self.repeats.setRange(1, 10000)
        setup.addWidget(self.recipe_name, 1)
        setup.addWidget(label("Циклы", "secondary"))
        setup.addWidget(self.repeats)
        self.load_button = button("Открыть JSON")
        self.save_button = button("Сохранить JSON")
        self.plan_button = button("Настройки…")
        self.plan_button.clicked.connect(self.plan_options)
        self.sample_button = button("Образец…")
        self.sample_button.clicked.connect(self.select_sample)
        self.analysis_template_button = button("Шаблон анализа")
        analysis_menu = QMenu(self.analysis_template_button)
        analysis_menu.addAction("Привязать шаблон анализа…").triggered.connect(self.bind_lab_template)
        self.detach_lab_template_action = analysis_menu.addAction("Отвязать шаблон анализа")
        self.detach_lab_template_action.triggered.connect(self.detach_lab_template)
        self.analysis_template_button.setMenu(analysis_menu)
        self.load_button.clicked.connect(self.load_recipe)
        self.save_button.clicked.connect(self.save_recipe)
        setup.addWidget(self.load_button)
        setup.addWidget(self.save_button)
        setup.addWidget(self.plan_button)
        setup.addWidget(self.sample_button)
        setup.addWidget(self.analysis_template_button)
        page.addLayout(setup)
        sweep = QHBoxLayout()
        self.frequency_plan = QCheckBox("Развёртка Е7-28 по циклам")
        self.frequency_plan.setToolTip("Частота шагов «Е7-28 / Измерить» меняется от цикла к циклу")
        self.frequency_from = QSpinBox()
        self.frequency_to = QSpinBox()
        for control, value in ((self.frequency_from, 100), (self.frequency_to, 10000)):
            control.setRange(25, 10_000_000)
            control.setValue(value)
            control.setSuffix(" Гц")
        self.frequency_scale = QComboBox()
        self.frequency_scale.addItem("Логарифмическая", "log")
        self.frequency_scale.addItem("Линейная", "linear")
        self.frequency_controls = QWidget()
        frequencies = QHBoxLayout(self.frequency_controls)
        frequencies.setContentsMargins(0, 0, 0, 0)
        frequencies.addWidget(self.frequency_from)
        frequencies.addWidget(label("→", "secondary"))
        frequencies.addWidget(self.frequency_to)
        frequencies.addWidget(self.frequency_scale)
        self.frequency_controls.hide()
        self.frequency_plan.toggled.connect(self.frequency_controls.setVisible)
        sweep.addWidget(self.frequency_plan)
        sweep.addWidget(self.frequency_controls)
        sweep.addStretch()
        page.addLayout(sweep)
        changes = QHBoxLayout()
        self.edit_buttons = []
        for text, callback in (
            ("Добавить шаг", self.add_step), ("Изменить", self.edit_step),
            ("Дублировать", self.duplicate_step), ("Удалить", self.remove_step),
            ("↑", lambda: self.move_step(-1)), ("↓", lambda: self.move_step(1)),
        ):
            control = button(text)
            control.clicked.connect(callback)
            self.edit_buttons.append(control)
            changes.addWidget(control)
        self.undo_button = button("↶")
        self.undo_button.setToolTip("Отменить правку шагов")
        self.undo_button.clicked.connect(self.undo_steps)
        changes.addWidget(self.undo_button)
        self.redo_button = button("↷")
        self.redo_button.setToolTip("Повторить правку шагов")
        self.redo_button.clicked.connect(self.redo_steps)
        changes.addWidget(self.redo_button)
        changes.addStretch()
        self.validate_button = button("Проверить")
        self.validate_button.clicked.connect(self.validate_plan)
        changes.addWidget(self.validate_button)
        self.start_button = button("Запустить эксперимент", "primary")
        self.start_button.clicked.connect(self.run_experiment)
        changes.addWidget(self.start_button)
        self.recording_button = button("Запись по расписанию…")
        self.recording_button.clicked.connect(self.open_recording)
        changes.addWidget(self.recording_button)
        page.addLayout(changes)
        self.plan_info = label("Строк сценария: 0", "secondary")
        details = QHBoxLayout()
        details.addWidget(self.plan_info, 1)
        self.blocks_button = button("Библиотека блоков…")
        self.blocks_button.clicked.connect(self.open_blocks)
        details.addWidget(self.blocks_button)
        self.power_program = button("Программа OWON…")
        self.power_program.clicked.connect(self.add_power_program)
        details.addWidget(self.power_program)
        self.revisions_button = button("Версии…")
        self.revisions_button.clicked.connect(self.open_revisions)
        details.addWidget(self.revisions_button)
        telemetry = button("Поток и интерфейсы…")
        telemetry.clicked.connect(self.open_telemetry)
        details.addWidget(telemetry)
        self.variables_button = button("Параметры проекта…")
        self.variables_button.clicked.connect(self.edit_variables)
        details.addWidget(self.variables_button)
        find = button("Найти шаг")
        find.clicked.connect(self.toggle_step_search)
        details.addWidget(find)
        page.addLayout(details)
        self.step_search = QWidget()
        search_controls = QHBoxLayout(self.step_search)
        search_controls.setContentsMargins(0, 0, 0, 0)
        self.step_text = QLineEdit()
        self.step_text.setPlaceholderText("Текст, роль или настройка")
        self.step_kind = QComboBox()
        self.step_kind.addItem("Все приборы", "")
        for kind, name in NAMES.items():
            self.step_kind.addItem(name, kind)
        self.step_action = QComboBox()
        self.step_kind.currentIndexChanged.connect(self.update_step_actions)
        self.update_step_actions()
        self.search_status = label("", "secondary")
        previous = button("←")
        previous.setToolTip("Предыдущее совпадение")
        previous.clicked.connect(lambda: self.find_step(-1))
        following = button("→")
        following.setToolTip("Следующее совпадение")
        following.clicked.connect(lambda: self.find_step(1))
        self.step_text.returnPressed.connect(lambda: self.find_step(1))
        search_controls.addWidget(self.step_text, 1)
        for control in (self.step_kind, self.step_action, previous, following, self.search_status):
            search_controls.addWidget(control)
        jump = button("К шагу…")
        jump.clicked.connect(self.jump_to_step)
        search_controls.addWidget(jump)
        self.step_search.hide()
        page.addWidget(self.step_search)
        self.table = StepTable()
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        columns = self.table.horizontalHeader()
        columns.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        columns.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for column, width in ((0, 147), (1, 150), (2, 112), (4, 111)):
            columns.resizeSection(column, width)
        self.table.doubleClicked.connect(lambda item: self.edit_step())
        self.table.reordered.connect(self.reorder_block)
        self.table.drag_rejected.connect(lambda message: self.status.setText(message))
        self.frequency_plan.toggled.connect(lambda: self.redraw_steps(self.table.currentRow()))
        shortcut = QShortcut(QKeySequence.StandardKey.Undo, self.table)
        shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        shortcut.activated.connect(self.undo_steps)
        shortcut = QShortcut(QKeySequence.StandardKey.Redo, self.table)
        shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        shortcut.activated.connect(self.redo_steps)
        shortcut = QShortcut(QKeySequence.StandardKey.Find, self.table)
        shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        shortcut.activated.connect(self.toggle_step_search)
        self.recipe_name.textChanged.connect(self.refresh_plan_info)
        self.repeats.valueChanged.connect(self.refresh_plan_info)
        self.frequency_from.valueChanged.connect(self.refresh_plan_info)
        self.frequency_to.valueChanged.connect(self.refresh_plan_info)
        self.frequency_scale.currentIndexChanged.connect(self.refresh_plan_info)
        page.addWidget(self.table, 3)
        output = QHBoxLayout()
        output.addWidget(label("Результаты", "sectionTitle"))
        self.output = QLineEdit(str(self.archive_path if self.project else
                                    self.settings.value("output", str(self.archive_path))))
        self.output.setPlaceholderText("Каталог результатов")
        output.addWidget(self.output, 1)
        self.choose_output = button("Обзор…")
        self.choose_output.clicked.connect(self.pick_output)
        self.open_output = button("Открыть папку")
        self.open_output.clicked.connect(self.show_output)
        self.view_results = button("К результатам")
        self.view_results.clicked.connect(lambda: self.switch_page("results"))
        self.queue_add = button("В очередь")
        self.queue_add.clicked.connect(self.enqueue_recipe)
        self.queue_open = button("Очередь…")
        self.queue_open.clicked.connect(self.open_queue)
        self.estimate_button = button("Оценка…")
        self.estimate_button.clicked.connect(self.show_estimate)
        self.timeline_button = button("Диаграмма…")
        self.timeline_button.clicked.connect(self.open_timeline)
        self.recovery_button = button("Восстановление…")
        self.recovery_button.clicked.connect(self.open_recovery)
        output.addWidget(self.choose_output)
        output.addWidget(self.estimate_button)
        output.addWidget(self.queue_add)
        output.addWidget(self.queue_open)
        output.addWidget(self.timeline_button)
        output.addWidget(self.recovery_button)
        output.addWidget(self.open_output)
        output.addWidget(self.view_results)
        page.addLayout(output)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        page.addWidget(self.progress)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(700)
        self.log.setPlaceholderText("Здесь появится журнал выполнения")
        self.log.setMinimumHeight(105)
        page.addWidget(self.log, 1)
        return widget

    def build_preferences(self):
        self.setMenuBar(QMenuBar(self))
        project = self.menuBar().addMenu("Проект")
        for title, action in (("Открыть проект…", self.open_project),
                              ("Просмотреть миграцию…", lambda: self.open_project(preview=True)),
                              ("Новый проект из шаблона…", self.new_project),
                              ("Создать копию…", lambda: self.new_project(copy=True)),
                              ("Общие и личные настройки…", self.project_parameters),
                              ("Общие шаблоны сценариев…", self.open_shared_templates),
                              ("Журнал общих настроек…", self.open_settings_journal)):
            project.addAction(title).triggered.connect(action)
        project.addAction("Локальные адаптеры…").triggered.connect(self.open_adapters)
        project.addAction("Отвязать сценарий от исходного прогона").triggered.connect(self.detach_repeat)
        archive = self.menuBar().addMenu("Архив")
        archive.addAction("Ссылки при переносе архива…").triggered.connect(self.open_archive_links)
        archive.addAction("Журнал путей внешних записей…").triggered.connect(self.open_recording_path_history)
        archive.addAction("История отчётов серий…").triggered.connect(self.open_series_report_history)
        archive.addAction("Сводка проверок по шаблонам…").triggered.connect(self.open_lab_history)
        archive.addAction("История проверок дифракции…").triggered.connect(self.open_structure_check_history)
        archive.addAction("Качество по партиям…").triggered.connect(lambda: self.open_lab_history(quality=True))
        for title, action in (("Создать резервную копию…", self.backup_archive),
                              ("Восстановить проект…", self.restore_archive),
                              ("Перенести архив…", self.relocate_recording),
                              ("Обезличить протокол…", self.redact_report),
                              ("Закрепить на хранение…", self.hold_data)):
            archive.addAction(title).triggered.connect(action)
        methods = self.menuBar().addMenu("Методики")
        for key, title in (("electro_optical", "Электрооптическая серия"),
                           ("light_impedance", "Импеданс при освещении"),
                           ("supply_transient", "Переходный процесс питания")):
            methods.addAction(title + "…").triggered.connect(lambda checked=False, method=key: self.make_method(method))
        methods.addAction("Запустить серию образцов…").triggered.connect(self.enqueue_samples)
        methods.addAction("Карточки партий…").triggered.connect(self.edit_lots)
        methods.addAction("Результаты серий образцов…").triggered.connect(self.show_sample_groups)
        analysis = self.menuBar().addMenu("Анализ")
        analysis.addAction("Вычислительная лаборатория…").triggered.connect(self.open_lab)
        analysis.addAction("Дифракция · XRD и SAED…").triggered.connect(self.open_diffraction)
        analysis.addAction("Барьеры и гетероструктуры…").triggered.connect(self.open_barriers)
        analysis.addAction("Многоканальный анализ…").triggered.connect(self.open_lab_channels)
        analysis.addAction("Пакетный анализ…").triggered.connect(self.open_lab_batch)
        analysis.addAction("Применить шаблон пакетного анализа…").triggered.connect(self.open_lab_template)
        analysis.addAction("Редактор пользовательских функций…").triggered.connect(lambda: self.open_lab(editor=True))
        analysis.addAction("Анализ на примере…").triggered.connect(lambda: self.open_lab(example=True))
        release = self.menuBar().addMenu("Выпуск")
        for title, action in (("Посмотреть поддержку…", self.open_compatibility),
                              ("Проверить сборку…", self.check_release),
                              ("Проверить обновления…", self.check_release_update),
                              ("Установить офлайн…", self.install_release),
                              ("Откатить приложение…", self.rollback_release),
                              ("Журнал установки…", self.release_log),
                              ("Пробный перенос…", self.trial_migration),
                              ("Готовность к вводу…", self.commission_release)):
            release.addAction(title).triggered.connect(action)
        simulation = self.menuBar().addMenu("Симуляция")
        for title, action in (("Выбрать виртуальный образец…", self.choose_virtual_sample),
                              ("Внести отказ…", self.inject_fault), ("Открыть запись обмена…", self.open_replay),
                              ("Начать запись сначала", self.rewind_replay),
                              ("Отключить отказ или повтор", self.reset_simulation_source),
                              ("Учебные примеры…", self.open_learning_examples),
                              ("Начать учебный сеанс…", self.tutorial)):
            simulation.addAction(title).triggered.connect(action)
        support = self.menuBar().addMenu("Диагностика")
        for title, action in (("Собрать пакет поддержки…", self.collect_support),
                              ("События прогона…", self.open_run_events),
                              ("Диагностика профилей SCPI…", self.open_profile_diagnostics),
                              ("Открыть длинный сценарий…", self.load_long_recipe),
                              ("Просмотреть журнал обмена…", self.show_exchange_trace),
                              ("Просмотреть проблемы…", self.show_crashes),
                              ("Диагностика среды…", self.show_environment),
                              ("Диагностика установки…", self.show_installation_diagnostics),
                              ("Совместимость архива…", self.show_archive_compatibility),
                              ("Проверить совместимость…", self.show_firmware),
                              ("Показать нагрузку…", self.open_performance),
                              ("Показать узкие места…", self.open_profile_report),
                              ("Открыть большие записи…", self.open_recording_parts),
                              ("Экспортировать длительную запись…", lambda: self.open_recording_parts(export=True))):
            support.addAction(title).triggered.connect(action)
        trace = support.addAction("Включить журнал обмена")
        trace.setCheckable(True)
        trace.toggled.connect(self.toggle_exchange_trace)
        menu = self.menuBar().addMenu("Интерфейс")
        self.page_shortcuts = {}
        self.command_menu = menu.addMenu("Перейти к разделу")
        for key, (title, _) in PAGE_COMMANDS.items():
            action = self.command_menu.addAction(title)
            action.triggered.connect(lambda checked=False, page=key: self.switch_page(page, focus=True))
            self.page_shortcuts[key] = action
        self.commands_action = menu.addAction(COMMANDS["commands"][0])
        self.commands_action.triggered.connect(self.show_commands)
        self.keys_action = menu.addAction("Настроить клавиши…")
        self.keys_action.triggered.connect(self.configure_keys)
        self.group_actions = []
        for title, key, direction in zip(("Следующая панель", "Предыдущая панель"), FOCUS_KEYS, (1, -1)):
            action = menu.addAction(title)
            action.setShortcut(QKeySequence(key))
            action.triggered.connect(lambda checked=False, delta=direction: self.cycle_focus(delta))
            self.group_actions.append(action)
        themes = menu.addMenu("Тема")
        group = QActionGroup(self)
        normal = self.standard_action = themes.addAction("Стандартная")
        self.contrast_action = themes.addAction("Высокая контрастность")
        for theme in (normal, self.contrast_action):
            theme.setCheckable(True)
            group.addAction(theme)
        self.contrast_action.setChecked(self.current_view().contrast)
        normal.setChecked(not self.contrast_action.isChecked())
        self.contrast_action.toggled.connect(self.change_contrast)
        self.contrast_table_action = themes.addAction("Таблица контраста")
        self.contrast_table_action.triggered.connect(lambda: show_contrast(self))
        self.scale_action = menu.addAction("Масштаб…")
        self.scale_action.triggered.connect(self.change_scale)
        menu.addAction("Язык интерфейса…").triggered.connect(self.change_language)
        menu.addAction("Числа и даты…").triggered.connect(self.change_locale)
        self.error_action = menu.addAction("Детали последней ошибки…")
        self.error_action.setEnabled(self.details is not None)
        self.error_action.triggered.connect(lambda: show_error(self, self.details))
        help_menu = self.menuBar().addMenu("Справка")
        help_menu.addAction("Гид по программе…").triggered.connect(self.program_guide)
        help_action = help_menu.addAction("Справка по экрану")
        help_action.setShortcut(QKeySequence("F1"))
        help_action.triggered.connect(self.screen_help)
        help_menu.addAction("Начать учебный сеанс…").triggered.connect(self.tutorial)
        help_menu.addAction("Учебные примеры…").triggered.connect(self.open_learning_examples)
        try:
            self.keys = keymap(json.loads(self.settings.value("keys", "{}", type=str)))
        except ValueError:
            self.keys = keymap({})
        self.apply_keys()
        self.apply_view_style()

    def launch_project(self, project):
        args = ["-m", "studio", "--project", str(project.root)]
        if self.demo:
            args.append("--demo")
        started, _ = QProcess.startDetached(sys.executable, args, str(ROOT))
        if not started:
            raise OSError("Не удалось открыть отдельное окно проекта")

    def open_compatibility(self):
        from .commissioning import build_registry
        from .live_check import qualification_evidence

        if self.busy:
            return
        path = self.state_path / "qualification.json"
        choices = ["Открыть сохранённый реестр", "Импортировать отчёт опроса"]
        if not self.demo and self.inventory is not None:
            choices.append("Проверить показания подключённых приборов")
        choice, accepted = QInputDialog.getItem(self, "Реестр совместимости", "Действие", choices, 0, False)
        if not accepted:
            return
        try:
            if choice == choices[0]:
                if path.is_file():
                    report = json.loads(path.read_text(encoding="utf-8-sig"))
                else:
                    inventory = self.inventory or Inventory(timestamp(), [], [], [])
                    report = build_registry(qualification_evidence(inventory, []), self.devices)
                connected = {(device.kind, device.identity, device.address) for device in self.devices
                             if device.transport != "demo"}
                for row in report.get("devices", []):
                    row["current"] = (row["kind"], row["identity"], row.get("address")) in connected
                self.show_json("Реестр совместимости", report)
            elif choice == choices[1]:
                source, _ = QFileDialog.getOpenFileName(self, "Отчёт живого опроса", str(ROOT / "verification"),
                                                        "JSON (*.json)")
                if source:
                    self.save_qualification(build_registry(source, self.devices))
            else:
                backend, inventory, devices = self.instruments, self.inventory, self.devices.copy()

                def qualify():
                    checks = verify_live(backend, inventory, cancel=self.cancel, include_sensors=True)
                    pause(self.cancel)
                    return build_registry(qualification_evidence(inventory, checks), devices)

                self.start_job("release_qualification", qualify, "Квалификация подключений…")
        except (OSError, ValueError, TypeError, KeyError) as error:
            QMessageBox.warning(self, "Реестр совместимости", str(error))

    def save_qualification(self, report):
        self.state_path.mkdir(parents=True, exist_ok=True)
        path = self.state_path / "qualification.json"
        atomic_json(path, report)
        self.show_json("Реестр совместимости", report)

    def check_release(self):
        from .releases import verify_build
        path = QFileDialog.getExistingDirectory(self, "Папка комплекта Windows")
        if path and not self.busy:
            self.start_job("release_verify", lambda: {key: value for key, value in verify_build(
                path, copy_safe=True, check_host=False).items() if key != "files"}, "Проверка состава сборки")

    def installed_location(self):
        value = os.environ.get("STUDIO_INSTALL_ROOT")
        if value and (Path(value) / "active.json").is_file():
            return Path(value)
        return None

    def choose_windows_bundle(self):
        if self.busy or os.name != "nt":
            return None
        return QFileDialog.getExistingDirectory(self, "Папка распакованного офлайн-комплекта")

    def check_release_update(self):
        from .releases import check_update

        bundle = self.choose_windows_bundle()
        if bundle:
            location = self.installed_location() or Path(os.environ["LOCALAPPDATA"]) / "Programs" / "RFE Analytics Studio"
            project = self.project.root if self.project else None
            archive = self.current_archive()
            self.start_archive_preflight("release_update_check",
                                         lambda: check_update(bundle, location, project, archive=archive))

    def install_release(self):
        from .releases import install

        bundle = self.choose_windows_bundle()
        if not bundle:
            return
        location = self.installed_location() or QFileDialog.getExistingDirectory(self, "Папка установки Studio")
        if location:
            project = self.project.root if self.project else None
            archive = self.current_archive()
            self.start_job("release_install", lambda: install(bundle, location, project, archive=archive),
                           "Установка офлайн…")

    def rollback_release(self):
        from .releases import rollback

        location = self.installed_location()
        if not location or self.busy:
            return
        if QMessageBox.question(self, "Откатить приложение", "Вернуть предыдущую установленную версию?",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            project = self.project.root if self.project else None
            archive = self.current_archive()
            self.start_job("release_rollback", lambda: rollback(location, project, archive=archive),
                           "Проверка предыдущей версии…")

    def release_log(self):
        location = self.installed_location()
        if location is None or self.busy:
            return
        try:
            with (location / "install-log.jsonl").open("rb") as stream:
                stream.seek(0, 2)
                offset = max(0, stream.tell() - 128 * 1024)
                stream.seek(offset)
                if offset:
                    stream.readline()
                rows = [json.loads(row) for row in stream.readlines()[-100:]]
            self.show_json("Журнал установки", rows)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Журнал установки", str(error))

    def program_guide(self):
        from .operator_help import program_guide
        from .releases import VERSION

        dialog = program_guide(ROOT, VERSION, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.switch_page(dialog.page, focus=True)
        dialog.deleteLater()

    def screen_help(self):
        from PySide6.QtWidgets import QTextBrowser
        from .operator_help import operator_section
        from .releases import VERSION

        page = list(self.navigation)[self.pages.currentIndex()]
        dialog = QDialog(self)
        dialog.setWindowTitle("Справка по экрану")
        dialog.resize(780, 600)
        layout = QVBoxLayout(dialog)
        mode = label("Симулятор" if self.demo else "Реальный стенд")
        layout.addWidget(mode)
        roles = QComboBox()
        roles.addItem("Оператор", "operator")
        roles.addItem("Обслуживание стенда", "maintenance")
        layout.addWidget(roles)
        revision = label("")
        layout.addWidget(revision)
        help_text = QTextBrowser()
        layout.addWidget(help_text, 1)

        def display():
            try:
                section = operator_section(ROOT, language(), page, roles.currentData(), VERSION)
                message = f"{section['title']} · {section['version']}"
                if section["stale"]:
                    message += f" · {tr('Редакция руководства отличается от версии программы')} {VERSION}"
                revision.setText(message)
                help_text.setMarkdown(f"## {section['title']}\n\n{section['text']}")
            except (OSError, ValueError) as error:
                revision.setText(tr("Справка недоступна"))
                help_text.setPlainText(str(error))

        roles.currentIndexChanged.connect(display)
        display()
        dialog.exec()

    def trial_migration(self):
        from .commissioning import migration_trial
        if self.busy:
            return
        files, _ = QFileDialog.getOpenFileNames(self, "Исходные сценарии", str(ROOT / "examples"), "JSON (*.json)")
        source, accepted = QInputDialog.getItem(self, "Пробный перенос", "Источник архива",
                                                ["Папка сохранённого прогона", "Старые файлы измерений", "Пропустить"],
                                                0, False)
        if not accepted:
            return
        archives = []
        if source == "Папка сохранённого прогона":
            folder = QFileDialog.getExistingDirectory(self, source, str(self.archive_path))
            archives = [folder] if folder else []
        elif source == "Старые файлы измерений":
            archives, _ = QFileDialog.getOpenFileNames(self, source, str(self.archive_path), "TXT / CSV (*.txt *.csv)")
        project = self.project.root if self.project else None
        if not (project or files or archives):
            return
        self.start_job("release_migration", lambda: migration_trial(project, files, archives,
                       check_cancel=lambda: pause(self.cancel)), "Проверка переноса…")

    def commission_release(self):
        from .commissioning import CRITICAL, DEVICE_KINDS, readiness, save_readiness
        if self.busy:
            return
        codes = ", ".join(kind for kind in DEVICE_KINDS if kind != "scpi")
        selection, accepted = QInputDialog.getText(self, "Готовность к вводу",
                                                   f"{tr('Коды критичных приборов')} · {codes}",
                                                   text=", ".join(CRITICAL))
        if not accepted:
            return
        path = self.state_path / "qualification.json"
        try:
            registry = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            required = [code.strip().lower() for code in selection.split(",") if code.strip()]
            report = readiness(ROOT / "ROADMAP-1000.md", registry, self.devices, required)
            target, _ = QFileDialog.getSaveFileName(self, "Отчёт готовности", "readiness.json", "JSON (*.json)")
            if target:
                save_readiness(target, report)
            title = {"critical_unavailable": "Критичный прибор недоступен или не квалифицирован", "pilot": "Пилотная версия",
                     "ready": "Готовность подтверждена"}[report["status"]]
            self.show_json(title, report)
        except (OSError, ValueError, KeyError) as error:
            QMessageBox.warning(self, "Готовность к вводу", str(error))

    def show_json(self, title, data, *, notice=None, links=None):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(710, 520)
        layout = QVBoxLayout(dialog)
        if notice:
            header = QLabel(notice)
            header.setWordWrap(True)
            layout.addWidget(header)
        for label, url in (links or {}).items():
            link = QLabel(f'<a href="{url}">{label}</a>')
            link.setOpenExternalLinks(True)
            layout.addWidget(link)
        text = QPlainTextEdit(json.dumps(data, ensure_ascii=False, indent=2))
        text.setReadOnly(True)
        layout.addWidget(text)
        close = button("Закрыть")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()

    def show_installation_diagnostics(self):
        if self.busy:
            return
        from .installation_diagnostics import diagnose_installation

        archive = self.current_archive()
        data = Path(os.environ["STUDIO_DATA"]) if os.environ.get("STUDIO_DATA") else (
            self.project.root if self.project else self.state_path)
        self.start_job("installation_diagnostics", lambda: diagnose_installation(data=data, archive=archive),
                       "Диагностика установки…")

    def show_archive_compatibility(self):
        if self.busy:
            return
        from .archive_compatibility import check_archives

        project = self.project.root if self.project else None
        archive = self.current_archive()
        self.start_archive_preflight("archive_compatibility",
                                     lambda: check_archives(projects=(project,), roots=(archive,)))

    def start_archive_preflight(self, job, check, report=None, selection=None, batch_folder=None, *, batch_apply=None):
        from .archive_compatibility import FORMATS, repair_recording_path
        from .archive_recording_search import preview_recording_search, save_recording_choices
        from .recording_path_history import recording_path_history

        archive = self.current_archive()

        def work():
            if selection is None and batch_folder is None and batch_apply is None:
                return check(), check, None
            formats = report.get("archive_formats", FORMATS)
            archives = report["archives"] if job == "release_update_check" else report
            try:
                if batch_apply is not None:
                    preview, choices = batch_apply
                    with recording_path_history(archive) as history:
                        batch = save_recording_choices(archives["external_recordings"], preview, choices,
                                                       formats=formats, write_change=history.operation("batch"))
                    attempt = {"saved": batch["saved"] > 0, "batch_result": batch}
                elif batch_folder is not None:
                    preview = preview_recording_search(archives["external_recordings"], batch_folder, formats=formats)
                    attempt = {"saved": False, "preview": preview}
                else:
                    recording, folder = selection
                    with recording_path_history(archive) as history:
                        attempt = repair_recording_path(recording, folder, formats=formats,
                                                        write_change=history.operation("single"))
            except (OSError, ValueError, RuntimeError) as error:
                path = batch_apply[0]["folder"] if batch_apply is not None else batch_folder
                attempt = {"saved": False, "batch": path is not None,
                           "path": path if path is not None else selection[1], "message": str(error)}
            updated = check() if attempt["saved"] else report
            return updated, check, attempt

        message = "Проверка локального обновления…" if job == "release_update_check" else "Совместимость архива…"
        if batch_apply is not None:
            message = "Проверка выбранных путей…"
        elif batch_folder is not None:
            message = "Поиск длительных записей…"
        elif selection is not None:
            message = "Проверка нового пути…"
        self.start_job(job, work, message)

    def show_archive_preflight(self, job, result, check, attempt):
        if self.closed_requested:
            return
        from .archive_preflight_dialog import ArchivePreflightDialog

        update = job == "release_update_check"
        title = "Локальное обновление" if update else "Совместимость архива"
        dialog = ArchivePreflightDialog(title, result, result["archives"] if update else result, self, attempt=attempt)
        if dialog.exec() and not self.busy:
            batch_apply = (attempt["preview"], dialog.batch_selection) if dialog.batch_selection else None
            self.start_archive_preflight(job, check, result, dialog.selection, dialog.batch_folder,
                                         batch_apply=batch_apply)

    def open_recording_path_history(self):
        if not self.busy:
            self.load_recording_path_history(self.current_archive())

    def load_recording_path_history(self, archive, *, undo=None, preview_batch=None, retry_operation=None,
                                    retry_chain=None):
        from .recording_path_history import recording_path_history

        def work():
            with recording_path_history(archive) as history:
                operation_id = history.undo(*undo) if undo is not None else None
                if retry_chain is not None:
                    operation_id = history.retry_undo_chain(*retry_chain)
                elif retry_operation is not None:
                    operation_id = history.retry_undo(retry_operation)
                preview = history.preview_undo(preview_batch) if preview_batch is not None else None
                return archive, history.report(), preview, operation_id, retry_chain is not None

        message = "Чтение журнала путей…"
        if retry_operation is not None or retry_chain is not None:
            message = "Повторная проверка пропущенных записей…"
        elif undo is not None:
            message = "Отмена пакетного сохранения путей…"
        elif preview_batch is not None:
            message = "Проверка путей перед отменой…"
        self.start_job("recording_path_history", work, message)

    def show_recording_path_history(self, archive, report, preview=None, operation_id=None, reopen_chain=False):
        if self.closed_requested:
            return
        from .archive_preflight_dialog import (RecordingPathHistoryDialog, RecordingPathUndoDialog,
                                               RecordingPathUndoResultDialog)

        if operation_id is not None and not reopen_chain:
            operation = next(row for row in report["operations"] if row["id"] == operation_id)
            result = RecordingPathUndoResultDialog(operation, self)
            action = result.exec()
            if action == result.RETRY:
                if not self.busy:
                    self.load_recording_path_history(archive, retry_operation=operation_id)
                return
            if action != result.DialogCode.Accepted:
                return
        if preview is not None:
            dialog = RecordingPathUndoDialog(preview, self)
            if dialog.exec():
                if not self.busy:
                    self.load_recording_path_history(archive, undo=(preview["batch"], dialog.selected_pointers()))
                return
        dialog = RecordingPathHistoryDialog(report, self, focus_operation=operation_id)
        if (reopen_chain and dialog.open_chain(operation_id)) or dialog.exec():
            if self.busy or self.closed_requested:
                return
            if dialog.retry_chain_request is not None:
                self.load_recording_path_history(archive, retry_chain=dialog.retry_chain_request)
            else:
                self.load_recording_path_history(archive, preview_batch=report["undo_batch"])

    def toggle_exchange_trace(self, enabled):
        from . import services
        from .protocol_trace import ExchangeTrace

        services.exchange_trace = ExchangeTrace(self.state_path / "diagnostics" / "exchange.jsonl") if enabled else None

    def show_exchange_trace(self):
        from . import services
        from .protocol_trace import ExchangeTrace

        active = services.exchange_trace
        trace = active or ExchangeTrace(self.state_path / "diagnostics" / "exchange.jsonl")
        rows, unavailable, issue = trace.snapshot()
        self.show_json("Журнал обмена", {
            tr("Запись"): tr("Включена" if active else "Отключена"),
            tr("Последние 200 событий"): rows,
            tr("Файлы с недоступными записями"): unavailable,
            tr("Последняя ошибка записи"): tr("Не удалось записать журнал обмена") if issue else None,
            tr("Двоичные ответы"): tr("Ответы свыше 64 КиБ отмечены binary_summary. Содержимое ответов скрыто."),
            tr("Демо"): tr("События simulate обозначают операции симулятора."),
        })

    def show_environment(self):
        from .environment_diagnostics import SOURCES, environment

        self.show_json("Диагностика среды", environment(self.visa_backend),
                       notice="Проверка выполнена локально. Ссылки на документацию требуют доступа в интернет.",
                       links=SOURCES)

    def show_firmware(self):
        from .firmware_diagnostics import firmware_report

        details = firmware_report(self.devices)
        if not details["devices"]:
            QMessageBox.information(self, "Совместимость", "Сначала выполните опрос приборов.")
            return
        path = self.state_path / "diagnostics" / "firmware.json"
        notice = "Профили выбраны по результатам последнего опроса."
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(path, details)
        except (OSError, ValueError):
            notice = "Не удалось сохранить отчёт о совместимости."
        for row in details["devices"]:
            row["warning"] = tr(row["warning"])
            row["limits"] = [tr(item) for item in row["limits"]]
        self.show_json("Совместимость", details, notice=notice)

    def show_crashes(self):
        groups, unreadable = self.problems.snapshot()
        self.show_json("История проблем", {
            tr("Группы сбоев"): groups,
            tr("Непрочитанные записи"): unreadable,
            tr("Ошибки сохранения за сеанс"): self.problems.handler_failures,
        })

    def record_problem(self, error, operation, step=None):
        if not self.problems.capture(error, operation, step):
            self.log.appendPlainText("Не удалось сохранить сбой в истории проблем.")

    def backup_archive(self):
        from .lifecycle import BackupPlan

        if self.busy:
            return
        target = QFileDialog.getExistingDirectory(self, "Каталог резервных копий")
        if not target:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Резервная копия")
        form = QFormLayout(dialog)
        runs = QCheckBox("Завершённые прогоны")
        recordings = QCheckBox("Завершённые длительные записи")
        project = QCheckBox("Настройки проекта, сценарии и ресурсы")
        for field in (runs, recordings):
            field.setChecked(True)
        project.setEnabled(bool(self.project and self.project.archive == self.current_archive()))
        for field in (runs, recordings, project):
            form.addRow(field)
        period = QSpinBox()
        period.setRange(0, 8760)
        period.setSpecialValueText(tr("Один раз"))
        form.addRow("Интервал, часов", period)
        create = button("Создать резервную копию")
        create.clicked.connect(dialog.accept)
        form.addRow(create)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            plan = BackupPlan(Path(target), recordings.isChecked(), period.value(), runs.isChecked(),
                              self.project.root if project.isChecked() else None)
            try:
                plan.validate()
            except ValueError as error:
                QMessageBox.warning(self, "Резервная копия", str(error))
                return
            self.start_backup(plan)

    def current_archive(self):
        return Path(self.output.text().strip() or self.archive_path).resolve()

    def open_archive_links(self):
        from .archive_link_dialog import ArchiveLinkDialog

        if not self.busy:
            dialog = ArchiveLinkDialog(self.current_archive(), self)
            dialog.exec()
            dialog.deleteLater()

    def archive_copy_progress(self, done, total, name):
        self.signals.event.emit("archive_progress", f"{done} / {total} · {name}")

    def start_backup(self, plan, *, scheduled=False):
        from .lifecycle import create_backup
        from time import time

        path = self.state_path / "backup-schedule.json"
        root = self.current_archive()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = {"root": str(root), "directory": str(plan.directory),
                    "with_recordings": plan.with_recordings, "with_runs": plan.with_runs,
                    "project": str(plan.project) if plan.project else None,
                    "interval_hours": plan.interval_hours, "last_attempt": time()}
            if scheduled:
                previous = json.loads(path.read_text(encoding="utf-8"))
                data["last_success"] = previous.get("last_success")
            atomic_json(path, data)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Резервная копия", str(error))
            return
        self.start_job("archive_backup_scheduled" if scheduled else "archive_backup", lambda: create_backup(
            root, plan, check=lambda: pause(self.cancel), progress=self.archive_copy_progress),
            "Копирование завершённых наборов")

    def check_backup_schedule(self):
        from .lifecycle import BackupPlan
        from time import time

        path = self.state_path / "backup-schedule.json"
        if self.busy or not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            interval = data["interval_hours"]
            if interval > 0 and time() >= data["last_attempt"] + interval * 3600 and (
                    self.current_archive() == Path(data["root"])):
                plan = BackupPlan(Path(data["directory"]), data["with_recordings"], interval,
                                  data.get("with_runs", True), Path(data["project"]) if data.get("project") else None)
                self.start_backup(plan, scheduled=True)
        except (OSError, ValueError, KeyError, TypeError):
            return

    def restore_archive(self):
        from PySide6.QtWidgets import QListWidget
        from .archive_backup import load_backup
        from .lifecycle import restore_backup, restore_project

        if self.busy:
            return
        folder = QFileDialog.getExistingDirectory(self, "Папка с backup.json")
        if not folder:
            return
        try:
            source, summary = load_backup(folder)
        except (OSError, ValueError, TypeError, KeyError) as error:
            QMessageBox.warning(self, "Восстановление из копии", str(error))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Восстановить проект")
        form = QFormLayout(dialog)
        mode = QComboBox()
        mode.addItem("В текущий архив", "archive")
        if summary.get("project"):
            mode.addItem("В новый проект", "project")
        form.addRow("Назначение", mode)
        selection = QListWidget()
        selection.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        names = [entry["path"] for entry in summary["runs"]]
        for entry in summary["runs"]:
            size = entry.get("bytes", sum(item["bytes"] for item in entry["files"].values()))
            selection.addItem(f"{entry['path']} · {size:,} B")
        selection.selectAll()
        form.addRow("Наборы данных", selection)
        keep = QCheckBox("При конфликте сохранить обе копии")
        form.addRow(keep)

        def update_mode():
            active = mode.currentData() == "archive"
            selection.setEnabled(active)
            keep.setEnabled(active)

        mode.currentIndexChanged.connect(update_mode)
        action = button("Восстановить")
        action.clicked.connect(dialog.accept)
        form.addRow(action)
        dialog.resize(640, 380)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        def check():
            pause(self.cancel)

        if mode.currentData() == "project":
            other, _ = QFileDialog.getSaveFileName(self, "Новая папка проекта", str(self.archive_path.parent))
            if other:
                self.start_job("archive_restore_project", lambda: (other, restore_project(
                    source, other, check=check, progress=self.archive_copy_progress)), "Восстановление проекта")
        else:
            selected = [names[index.row()] for index in selection.selectedIndexes()]
            if selected:
                target = self.current_archive()
                keep_both = keep.isChecked()
                self.start_job("archive_restore", lambda: restore_backup(source, target, keep_both=keep_both,
                    selection=selected, check=check, progress=self.archive_copy_progress), "Восстановление прогона")

    def relocate_recording(self):
        from datetime import date, timedelta
        from .lifecycle import move_recording, read_pointer
        if self.busy:
            return
        source = QFileDialog.getExistingDirectory(self, "Длительная запись", str(self.archive_path))
        if not source:
            return
        target = QFileDialog.getExistingDirectory(self, "Носитель для хранения")
        if not target:
            return
        age, accepted = QInputDialog.getInt(self, "Перенос записи", "Минимальный возраст в днях", 30, 0, 36500)
        if not accepted:
            return
        size, accepted = QInputDialog.getInt(self, "Перенос записи", "Минимальный размер, МиБ", 0, 0, 1_000_000)
        if not accepted:
            return
        expires, accepted = QInputDialog.getText(self, "Перенос записи", "Срок хранения ГГГГ-ММ-ДД",
                                                 text=(date.today() + timedelta(days=365)).isoformat())
        if accepted and QMessageBox.question(self, "Перенос записи",
                                             "В папке записи останется ссылка на проверенную копию. Перенести?") == (
                                                 QMessageBox.StandardButton.Yes):
            def work():
                move_recording(source, target, age, expires, minimum_bytes=size * 1024 * 1024,
                               check=lambda: pause(self.cancel))
                return read_pointer(Path(source))
            self.start_job("archive_relocate", work, "Перенос завершённой записи")

    def redact_report(self):
        from .lifecycle import report_retention
        from .report_redaction import RedactionPlan, anonymize_report
        from .reports import load_revision

        source, _ = QFileDialog.getOpenFileName(self, "Редакция протокола", str(self.archive_path), "JSON (*.json)")
        if not source:
            return
        codes, accepted = QInputDialog.getMultiLineText(self, "Обезличенный протокол",
                                                        "Личные коды, по одному на строку (необязательно)")
        if not accepted:
            return
        replacement, accepted = QInputDialog.getText(self, "Обезличенный протокол", "Текст замены",
                                                     text="[скрыто]")
        if not accepted:
            return
        try:
            plan = RedactionPlan(replacement, private_codes=tuple(code.strip() for code in codes.splitlines()
                                                                 if code.strip()))
            report = anonymize_report(load_revision(Path(source)), plan)
            policy = report_retention(source)
            if policy and policy.protected:
                report["source_policy"] = {"until": policy.until, "protected": True, "state": policy.state}
            self.show_json("Обезличенный протокол", report["redactions"],
                           notice="Проверьте категории, которые будут заменены в новой копии.")
            target, _ = QFileDialog.getSaveFileName(self, "Сохранить обезличенную копию",
                                                    "report-public.json", "JSON (*.json)")
            if target:
                path = Path(target)
                if path.exists():
                    raise ValueError("Для обезличенной редакции требуется новый файл")
                atomic_json(path, report)
        except (OSError, ValueError, KeyError, TypeError) as error:
            QMessageBox.warning(self, "Обезличенный протокол", str(error))

    def hold_data(self):
        from datetime import date, timedelta
        from .lifecycle import Retention, set_retention, stored_retention

        if self.busy:
            return
        target = QFileDialog.getExistingDirectory(self, "Каталог прогона", str(self.archive_path))
        if not target:
            return
        try:
            policy = stored_retention(target)
            dialog = QDialog(self)
            dialog.setWindowTitle("Удержание данных")
            form = QFormLayout(dialog)
            until = QLineEdit(policy.until if policy else (date.today() + timedelta(days=365)).isoformat())
            reason = QLineEdit(policy.reason if policy else "")
            protected = QCheckBox("Запретить удаление и перенос")
            protected.setChecked(policy.protected if policy else True)
            form.addRow("Дата ГГГГ-ММ-ДД", until)
            form.addRow("Основание", reason)
            form.addRow(protected)
            save = button("Сохранить")
            save.clicked.connect(dialog.accept)
            form.addRow(save)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                state = set_retention(target, Retention(until.text(), reason.text(), protected.isChecked()))
                self.status.setText({"overdue_protected": "Удержание действует · срок истёк",
                                     "protected": "Удержание данных установлено",
                                     "released": "Удержание данных снято"}[state])
        except (OSError, ValueError, KeyError) as error:
            QMessageBox.warning(self, "Удержание данных", str(error))

    def open_performance(self):
        self.show_json("Нагрузка экрана", {
            tr("Кеш графиков"): self.plot_reader.cache.report(),
            tr("Бюджет слоёв"): {"layers": MAX_LAYERS, "points": LAYER_POINT_BUDGET},
            "telemetry": self.telemetry.summary() if self.telemetry else None,
            "processing": self.telemetry.timings.summary() if self.telemetry else {},
        })

    def log_cache_pressure(self):
        report = self.plot_reader.cache.report()
        pressure = report["evicted"] + report["oversize"]
        if pressure == self.logged_cache_pressure:
            return
        self.logged_cache_pressure = pressure
        try:
            path = self.state_path / "diagnostics" / "plot-cache.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(path, {"time": timestamp(), **report})
        except OSError as error:
            self.log.appendPlainText(f"{tr('Не удалось записать статистику кеша')} · {error}")

    def make_method(self, name):
        from .methods import build_method
        if self.busy:
            return
        draft = {"channel": 1, "current": 0.02, "volts": [1.0, 1.5], "hold_s": 0.3,
                 "intensity_min": 1000, "optical": {"exposure_ms": 100}, "targets": {}}
        if name == "electro_optical":
            draft.update(intensity_min=None, drift_percent=5)
        elif name == "light_impedance":
            draft.update(meter="gw", frequency={"start": 100, "stop": 10000, "points": 21, "scale": "log",
                                                  "test_level": 1.0}, segments="100 10000 21 log", settle_s=0.2)
        elif name == "supply_transient":
            draft = {"channel": 1, "current": 0.02, "volts": [1.0], "scope_channel": 1,
                     "trigger_v": 0.5, "slope": "POS", "timeout_s": 3.0, "targets": {}}
        raw, accepted = QInputDialog.getMultiLineText(self, "Настройки связанного эксперимента", "Параметры JSON",
                                                       json.dumps(draft, ensure_ascii=False, indent=2))
        if not accepted:
            return
        try:
            base = Recipe("Проект", 1, (), metadata=self.plan_metadata, sample=self.sample,
                          disk_reserve_mib=self.disk_reserve_mib, telemetry=self.telemetry_settings,
                          services=self.service_settings, sync=self.sync_settings, storage_mode=self.storage_mode)
            recipe = build_method(name, base, json.loads(raw))
            if self.steps and QMessageBox.question(self, "Загрузить методику", "Заменить текущий сценарий?") != (
                    QMessageBox.StandardButton.Yes):
                return
            self.apply_recipe(recipe)
            self.switch_page("recipe", focus=True)
        except (ValueError, KeyError, TypeError) as error:
            QMessageBox.warning(self, "Методика", str(error))

    def enqueue_samples(self):
        from .methods import sample_series
        from .series_preview import preview_series
        from .series_preview_dialog import SeriesPreviewDialog
        if self.busy:
            return
        try:
            base = self.recipe()
            library = {item.code: item for item in self.sample_library.load()}
            if not library:
                raise ValueError("Добавьте образцы в библиотеку проекта")
            text, accepted = QInputDialog.getMultiLineText(self, "Серия образцов",
                                                           "Коды образцов в порядке измерения, по одному на строку",
                                                           "\n".join(library))
            if not accepted:
                return
            operator, accepted = QInputDialog.getText(self, "Серия образцов", "Оператор", text=base.metadata.operator)
            if not accepted:
                return
            codes = [key for key in map(str.strip, text.splitlines()) if key]
            missing = sorted(set(codes) - library.keys())
            if missing:
                raise ValueError(f"В библиотеке отсутствуют образцы · {', '.join(missing)}")
            parameters = {}
            if base.variables:
                dialog = VariableDialog(base.variables, self, series=True)
                accepted = dialog.exec() == QDialog.DialogCode.Accepted
                parameters = {variable.name: variable.value for variable in dialog.variables}
                dialog.deleteLater()
                if not accepted:
                    return
            samples = [library[key] for key in codes]
            plans = sample_series(base, samples, operator, parameters=parameters)
            output = self.current_archive()
            rows, problems = preview_series(plans, self.archive_runs(str(output)), self.devices,
                                             self.active_stand, self.demo, output)
            dialog = SeriesPreviewDialog(rows, problems, self, parameters=plans[0].variables)
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            dialog.deleteLater()
            if not accepted or problems or any(row.problems for row in rows):
                return
            identities = self.run_queue.add_many(plans, self.active_stand, self.demo, output)
            self.status.setText(f"Серия образцов в очереди · {len(identities)}")
            self.refresh_queue()
            self.open_queue()
        except (OSError, ValueError, KeyError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Серия образцов", str(error))

    def show_sample_groups(self):
        from .methods import sample_run_groups

        self.finish_series_reports()
        groups = sample_run_groups(self.archive_runs(self.output.text().strip()))
        root = self.archive_path / "series-reports"
        links = {f"{tr('Отчёты серии')} · {path.parent.name[:8]}": QUrl.fromLocalFile(str(path.parent)).toString()
                 for path in sorted(root.glob("*/series.json"))}
        self.show_json("Результаты серий образцов", groups, links=links)

    def open_series_report_history(self):
        from .series_report_dialog import SeriesReportDialog

        if self.busy:
            return
        try:
            self.finish_series_reports()
            dialog = SeriesReportDialog(self.archive_path, self, query_path=self.state_path / "series-searches.json")
            dialog.exec()
            target = dialog.target_run
            dialog.deleteLater()
            if target is not None:
                QTimer.singleShot(0, lambda: self.open_archive_folder(target, show_results=True))
        except OSError as error:
            QMessageBox.warning(self, "История отчётов серий", str(error))

    def finish_series_reports(self):
        from .series_reports import save_series_reports

        try:
            for series, jobs in self.run_queue.finished_series().items():
                folder = save_series_reports(self.archive_path, series, jobs)
                if folder is not None:
                    self.log.appendPlainText(f"{tr('Отчёты серии сохранены')} · {folder}")
        except (OSError, ValueError, ImportError, sqlite3.Error, ResourceBusy) as error:
            self.log.appendPlainText(f"{tr('Не удалось сохранить отчёты серии')} · {error}")

    def open_profile_report(self):
        run = self.results.visible_run
        path = (run.directory / "performance.json") if run else None
        if path is None or not path.is_file():
            path, _ = QFileDialog.getOpenFileName(self, "Профиль прогона", str(self.archive_path), "JSON (*.json)")
        if path:
            try:
                path = Path(path)
                data = json.loads(path.read_text(encoding="utf-8"))
                screen = path.with_name("performance-ui.json")
                if path.name == "performance.json" and screen.is_file():
                    data = {tr("Обмен и архив"): data,
                            tr("Обновление интерфейса"): json.loads(screen.read_text(encoding="utf-8"))}
                self.show_json("Узкие места прогона", data,
                               notice="Сбор профиля влияет на тайминг. Частоту замеров можно снизить или отключить их в настройках эксперимента.")
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, "Профиль прогона", str(error))

    def open_recording_parts(self, export=False):
        from .performance import RecordingRead, export_recording, read_recording_parts
        from .lifecycle import locate_recording

        if self.busy:
            return
        directory = QFileDialog.getExistingDirectory(self, "Папка длительной записи", str(self.archive_path))
        if not directory:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Большая запись")
        form = QFormLayout(dialog)
        first, last, workers, prefetch = QSpinBox(), QSpinBox(), QSpinBox(), QSpinBox()
        for field, low, high, value in ((first, 1, 1_000_000, 1), (last, 1, 1_000_000, 1_000_000),
                                       (workers, 1, 8, 4), (prefetch, 4, 16, 8)):
            field.setRange(low, high)
            field.setValue(value)
        first.valueChanged.connect(last.setMinimum)
        workers.valueChanged.connect(prefetch.setMinimum)
        form.addRow("Первый отсчёт", first)
        form.addRow("Последний отсчёт", last)
        if not export:
            form.addRow("Параллельные обработчики", workers)
            form.addRow("Очередь предзагрузки частей", prefetch)
        proceed = button("Прочитать диапазон" if not export else "Продолжить экспорт")
        proceed.clicked.connect(dialog.accept)
        form.addRow(proceed)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        def check():
            pause(self.cancel)

        def progress(*counts):
            self.signals.event.emit("recording_parts", counts)

        start, stop = first.value(), last.value()
        if export:
            target, _ = QFileDialog.getSaveFileName(self, "Экспорт длительной записи", "recording.csv", "CSV (*.csv)")
            if target:
                self.start_job("archive_recording_export", lambda: export_recording(
                    locate_recording(directory), target, start, stop, progress, check),
                    "Экспорт длительной записи")
        else:
            options = RecordingRead(workers.value(), prefetch.value())
            self.start_job("archive_recording_parts", lambda: read_recording_parts(
                locate_recording(directory), start, stop, options=options, check_cancel=check, partial=progress),
                "Чтение частей записи")

    def collect_support(self):
        from .environment_diagnostics import environment
        from .support_dialog import SupportDialog

        SupportDialog(self, self.state_path, lambda: environment(self.visa_backend)).exec()

    def open_profile_diagnostics(self):
        from .channel_profiles import ChannelProfiles
        from .profile_diagnostics import live_identity
        from .profile_diagnostics_dialog import ProfileDiagnosticsDialog

        if self.busy:
            return
        store = ChannelProfiles(self.state_path / "scpi-channels.json")
        try:
            dialog = ProfileDiagnosticsDialog(store, () if self.demo else self.devices, self.simulation.profile, self)
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            device = dialog.live_device
            dialog.deleteLater()
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Диагностика профилей SCPI", tr(str(error)))
            return
        if accepted and device is not None:
            self.start_job("scpi_profile_identity", lambda: (device, live_identity(self.hardware, device, self.cancel)),
                           "Сверка идентификатора SCPI…", device.address)

    def open_adapters(self):
        if self.busy:
            return
        from .adapter_dialog import AdapterDialog
        from .adapters import AdapterRegistry
        try:
            dialog = AdapterDialog(self, AdapterRegistry(self.state_path / "adapters.json"),
                                   lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(ROOT / "examples/sdk/README.md"))))
        except (OSError, ValueError, KeyError, TypeError) as error:
            QMessageBox.warning(self, "Локальные адаптеры", str(error))
            return
        dialog.exec()

    def simulation_available(self):
        if self.busy or not self.demo:
            QMessageBox.information(self, "Симуляция", "Откройте демо-режим и дождитесь завершения операции.")
            return False
        return True

    def choose_virtual_sample(self):
        if not self.simulation_available():
            return
        from .virtual_sample_dialog import VirtualSampleDialog
        dialog = VirtualSampleDialog(self, self.simulation.profile)
        if dialog.exec():
            try:
                self.state_path.mkdir(parents=True, exist_ok=True)
                dialog.selected.save(self.virtual_sample_path)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, "Виртуальный образец", str(error))
                return
            self.simulation = Simulator(profile=dialog.selected)
            self.update_simulation_mode()
            for card in self.bench.cards.values():
                card.clear()
            self.status.setText(f"{tr('Виртуальный образец')} · {dialog.selected.name}")

    def inject_fault(self):
        if not self.simulation_available():
            return
        from .fault_dialog import FAULT_CAPTIONS, FaultDialog
        dialog = FaultDialog(self, self.simulation.fault)
        if dialog.exec():
            fault = dialog.fault()
            self.simulation = Simulator(profile=self.simulation.profile, fault=fault)
            self.preview_on_scan = False
            self.update_simulation_mode()
            self.status.setText(f"{tr('Искусственный отказ')} · {tr(NAMES[fault.kind])} · "
                                f"{tr(FAULT_CAPTIONS[fault.mode])} · {fault.after} × {fault.times}")

    def reset_simulation_source(self):
        if self.simulation_available():
            self.simulation = Simulator(profile=self.simulation.profile)
            self.update_simulation_mode()
            self.status.setText("Источник данных · виртуальный образец")

    def update_simulation_mode(self):
        if not self.demo:
            title = "РЕАЛЬНЫЕ ПРИБОРЫ"
        elif self.simulation.replay:
            title = "ПОВТОР ОБМЕНА"
        elif self.simulation.fault:
            title = "ДЕМО · ОТКАЗ"
        else:
            title = "ДЕМОНСТРАЦИЯ"
        self.mode.setText(f"●  {tr(title)}")
        replay = self.simulation.replay.context() if self.demo and self.simulation.replay else None
        self.mode.setToolTip(f"{tr('Кадры записи')} · {replay['index']}/{replay['frames']}" if replay else "")

    def open_replay(self):
        from .exchange_replay import Replay
        from .replay_dialog import ReplayDialog
        if not self.simulation_available():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Запись обмена", "", "JSON (*.json)")
        if path:
            try:
                replay = Replay(path)
            except (OSError, ValueError, TypeError) as error:
                QMessageBox.warning(self, "Запись обмена", str(error))
                return
            dialog = ReplayDialog(self, replay)
            if dialog.exec():
                replay.speed = dialog.speed.value()
                self.simulation = Simulator(profile=self.simulation.profile, replay=replay)
                self.preview_on_scan = False
                self.update_simulation_mode()
                self.status.setText(f"{tr('Повтор записанного обмена')} · {replay.path.name} · 0/{len(replay.frames)}")

    def rewind_replay(self):
        if not self.simulation_available():
            return
        replay = self.simulation.replay
        if replay:
            replay.rewind()
            self.simulation = Simulator(profile=self.simulation.profile, replay=replay)
            self.update_simulation_mode()
            self.status.setText(f"{tr('Повтор записанного обмена')} · 0/{len(replay.frames)}")

    def tutorial(self):
        if not self.simulation_available():
            return
        from .learning_dialog import LearningDialog
        if self.learning_dialog is None:
            self.learning_dialog = LearningDialog(self)
        self.learning_dialog.show()
        self.learning_dialog.raise_()
        self.learning_dialog.activateWindow()

    def open_learning_examples(self):
        if not self.simulation_available():
            return
        from .learning_examples import EXAMPLES, run_example

        examples = {tr(example.title): example for example in EXAMPLES.values()}
        selected, accepted = QInputDialog.getItem(self, "Учебные примеры", "Выберите пример", list(examples),
                                                  editable=False)
        if not accepted:
            return
        example = examples[selected]
        if QMessageBox.question(self, tr(example.title), tr(example.instruction),
                                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
                                QMessageBox.StandardButton.Ok) != QMessageBox.StandardButton.Ok:
            return
        archive = self.current_archive()
        self.start_job("learning_example", lambda: run_example(example, archive, self.cancel),
                       "Учебный прогон…")

    def note_learning(self, key):
        if self.demo and self.learning_dialog is not None:
            self.learning_dialog.note(key)

    def open_project(self, checked=False, preview=False):
        folder = QFileDialog.getExistingDirectory(self, "Рабочая папка проекта",
                                                  str(self.project.root if self.project else ROOT))
        if not folder:
            return
        try:
            project = open_project_folder(self, folder)
            if project is None:
                return
            if preview:
                QMessageBox.information(self, "Миграция проекта", "Формат проекта актуален.")
            else:
                self.launch_project(project)
        except (OSError, ValueError, ResourceBusy) as error:
            QMessageBox.warning(self, "Рабочая папка проекта", str(error))

    def new_project(self, copy=False):
        if self.busy:
            QMessageBox.information(self, "Проект", "Дождитесь завершения текущей операции.")
            return
        current = self.project or Project(ROOT, "Основная папка", plans_path="examples")
        try:
            dialog = ProjectDialog(self, current, self.devices, copy)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Проект", str(error))
            return
        if not dialog.exec():
            return
        target, title, mode, selection = dialog.target, dialog.project_title, dialog.kind, dialog.selection
        self.start_job("project_create", lambda: prepare_project(target, title, current,
                                                                  kind=mode, selection=selection),
                       "Подготовка рабочей папки проекта…")

    def project_parameters(self):
        if self.busy:
            self.status.setText("Дождитесь завершения текущей операции.")
            return
        dialog = ProjectSettingsDialog(self, self.project, self.personal_view(), self.team_operator())
        while dialog.exec():
            try:
                if self.project:
                    actor = operator_name(dialog.actor.text())
                    updated = self.resolve_project_settings(dialog, actor)
                    if updated is None:
                        continue
                    self.project = updated
                    self.settings.setValue("team_operator", actor)
                    self.setWindowTitle(f"{self.project.title} · RFE Analytics Studio")
                personal = dialog.personal()
                for key in ("ui_scale", "contrast"):
                    if key in personal:
                        self.settings.setValue(key, personal[key])
                    else:
                        self.settings.remove(key)
                theme = self.current_view().contrast
                with QSignalBlocker(self.contrast_action), QSignalBlocker(self.standard_action):
                    self.contrast_action.setChecked(theme)
                    self.standard_action.setChecked(not theme)
                self.apply_view_style()
            except (OSError, ValueError, ResourceBusy) as error:
                QMessageBox.warning(dialog, "Общие и личные настройки…", str(error))
                continue
            break
        dialog.deleteLater()

    def resolve_project_settings(self, dialog, actor):
        resolutions = {}
        while True:
            try:
                return update_project(self.project, dialog.title.text(), dialog.shared(), dialog.default_plan.currentData(),
                                      actor=actor, resolutions=resolutions)
            except SharedSettingsConflict as error:
                conflict = SharedSettingsConflictDialog(error.conflicts, dialog)
                accepted = conflict.exec() == QDialog.DialogCode.Accepted
                resolutions.update(conflict.resolutions)
                conflict.deleteLater()
                if not accepted:
                    return None

    def team_operator(self):
        stored = self.settings.value("team_operator", self.plan_metadata.operator, type=str)
        try:
            return operator_name(stored)
        except ValueError:
            return operator_name()

    def open_shared_templates(self):
        if self.busy or self.project is None:
            if self.project is None:
                self.status.setText("Откройте папку проекта для совместной работы")
            return
        dialog = SharedTemplatesDialog(self.project, self.team_operator(), self.recipe, self)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        recipe = dialog.loaded
        actor = dialog.actor.text().strip()
        dialog.deleteLater()
        if actor and len(actor) <= 120:
            self.settings.setValue("team_operator", actor)
        if accepted and recipe is not None and (not self.steps or QMessageBox.question(
                self, "Открыть шаблон", "Заменить текущий сценарий?", QMessageBox.StandardButton.Yes |
                QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes):
            self.apply_recipe(recipe)
            self.switch_page("recipe", focus=True)

    def open_settings_journal(self):
        if self.busy or self.project is None:
            if self.project is None:
                self.status.setText("Откройте папку проекта для совместной работы")
            return
        try:
            dialog = SettingsJournalDialog(team_state(self.project).events, self)
            dialog.exec()
            dialog.deleteLater()
        except (OSError, ValueError, ResourceBusy) as error:
            QMessageBox.warning(self, "Журнал общих настроек", str(error))

    def personal_view(self):
        result = {}
        if self.settings.contains("ui_scale"):
            result["ui_scale"] = max(80, min(160, self.settings.value("ui_scale", 100, type=int)))
        if self.settings.contains("contrast"):
            result["contrast"] = self.settings.value("contrast", False, type=bool)
        return result

    def current_view(self):
        defaults = self.project.view if self.project else ViewDefaults()
        return effective_view(defaults, self.personal_view())[0]

    def apply_keys(self):
        for key, action in (self.page_shortcuts | {"commands": self.commands_action}).items():
            action.setShortcut(QKeySequence.fromString(self.keys[key], QKeySequence.SequenceFormat.PortableText))

    def configure_keys(self):
        dialog = ShortcutDialog(self, self.keys)
        if dialog.exec():
            self.keys = dialog.keys
            self.settings.setValue("keys", json.dumps(self.keys))
            self.apply_keys()

    def show_commands(self):
        actions = (*self.page_shortcuts.values(), *self.group_actions, self.keys_action,
                   self.scale_action, self.contrast_table_action, self.error_action)
        dialog = CommandDialog(self, actions)
        if dialog.exec() and dialog.chosen:
            dialog.chosen.trigger()

    def cycle_focus(self, direction):
        groups = (self.sidebar_rail, self.pages.currentWidget().widget(),
                  self.footer_scroll.widget())
        focused = QApplication.focusWidget()
        index = next((index for index, area in enumerate(groups) if focused and area.isAncestorOf(focused)),
                     -1 if direction > 0 else 0)
        for _ in groups:
            index = (index + direction) % len(groups)
            if index == 0:
                active = list(self.navigation.values())[self.pages.currentIndex()]
                (self.nav_filter if active.isHidden() else active).setFocus()
                return
            if focus_first(groups[index]):
                return

    def change_contrast(self, value):
        self.settings.setValue("contrast", value)
        self.apply_view_style()

    def apply_view_style(self):
        scale = self.current_view().ui_scale
        self.view_scale = ViewScale(scale)
        edge = self.view_scale.pixels(42)
        self.mascot.setPixmap(QPixmap(str(MASCOT)).scaled(edge, edge, Qt.AspectRatioMode.KeepAspectRatio,
                                                        Qt.TransformationMode.SmoothTransformation))
        self.scale_action.setText(f"{tr('Масштаб…')}  {scale}%")
        high = self.contrast_action.isChecked()
        app = QApplication.instance()
        app.setFont(QFont("Segoe UI", self.view_scale.pixels(10)))
        app.setProperty("studio_high_contrast", high)
        app.setStyleSheet(ui_style(STYLE, high, self.view_scale))
        for plot in self.findChildren(PlotWidget):
            plot.apply_contrast(high)
        controls = self.footer_scroll.widget()
        controls.adjustSize()
        self.footer_scroll.setFixedHeight(
            controls.sizeHint().height() + self.style().pixelMetric(self.style().PixelMetric.PM_ScrollBarExtent))
        screen = self.screen()
        if screen is not None:
            self.sidebar_rail.setFixedWidth(self.view_scale.sidebar_width(screen.availableGeometry().width()))

    def change_scale(self):
        scale, accepted = QInputDialog.getInt(self, "Масштаб интерфейса", "Процент",
                                              self.current_view().ui_scale, 80, 160, 5)
        if accepted:
            self.settings.setValue("ui_scale", scale)
            self.apply_view_style()

    def change_locale(self):
        names = {"Русские форматы": "ru", "Английские форматы": "en"}
        items = list(names)
        chosen, accepted = QInputDialog.getItem(self, "Числа и даты", "Региональный формат", items,
                                                 int(self.settings.value("locale", "ru", type=str) == "en"), False)
        if accepted:
            self.settings.setValue("locale", names[chosen])
            set_locale(language(), names[chosen])

    def change_language(self):
        names = {"Русский": "ru", "English": "en"}
        chosen, accepted = QInputDialog.getItem(self, "Язык интерфейса", "Язык", list(names),
                                               int(language() == "en"), False)
        if accepted:
            self.settings.setValue("ui_language", names[chosen])
            if names[chosen] != language():
                QMessageBox.information(self, "Язык интерфейса", "Язык изменится при следующем запуске Studio.")

    def filter_navigation(self, text):
        words = text.casefold().split()
        matches = False
        for heading, pages in self.nav_groups.values():
            any_visible = False
            for key in pages:
                identities = " ".join(device.label for device in self.devices if device.kind == key)
                haystack = " ".join((key, self.nav_titles[key], identities)).casefold()
                visible = all(word in haystack for word in words)
                self.navigation[key].setVisible(visible)
                any_visible |= visible
            heading.setVisible(any_visible)
            matches |= any_visible
        self.nav_empty.setVisible(not matches)

    def open_filtered_page(self):
        if self.nav_filter.text().strip():
            match = next((key for key, nav in self.navigation.items() if not nav.isHidden()), None)
            if match:
                panel = self.panels.get(match)
                if panel:
                    words = self.nav_filter.text().casefold().split()
                    prefix = f"{match} {self.nav_titles[match]}"
                    devices = [device for device in panel.devices
                               if all(word in f"{prefix} {device.label}".casefold() for word in words)]
                    if len(devices) == 1:
                        panel.target.setCurrentIndex(panel.target.findData(devices[0].address))
                self.switch_page(match, focus=True)

    def move_navigation(self, delta):
        position = self.nav_position + delta
        if 0 <= position < len(self.nav_history):
            self.nav_position = position
            self.switch_page(self.nav_history[position], focus=True, remember=False)

    def switch_page(self, name, focus=False, *, remember=True):
        if self.nav_filter.text() and self.navigation[name].isHidden():
            self.nav_filter.clear()
        if remember and (self.nav_position == -1 or self.nav_history[self.nav_position] != name):
            self.nav_history = [*self.nav_history[:self.nav_position + 1], name][-40:]
            self.nav_position = len(self.nav_history) - 1
        self.nav_back.setEnabled(self.nav_position > 0)
        self.nav_forward.setEnabled(self.nav_position < len(self.nav_history) - 1)
        self.nav_location.setText(f"{tr(self.nav_sections[name])}  /  {self.nav_titles[name]}")
        for key, nav in self.navigation.items():
            nav.setChecked(key == name)
        self.pages.setCurrentIndex(list(self.navigation).index(name))
        if focus:
            if not focus_first(self.pages.currentWidget().widget()):
                self.navigation[name].setFocus()
        if name == "results" and not self.busy:
            latest = Path(self.last_directory).resolve() if self.last_directory else None
            known = {run.directory for run in self.results.runs}
            if not known or latest and latest not in known:
                self.refresh_archive(latest)

    def update_devices(self, devices, inventory=None):
        self.devices = devices
        self.filter_navigation(self.nav_filter.text())
        self.inventory = inventory
        usb = inventory.usb if inventory else []
        self.bench.set_devices(devices, self.demo, usb)
        count = len(devices)
        if usb:
            self.device_count.setText(f"Видны по USB: {len(usb)}  ·  Протокол подтверждён: {count}")
        else:
            self.device_count.setText(f"Обнаружено приборов: {count}" if count else "Приборы не обнаружены")
        self.update_simulation_mode()
        self.mode.setStyleSheet("color: #ffbd73;" if self.demo else "")
        for kind, panel in self.panels.items():
            panel.set_devices(devices)
            matches = panel.devices
            physical = [row for row in usb if row.kind == kind and row.state != "ready"]
            state = self.cards[kind]
            state.setText(f"●  {matches[0].address}" if len(matches) == 1
                          else f"●  Подключено: {len(matches)}" if matches else
                          f"◐  {physical[0].status}" if physical else "○  Не подключён")
            state.setStyleSheet("color: #7de1c4;" if matches else "color: #ffc98c;" if physical else "")
            details = [device.label for device in matches] + [f"{row.model} · {row.status}\n{row.hint}" for row in physical]
            state.setToolTip("\n".join(details))
            if physical and not matches:
                panel.target.setItemText(0, physical[0].status)
                panel.target.setToolTip("\n".join(details))
            else:
                panel.target.setToolTip("")
        self.bench.set_available(not self.busy)
        self.usb_details.setEnabled(not self.busy and inventory is not None and not self.demo)

    def open_usb_details(self):
        if self.inventory and not self.demo:
            dialog = self.usb_dialog = InventoryDialog(self.inventory, self)
            dialog.profile_requested.connect(self.change_usb_profile)
            dialog.probe_requested.connect(self.refresh_usb_device)
            dialog.history_requested.connect(self.show_usb_history)
            try:
                dialog.exec()
            finally:
                self.usb_dialog = None

    def profile_inventory(self, report, *, record):
        try:
            return self.profiles.decorate(report, record=record)
        except (OSError, sqlite3.Error) as error:
            report.notes.append(f"Паспорта приборов · {error}")
            return report

    def change_usb_profile(self, key, values):
        if self.busy or self.inventory is None:
            return
        try:
            self.profiles.change(key, **values)
        except (ValueError, OSError, sqlite3.Error) as error:
            QMessageBox.warning(self.usb_dialog, "Паспорт прибора", str(error))
            return
        report = self.profile_inventory(self.inventory, record=False)
        self.update_devices(report.ready, report)
        self.diagnostics.setPlainText("\n".join(report.lines()))
        if self.usb_dialog:
            self.usb_dialog.set_report(report)

    def refresh_usb_device(self, key):
        if self.busy or self.inventory is None:
            return
        previous = self.inventory
        if self.usb_dialog:
            self.usb_dialog.set_busy(True)

        def recheck():
            return self.profile_inventory(targeted_scan(self.hardware, previous, key), record=True)

        self.start_job("usb_probe", recheck, "Перепроверка USB-прибора…")

    def show_usb_history(self, key):
        try:
            DeviceHistoryDialog(self.profiles, key, self.usb_dialog or self).exec()
        except (OSError, sqlite3.Error) as error:
            QMessageBox.warning(self, "История приборов", str(error))

    def toggle_demo(self):
        if self.busy:
            return
        self.demo = not self.demo
        if not self.demo and self.learning_dialog is not None:
            self.learning_dialog.hide()
        self.preview_on_scan = self.demo and not (self.simulation.fault or self.simulation.replay)
        self.toggle.setText("Реальные приборы" if self.demo else "Демо-режим")
        self.records.clear()
        self.snapshot_records.clear()
        self.bench.export.setEnabled(False)
        self.last_directory = ""
        for panel in self.panels.values():
            panel.reset_series()
            panel.last = None
            panel.export_button.setEnabled(False)
            for caption, display in panel.cards:
                caption.setText("—")
                display.setText("—")
            panel.details.setText("Ожидание измерения")
        self.update_devices([])
        self.detect()

    def change_addresses(self):
        options = ConnectionDialog(self.manual, self.visa_backend, self)
        if options.exec() == QDialog.DialogCode.Accepted:
            updated = replace(self.active_stand, addresses=tuple(options.addresses), visa_backend=options.backend)
            self.save_stands(tuple(updated if stand.id == updated.id else stand for stand in self.stands), updated.id)

    def open_stands(self):
        if self.busy:
            return
        if self.stand_error:
            QMessageBox.warning(self, "Файл стендов", self.stand_error)
            return
        dialog = StandDialog(self.stands, self.stand_id, self.devices,
                             self.inventory.usb if self.inventory else (), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.save_stands(dialog.stands, dialog.active)

    def save_stands(self, stands, active):
        if self.stand_error:
            QMessageBox.warning(self, "Файл стендов", self.stand_error)
            return
        try:
            self.stands, self.stand_id = self.stand_store.save(stands, active)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Стенды", str(error))
            return
        self.active_stand = next(stand for stand in self.stands if stand.id == self.stand_id)
        self.manual, self.visa_backend = list(self.active_stand.addresses), self.active_stand.visa_backend
        self.stand_button.setText(self.active_stand.name)
        self.detect()

    def report_stand_changes(self, report):
        active = {role.target for role in self.active_stand.roles if role.target}
        observed = {device.address for device in report.ready} | {item.key for item in report.usb}
        for stand in self.stands:
            if stand.id == self.stand_id:
                continue
            for role in stand.roles:
                if role.target in observed and role.target not in active:
                    report.notes.append(f"Стенд «{stand.name}» · его прибор для роли «{role.name}» виден на текущем стенде")
        return report

    def periodic_scan(self):
        if self.auto.isChecked() and not self.demo and not self.busy and not self.queue_active and self.usb_dialog is None:
            self.detect()

    def detect(self):
        if self.busy:
            return
        backend, addresses, visa = self.instruments, self.manual.copy(), self.visa_backend
        self.scan_label.setText("Опрос подключений…")
        demo = self.demo

        def detect_devices():
            if not demo:
                backend.configure_visa(visa)
                return self.report_stand_changes(self.profile_inventory(scan_inventory(backend, addresses), record=True))
            devices, notes = backend.discover(addresses)
            return Inventory(timestamp(), [], devices, notes)

        self.start_job("scan", detect_devices, "Опрос подключений…")

    def start_job(self, job, function, message, resource=""):
        self.busy = job
        self.job_operation, self.job_resource = message.removesuffix("…"), resource
        self.job_failure = None
        self.cancel.clear()
        self.status.setText(message)
        self.set_enabled(False)

        def execute():
            try:
                result = function()
            except Exception as error:
                self.signals.finished.emit(job, None, error)
            else:
                self.signals.finished.emit(job, result, None)

        self.pool.submit(execute)

    def set_enabled(self, enabled):
        self.drift_notice.setEnabled(enabled)
        if self.run_event_dialog is not None:
            self.run_event_dialog.set_actions(enabled and self.demo, self.busy == "journal_replay")
        for control in (self.toggle, self.scan, self.addresses, self.stand_button, self.recipe_name, self.repeats, self.load_button,
                        self.save_button, self.start_button, self.output, self.choose_output, self.plan_button,
                        self.analysis_template_button,
                        self.validate_button, self.sample_button, self.blocks_button, self.revisions_button,
                        self.variables_button, self.queue_add, self.estimate_button, self.recovery_button, self.power_program,
                        self.recording_button,
                        self.frequency_plan, self.frequency_controls, self.view_results, *self.edit_buttons):
            control.setEnabled(enabled)
        custom_cycles = bool(self.cycle_table or self.sweep_plan)
        self.repeats.setEnabled(enabled and not custom_cycles)
        self.frequency_plan.setEnabled(enabled and not custom_cycles)
        self.undo_button.setEnabled(enabled and bool(self.edits.previous))
        self.redo_button.setEnabled(enabled and bool(self.edits.next))
        self.stop.setEnabled(not enabled and self.busy in ("manual", "experiment", "snapshot",
                                                          "archive_simulation_choices", "archive_simulation_fit",
                                                          "archive_recording_parts", "archive_recording_export",
                                                          "archive_index", "archive_layers", "archive_lab_batch", "archive_lab_history",
                                                          "archive_lot_quality", "archive_lab_channels",
                                                          "scpi_profile_identity",
                                                          "archive_backup",
                                                          "archive_backup_scheduled", "archive_restore",
                                                          "archive_restore_project", "archive_relocate", "journal_replay"))
        self.pause_run.setEnabled(not enabled and self.busy == "experiment")
        self.recording_pause.setEnabled(not enabled and self.busy == "recording")
        self.power_stop_button.setEnabled(not self.emergency_running)
        self.bench.set_available(enabled)
        self.usb_details.setEnabled(enabled and self.inventory is not None and not self.demo)
        self.power_state_button.setEnabled(enabled)
        self.results.set_available(enabled)
        self.table.setDragEnabled(enabled)
        self.table.setAcceptDrops(enabled)
        for panel in self.panels.values():
            panel.run_button.setEnabled(enabled and bool(panel.devices))
            for control in (panel.parameters, panel.target, panel.action, panel.add_button, panel.live,
                            panel.auto_range, panel.wait_settings, panel.apply_exposure, panel.trigger_wait):
                control.setEnabled(enabled)

    def stop_job(self, *, reason="Остановлено оператором"):
        if self.run_control is not None:
            self.run_control.cancel_reason = reason
        self.queue_active = False
        self.cancel.set()
        if self.pending_operator is not None:
            self.pending_operator.close()
        self.stop.setEnabled(False)
        self.status.setText("Остановка…")

    def recipe(self):
        plan = None
        if self.frequency_plan.isChecked():
            plan = self.frequency_from.value(), self.frequency_to.value(), self.frequency_scale.currentData()
        return Recipe(self.recipe_name.text(), self.repeats.value(), tuple(self.steps), plan,
                      self.plan_metadata, self.cycle_table, self.sample, self.revision, self.variables,
                      self.sweep_plan, self.flow, self.disk_reserve_mib, self.telemetry_settings,
                      self.service_settings, self.parallel, self.sync_settings,
                      self.calibrations, self.uncertainty, self.storage_mode, self.repeat_of,
                      self.analysis_template).normalized()

    def edit_variables(self):
        if self.busy:
            return
        dialog = VariableDialog(self.variables, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.variables = dialog.variables
            self.redraw_steps(self.table.currentRow())

    def select_sample(self):
        try:
            library = self.sample_library.load()
            dialog = SampleDialog(library, self.sample, self, lots=self.sample_library.load_lots())
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.sample_library.save(dialog.samples)
                self.sample = dialog.sample
                self.plan_metadata = replace(self.plan_metadata, sample=self.sample.code if self.sample else "")
                self.redraw_steps(self.table.currentRow())
        except (ValueError, OSError, ResourceBusy) as error:
            QMessageBox.warning(self, "Библиотека образцов", str(error))

    def edit_lots(self):
        if self.busy:
            return
        try:
            dialog = LotDialog(self.sample_library.load_lots(), self)
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            lot, original = dialog.lot, dialog.original
            dialog.deleteLater()
            if accepted:
                self.sample_library.save_lot(lot, original)
        except (ValueError, OSError, ResourceBusy) as error:
            QMessageBox.warning(self, "Карточки партий", str(error))

    def plan_options(self):
        dialog = PlanOptions(self.plan_metadata, self.cycle_table, self, sweep_plan=self.sweep_plan,
                             steps=self.steps, flow=self.flow, disk_reserve_mib=self.disk_reserve_mib,
                             telemetry=self.telemetry_settings, services=self.service_settings, parallel=self.parallel,
                             sync=self.sync_settings, calibrations=self.calibrations, uncertainty=self.uncertainty,
                             storage_mode=self.storage_mode)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if self.cycle_table != dialog.cycle_table:
                self.edits.clear()
            self.plan_metadata, self.cycle_table = dialog.metadata, dialog.cycle_table
            self.sweep_plan = dialog.sweep_plan
            self.flow = dialog.flow
            self.disk_reserve_mib = dialog.disk_reserve_mib
            self.telemetry_settings = dialog.telemetry
            self.service_settings = dialog.services
            self.parallel = dialog.parallel
            self.sync_settings = dialog.sync
            self.calibrations, self.uncertainty = dialog.calibrations, dialog.uncertainty
            self.storage_mode = dialog.storage_mode
            if self.sample and self.sample.code != self.plan_metadata.sample:
                self.sample = None
            if self.cycle_table:
                self.repeats.setValue(len(self.cycle_table))
                self.frequency_plan.setChecked(False)
            if self.sweep_plan:
                self.frequency_plan.setChecked(False)
                try:
                    self.repeats.setValue(self.sweep_plan.compile(self.steps).total)
                except ValueError as error:
                    self.status.setText(str(error))
            self.set_enabled(True)
            self.redraw_steps(self.table.currentRow())

    def validate_plan(self):
        from .lab_run import load_run_template

        try:
            recipe = self.recipe()
            if recipe.analysis_template:
                load_run_template(recipe)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Проверка плана", str(error))
            return
        active = sum(step.enabled for step in recipe.steps)
        lines = [f"Активных шагов: {active} из {len(recipe.steps)}",
                 f"Стенд: {self.active_stand.name}",
                 f"Циклов: {recipe.repeats} · действий: {active * recipe.repeats}",
                 f"Шагов с допуском: {sum(step.enabled and step.limit is not None for step in recipe.steps)}"]
        try:
            devices = bind_recipe(recipe, self.devices, self.active_stand)
        except ValueError as error:
            lines.append(f"Для запуска требуется подключение · {error}")
        else:
            role_bindings = self.active_stand.bindings(self.devices)
            for role in self.active_stand.roles:
                device, issue = role_bindings[role.key]
                lines.append(f"{role.name}  →  {device.label if device else issue}")
            lines.extend(device.label for device in dict.fromkeys(devices) if device is not None)
        changed = []
        for number, step in enumerate(recipe.steps, 1):
            if not step.enabled:
                continue
            step = step.resolve(recipe.variables)
            if step.kind == "owon" and step.action in {"set", "output_on", "output_off"}:
                channel = step.args["channel"]
                if step.sources or step.formulas:
                    effect = "Уставки вычисляются по показаниям или формулам"
                else:
                    effect = (f"{step.args['volts']:g} В, {step.args['amps']:g} А"
                              if step.action == "set" else step.label)
                changed.append(f"Шаг {number} · OWON CH{channel} · {effect}")
            elif (step.kind == "rigol" and step.action in {"setup", "run", "stop", "single"} or
                  step.kind == "gw" and step.action == "command"):
                effect = step.args.get("command", step.label)
                changed.append(f"Шаг {number} · {NAMES[step.kind]} · {effect}")
        if changed:
            lines.extend(("", "Изменения состояния приборов", *changed[:12]))
            if len(changed) > 12:
                lines.append(f"Ещё {len(changed) - 12} операций")
        QMessageBox.information(self, "План проверен", "\n".join(lines))

    def draft_signature(self):
        sweep = None
        if self.frequency_plan.isChecked():
            sweep = self.frequency_from.value(), self.frequency_to.value(), self.frequency_scale.currentData()
        return (self.recipe_name.text(), self.repeats.value(), sweep, self.plan_metadata,
                self.sample, tuple(self.steps), tuple(dict(row) for row in self.cycle_table), self.variables,
                self.sweep_plan, self.flow, self.disk_reserve_mib, self.telemetry_settings, self.service_settings,
                self.parallel, self.sync_settings, self.calibrations, self.uncertainty, self.storage_mode, self.repeat_of,
                self.analysis_template)

    def refresh_plan_info(self):
        active = sum(step.enabled for step in self.steps)
        text = f"Активных шагов: {active} из {len(self.steps)}"
        if self.cycle_table:
            text += f"  ·  Таблица циклов: {len(self.cycle_table)}"
        if self.sweep_plan:
            text += f"  ·  Развёртка: {len(self.sweep_plan.axes)} осей"
        if self.flow:
            text += f"  ·  Блоков управления: {len(self.flow)}"
        if self.plan_metadata.sample:
            text += f"  ·  Образец: {self.plan_metadata.sample}"
        if self.revision:
            text += f"  ·  Версия {self.revision[:8]}"
        if self.variables:
            text += f"  ·  Переменных: {len(self.variables)}"
        if self.analysis_template:
            text += f"  ·  {tr('Шаблон анализа')} {Path(self.analysis_template).name}"
        self.detach_lab_template_action.setEnabled(bool(self.analysis_template))
        self.analysis_template_button.setToolTip(self.analysis_template)
        if self.saved_draft is not None and self.saved_draft != self.draft_signature():
            text += "  ·  Изменён"
        self.plan_info.setText(text)
        self.undo_button.setEnabled(not self.busy and bool(self.edits.previous))
        self.redo_button.setEnabled(not self.busy and bool(self.edits.next))
        self.blocks_button.setEnabled(not self.busy)

    def capture_steps(self):
        return EditState(tuple(self.steps), tuple(dict(row) for row in self.cycle_table), self.selected_steps())

    def restore_steps(self, state):
        if state is not None:
            self.steps, self.cycle_table = list(state.steps), state.cycle_table
            self.redraw_steps()
            self.select_steps(state.selected)

    def undo_steps(self):
        if not self.busy:
            self.restore_steps(self.edits.undo(self.capture_steps()))

    def redo_steps(self):
        if not self.busy:
            self.restore_steps(self.edits.redo(self.capture_steps()))

    def redraw_steps(self, row=None):
        self.refresh_plan_info()
        self.table.model().reset_rows(len(self.steps), self.step_row)
        if row is not None and 0 <= row < len(self.steps):
            self.table.selectRow(row)
        self.search_status.clear()

    def step_row(self, row):
        step = self.steps[row]
        fields = []
        for parameter in ACTIONS[step.kind][step.action].parameters:
            key = parameter.key
            if key == "frequency" and step.kind == "e7" and self.frequency_plan.isChecked():
                fields.append("Частота: по циклу")
            elif key in step.bindings:
                fields.append(parameter.label + ": ${" + step.bindings[key] + "}")
            elif key in step.formulas:
                fields.append(f"{parameter.label} = {step.formulas[key]}")
            elif key in step.sources:
                fields.append(f"{parameter.label} ← {step.sources[key].parameter}")
            elif key in step.unit_inputs:
                fields.append(f"{parameter.label}: {step.unit_inputs[key]} → {step.args[key]:g} {parameter.unit}")
            elif step.args.get(key) not in ("", None):
                fields.append(f"{parameter.label}: {step.args[key]}")
        if step.limit:
            fields.insert(0, f"Допуск: {step.limit.parameter}")
        if step.origin:
            fields.append(step.origin)
        if step.calculations:
            fields.append("Расчёт: " + ", ".join(item.name for item in step.calculations))
        if step.monitor:
            fields.append("До стабилизации" if step.monitor.mode == "stable" else "До порога")
        if step.retry:
            fields.append(f"Попыток: {step.retry.attempts}")
        target = f"Роль · {step.target[5:]}" if step.target.startswith("role:") else step.target or "Автовыбор"
        return NAMES[step.kind], step.label, target, "  ·  ".join(fields), "—" if step.enabled else "Пропуск"

    def selected_steps(self):
        return tuple(sorted(index.row() for index in self.table.selectionModel().selectedRows()))

    def select_steps(self, rows):
        model = self.table.model()
        selection = self.table.selectionModel()
        selected = QItemSelection()
        if rows:
            first = last = rows[0]
            for row in rows[1:]:
                if row != last + 1:
                    selected.select(model.index(first, 0), model.index(last, model.columnCount() - 1))
                    first = row
                last = row
            selected.select(model.index(first, 0), model.index(last, model.columnCount() - 1))
        selection.select(selected, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        if rows:
            selection.setCurrentIndex(model.index(rows[-1], 0), QItemSelectionModel.SelectionFlag.NoUpdate)

    def jump_to_step(self):
        if not self.steps:
            return
        number, accepted = QInputDialog.getInt(self, "К шагу", "Номер шага", max(1, self.table.currentRow() + 1),
                                               1, len(self.steps))
        if accepted:
            self.table.selectRow(number - 1)
            self.table.scrollTo(self.table.model().index(number - 1, 0))

    def toggle_step_search(self):
        show = self.step_search.isHidden()
        self.step_search.setVisible(show)
        if show:
            self.step_text.setFocus()
            self.step_text.selectAll()
        else:
            self.table.setFocus()

    def update_step_actions(self):
        kind = self.step_kind.currentData()
        actions = ACTIONS[kind].values() if kind else (action for group in ACTIONS.values() for action in group.values())
        self.step_action.clear()
        self.step_action.addItem("Все действия", "")
        self.step_action.addItems(sorted({action.label for action in actions}))

    def find_step(self, delta):
        kind = self.step_kind.currentData()
        action = self.step_action.sourceText() if self.step_action.currentIndex() else ""
        needle = self.step_text.text().strip().casefold()
        matches = []
        for row, step in enumerate(self.steps):
            if kind and step.kind != kind or action and step.label != action:
                continue
            if not needle or needle in " ".join(self.step_row(row)).casefold():
                matches.append(row)
        if not matches:
            self.search_status.setText("Совпадений нет")
            return
        current = self.table.currentRow()
        if delta > 0:
            row = next((row for row in matches if row > current), matches[0])
        else:
            row = next((row for row in reversed(matches) if row < current), matches[-1])
        self.table.selectRow(row)
        self.table.scrollTo(self.table.model().index(row, 0))
        self.search_status.setText(f"{matches.index(row) + 1} из {len(matches)}")

    def add_step(self):
        if self.busy:
            return
        dialog = StepDialog(self.devices, self, roles=self.active_stand.roles,
                            variables=self.variables, previous=self.steps)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.append_steps((dialog.step,))

    def add_power_program(self):
        if self.busy:
            return
        options = ("Настроить запуск питания", "Задать профиль питания")
        action, accepted = QInputDialog.getItem(self, "Программа OWON", "Действие", options, editable=False)
        if not accepted:
            return
        if action == options[0]:
            text, accepted = QInputDialog.getMultiLineText(self, action,
                "Один канал на строку. Канал, В, А и пауза после включения в секундах.", "1 1 0.02 0.5")
            parser = sequence
        else:
            text, accepted = QInputDialog.getText(self, action,
                "Канал, начальные В, конечные В, шаг В, предел А и интервал в секундах.",
                text="1 0 1 0.1 0.02 0.5")
            parser = ramp
        if accepted:
            try:
                self.append_steps(parser(text))
            except (ArithmeticError, ValueError) as error:
                QMessageBox.warning(self, action, str(error))

    def append_steps(self, steps):
        return self.insert_steps(len(self.steps), steps)

    def insert_steps(self, index, steps):
        steps = tuple(steps)
        if self.busy or not steps:
            return False
        if len(self.steps) + len(steps) > MAX_RECIPE_STEPS:
            QMessageBox.warning(self, "Сценарий", "В сценарии допускается до 20 000 шагов")
            return False
        self.edits.record(self.capture_steps())
        mapping = list(range(len(self.steps)))
        mapping[index:index] = [None] * len(steps)
        self.remap_cycles(mapping)
        self.steps[index:index] = Step.copy_steps(steps)
        self.redraw_steps(index + len(steps) - 1)
        return True

    def open_blocks(self):
        if self.busy:
            return
        try:
            blocks = self.block_library.load()
            options = []
            if blocks:
                options.append("Вставить сохранённый блок")
            if self.steps:
                options.append("Сохранить диапазон шагов")
            if not options:
                self.status.setText("Добавьте шаги, чтобы создать первый блок")
                return
            action, accepted = QInputDialog.getItem(self, "Библиотека блоков", "Действие", options, editable=False)
            if accepted and action == "Сохранить диапазон шагов":
                self.save_block()
            elif accepted:
                choices = {block.caption: block for block in reversed(blocks)}
                caption, chosen = QInputDialog.getItem(self, "Вставить блок", "Блок и версия",
                                                       list(choices), editable=False)
                if chosen:
                    self.insert_block(choices[caption])
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "Библиотека блоков", str(error))

    def open_revisions(self):
        if self.busy:
            return
        title = "Версии сценария"
        try:
            versions = self.revision_library.load()
            options = []
            if self.steps:
                options.append("Создать версию текущего сценария")
            if versions:
                options.extend(("Открыть версию", "Изменения относительно родительской версии"))
            if not options:
                self.status.setText("Добавьте шаги, чтобы создать версию сценария")
                return
            action, accepted = QInputDialog.getItem(self, title, "Действие", options, editable=False)
            if not accepted:
                return
            if action.startswith("Создать"):
                comment, accepted = QInputDialog.getText(self, title, "Комментарий об изменениях")
                if accepted:
                    version = self.revision_library.create(self.recipe(), comment)
                    self.revision = version.id
                    self.saved_draft = self.draft_signature()
                    self.refresh_plan_info()
                    self.status.setText(f"Сохранена версия · {version.caption}")
                return
            choices = {version.caption: version for version in versions}
            caption, accepted = QInputDialog.getItem(self, title, "Версия", list(choices), editable=False)
            if not accepted:
                return
            version = choices[caption]
            if action == "Открыть версию":
                if self.saved_draft != self.draft_signature() and QMessageBox.question(
                    self, title, "Заменить несохранённые правки выбранной версией?",
                ) != QMessageBox.StandardButton.Yes:
                    return
                self.apply_recipe(version.recipe)
                self.status.setText(f"Открыта версия · {version.caption}")
                return
            parent = next((entry for entry in versions if entry.id == version.parent), None)
            if parent:
                changes = describe_changes(parent.recipe, version.recipe)
            else:
                changes = f"Родительская версия {version.parent[:8]} отсутствует в библиотеке" if version.parent else "Первая версия"
            dialog = QMessageBox(QMessageBox.Icon.Information, title, version.caption, parent=self)
            dialog.setDetailedText(changes)
            dialog.exec()
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, title, str(error))

    def save_block(self):
        title = "Сохранить блок"
        count = len(self.steps)
        first, accepted = QInputDialog.getInt(self, title, "Первый шаг", max(1, self.table.currentRow() + 1), 1, count)
        if not accepted:
            return
        last, accepted = QInputDialog.getInt(self, title, "Последний шаг", first, first, count)
        if not accepted:
            return
        name, accepted = QInputDialog.getText(self, title, "Имя блока")
        if not accepted:
            return
        group, accepted = QInputDialog.getText(self, title, "Группа (можно оставить пустой)")
        if accepted:
            block = self.block_library.append(name, self.steps[first - 1:last], group)
            self.status.setText(f"Сохранён блок · {block.caption}")

    def insert_block(self, block):
        roles = {role.name: role.kind for role in self.active_stand.roles}
        for step in block.steps:
            role = step.target.removeprefix("role:") if step.target.startswith("role:") else ""
            if role in roles and roles[role] != step.kind:
                raise ValueError(f"Роль {role} на выбранном стенде относится к другому прибору")
        row = self.table.currentRow()
        position = row + 1 if row >= 0 else len(self.steps)
        if self.insert_steps(position, (replace(step, origin=block.origin) for step in block.steps)):
            self.status.setText(f"Вставлен блок · {block.caption}")

    def add_current(self, kind):
        try:
            panel = self.panels[kind]
            step = panel.get_step()
            if len(panel.devices) < 2:
                step = replace(step, target="")
            else:
                selected = step.bind(self.devices)
                if selected.stable_id:
                    step = replace(step, target=selected.stable_id)
        except ValueError as error:
            QMessageBox.warning(self, "Настройки прибора", str(error))
            return
        if self.append_steps((step,)):
            self.status.setText(f"Добавлен шаг {len(self.steps)} · {NAMES[kind]} · {step.label}")

    def edit_step(self):
        row = self.table.currentRow()
        if self.busy or row < 0:
            return
        dialog = StepDialog(self.devices, self, self.steps[row], self.active_stand.roles, self.variables, self.steps[:row])
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if self.steps[row] != dialog.step:
                self.edits.record(self.capture_steps())
                self.steps[row] = dialog.step
                self.redraw_steps(row)

    def remove_step(self):
        rows = self.selected_steps()
        if not self.busy and rows:
            self.edits.record(self.capture_steps())
            removing = set(rows)
            remaining = [index for index in range(len(self.steps)) if index not in removing]
            self.remap_cycles(remaining)
            self.steps = [self.steps[index] for index in remaining]
            self.redraw_steps(min(rows[0], len(self.steps) - 1))

    def duplicate_step(self):
        rows = self.selected_steps()
        if not self.busy and rows:
            if len(self.steps) + len(rows) > MAX_RECIPE_STEPS:
                QMessageBox.warning(self, "Сценарий", "В сценарии допускается до 20 000 шагов")
                return
            self.edits.record(self.capture_steps())
            mapping = list(range(len(self.steps)))
            index = rows[-1] + 1
            mapping[index:index] = rows
            self.remap_cycles(mapping)
            self.steps[index:index] = Step.copy_steps(self.steps[row] for row in rows)
            self.redraw_steps()
            self.select_steps(tuple(range(index, index + len(rows))))

    def set_step_status(self, row, state):
        if self.run_foreign:
            return
        self.table.model().set_status(row, state)

    def confirm_demo_replacement(self):
        if not self.demo or self.busy:
            return False
        return not self.steps or QMessageBox.question(
            self, "Открыть демо-эксперимент",
            "Заменить текущий сценарий демонстрационным?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def demo_recipe(self):
        if not self.confirm_demo_replacement():
            return
        steps = tuple(Step(kind, action, settings) for kind, action, settings in (
            ("e7", "measure", {"settle": 0.1}),
            ("gw", "measure", {}),
            ("owon", "measure", {}),
            ("rigol", "capture", {}),
            ("s100", "capture", {}),
        ))
        self.apply_recipe(Recipe("Спектр и электрические измерения", 3, steps, (100, 10000, "log")).normalized())
        self.switch_page("recipe")
        self.status.setText("Демо-сценарий загружен")

    def demo_stress(self):
        if self.confirm_demo_replacement():
            self.apply_recipe(stress_recipe())
            self.switch_page("recipe")
            self.status.setText("Загружен демо-сценарий из 1000 шагов")

    def move_step(self, delta):
        rows = self.selected_steps()
        if self.busy or not rows or rows[0] + delta < 0 or rows[-1] + delta >= len(self.steps):
            return
        self.edits.record(self.capture_steps())
        mapping = list(range(len(self.steps)))
        for row in rows if delta < 0 else reversed(rows):
            adjacent = row + delta
            mapping[row], mapping[adjacent] = mapping[adjacent], mapping[row]
        self.remap_cycles(mapping)
        self.steps = [self.steps[row] for row in mapping]
        self.redraw_steps()
        self.select_steps(tuple(row + delta for row in rows))

    def reorder_block(self, first, end, target):
        from .experiment import check_step_sources
        from .parallel import compile_groups

        if self.busy or not (0 <= first < end <= len(self.steps) and 0 <= target <= len(self.steps)):
            return
        if first <= target <= end:
            return
        mapping = list(range(len(self.steps)))
        moved = mapping[first:end]
        del mapping[first:end]
        position = target if target < first else target - len(moved)
        mapping[position:position] = moved
        steps = [self.steps[index] for index in mapping]
        try:
            check_step_sources(steps)
            if self.flow:
                compile_flow(self.flow, steps, self.repeats.value())
            if self.parallel:
                compile_groups(self.parallel, steps, self.flow)
        except ValueError as error:
            self.status.setText(f"{tr('Блок оставлен на месте')} · {tr(str(error))}")
            return
        self.edits.record(self.capture_steps())
        self.remap_cycles(mapping)
        self.steps = steps
        self.redraw_steps()
        self.select_steps(range(position, position + len(moved)))
        self.table.scrollTo(self.table.model().index(position, 0))
        self.status.setText(tr("Шаги {0}–{1} перемещены").format(position + 1, position + len(moved)))

    def remap_cycles(self, mapping):
        if not self.cycle_table:
            return
        targets = {}
        for new, old in enumerate(mapping, 1):
            if old is not None:
                targets.setdefault(old + 1, []).append(new)
        remapped = []
        for row in self.cycle_table:
            updated = {}
            for column, value in row.items():
                old, parameter = parse_column(column)
                for new in targets.get(old, ()):
                    updated[f"{new}.{parameter}"] = value
            remapped.append(updated)
        self.cycle_table = tuple(remapped)

    def load_recipe(self):
        self.open_recipe_file("Открыть эксперимент")

    def load_long_recipe(self):
        self.open_recipe_file("Открыть длинный сценарий")

    def open_recipe_file(self, title):
        if self.busy:
            return
        path, _ = QFileDialog.getOpenFileName(self, title, str(self.project.plans) if self.project else "",
                                              "Эксперимент (*.json)")
        if path:
            self.start_job("recipe_open", lambda: Recipe.load(path), "Чтение сценария…")

    def apply_recipe(self, recipe):
        self.edits.clear()
        self.revision = recipe.revision
        self.variables = recipe.variables
        self.sweep_plan = recipe.sweep_plan
        self.flow = recipe.flow
        self.parallel = recipe.parallel
        self.sync_settings = recipe.sync
        self.calibrations, self.uncertainty = recipe.calibrations, recipe.uncertainty
        self.storage_mode = recipe.storage_mode
        self.repeat_of = recipe.repeat_of
        self.analysis_template = recipe.analysis_template
        self.disk_reserve_mib = recipe.disk_reserve_mib
        self.telemetry_settings = recipe.telemetry
        self.service_settings = recipe.services
        self.recipe_name.setText(recipe.name)
        self.repeats.setValue(recipe.repeats)
        self.frequency_plan.setChecked(recipe.e7_sweep is not None)
        if recipe.e7_sweep:
            start, stop, scale = recipe.e7_sweep
            self.frequency_from.setValue(start)
            self.frequency_to.setValue(stop)
            self.frequency_scale.setCurrentIndex(self.frequency_scale.findData(scale))
        self.steps = [step if step.id else step.copied() for step in recipe.steps]
        self.plan_metadata, self.cycle_table = recipe.metadata, recipe.cycle_table
        self.sample = recipe.sample
        self.saved_draft = self.draft_signature()
        self.set_enabled(True)
        self.redraw_steps(0)

    def save_recipe(self):
        try:
            recipe = self.recipe()
            path, _ = QFileDialog.getSaveFileName(self, "Сохранить эксперимент",
                                                  str(self.project.plans) if self.project else "", "Эксперимент (*.json)")
            if path:
                root = self.project.root if self.project and Path(path).resolve().is_relative_to(self.project.root) else None
                recipe.save(path, root)
                self.saved_draft = self.draft_signature()
                self.refresh_plan_info()
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "Файл эксперимента", str(error))

    def pick_output(self):
        path = QFileDialog.getExistingDirectory(self, "Каталог результатов", self.output.text())
        if path:
            self.output.setText(path)

    def show_output(self):
        path = Path(self.last_directory or self.output.text())
        if path.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))
        else:
            self.status.setText("Папка появится после запуска эксперимента")

    def archive_runs(self, folder):
        known = {run.directory: run for run in discover_runs(folder)} if folder else {}
        known.update({path: run for path, run in self.external_runs.items() if path not in known})
        return list(known.values())

    def refresh_archive(self, selected=None):
        if self.busy:
            return
        try:
            runs = self.archive_runs(self.output.text().strip())
            if selected is None and self.results.visible_run:
                selected = self.results.visible_run.directory
            if selected is None and runs:
                selected = Path(self.last_directory).resolve() if self.last_directory else runs[0].directory
            run = self.results.set_runs(runs, selected)
            if run:
                self.load_archive_index(run)
            else:
                self.results.set_index(None, {})
        except (OSError, ValueError) as error:
            self.results.summary.setText(f"Не удалось открыть архив · {error}")

    def open_archive_folder(self, path, *, show_results=False):
        if self.busy:
            return
        try:
            run = describe_run(path)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Архив результатов", str(error))
            return
        self.external_runs[run.directory] = run
        self.refresh_archive(run.directory)
        if show_results and self.busy == "archive_index":
            self.switch_page("results", focus=True)

    def load_archive_index(self, run):
        if not self.busy:
            self.cancel_plot()
            self.results.zoom_timer.stop()
            self.start_job("archive_index", lambda: (run, self.plot_reader.index(run.directory, lambda: pause(self.cancel))),
                           "Чтение архива…")

    def load_associations(self, run):
        if not self.busy:
            self.start_job("archive_sync", lambda: describe_associations(run.directory), "Сопоставление измерений…")

    def load_dataset(self, run, verify):
        if not self.busy:
            self.start_job("archive_dataset", lambda: inspect_dataset(run.directory, verify), "Чтение набора данных…")

    def open_catalog(self, rebuild=False):
        if self.busy:
            return
        catalog = ArchiveCatalog(self.output.text().strip() or self.archive_path)

        def work():
            catalog.update(lambda done, total: self.signals.event.emit("archive_progress", f"Каталог {done}/{total}"), rebuild)
            return catalog

        self.start_job("archive_catalog", work, "Индексация каталога…")

    def open_full_table(self, run, series, cycle):
        if self.busy:
            return
        indexed = TraceTable(run.directory)

        def work():
            indexed.prepare(lambda count: self.signals.event.emit("archive_progress", f"Индексировано строк: {count:,}"),
                            lambda: pause(self.cancel))
            return indexed, series, cycle

        self.start_job("archive_table", work, "Подготовка полной таблицы…")

    def open_analysis(self, run, series, cycle, comparison):
        if not self.busy:
            self.start_job("archive_analysis", lambda: (prepare_analysis(run, series, cycle, comparison), series),
                           "Подготовка ряда для анализа…")

    def open_barriers(self):
        if self.busy:
            return
        from .barrier_dialog import BarrierDialog

        dialog = BarrierDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def open_structure_check_history(self):
        if self.busy or self.project is None:
            if self.project is None:
                QMessageBox.information(self, tr("История проверок дифракции"), tr("Сначала откройте проект."))
            return
        from .structure_check_history_dialog import StructureCheckHistoryDialog

        dialog = StructureCheckHistoryDialog(self, self.project.archive)
        dialog.exec()
        dialog.deleteLater()

    def open_diffraction(self):
        if self.busy:
            return
        from .diffraction_dialog import DiffractionDialog

        dialog = DiffractionDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def open_lab(self, *, example=False, editor=False):
        from .lab_analysis import archive_source
        from .lab_dialog import LabDialog

        if self.busy:
            return
        library = self.state_path / "lab-functions.json"
        if example or editor:
            import numpy as np

            x = np.arange(2048) / 2048
            y = np.sin(2 * np.pi * 48 * x) + 0.25 * np.sin(2 * np.pi * 160 * x) + x
            try:
                LabDialog(library, (x, y, {"title": tr("Учебный сигнал · 48 и 160 Гц"),
                                          "x_label": tr("Время, с"), "example": "two_tones_v1"}),
                          self, editor=editor).exec()
            except (OSError, ValueError, TypeError) as error:
                QMessageBox.warning(self, "Вычислительная лаборатория", str(error))
            return
        try:
            run, series, cycle = self.results.chosen_series()
        except ValueError as error:
            QMessageBox.warning(self, "Вычислительная лаборатория", str(error))
            return

        region = self.results.scope_region if series.trace else None
        restore_order = bool(self.results.point_order.currentData())

        def work():
            source = archive_source(run, series, cycle, region, restore_order, lambda: pause(self.cancel))
            return source, run.directory, None

        self.start_job("archive_lab", work, "Подготовка ряда для анализа…")

    def open_lab_channels(self):
        from .lab_channels import align_archive_channels
        from .lab_channels_dialog import ChannelSelectionDialog

        if self.busy:
            return
        run = self.results.visible_run
        if run is None:
            QMessageBox.warning(self, "Многоканальный анализ", "Откройте архивный прогон")
            return
        dialog = ChannelSelectionDialog(run, self.results.active_index, self.results.series.currentData(),
                                        self.results.cycle.currentData(), self)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        request = dialog.request
        dialog.deleteLater()
        if not accepted:
            return
        channels, options = request

        def work():
            source, aligned = align_archive_channels(run, channels, **options, check_cancel=lambda: pause(self.cancel))
            return source, run.directory, aligned

        self.start_job("archive_lab_channels", work, "Совмещение каналов по времени…")

    def open_lab_batch(self):
        from .lab_analysis import read_library
        from .lab_batch_dialog import BatchSelectionDialog

        if self.busy:
            return
        try:
            reference, series, cycle = self.results.chosen_series()
            library = read_library(self.state_path / "lab-functions.json")
            if not library:
                raise ValueError("Сохраните функцию в редакторе пользовательских функций")
            runs = [reference, *(run for run in self.results.runs if run.directory != reference.directory)]
            if len(runs) < 2:
                raise ValueError("Для пакетного анализа нужны как минимум два прогона")
            region = self.results.scope_region if series.trace else None
            restore_order = bool(self.results.point_order.currentData())
            dialog = BatchSelectionDialog(library, runs, reference, series, cycle, region, self)
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            analysis, selected = dialog.analysis, dialog.selected_runs
            dialog.deleteLater()
            if not accepted:
                return
        except (OSError, ValueError, TypeError) as error:
            QMessageBox.warning(self, "Пакетный анализ", tr(str(error)))
            return

        self.start_lab_batch(analysis, selected, series, cycle, region, restore_order)

    def lab_template_folder(self):
        return (self.project.resources if self.project else self.state_path) / "lab-templates"

    def bind_lab_template(self):
        from .lab_run import load_analysis_template
        from .lab_templates import TEMPLATE_FILTER

        if self.busy:
            return
        folder = self.lab_template_folder()
        path, _ = QFileDialog.getOpenFileName(self, "Привязать шаблон анализа",
                                               self.analysis_template or str(folder if folder.is_dir() else folder.parent),
                                               TEMPLATE_FILTER)
        if not path:
            return
        try:
            load_analysis_template(path)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Шаблон анализа", tr(str(error)))
            return
        self.analysis_template = str(Path(path).resolve())
        self.refresh_plan_info()

    def detach_lab_template(self):
        self.analysis_template = ""
        self.refresh_plan_info()

    def show_lab_check(self, run):
        from .lab_run import ANALYSIS_CHECK_FILE

        if run is None:
            return
        path = run.directory / ANALYSIS_CHECK_FILE
        title = "Проверка по шаблону анализа"
        if not path.is_file():
            QMessageBox.information(self, title, "В архиве нет проверки по шаблону")
            return
        try:
            report = json.loads(path.read_text(encoding="utf-8-sig"))
            self.show_json(title, report)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, title, str(error))

    def open_lab_history(self, *, quality=False, folder=None):
        from .lab_history import load_check_history
        from .lot_quality import lot_quality

        if self.busy:
            return
        folder = self.output.text().strip() if folder is None else folder
        external = tuple(self.external_runs.values())

        def progress(index, total):
            if index % 32 == 0 or index == total:
                self.signals.event.emit("archive_progress", tr("Проверки по шаблонам · {0}/{1}").format(index, total))

        def work():
            runs = discover_runs(folder) if folder else []
            known = {run.directory: run for run in (*external, *runs)}
            rows = load_check_history(tuple(known.values()), lambda: pause(self.cancel), progress)
            return lot_quality(rows) if quality else rows

        self.start_job("archive_lot_quality" if quality else "archive_lab_history",
                       work, "Чтение проверок по шаблонам…")

    def open_lab_template(self):
        from .lab_batch_dialog import BatchSelectionDialog
        from .lab_templates import TEMPLATE_FILTER, BatchTemplate

        if self.busy:
            return
        folder = self.lab_template_folder()
        target, _ = QFileDialog.getOpenFileName(self, "Применить шаблон пакетного анализа",
                                                 str(folder if folder.is_dir() else folder.parent), TEMPLATE_FILTER)
        if not target:
            return
        try:
            template = BatchTemplate.load(Path(target))
            runs = self.archive_runs(self.output.text().strip())
            if not runs:
                raise ValueError("Для применения шаблона нужен хотя бы один архивный прогон")
            dialog = BatchSelectionDialog({}, runs, self.results.visible_run, template.series,
                                          template.cycle, template.region, self, template=template)
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            selected = dialog.selected_runs
            dialog.deleteLater()
            if not accepted:
                return
        except (OSError, ValueError, TypeError) as error:
            QMessageBox.warning(self, "Применить шаблон пакетного анализа", tr(str(error)))
            return

        self.start_lab_batch(template.analysis, selected, template.series, template.cycle,
                             template.region, template.restore_order, template=template)

    def start_lab_batch(self, analysis, selected, series, cycle, region, restore_order, *, template=None):
        from .lab_analysis import analyze_batch

        def work():
            result = analyze_batch(analysis, selected, series, cycle, region, restore_order, template=template,
                                   check_cancel=lambda: pause(self.cancel),
                                   progress=lambda number, total, run: self.archive_copy_progress(number, total, run.caption))
            return result, template

        self.start_job("archive_lab_batch", work, "Обработка архивных прогонов…")

    def open_statistics(self, run, series, cycle):
        if self.busy:
            return
        choices = {option.caption: option for option in self.results.runs if option.directory != run.directory}
        selected = []
        if choices:
            dialog = QDialog(self)
            dialog.setWindowTitle("Качество данных · прогоны для сводки")
            panel = QVBoxLayout(dialog)
            from PySide6.QtWidgets import QListWidget
            listing = QListWidget()
            listing.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
            listing.addItems(list(choices))
            panel.addWidget(listing)
            action = button("Открыть анализ", "primary")
            action.clicked.connect(dialog.accept)
            panel.addWidget(action)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            selected = [choices[item.text()] for item in listing.selectedItems()]
        self.start_job("archive_analysis", lambda: (prepare_analysis(run, series, cycle, selected, True), series),
                       "Подготовка статистики…")

    def load_layers(self, run, series, cycle, others):
        if self.busy or len(others) >= MAX_LAYERS:
            return
        self.cancel_plot()
        self.results.zoom_timer.stop()
        points = min(self.results.detail.currentData(), LAYER_POINT_BUDGET // (len(others) + 1))

        def work():
            def check():
                pause(self.cancel)

            layers = [(run.title, self.plot_reader.series(run.directory, series, cycle, False, None, points, check))]
            for other in others:
                options = self.plot_reader.index(other.directory, check)
                compatible = match_series(series, options)
                if compatible and (not compatible.trace or cycle in options[compatible]):
                    data = self.plot_reader.series(other.directory, compatible, cycle, False, None, points, check)
                    layers.append((other.title, data))
            return run, series, layers

        self.start_job("archive_layers", work, "Чтение совместимых слоёв…")

    def prepare_simulation_comparison(self, run, series, cycle, comparison, region):
        if self.busy:
            return

        def choices():
            return (run, series, cycle, comparison,
                    index_run(comparison.directory, check_cancel=lambda: pause(self.cancel)), region)

        self.start_job("archive_simulation_choices", choices, "Поиск совместимых рядов…")

    def start_simulation_comparison(self, request):
        if self.busy or self.closed_requested:
            return
        from .simulation_comparison import compare_simulation
        self.start_job("archive_simulation_fit", lambda: compare_simulation(request, lambda: pause(self.cancel)),
                       "Калибровка виртуального ряда…")

    def simulation_report_saved(self, path):
        self.note_learning("report")
        self.status.setText(f"{tr('Отчёт сохранён')} · {path}")

    def reference_job(self, operation, run, series, cycle, region, restore_order, path, options):
        if self.busy:
            return
        from .reproducibility import archive_reference

        def work():
            def check_cancel():
                pause(self.cancel)

            if operation == "export":
                options.export(path, check_cancel)
                return path
            return archive_reference(operation, run, series, cycle, region, restore_order, path, options, check_cancel)

        self.start_job(f"archive_reference_{operation}", work, "Обработка эталонного ряда…")

    def review_job(self, path, run, selections, comment):
        if self.busy:
            return
        from .reproducibility import report_bundle
        self.start_job("archive_review", lambda: report_bundle(path, run, selections, comment,
                       lambda: pause(self.cancel)), "Сборка обзора…")

    def repeat_configuration(self, run):
        if self.busy:
            return
        from .run_repeat import check_simulation_repeat
        try:
            recipe = replace(Recipe.load(run.directory / "recipe.json"), repeat_of=str(run.directory))
            bind_recipe(recipe, self.devices, self.active_stand)
            check_simulation_repeat(recipe, self.simulation.repeat_context() if self.demo else None)
            if self.saved_draft != self.draft_signature() and QMessageBox.question(
                    self, "Повторить конфигурацию", "Заменить текущий черновик архивным сценарием?") != QMessageBox.StandardButton.Yes:
                return
            self.apply_recipe(recipe)
            self.switch_page("recipe")
            self.status.setText(f"Конфигурация загружена · {run.title}")
        except (OSError, ValueError, KeyError) as error:
            QMessageBox.warning(self, "Повторить конфигурацию", str(error))

    def detach_repeat(self):
        if not self.busy and self.repeat_of:
            self.repeat_of = ""
            self.status.setText("Сценарий отвязан от исходного прогона")

    def open_legacy(self):
        if self.busy:
            return
        source, _ = QFileDialog.getOpenFileName(self, "Открыть старый TXT", str(ROOT / "OLD"),
                                                "Текст (*.txt *.csv *.dat)")
        if not source:
            return
        from .localized_widgets import QFormLayout
        dialog = QDialog(self)
        dialog.setWindowTitle("Импорт замеров")
        layout = QFormLayout(dialog)
        mode, encoding, delimiter = QComboBox(), QComboBox(), QComboBox()
        for caption, key in (("Определить автоматически", "auto"), ("Е7-28", "e7"),
                             ("CCD Tool · длина волны", "ccd_nm"), ("CCD Tool · номер пикселя", "ccd_pixel")):
            mode.addItem(caption, key)
        for caption, key in (("Определить автоматически", "auto"), ("UTF-8", "utf-8"),
                             ("Windows-1251", "cp1251"), ("UTF-16", "utf-16")):
            encoding.addItem(caption, key)
        delimiter.addItem("Определить автоматически", "auto")
        delimiter.addItem("Запятая между столбцами", "comma")
        layout.addRow("Исходный формат", mode)
        layout.addRow("Кодировка", encoding)
        layout.addRow("Разделитель", delimiter)
        preview = button("Посмотреть перед импортом", "primary")
        preview.clicked.connect(dialog.accept)
        layout.addRow(preview)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            options = LegacyOptions(mode.currentData(), encoding.currentData(), delimiter.currentData())
            output = self.output.text().strip() or str(self.archive_path)
            self.start_job("archive_legacy_preview", lambda: (read_legacy(source, options), output),
                           "Чтение старого файла…")

    def import_external_metadata(self, run):
        from .run_provenance import import_external_metadata

        if self.busy or run is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Импорт внешних метаданных…", "", "JSON (*.json)")
        if path:
            self.start_job("archive_external_metadata", lambda: import_external_metadata(run.directory, path),
                           "Импорт внешних метаданных…")

    def export_run_provenance(self, run):
        if self.busy or run is None:
            return
        filename, _ = QFileDialog.getSaveFileName(self, "Экспорт происхождения данных…",
                                                  f"{run.directory.name}.provenance.json", "JSON (*.json)")
        if filename:
            target = Path(filename)
            if target.suffix.casefold() != ".json":
                target = target.with_name(target.name + ".json")
            self.start_job("archive_export_provenance", lambda: export_provenance(run.directory, target),
                           "Экспорт происхождения данных…")

    def export_one_run(self, run, series, cycle, format_name):
        if self.busy:
            return
        selected = ExportSelection()
        if series is not None:
            choices = ("Весь прогон", "Выбранный ряд")
            answer, accepted = QInputDialog.getItem(self, "Экспорт набора", "Какие данные сохранить", choices, editable=False)
            if not accepted:
                return
            if answer == choices[1]:
                selected = ExportSelection(series, cycle if series.trace else None)
        suffix = "." + format_name
        filename, _ = QFileDialog.getSaveFileName(self, "Экспорт набора", run.directory.name + suffix,
                                                  f"{format_name.upper()} (*{suffix})")
        if filename:
            if not Path(filename).suffix:
                filename += suffix
            self.start_job("archive_export_one", lambda: (filename, export_run(run, filename, format_name, selected)),
                           "Экспорт набора…")

    def export_runs(self):
        if self.busy or not self.results.runs:
            return
        from PySide6.QtWidgets import QListWidget
        dialog = QDialog(self)
        dialog.setWindowTitle("Экспортировать группу")
        layout = QVBoxLayout(dialog)
        listing = QListWidget()
        listing.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        listing.addItems([run.caption for run in self.results.runs])
        layout.addWidget(listing)
        format_box = QComboBox()
        format_box.addItem("Excel XLSX", "xlsx")
        format_box.addItem("CSV", "csv")
        format_box.addItem("Parquet", "parquet")
        format_box.addItem("Происхождение данных", "provenance")
        layout.addWidget(format_box)
        naming = QComboBox()
        naming.addItem("Имя папки и название прогона", "archive-title")
        naming.addItem("Название прогона", "title")
        layout.addWidget(naming)
        ok = button("Выбрать каталог", "primary")
        ok.clicked.connect(dialog.accept)
        layout.addWidget(ok)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        runs = [self.results.runs[index.row()] for index in listing.selectedIndexes()]
        if not runs and self.results.visible_run:
            runs = [self.results.visible_run]
        if not runs:
            return
        destination = QFileDialog.getExistingDirectory(self, "Каталог экспорта")
        if not destination:
            return
        target_format = format_box.currentData()
        target_naming = naming.currentData()
        self.start_job("archive_export", lambda: batch_export(runs, destination, target_format,
            lambda done, total: self.signals.event.emit("archive_progress", f"Экспорт {done}/{total}"),
            naming=target_naming), "Экспорт группы…")

    def cancel_plot(self):
        self.plot_revision += 1
        if self.plot_task:
            cancel, future = self.plot_task
            cancel.set()
            future.cancel()
            self.plot_task = None

    def load_archive_series(self, run, series, cycle, comparison, restore_order, region, points):
        if self.closed_requested:
            return
        self.cancel_plot()
        request = PlotRequest(run, series, cycle, comparison, restore_order, region, points)
        revision = self.plot_revision
        cancel = Event()

        def work():
            try:
                result = self.plot_reader.read(request, lambda: pause(cancel))
            except Cancelled:
                return
            except Exception as error:
                self.signals.plot_ready.emit(revision, None, error)
            else:
                self.signals.plot_ready.emit(revision, result, None)

        self.plot_task = cancel, self.plot_pool.submit(work)

    def show_archive_series(self, revision, result, error):
        if revision != self.plot_revision or self.closed_requested:
            return
        self.plot_task = None
        if error:
            self.results.summary.setText(f"{tr('Ошибка чтения')} · {tr(str(error))}")
            self.results.zoom_enabled = False
            return
        self.results.show_series(*result)
        self.log_cache_pressure()
        run, series, baseline, *_ = result
        if run.demo and baseline.x:
            self.note_learning("archive")
            if series.trace and baseline.numeric >= 3:
                self.note_learning("trace")
        self.results.set_available(not self.busy and not self.emergency_running)

    def snapshot(self):
        if self.busy or not self.devices:
            return
        selected = []
        for kind, panel in self.panels.items():
            device = next((device for device in panel.devices if device.address == panel.target.currentData()), None)
            if device is None:
                continue
            action = "capture" if kind in ("s100", "rigol") else "measure"
            action = {"dmm": "fetch", "scpi": "profile"}.get(kind, action)
            values = panel.parameters.values() if panel.action.currentData() == action else panel.action_values.get(action, {})
            snapshot_args = {}
            if kind == "e7":
                snapshot_args = {"frequency": 0, "pair": values.get("pair", "Z–θ"), "circuit": values.get("circuit", "S")}
            elif kind in ("owon", "rigol", "scope", "supply", "generator"):
                snapshot_args = {"channel": values.get("channel", 1)}
            elif kind == "s100":
                calibrated = self.demo or bool(values.get("calibration")) or device.address.upper() in {"CCD::SS1-181", "CCD::181"}
                snapshot_args = {
                    "exposure_ms": values.get("exposure_ms", 100), "calibration": values.get("calibration", ""),
                    "x_axis": values.get("x_axis", "нм") if calibrated else "канал",
                }
            selected.append((device, action, snapshot_args))
        backend = self.instruments
        self.snapshot_records = []
        self.bench.export.setEnabled(False)
        self.bench.activity.setText("Снимаем показания по очереди…")

        def work():
            failures = []
            for index, (device, action, options) in enumerate(selected, 1):
                pause(self.cancel)
                try:
                    step = Step(device.kind, action, options).normalized()
                    for measurement, result in enumerate(backend.execute(device, action, step.args, self.cancel), 1):
                        context = (timestamp(), 1, index, NAMES[device.kind], device.address, step.label, measurement)
                        self.signals.event.emit("snapshot_result", (device.kind, action, measurement, context, result))
                except Cancelled:
                    raise
                except Exception as error:
                    failures.append(describe_error(error, NAMES[device.kind], device.address))
            return len(selected) - len(failures), failures

        self.start_job("snapshot", work, "Снимок рабочего стола…")

    def export_snapshot(self):
        if not self.snapshot_records:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт снимка приборов", "bench.csv", "CSV (*.csv)")
        if path:
            try:
                export_results(path, self.snapshot_records)
                self.status.setText(f"Снимок сохранён · {path}")
            except OSError as error:
                QMessageBox.warning(self, "Экспорт снимка", str(error))

    def confirm_output(self, steps):
        steps = tuple(step for step in steps if step.enabled)
        messages = []
        commands = [f"CH{step.args['channel']}" for step in steps if step.kind == "owon" and step.action == "output_on"]
        if commands:
            messages.append(f"OWON · включение {', '.join(dict.fromkeys(commands))}")
        if any(step.kind == "e7" and step.action == "bias" for step in steps):
            messages.append("Е7-28 · изменение постоянного смещения")
        for step in steps:
            if step.action == "auto_setup":
                messages.append(tr("Осциллограф · изменение шкал и триггера"))
            elif step.kind == "dmm" and step.action == "measure":
                messages.append(f"{tr('Мультиметр · переключение режима')} {step.args['mode']}")
            elif "request" in step.args and step.args["request"].upper() != "*IDN?":
                messages.append(f"SCPI · {step.args['request']}")
            elif step.kind == "generator" and step.action == "configure":
                messages.append(tr("Генератор · изменение уставок при выключенном выходе"))
            elif step.kind == "gw" and step.action == "configure":
                messages.append("GW Instek · изменение частоты, уровня сигнала и схемы замещения")
            elif step.kind == "gw" and step.action == "correction":
                if step.args["correction"] == "load":
                    messages.append("GW Instek · установите пассивный эталон LOAD и оставьте экран измерения R-X")
                else:
                    messages.append(f"GW Instek · установите эталон {step.args['correction'].upper()} и откройте страницу компенсации")
        if not messages or self.demo:
            return True
        return QMessageBox.question(
            self, "Подтверждение выходных уставок",
            "\n".join(messages) + "\nПроверьте подключение и уставки. Продолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def run_manual(self, kind):
        from .experiment import step_results

        if self.busy:
            return
        panel = self.panels[kind]
        try:
            step = panel.get_step()
            device = step.bind(self.devices)
            rule = (channel_rule(self.active_stand, device, step.args["channel"], step.action, self.devices)
                    if kind == "owon" and step.action in POWER_CHANGES else None)
            if rule and step.action == "output_on" and rule.max_on_seconds:
                raise ValueError("Для канала с ограничением времени запустите сценарий")
        except ValueError as error:
            QMessageBox.warning(self, "Настройки прибора", str(error))
            return
        if rule is None and not self.confirm_output((step,)):
            return
        continuous = step.action == "capture" and panel.live.isChecked()
        backend = self.instruments
        stand = self.active_stand
        limits = stand.power_limits.combined(self.sample.power_limits) if self.sample else stand.power_limits

        def work():
            with enforce_limits(limits):
                if kind == "owon" and step.action in {"set", "output_on"} and stand.power_start == "off":
                    if any(backend.power_snapshot(device)):
                        raise ValueError("Условия старта стенда · все выходы OWON должны быть выключены")
                if rule:
                    confirm_channel(backend, device, rule, step.action, self.cancel, self.await_operator,
                                    lambda data: self.write_power_event("approval", data))
                return measure()

        def measure():
            count = 0

            def acquire():
                return backend.execute(device, step.action, step.args, self.cancel,
                                       lambda channel: self.manual_power.own_output((device, channel)))

            while True:
                for result in step_results(step, acquire, self.cancel,
                                           lambda event, data: self.signals.event.emit(event, (1, data)), 1):
                    count += 1
                    context = (timestamp(), 1, 1, NAMES[kind], device.address, step.label, count)
                    self.signals.event.emit("manual_result", (kind, step.action, count, context, result))
                if not continuous:
                    if kind == "owon" and step.action == "output_off":
                        self.manual_power.release_output((device, step.args["channel"]))
                    return count
                pause(self.cancel, 0.12)

        self.start_job("manual", work, f"{NAMES[kind]} · {step.label}…", device.address)

    def show_power_state(self):
        if self.busy:
            return
        devices = [device for device in self.devices if device.kind == "owon"]
        if not devices:
            self.status.setText("Опросите подключённый OWON")
            return
        backend = self.instruments

        def work():
            readings = []
            for device in devices:
                try:
                    flags = backend.power_snapshot(device)
                    state = " · ".join(f"CH{index}: {'ВКЛ' if enabled else 'ВЫКЛ'}"
                                       for index, enabled in enumerate(flags, 1))
                except Exception as error:
                    state = f"Состояние не подтверждено · {error}"
                readings.append(f"{device.label}\n{state}")
            return "\n\n".join(readings)

        self.start_job("power_state", work, "Чтение состояний выходов OWON…")

    @staticmethod
    def write_power_event(event, data):
        path = self.state_path / "power-events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            json_line(stream, {"event": event, "time": timestamp(), **data})

    def stop_power_outputs(self):
        if self.emergency_running:
            return
        current = self.run_control
        managed = set(self.manual_power.managed_outputs())
        if current:
            managed.update(current.managed_outputs())
        self.stop_job(reason="Запрошено отключение управляемых выходов")
        if not managed:
            self.status.setText("У приложения нет зарегистрированных включённых выходов")
            return
        self.emergency_running = True
        self.set_enabled(False)
        demo = self.demo
        backend_name = self.visa_backend

        def finish():
            lines = []
            real = None
            try:
                if current:
                    managed.update(current.managed_outputs())
                for virtual in (True, False):
                    targets = [(device, channel) for device, channel in managed
                               if (device.transport == "demo") == virtual]
                    if not targets:
                        continue
                    if virtual:
                        backend = self.simulation
                    else:
                        real = backend = Instruments(backend_name if not demo else "auto")
                    for device, channel, confirmed, reason in stop_managed_outputs(backend, targets):
                        if confirmed:
                            self.manual_power.release_output((device, channel))
                            if current:
                                current.release_output((device, channel))
                        state = "выключен" if confirmed else f"выключение не подтверждено · {reason}"
                        lines.append(f"{device.address} · CH{channel} · {state}")
                        self.write_power_event("stop", {"device": device.identity, "address": device.address,
                                                        "channel": channel, "confirmed": confirmed, "reason": reason})
            except Exception as error:
                lines.append(f"Отключение не подтверждено · {error}")
            finally:
                try:
                    if real:
                        real.close()
                except Exception as error:
                    lines.append(f"Ошибка закрытия VISA · {error}")
                self.signals.event.emit("emergency_done", "\n".join(lines))

        self.emergency_pool.submit(finish)

    def export_manual(self, kind):
        records = self.records.get(kind)
        if not records:
            self.status.setText("Снимите показания на панели прибора или откройте результаты эксперимента")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт измерений", f"{kind}.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            export_results(path, records)
            self.status.setText(f"Экспортировано · {path}")
        except OSError as error:
            QMessageBox.warning(self, "Экспорт CSV", str(error))

    def show_estimate(self):
        try:
            recipe = self.recipe()
            estimate = estimate_load(recipe)
            output = self.output.text().strip()
            if not output:
                raise ValueError("Укажите каталог результатов")
            disk = DiskGuard(output, recipe.disk_reserve_mib)
            free = disk.free_bytes(output)
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "Оценка нагрузки", str(error))
            return
        QMessageBox.information(self, "Оценка нагрузки", f"{estimate.summary()}\n\n"
                                f"Свободно {free // (1024*1024):,} МиБ · резерв {recipe.disk_reserve_mib:,} МиБ")

    def open_recording(self):
        if self.busy:
            return
        options = ("Запустить запись по расписанию", "Продолжить прерванный сеанс", "Проверить целостность сеанса")
        option, accepted = QInputDialog.getItem(self, "Длительная запись", "Операция", options, editable=False)
        if not accepted:
            return
        resume = None
        try:
            if option != options[0]:
                resume = QFileDialog.getExistingDirectory(self, "Папка сеанса", self.last_directory or self.output.text())
                if not resume:
                    return
                manifest = verify_recording(resume)
                if option == options[2]:
                    QMessageBox.information(self, "Длительная запись",
                        f"Проверено частей: {len(manifest['parts'])}\n"
                        f"Состояние: {manifest['status']}\nПрерванных частей: {len(manifest.get('interrupted_parts', ())) + bool(manifest.get('active_part'))}")
                    return
                recipe = Recipe.load(Path(resume) / "recipe.json")
                plan = RecordingPlan(**manifest["plan"]).normalized(recipe)
            else:
                recipe = self.recipe()
                template = json.dumps(asdict(RecordingPlan()), indent=2)
                text, accepted = QInputDialog.getMultiLineText(self, "Запуск записи",
                    "Интервал, число циклов, ротация и условие триггера. Пустой trigger_parameter пишет все циклы.", template)
                if not accepted:
                    return
                plan = RecordingPlan(**json.loads(text)).normalized(recipe)
            bind_recipe(recipe, self.devices, self.active_stand)
            output = self.output.text().strip()
            if not output:
                raise ValueError("Укажите каталог результатов")
        except (OSError, ValueError, TypeError, KeyError) as error:
            QMessageBox.warning(self, "Длительная запись", str(error))
            return
        stand, devices, backend = self.active_stand, self.devices.copy(), self.instruments
        self.progress.setRange(0, plan.count)
        self.progress.setValue(0)
        self.start_job("recording", lambda: run_recording(recipe, plan, devices, backend, output,
                                                         self.cancel, self.signals.event.emit, stand, resume),
                       "Длительная запись…")

    def open_recovery(self):
        if self.busy:
            return
        options = ("Просмотреть точку восстановления", "Продолжить прерванный прогон")
        action, accepted = QInputDialog.getItem(self, "Восстановление", "Действие", options, editable=False)
        if not accepted:
            return
        directory = QFileDialog.getExistingDirectory(self, "Папка прогона", self.last_directory or self.output.text())
        if not directory:
            return
        try:
            checkpoint = Checkpoint.load(directory)
            if action == options[0]:
                arguments = "\n".join(f"{key} = {value}" for key, value in checkpoint.args.items())
                QMessageBox.information(self, "Точка восстановления",
                                        f"Цикл {checkpoint.cycle} · шаг {checkpoint.step}\n"
                                        f"Ревизия {checkpoint.revision or 'черновик'} · {checkpoint.time}\n\n{arguments}")
                return
            recipe = Recipe.load(Path(directory) / "recipe.json")
            verify_checkpoint(directory, checkpoint)
            bound = bind_recipe(recipe, self.devices, self.active_stand)
            cycle, step = resume_position(recipe, checkpoint, bound, self.active_stand)
            output = self.output.text().strip()
            if not output:
                raise ValueError("Укажите каталог результатов")
            if QMessageBox.question(self, "Продолжить прогон", f"Начать с цикла {cycle}, шага {step} в новой папке результатов?",
                                   QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                   QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                self.launch_recipe(recipe, Path(output), self.active_stand, resume=(checkpoint, directory))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Восстановление", str(error))

    def enqueue_recipe(self):
        try:
            output = self.output.text().strip()
            if not output:
                raise ValueError("Укажите каталог результатов")
            identity = self.run_queue.add(self.recipe(), self.active_stand, self.demo, Path(output).resolve())
        except (ValueError, OSError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Очередь прогонов", str(error))
            return
        self.status.setText(f"Добавлено задание #{identity}")
        self.refresh_queue()

    def open_queue(self):
        if not self.busy:
            self.recover_queue()
        self.finish_series_reports()
        if self.queue_dialog is None:
            dialog = self.queue_dialog = QueueDialog(self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.destroyed.connect(lambda: setattr(self, "queue_dialog", None))
            dialog.start_requested.connect(self.start_queue)
            dialog.stop_requested.connect(self.choose_queue_stop)
            dialog.move_requested.connect(self.move_job)
            dialog.cancel_requested.connect(self.cancel_queue_job)
            dialog.independent_requested.connect(self.start_independent_queue)
            dialog.requeue_requested.connect(self.requeue_job)
            dialog.archive_requested.connect(lambda directory: self.open_archive_folder(directory, show_results=True))
        self.refresh_queue()
        self.queue_dialog.show()
        self.queue_dialog.raise_()

    def refresh_queue(self):
        if self.queue_dialog is not None:
            try:
                self.queue_dialog.set_jobs(self.run_queue.jobs(), self.active_stand, self.demo)
            except (OSError, sqlite3.Error) as error:
                self.queue_dialog.status.setText(str(error))

    def move_job(self, identity, delta):
        try:
            self.run_queue.move(identity, delta)
        except (OSError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Очередь прогонов", str(error))
        self.refresh_queue()

    def cancel_queue_job(self, identity):
        try:
            self.run_queue.cancel_pending("Оператор отменил задание", identity)
        except (OSError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Очередь прогонов", str(error))
        self.refresh_queue()
        self.finish_series_reports()

    def recover_queue(self):
        try:
            recovered = self.run_queue.recover()
        except ResourceBusy:
            self.status.setText("Очередь уже выполняется в другом окне")
            return False
        except (OSError, sqlite3.Error) as error:
            self.status.setText(str(error))
            return False
        if recovered:
            self.log.appendPlainText(f"{tr('Восстановлены состояния заданий')} · {len(recovered)}")
            self.refresh_queue()
        return True

    def requeue_job(self, identity):
        try:
            self.run_queue.requeue_skipped(identity)
        except (OSError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Очередь прогонов", str(error))
        self.refresh_queue()

    def start_independent_queue(self):
        self.start_queue(recovery=True)

    def start_queue(self, *, recovery=False):
        if self.busy or not self.recover_queue():
            return
        self.queue_recovery = recovery
        self.queue_active = True
        self.dispatch_queue()

    def queue_configuration(self, job):
        if job.stand_id != self.active_stand.id or bool(job.demo) != self.demo:
            raise ValueError(f"{tr('Требуются другой стенд или режим')} · {job.stand_name}")
        recipe, stand = self.run_queue.load(job)
        if replace(stand, name=self.active_stand.name) != self.active_stand:
            raise ValueError(tr("Настройки сохранённого стенда изменились"))
        from .methods import SERIES_PREFIX

        sample_job = recipe.metadata.notes.startswith(SERIES_PREFIX)
        if self.queue_recovery:
            from .cli import changing_steps

            if recipe.repeat_of:
                raise ValueError(tr("Прогон связан с исходным архивом"))
            changes = changing_steps(recipe)
            if changes:
                raise ValueError(tr("Требуется обычный запуск: сценарий изменяет состояние прибора") +
                                 f" · {', '.join(str(item['step']) for item in changes)}")
        if self.queue_recovery or sample_job:
            from .series_preview import archive_resources, recipe_resources

            problems = archive_resources(job.output, recipe.disk_reserve_mib) + recipe_resources(recipe, self.devices, stand)
            if problems:
                raise ValueError(" · ".join(problems))
        else:
            bind_recipe(recipe, self.devices, stand)
        return recipe, stand, sample_job

    def release_queue_lease(self):
        if self.queue_lease is not None:
            lease, self.queue_lease = self.queue_lease, None
            lease.__exit__(None, None, None)

    def dispatch_queue(self):
        if not self.queue_active or self.busy or self.emergency_running or self.closed_requested:
            return
        try:
            lease = self.run_queue.execution_lease()
            lease.__enter__()
            self.queue_lease = lease
            jobs = self.run_queue.jobs()
            if any(job.state == "running" for job in jobs):
                raise ValueError("В очереди уже есть активный прогон")
            job = None
            for entry in jobs:
                if entry.state != "queued":
                    continue
                try:
                    recipe, stand, sample_job = self.queue_configuration(entry)
                except (ValueError, OSError) as error:
                    if not self.queue_recovery:
                        raise
                    self.run_queue.skip(entry.id, str(error))
                    continue
                job = entry
                break
            if job is None:
                self.queue_active = False
                self.status.setText("Очередь завершена")
                self.refresh_queue()
                self.finish_series_reports()
                return
            if sample_job and QMessageBox.question(
                    self, "Смена образца", f"Установите образец «{recipe.metadata.sample}» и подтвердите подключение.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No
            ) != QMessageBox.StandardButton.Yes:
                raise ValueError(f"Задание #{job.id} ожидает смены образца")
            if not self.confirm_output(step.resolve(recipe.variables) for step in recipe.steps if step.enabled):
                raise ValueError(f"Задание #{job.id} ожидает подтверждения уставок")
            if not self.run_queue.claim(job.id):
                raise ValueError("Очередь изменилась в другом окне")
            self.active_queue_job = job
            self.launch_recipe(recipe, Path(job.output), stand)
            self.refresh_queue()
        except (ValueError, OSError, sqlite3.Error, ResourceBusy) as error:
            self.queue_active = False
            self.status.setText(str(error))
            if self.queue_dialog is not None:
                self.queue_dialog.status.setText(str(error))
        finally:
            if not self.busy:
                if self.active_queue_job is not None and self.queue_lease is not None:
                    launch_job, self.active_queue_job = self.active_queue_job, None
                    try:
                        self.run_queue.finish(launch_job.id, "failed", tr("Задание не запустилось"))
                    except (OSError, sqlite3.Error) as error:
                        self.log.appendPlainText(str(error))
                self.release_queue_lease()

    def choose_queue_stop(self):
        options = ("Остановить текущий, оставить ожидающие", "Дождаться текущего, отменить ожидающие",
                   "Остановить текущий и отменить ожидающие")
        choice, accepted = QInputDialog.getItem(self, "Остановка очереди", "Что сделать", options, editable=False)
        if not accepted:
            return
        self.queue_active = False
        try:
            if choice in options[1:]:
                count = self.run_queue.cancel_pending(choice)
                self.status.setText(f"Отменено ожидающих заданий: {count}")
            if choice != options[1] and self.active_queue_job is not None:
                self.stop_job(reason=choice)
        except (OSError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Очередь прогонов", str(error))
        self.refresh_queue()
        self.finish_series_reports()

    def open_timeline(self):
        if self.timeline_dialog is None:
            dialog = self.timeline_dialog = TimelineDialog(self.last_directory, self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.destroyed.connect(lambda: setattr(self, "timeline_dialog", None))
        self.timeline_dialog.show()
        self.timeline_dialog.raise_()

    def open_telemetry(self):
        if self.telemetry_dialog is None:
            dialog = self.telemetry_dialog = QMessageBox(QMessageBox.Icon.Information, "Монитор потока данных",
                                                         "", QMessageBox.StandardButton.Close, self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.destroyed.connect(lambda: setattr(self, "telemetry_dialog", None))
        self.update_telemetry_dialog()
        self.telemetry_dialog.show()

    def update_telemetry_dialog(self):
        active, history = self.service_monitor.snapshot() if self.service_monitor is not None else ((), ())
        if self.telemetry_dialog is not None:
            lines = [self.telemetry.summary() if self.telemetry else "Прогон ещё не выполнялся"]
            lines.extend(f"{item['resource']} · {item['action']} · {item['elapsed_s']:.2f} с / {item['limit_s']:g} с"
                         for item in active)
            last = history[-1] if history else self.last_service_diagnostic
            if last:
                lines.append(f"{last['resource']} · {last['operation']} · {last['status']}")
                stack = "\n".join(last["stack"])
                if self.telemetry_dialog.detailedText() != stack:
                    self.telemetry_dialog.setDetailedText(stack)
            self.telemetry_dialog.setText("\n".join(lines))

    def show_pending_telemetry(self, final=False):
        if self.telemetry is not None:
            maximum = self.telemetry.settings.capacity if final else 40
            batch = self.telemetry.take(maximum)
            if batch:
                began = self.telemetry.timings.begin("ui_batch")
                for event, data in batch:
                    self.on_event(event, data)
                self.telemetry.timings.end("ui_batch", began)
        self.update_telemetry_dialog()

    def toggle_run_pause(self):
        control = self.run_control
        if self.busy != "experiment" or control is None:
            return
        if control.paused.is_set():
            control.paused.clear()
            self.pause_run.setText("Пауза после действия")
            self.status.setText("Продолжение прогона")
        else:
            control.paused.set()
            self.pause_run.setText("Продолжить")
            self.status.setText("Пауза запрошена после текущего действия")

    def run_experiment(self):
        if self.busy:
            return
        try:
            recipe = self.recipe()
            bind_recipe(recipe, self.devices, self.active_stand)
            output = self.output.text().strip()
            if not output:
                raise ValueError("Укажите каталог результатов")
            previous = recipe.revision and any(entry.parent == recipe.revision for entry in self.revision_library.load())
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "Эксперимент", str(error))
            return
        if previous and QMessageBox.question(
            self, "Версия сценария", f"Сценарий основан на версии {recipe.revision[:8]}, у которой есть обновления. Запустить?",
        ) != QMessageBox.StandardButton.Yes:
            return
        if not self.confirm_output(step.resolve(recipe.variables) for step in recipe.steps if step.enabled):
            return
        if not self.project:
            self.settings.setValue("output", output)
        self.launch_recipe(recipe, Path(output), self.active_stand)

    def run_event_view(self):
        if self.run_event_dialog is None:
            self.run_event_dialog = RunEventDialog(self)
            self.run_event_dialog.replay_requested.connect(self.open_run_journal)
            self.run_event_dialog.stop_requested.connect(self.stop_job)
        self.run_event_dialog.set_actions(self.demo and not self.busy, self.busy == "journal_replay")
        return self.run_event_dialog

    def open_run_events(self):
        dialog = self.run_event_view()
        dialog.show()
        dialog.raise_()

    def open_run_journal(self, speed):
        if self.busy or not self.demo:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Повторить журнал…", self.last_directory or self.output.text(),
                                              "JSON Lines (*.jsonl);;Все файлы (*)")
        if path:
            self.play_run_journal(path, speed)

    def play_run_journal(self, path, speed):
        if self.busy or not self.demo:
            return
        dialog = self.run_event_view()
        dialog.reset(tr("Повтор журнала…"))

        def replay():
            with self.run_events.subscribe(dialog.record, status_only=True):
                return Simulator.replay_journal(path, self.cancel, self.run_events, speed)

        self.start_job("journal_replay", replay, "Повтор журнала…", str(path))

    def launch_recipe(self, recipe, output, stand, resume=None):
        directory = output / "demo" if self.demo else output
        _, _, budget = compile_flow(recipe.flow, recipe.steps, recipe.repeats)
        self.flow_progress = bool(recipe.flow)
        self.progress.setRange(0, recipe.repeats * budget)
        self.progress.setValue(0)
        self.log.clear()
        self.last_directory = ""
        self.lot_drift_alert = ""
        self.run_foreign = self.active_queue_job is not None or resume is not None
        self.telemetry = telemetry = Telemetry(recipe.telemetry)
        self.service_monitor = services = ServiceMonitor(recipe.services)
        self.last_service_diagnostic = None
        self.telemetry_timer.start(recipe.telemetry.interval_ms)
        self.run_control = control = RunControl()
        self.pause_run.setText("Пауза после действия")
        self.running_steps = len(recipe.steps)
        self.active_step = None
        self.active_cycle = None
        self.follow_row = None
        if not self.run_foreign:
            self.table.model().reset_status(lambda row: self.steps[row].enabled)
        backend = self.instruments
        if self.demo and len(recipe.steps) == 1000 and not (self.simulation.fault or self.simulation.replay):
            backend = Simulator(delay_scale=0, profile=self.simulation.profile)
        devices = self.devices.copy()
        queue_id = self.active_queue_job.id if self.active_queue_job is not None else None
        event_view = self.run_event_view()
        event_view.reset(tr("Ожидание прогона"))

        def display_event(event, data):
            if event == "directory" and queue_id is not None:
                self.run_queue.attach_archive(queue_id, data)
            if event in DISPLAY_EVENTS:
                telemetry.put(event, data)
            else:
                self.signals.event.emit(event, data)

        def run():
            with self.run_events.subscribe(event_view.record, status_only=True):
                result = run_recipe(recipe, devices, backend, directory, self.cancel, display_event, stand,
                                    self.await_operator, control, resume, services, run_events=self.run_events)
            if recipe.sample and recipe.sample.lot and recipe.analysis_template and result[0] in {"completed", "out_of_limit"}:
                from .lot_quality import alerts_for_run

                try:
                    alerts = alerts_for_run(result[2], lambda: pause(self.cancel))
                except Cancelled:
                    pass
                except (OSError, ValueError, TypeError) as error:
                    self.signals.event.emit("lot_quality_warning", str(error))
                else:
                    if alerts:
                        self.signals.event.emit("lot_quality_alert", (recipe.sample.lot.code, alerts, output))
            return result

        self.start_job("experiment", run, f"{recipe.name} · запуск…")

    def await_operator(self, message, cancel):
        done = Event()
        answer = []
        self.signals.event.emit("operator_prompt", (message, done, answer))
        while not done.wait(0.1):
            pause(cancel)
        pause(cancel)
        return bool(answer and answer[0])

    def operator_prompt(self, message, done, answer):
        if self.cancel.is_set():
            done.set()
            return
        dialog = QMessageBox(QMessageBox.Icon.Question, "Пауза оператора", message,
                             QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        dialog.button(QMessageBox.StandardButton.Yes).setText("Продолжить")
        dialog.button(QMessageBox.StandardButton.No).setText("Завершить прогон")
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        self.pending_operator = dialog

        def finish(result):
            self.pending_operator = None
            answer.append(result == QMessageBox.StandardButton.Yes)
            done.set()
            dialog.deleteLater()

        dialog.finished.connect(finish)
        dialog.open()

    def on_event(self, event, data):
        if event == "lot_quality_alert":
            from .lot_quality import METRICS, SIGNALS

            lot, alerts, self.drift_archive = data
            self.lot_drift_alert = tr("Оповещение о дрейфе") + f" · {lot}"
            self.drift_notice.setToolTip(self.lot_drift_alert)
            self.drift_notice.show()
            for metric, reasons in alerts:
                details = " · ".join(tr(SIGNALS[reason]) for reason in reasons)
                self.log.appendPlainText(f"{self.lot_drift_alert} · {tr(METRICS[metric])} · {details}")
            return
        if event == "lot_quality_warning":
            self.log.appendPlainText(f"{tr('Не удалось проверить дрейф партии')} · {data}")
            return
        if event == "analysis_check":
            labels = {"within_tolerance": "В допуске", "out_of_tolerance": "Вне допуска",
                      "unavailable": "Проверка недоступна", "skipped": "Проверка пропущена"}
            self.log.appendPlainText(f"{tr('Проверка по шаблону анализа')} · {tr(labels[data['status']])}")
            return
        if event == "problem":
            self.record_problem(*data)
        elif event == "failure_details":
            self.job_failure = ErrorDetails(**data)
        elif event == "simulation_issue":
            cycle, issue = data
            self.log.appendPlainText(f"{tr('Событие симуляции')} · {cycle}:{issue['step']} · "
                                     f"{issue['source']} · {issue.get('mode', issue.get('code', ''))}")
        elif event == "directory":
            self.last_directory = data
            self.log.appendPlainText(f"Каталог  {data}")
            if self.timeline_dialog is not None:
                self.timeline_dialog.set_directory(data)
        elif event == "step_interval":
            if self.timeline_dialog is not None:
                self.timeline_dialog.add(data)
        elif event == "service":
            self.last_service_diagnostic = data
            self.log.appendPlainText(f"{data['resource']} · {data['operation']} · {data['status']} · {data['elapsed_s']:g} с")
        elif event == "parallel_group":
            cycle, detail = data
            order = ", ".join(map(str, detail["start_order"]))
            self.log.appendPlainText(f"Цикл {cycle} · порядок старта параллельных чтений: {order}")
        elif event == "clock_jump":
            self.log.appendPlainText(f"Сдвиг системных часов · {data['previous_ms']:g} → {data['current_ms']:g} мс")
        elif event == "profile_warning":
            self.log.appendPlainText(f"{tr('Не удалось записать профиль прогона')} · {data}")
        elif event == "archive_progress":
            self.status.setText(data)
        elif event == "recording_parts":
            if self.busy in ("archive_recording_parts", "archive_recording_export") and not self.cancel.is_set():
                done, total, *counts = data
                message = tr("Части записи · {0} / {1}").format(done, total)
                if counts:
                    message += " · " + tr("отсчётов: {0}, пропущено тактов: {1}").format(*counts)
                self.status.setText(message)
        elif event == "recording_tick":
            index, total, late = data
            self.progress.setValue(index)
            self.status.setText(f"Запись {index}/{total} · пропущено тактов: {late}")
        elif event == "emergency_done":
            self.emergency_running = False
            self.status.setText(data.replace("\n", " · "))
            self.log.appendPlainText(data)
            self.set_enabled(not self.busy)
            if self.closed_requested:
                QTimer.singleShot(0, self.close)
        elif event == "step":
            cycle, index, text = data
            self.mark_cycle(cycle)
            self.active_step = index - 1
            self.set_step_status(self.active_step, "В работе")
            self.follow_row = self.active_step if not self.run_foreign else None
            if not self.flow_progress:
                self.progress.setValue((cycle - 1) * self.running_steps + index - 1)
            self.status.setText(f"Цикл {cycle} · шаг {index} · {text}")
            self.log.appendPlainText(f"Цикл {cycle}  /  шаг {index}  ·  {text}")
        elif event in ("step_done", "step_limit", "step_skipped"):
            cycle, index = data
            self.mark_cycle(cycle)
            states = {"step_done": "Готово", "step_limit": "Вне допуска", "step_skipped": "Пропуск"}
            self.set_step_status(index - 1, states[event])
            if self.flow_progress:
                self.progress.setValue(self.progress.value() + 1)
            else:
                self.progress.setValue((cycle - 1) * self.running_steps + index)
            self.active_step = None
        elif event == "operator_prompt":
            self.operator_prompt(*data)
        elif event in ("pause", "resume"):
            cycle, detail = data
            text = "Пауза между действиями" if event == "pause" else "Прогон продолжен"
            if detail["outputs_owned"]:
                text += f" · выходов, включённых прогоном: {len(detail['outputs_owned'])}"
            self.status.setText(text)
            self.log.appendPlainText(f"Цикл {cycle} · {text}")
        elif event in ("branch", "loop", "monitor", "retry"):
            cycle, detail = data
            if event == "branch":
                text = f"Условие · ветвь «{detail['branch']}» · значение {detail['value']:g}"
            elif event == "loop":
                text = f"Блок со строки {detail['block']} · повтор {detail['iteration']}"
            elif event == "monitor":
                text = f"Шаг {detail['step']} · {detail['elapsed_s']:g} с · значение {detail['value']:g}"
                if detail.get("mode") == "stable":
                    text += f" · {tr('Разброс')} {detail['spread']:g} · {tr('Отсчётов подряд')} {detail['matched']}"
                self.status.setText(text)
            else:
                text = f"Шаг {detail['step']} · попытка {detail['attempt']} · {detail.get('error', 'получен ответ')}"
            self.log.appendPlainText(f"Цикл {cycle} · {text}")
        elif event == "result":
            kind, action, measurement, result, address, time = data
            self.panels[kind].update_result(action, measurement, result, address)
            self.bench.show_result(kind, result, address, time)
            if measurement == 1:
                self.log.appendPlainText("    " + "   ·   ".join(
                    f"{key} {self.panels[kind].format_reading(value, result.units.get(key, ''))}"
                    for key, value in list(result.values.items())[:3]
                ))
        elif event in ("manual_result", "snapshot_result"):
            kind, action, measurement, context, result = data
            if event == "manual_result" and (kind, action) == ("rigol", "capture") and len(result.x) > 1:
                self.note_learning("capture")
            if event == "snapshot_result":
                self.snapshot_records.append((context, result))
                self.bench.export.setEnabled(True)
            if action == "capture" or measurement == 1:
                self.records[kind] = [(context, result)]
            else:
                self.records[kind].append((context, result))
            panel = self.panels[kind]
            panel.update_result(action, measurement, result, context[4])
            panel.export_button.setEnabled(True)
            self.bench.show_result(kind, result, context[4], context[0])

    def mark_cycle(self, cycle):
        if cycle != self.active_cycle:
            self.active_cycle = cycle
            if not self.run_foreign:
                self.table.model().reset_status(lambda row: self.steps[row].enabled)

    def draw(self):
        timings = self.telemetry.timings if self.busy == "experiment" and self.telemetry else None
        began = timings.begin("ui_draw") if timings else None
        if getattr(self, "follow_row", None) is not None:
            self.table.selectRow(self.follow_row)
            self.follow_row = None
        for panel in self.panels.values():
            panel.draw()
        if timings:
            timings.end("ui_draw", began)

    def present_error(self, details, popup=True):
        self.details = details
        self.error_action.setEnabled(True)
        try:
            atomic_json(self.error_path, asdict(details) | {"time": timestamp()})
        except OSError as error:
            self.log.appendPlainText(f"{tr('Не удалось сохранить детали ошибки')} · {error}")
        if popup and not self.closed_requested:
            show_error(self, details)

    def finished(self, job, result, error):
        self.busy = ""
        if job in {"experiment", "journal_replay"} and self.run_event_dialog is not None:
            self.run_event_dialog.flush()
            if error is not None:
                self.run_event_dialog.status.setText(str(error))
        if self.demo and self.simulation.replay:
            self.update_simulation_mode()
        if job == "experiment":
            self.telemetry_timer.stop()
            self.show_pending_telemetry(final=True)
            if self.run_control is not None:
                for item in self.run_control.managed_outputs():
                    self.manual_power.own_output(item)
            self.run_control = None
            if self.active_queue_job is not None:
                from .lab_run import ANALYSIS_LIMIT_MESSAGE
                from .methods import sample_series_marker

                state, reason, output = result if error is None else ("failed", str(error), self.last_directory)
                continue_series = False
                try:
                    self.run_queue.finish(self.active_queue_job.id, state, reason, output)
                    if state == "out_of_limit" and reason == ANALYSIS_LIMIT_MESSAGE:
                        queued_recipe, _ = self.run_queue.load(self.active_queue_job)
                        continue_series = sample_series_marker(queued_recipe.metadata.notes) is not None
                except (OSError, ValueError, sqlite3.Error) as update_error:
                    self.log.appendPlainText(f"Ошибка записи очереди · {update_error}")
                    self.queue_active = False
                finally:
                    self.release_queue_lease()
                if state != "completed" and not continue_series:
                    self.queue_active = False
        if error:
            if isinstance(error, Cancelled):
                self.status.setText("Остановлено оператором")
                if job == "snapshot":
                    self.bench.activity.setText(f"Снимок остановлен · получено {len(self.snapshot_records)}")
            else:
                self.status.setText("Операция завершилась с ошибкой")
                if job == "scan":
                    self.scan_label.setText("Ошибка опроса")
                    self.diagnostics.setPlainText(str(error))
                if job == "experiment":
                    self.log.appendPlainText(str(error))
                if job.startswith("archive_"):
                    self.results.summary.setText(f"Ошибка чтения · {error}")
                step = self.active_step if job == "experiment" else None
                self.record_problem(error, job, None if step is None else step + 1)
                self.present_error(describe_error(error, self.job_operation, self.job_resource))
        elif job == "recipe_open":
            if not self.closed_requested:
                self.apply_recipe(result)
                self.switch_page("recipe")
                self.status.setText(tr("Сценарий открыт · шагов: {0}").format(len(result.steps)))
        elif job == "journal_replay":
            message = (tr("Журнал закончился до итога прогона") if result["run_status"] == "interrupted"
                       else tr("Повтор журнала завершён"))
            self.status.setText(message)
            if result["run_status"] == "interrupted":
                self.run_event_dialog.status.setText(message)
        elif job == "scpi_profile_identity":
            device, check = result
            confirmed = check.status == "passed"
            message = tr("Идентификатор совпал" if confirmed else "Идентификатор прибора изменился")
            self.status.setText(message)
            if not self.closed_requested:
                self.show_json("Диагностика профилей SCPI",
                               {tr("Адрес"): device.address, tr("Запрос"): check.command,
                                tr("Ожидаемый идентификатор"): device.identity, tr("Ответ"): check.reply},
                               notice=message)
        elif job == "project_create":
            self.status.setText(f"{tr('Проект создан')} · {result.root}")
            try:
                self.launch_project(result)
            except OSError as launch_error:
                self.present_error(describe_error(launch_error, "Открыть проект…", str(result.root)))
        elif job in {"scan", "usb_probe"}:
            self.update_devices(result.ready, result)
            self.scan_label.setText("Виртуальные подключения" if self.demo else f"Последний опрос  {timestamp()[11:19]}")
            self.diagnostics.setPlainText("\n".join(result.lines())
                                          or "Нет ответов по доступным интерфейсам.")
            self.status.setText("Опрос завершён")
            if self.usb_dialog:
                self.usb_dialog.set_report(result)
        elif job == "experiment":
            state, detail, path = result
            try:
                atomic_json(Path(path) / "performance-ui.json", self.telemetry.timings.report())
            except OSError as write_error:
                self.on_event("profile_warning", str(write_error))
            messages = {"completed": "Эксперимент завершён", "cancelled": "Эксперимент остановлен",
                        "out_of_limit": "Результат вне допуска",
                        "failed": "Эксперимент завершился с ошибкой"}
            self.log.appendPlainText(messages[state] + (f"\n{detail}" if detail else ""))
            self.status.setText(" · ".join(filter(None, (tr(messages[state]), self.lot_drift_alert))))
            if self.active_step is not None:
                self.set_step_status(self.active_step, "Ошибка" if state == "failed" else "Остановлен")
            if state == "completed":
                self.progress.setValue(self.progress.maximum())
                self.note_learning("run")
            elif state == "failed":
                self.present_error(self.job_failure or describe_error(RuntimeError(detail), self.job_operation))
        elif job == "snapshot":
            count, failures = result
            message = f"Снято показаний с приборов: {count}"
            if failures:
                message += f"  ·  ошибок: {len(failures)}"
                lines = "\n".join(f"{item.operation} · {item.resource} · {item.code} · {item.detail}"
                                  for item in failures)
                self.present_error(replace(failures[0], detail=lines), popup=False)
            self.bench.activity.setText(message)
            self.bench.activity.setToolTip(lines if failures else "")
            self.status.setText(message)
        elif job == "power_state":
            self.status.setText("Опрос выходов завершён")
            if not self.closed_requested:
                QMessageBox.information(self, "Исходное питание", result)
        elif job == "recording":
            state, detail, path = result
            self.status.setText(f"Длительная запись · {state}" + (f" · {detail}" if detail else ""))
            self.log.appendPlainText(str(path))
            if state == "failed":
                self.present_error(self.job_failure or describe_error(RuntimeError(detail), self.job_operation))
        elif job == "archive_index":
            self.status.setText("Прогон открыт")
        elif job == "archive_sync":
            summary, details = result
            dialog = QMessageBox(QMessageBox.Icon.Information, "Сопоставления", summary, parent=self)
            dialog.setDetailedText(details)
            if not self.closed_requested:
                dialog.exec()
            self.status.setText("Сопоставления открыты")
        elif job == "archive_dataset":
            title, details = result
            dialog = QMessageBox(QMessageBox.Icon.Information, "Сводная карточка", title, parent=self)
            dialog.setDetailedText(details)
            if not self.closed_requested:
                dialog.exec()
            self.status.setText("Набор данных открыт")
        elif job == "archive_catalog":
            if not self.closed_requested:
                dialog = CatalogDialog(result, self)
                dialog.open_requested.connect(lambda directory: QTimer.singleShot(0, lambda: self.open_archive_folder(directory)))
                dialog.rebuild_requested.connect(lambda: (dialog.accept(), QTimer.singleShot(0, lambda: self.open_catalog(True))))
                dialog.exec()
        elif job == "archive_table":
            if not self.closed_requested:
                BigTableDialog(*result, self).exec()
        elif job == "archive_analysis":
            if not self.closed_requested:
                AnalysisDialog(*result, self).exec()
        elif job in {"archive_lab", "archive_lab_channels"}:
            if not self.closed_requested:
                from .lab_dialog import LabDialog
                try:
                    source, directory, channels = result
                    dialog = LabDialog(self.state_path / "lab-functions.json", source, self, archive_directory=directory,
                                       channels=channels)
                    dialog.exec()
                    dialog.deleteLater()
                except (OSError, ValueError, TypeError) as error:
                    QMessageBox.warning(self, "Вычислительная лаборатория", str(error))
        elif job == "archive_lab_batch":
            if not self.closed_requested:
                from .lab_batch_dialog import BatchResultsDialog

                self.status.setText("Пакетный анализ завершён")
                batch, template = result
                dialog = BatchResultsDialog(batch, self, template=template, template_folder=self.lab_template_folder())
                dialog.exec()
                dialog.deleteLater()
        elif job in {"archive_lab_history", "archive_lot_quality"}:
            if not self.closed_requested:
                from .lab_history_dialog import CheckHistoryDialog
                from .lot_quality_dialog import LotQualityDialog

                dialog_type = LotQualityDialog if job == "archive_lot_quality" else CheckHistoryDialog
                if job == "archive_lot_quality":
                    self.drift_notice.hide()
                self.status.setText("Сводка проверок готова")
                dialog = dialog_type(result, self)
                dialog.exec()
                target = dialog.target_run
                dialog.deleteLater()
                if target is not None:
                    QTimer.singleShot(0, lambda: self.open_archive_folder(target, show_results=True))
        elif job == "archive_simulation_choices":
            if not self.closed_requested:
                from .simulation_comparison_dialog import SimulationOptionsDialog
                self.status.setText("Выберите параметры сравнения")
                dialog = SimulationOptionsDialog(self, *result)
                if dialog.exec():
                    request = dialog.request()
                    QTimer.singleShot(0, lambda: self.start_simulation_comparison(request))
                else:
                    self.status.setText("Сравнение отменено")
        elif job == "archive_simulation_fit":
            self.status.setText("Сравнение построено")
            if not self.closed_requested:
                from .simulation_comparison_dialog import SimulationFitDialog
                dialog = SimulationFitDialog(self, result)
                dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
                dialog.saved.connect(self.simulation_report_saved)
                self.note_learning("fit")
                dialog.show()
        elif job == "archive_layers":
            self.results.show_layers(*result)
            self.log_cache_pressure()
            self.status.setText("Сравнение построено")
        elif job == "archive_reference_compare":
            self.results.show_reference_comparison(result)
            self.status.setText("Сравнение построено")
        elif job in {"archive_reference_save", "archive_reference_export"}:
            self.status.setText(f"Сохранено · {result}")
        elif job == "archive_review":
            path, included, skipped = result
            self.status.setText(f"Обзор сохранён · рядов: {included} · пропущено: {skipped} · {path}")
        elif job == "archive_legacy_preview":
            data, output = result
            meta = data.metadata
            summary = (f"{meta['source_file']} · {meta['encoding']} · {', '.join(meta['layouts'])}\n"
                       f"Измерений: {meta['records']} · точек по оси X: {meta['points']}\n"
                       "Импортировать в архив?")
            if not self.closed_requested and QMessageBox.question(
                    self, "Просмотр импорта", summary) == QMessageBox.StandardButton.Yes:
                QTimer.singleShot(0, lambda: self.start_job("archive_legacy",
                    lambda: save_legacy(data, output, lambda: pause(self.cancel)), "Импорт замеров…"))
        elif job == "archive_legacy":
            self.status.setText("Старые измерения импортированы")
            if not self.closed_requested:
                QTimer.singleShot(0, lambda: self.open_archive_folder(result))
        elif job == "archive_export":
            report = json.loads(result.read_text(encoding="utf-8"))
            complete = sum(not entry["error"] for entry in report["entries"])
            self.status.setText(f"Экспортировано: {complete} из {len(report['entries'])} · {result}")
        elif job == "archive_export_one":
            filename, report = result
            self.status.setText(f"Экспортировано строк: {report['rows']} · {filename}")
        elif job == "archive_external_metadata":
            path, record, added = result
            message = tr("Внешние метаданные добавлены" if added else "Эти метаданные уже импортированы")
            self.status.setText(f"{message} · {path}")
            if not self.closed_requested:
                self.show_json("Внешние метаданные", record, notice=message)
        elif job == "archive_export_provenance":
            self.status.setText(f"{tr('Происхождение данных экспортировано')} · {result['provenance']}")
        elif job == "archive_recording_parts":
            if not self.closed_requested:
                self.show_json("Части длительной записи", result)
        elif job == "archive_recording_export":
            path, count = result
            self.status.setText(f"Экспортировано {count} показаний · {path}")
        elif job in {"archive_restore", "archive_restore_project"}:
            if not self.closed_requested:
                if job == "archive_restore":
                    self.show_json("Восстановление из копии", result)
                    QTimer.singleShot(0, self.refresh_archive)
                else:
                    path, rows = result
                    self.show_json("Восстановление проекта", {"destination": path, "created": Path(path).is_dir(),
                                                              "runs": rows})
        elif job in {"archive_backup", "archive_backup_scheduled"}:
            from .lifecycle import BACKUP
            from time import time

            path = self.state_path / "backup-schedule.json"
            summary = json.loads((result / BACKUP).read_text(encoding="utf-8"))
            try:
                schedule = json.loads(path.read_text(encoding="utf-8"))
                atomic_json(path, {**schedule, "last_success": time(), "last_backup": str(result)})
            except (OSError, ValueError) as error:
                self.log.appendPlainText(str(error))
            self.status.setText(f"Сохранено · {result}")
            if job == "archive_backup" and not self.closed_requested:
                self.show_json("Резервная копия", {"directory": str(result), "bytes": summary["bytes"],
                    "runs": [{key: value for key, value in row.items() if key != "files"} for row in summary["runs"]],
                    "skipped": summary["skipped"]})
        elif job == "archive_relocate":
            self.status.setText(f"Сохранено · {result['target']}")
            if not self.closed_requested:
                self.show_json("Перенос записи", result)
        elif job == "release_verify":
            self.show_json("Проверенная сборка", result)
        elif job == "installation_diagnostics" and not self.closed_requested:
            self.show_json("Диагностика установки", result)
        elif job in {"archive_compatibility", "release_update_check"} and not self.closed_requested:
            QTimer.singleShot(0, lambda: self.show_archive_preflight(job, *result))
        elif job == "recording_path_history" and not self.closed_requested:
            QTimer.singleShot(0, lambda: self.show_recording_path_history(*result))
        elif job == "learning_example":
            self.status.setText(tr("Учебный прогон сохранён"))
            self.note_learning("run")
            if not self.closed_requested:
                QTimer.singleShot(0, lambda: self.open_archive_folder(result, show_results=True))
        elif job == "release_qualification" and not self.closed_requested:
            try:
                self.save_qualification(result)
            except OSError as error:
                QMessageBox.warning(self, "Реестр совместимости", str(error))
        elif job == "release_migration" and not self.closed_requested:
            self.show_json("Пробный перенос", result)
            target, _ = QFileDialog.getSaveFileName(self, "Сохранить отчёт переноса", "migration.json", "JSON (*.json)")
            if target:
                try:
                    if Path(target).exists():
                        raise ValueError("Для отчёта переноса выберите новый файл")
                    atomic_json(Path(target), result)
                except (OSError, ValueError) as error:
                    QMessageBox.warning(self, "Пробный перенос", str(error))
        elif job in {"release_install", "release_rollback"}:
            self.status.setText(f"{tr('Активная версия изменена. Перезапустите Studio.')} · {result}")
        else:
            self.status.setText(f"Измерение завершено · записей: {result}")
        if job == "experiment":
            if self.active_queue_job is not None:
                self.finish_series_reports()
            self.active_queue_job = None
            self.run_foreign = False
            self.refresh_queue()
        self.set_enabled(not self.emergency_running)
        if self.usb_dialog and job == "usb_probe":
            self.usb_dialog.set_busy(False)
        self.draw()
        if self.closed_requested:
            QTimer.singleShot(0, self.close)
        elif job == "archive_index" and not error:
            self.results.set_index(*result)
            if not self.busy:
                self.results.set_available(True)
        elif job == "scan" and not error and self.preview_on_scan:
            self.preview_on_scan = False
            QTimer.singleShot(0, self.snapshot)
        if self.queue_active and not self.closed_requested:
            QTimer.singleShot(0, self.dispatch_queue)

    def closeEvent(self, event):
        if self.emergency_running:
            event.ignore()
            self.closed_requested = True
            return
        if self.busy:
            event.ignore()
            self.closed_requested = True
            if self.busy != "scan":
                self.stop_job(reason="Приложение закрывается")
            return
        self.scan_timer.stop()
        self.release_queue_lease()
        self.cancel_plot()
        self.results.zoom_timer.stop()
        self.plot_pool.shutdown(wait=True, cancel_futures=True)
        self.toggle_exchange_trace(False)
        self.pool.submit(self.hardware.close).result()
        self.pool.shutdown()
        self.emergency_pool.shutdown()
        event.accept()


def main(argv=None):
    from .cli_output import CLI_COMMANDS

    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in CLI_COMMANDS:
        from .cli import main as command
        return command(argv)
    parser = argparse.ArgumentParser(description="RFE Analytics Studio")
    parser.add_argument("--demo", action="store_true", help="Начать с виртуальными приборами")
    parser.add_argument("--language", choices=LANGUAGES, help="Язык интерфейса / Interface language")
    parser.add_argument("--project", type=Path, help="Открыть рабочую папку проекта")
    parser.add_argument("--portable", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--inventory", action="store_true", help="Опросить реальные интерфейсы без запуска окна")
    parser.add_argument("--inventory-json", type=Path, help="Сохранить отчёт о подключениях в JSON")
    parser.add_argument("--verify-live", type=Path, metavar="JSON", help="Считать показания реальных приборов и сохранить отчёт")
    parser.add_argument("--address", action="append", default=[], help="Дополнительный адрес для --inventory")
    parser.add_argument("--visa-backend", default="auto", help="Бэкенд для --inventory: auto, @ivi, @py или путь DLL")
    args = parser.parse_args(argv)
    if args.inventory or args.inventory_json or args.verify_live:
        hardware = None
        try:
            hardware = Instruments(args.visa_backend)
            report = scan_inventory(hardware, args.address)
            for line in report.lines():
                print(line)
            print(f"USB: {len(report.usb)} · подтверждены протоколом: {len(report.ready)}")
            if args.inventory_json:
                report.save(args.inventory_json)
            if args.verify_live:
                checks = verify_live(hardware, report)
                save_checks(args.verify_live, report, checks)
                for check in checks:
                    values = " · ".join(f"{key} {value} {check.units.get(key, '')}".strip()
                                        for key, value in check.readings.items() if value is not None)
                    print(f"{check.instrument} · {check.address or check.detail}" +
                          (f" · {values}" if values else f" · {check.status}"))
                if any(check.status != "read" for check in checks):
                    return 2
        except (OSError, ValueError) as error:
            print(f"Диагностика · {error}", file=sys.stderr)
            return 1
        finally:
            if hardware:
                hardware.close()
        return 0
    app = QApplication(sys.argv[:1])
    app.setDesktopFileName("rfe-analytics-studio")
    app.setWindowIcon(QIcon(str(MASCOT)))
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    app.setStyleSheet(STYLE)
    try:
        managed_data = os.environ.get("STUDIO_DATA")
        if args.project:
            project = open_project_folder(None, args.project)
            if project is None:
                return 0
        elif managed_data:
            root = Path(managed_data).resolve()
            project = open_project_folder(None, root) if root.exists() else prepare_project(root, "Измерения")
            if project is None:
                return 0
        else:
            project = None
    except (OSError, ValueError, ResourceBusy) as error:
        QMessageBox.warning(None, "Рабочая папка проекта", str(error))
        return 2
    window = Studio(args.demo, project=project, ui_language=args.language)
    if args.portable or os.environ.get("STUDIO_PORTABLE"):
        window.setWindowTitle(window.windowTitle() + " · Портативный режим")
    previous_hook = sys.excepthook
    handling_exception = False

    def handle_exception(kind, error, traceback_object):
        nonlocal handling_exception
        if handling_exception:
            sys.__excepthook__(kind, error, traceback_object)
            return
        handling_exception = True
        try:
            step = window.active_step if window.busy == "experiment" else None
            window.record_problem(error, window.busy or "interface", None if step is None else step + 1)
        finally:
            handling_exception = False
            previous_hook(kind, error, traceback_object)

    sys.excepthook = handle_exception
    try:
        window.show()
        return app.exec()
    finally:
        sys.excepthook = previous_hook
