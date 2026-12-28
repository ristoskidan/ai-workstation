"""MikroFIX desktop workspace for the existing MF-CLI runtime."""

from __future__ import annotations

from datetime import datetime
import difflib
import json
import os
import re
from pathlib import Path

from PySide6.QtCore import QIODevice, QProcess, QSaveFile, QPoint, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QFontDatabase, QFontMetrics, QIcon, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
    QInputDialog, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QSplitter, QStatusBar,
    QTextEdit, QVBoxLayout, QWidget, QGroupBox, QTabWidget, QLineEdit, QToolButton,
    QSystemTrayIcon, QMenu
)

from local_agent.diagnostics import failure as log_failure, recent_events, redact
from local_agent.skill_activity import MAX_SKILL_CALLS, skill_target
from local_agent.gui_port_selector import detect_llama_ports, get_preferred_port
from local_agent.plan_mode import NOTICE as PLAN_NOTICE
from .components import (
    LIVE_PREVIEW_CHARS, LIVE_PREVIEW_LINES, STREAM_RENDER_INTERVAL_MS,
    CommandPaletteDialog, InlineToolCard, MessageCard, PixelMotif, StatusIndicatorCard, SystemPromptDialog,
    TextDialog, ToolCard, animate_appearance,
)
from .protocol_client import ProtocolClient
from .theme import COLORS, DEFAULT_THEME, THEMES, ThemeCanvas, apply_theme, theme_background
from .voice import VoiceController


class CommandInput(QTextEdit):
    submit_requested = Signal()
    complete_suggestion = Signal()
    move_suggestion = Signal(int)
    dismiss_suggestions = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.suggestions_visible = False

    def keyPressEvent(self, event):
        key = event.key()
        modifiers = event.modifiers()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if modifiers & Qt.KeyboardModifier.ControlModifier:
                self.submit_requested.emit()
                event.accept()
                return
            if modifiers & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
                return
            if self.suggestions_visible:
                self.complete_suggestion.emit()
            else:
                self.submit_requested.emit()
            event.accept()
            return
        if self.suggestions_visible and key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.move_suggestion.emit(-1 if key == Qt.Key.Key_Up else 1)
            event.accept()
            return
        if self.suggestions_visible and key == Qt.Key.Key_Tab:
            self.complete_suggestion.emit()
            event.accept()
            return
        if self.suggestions_visible and key == Qt.Key.Key_Escape:
            self.dismiss_suggestions.emit()
            event.accept()
            return
        super().keyPressEvent(event)


GUI_COMMANDS = (*CommandPaletteDialog.COMMANDS, ('/commands', 'Odpri ukazno paleto'))


class MFCLIWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('MikroFix | Ai Workstation')
        self.setMinimumSize(1024, 660)
        self.resize(1440, 900)
        self.settings = QSettings('MikroFIX', 'MF-CLI Workstation')
        saved_theme = self.settings.value('appearance/theme', DEFAULT_THEME, type=str)
        self.theme_id = saved_theme if saved_theme in THEMES else DEFAULT_THEME
        self._theme_texture = theme_background(self.theme_id)
        try:
            self.font_size_pt = min(16, max(10, int(self.settings.value('appearance/font_size_pt', 11))))
        except (TypeError, ValueError):
            self.font_size_pt = 11
        self.show_system_panel = self.settings.value('appearance/show_system_panel', True, type=bool)
        self.animations_enabled = self.settings.value('appearance/animations_enabled', True, type=bool)
        self._system_panel_override: bool | None = None
        self._last_width_is_narrow: bool | None = None
        apply_theme(QApplication.instance(), font_size_pt=self.font_size_pt, theme_id=self.theme_id)
        self.session_id: str | None = None
        self.plan_mode = False
        self.session_name = 'nova-seja'
        self.selected_model: str | None = None
        self.models: list[dict] = []
        self.sessions: list[dict] = []
        self._admin_dialogs: dict[str, QDialog] = {}
        self.skills: list[dict] = []
        self._skills_search_request_id: str | None = None
        self._skill_search_timer = QTimer(self)
        self._skill_search_timer.setSingleShot(True)
        self._skill_search_timer.setInterval(250)
        self._skill_search_timer.timeout.connect(self._request_skill_search)
        saved_cwd = Path(self.settings.value('workspace/last_cwd', str(Path.home()))).expanduser()
        self.selected_cwd = saved_cwd.resolve() if saved_cwd.is_dir() else Path.home()
        self.session_cwd: Path | None = None
        self.busy = False
        self.jobs = {}
        self._job_events = {}
        self._job_results = {}
        self._session_drafts = {}
        self._replaying_job = False
        self._context_request = None
        self._follow_transcript = True
        self.ready = False
        self.closing = False
        self._changing_model_combo = False
        self._retry_actions: dict[str, dict] = {}
        self._pending_turn_inputs: dict[str, tuple[str, str]] = {}
        self._pending_prompt_saves: dict[str, str] = {}
        self._prompt_draft_after_error: str | None = None
        self._prompt_draft_notice = ''
        self._unsent_bubbles: dict[str, MessageCard] = {}
        self._tool_cards: dict[str, ToolCard] = {}
        self._inline_tool_cards: dict[str, InlineToolCard] = {}
        self._history_before = 0
        self._history_page_turns = 20
        self._history_request_id: str | None = None
        self._stale_history_requests: set[str] = set()
        self._history_button: QPushButton | None = None
        self._history_insert_index: int | None = None
        self._prepending_history = False
        self._history_tool_insert_index = 1
        self._active_turn_user_card: MessageCard | None = None
        self._session_skill_calls = {}
        self._active_model_card: MessageCard | None = None
        self._active_model_parts: list[str] = []
        self._pending_model_parts: list[str] = []
        self._active_preview_text = ''
        self._active_model_chars = 0
        self.pipeline_stage: str | None = None
        self.pipeline_cards: dict[str, StatusIndicatorCard] = {}
        self._stream_should_follow = True
        self._stream_flush_timer = QTimer(self)
        self._stream_flush_timer.setSingleShot(True)
        self._stream_flush_timer.setInterval(STREAM_RENDER_INTERVAL_MS)
        self._stream_flush_timer.timeout.connect(self._flush_stream_text)
        self._history_notice: MessageCard | None = None
        self._resume_after_runtime_id: str | None = None
        self._refresh_context_after_operation = False
        self._new_session_after_cancel = False
        self.voice = VoiceController(self)
        self._setup_ui()
        self.voice.status.connect(self.show_status)
        self.voice.transcript_ready.connect(self._insert_transcript)
        self.voice.busy_changed.connect(self._update_voice_controls)
        self._setup_command_suggestions()
        self._restore_window()
        self._apply_system_panel_visibility()
        self.client = ProtocolClient(self)
        self.client.event_received.connect(self.handle_event)
        self.client.protocol_error.connect(self._protocol_problem)
        self.client.process_error.connect(self._process_problem)
        self.client.process_finished.connect(self._process_finished)
        self.client.started.connect(self._runtime_started)
        self.client.start()
        self.status_timer = QTimer(self)
        self.status_timer.setInterval(20_000)
        self.status_timer.timeout.connect(self._refresh_status)
        self.status_timer.start()

    def _setup_ui(self):
        root = ThemeCanvas(self.theme_id, self._theme_texture)
        root.setObjectName('appContent')
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._header())

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setObjectName('workspaceSplitter')
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._left_panel())
        splitter.addWidget(self._conversation_panel())
        splitter.addWidget(self._system_panel())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([270, 920, 330])
        self.workspace_splitter = splitter
        outer.addWidget(splitter, 1)
        self.setCentralWidget(root)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage('Čakam na izvajalnik …')
        self._set_controls_enabled(False)
        for shortcut, action in (
            ('Ctrl+K', self.open_command_palette),
            ('Ctrl+N', self.create_session),
            ('Ctrl+O', self.open_resume_picker),
            ('Ctrl+,', self.open_preferences),
            ('Ctrl+Shift+X', self.cancel_operation),
        ):
            QShortcut(QKeySequence(shortcut), self, activated=action)

    def _setup_command_suggestions(self):
        self.command_suggestions = QListWidget(self.centralWidget())
        self.command_suggestions.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.command_suggestions.setMaximumHeight(280)
        self.command_suggestions.setAccessibleName('Predlogi ukazov')
        self.command_suggestions.itemClicked.connect(lambda _item: self._complete_command_suggestion())
        self.input.textChanged.connect(self._update_command_suggestions)
        self.command_suggestions.hide()

    def _update_command_suggestions(self):
        text = self.input.toPlainText()
        first_line = text.splitlines()[0] if text else ''
        if not first_line.startswith('/') or any(character.isspace() for character in first_line):
            self._hide_command_suggestions()
            return
        query = first_line.casefold()
        self.command_suggestions.clear()
        for command, description in GUI_COMMANDS:
            if command.casefold().startswith(query):
                item = QListWidgetItem(f'{command}  —  {description}')
                item.setData(Qt.ItemDataRole.UserRole, command)
                self.command_suggestions.addItem(item)
        count = self.command_suggestions.count()
        if not count:
            self._hide_command_suggestions()
            return
        self.command_suggestions.setCurrentRow(0)
        row_height = self.command_suggestions.sizeHintForRow(0)
        height = min(280, max(40, (row_height + 2) * count + 8))
        origin = self.input.mapTo(self.centralWidget(), QPoint(0, 0))
        y = origin.y() - height - 5
        if y < 0:
            y = origin.y() + self.input.height() + 5
        width = min(max(self.input.width(), 350), max(350, self.centralWidget().width() - origin.x()))
        self.command_suggestions.setGeometry(origin.x(), y, width, height)
        self.command_suggestions.raise_()
        self.command_suggestions.show()
        self.input.suggestions_visible = True

    def _move_command_suggestion(self, delta: int):
        count = self.command_suggestions.count()
        if count:
            row = self.command_suggestions.currentRow()
            self.command_suggestions.setCurrentRow(min(count - 1, max(0, row + delta)))

    def _complete_command_suggestion(self):
        item = self.command_suggestions.currentItem()
        if not item:
            self._hide_command_suggestions()
            return
        command = item.data(Qt.ItemDataRole.UserRole)
        self.input.setPlainText(command + ' ')
        cursor = self.input.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.input.setTextCursor(cursor)
        self.input.setFocus()
        self._hide_command_suggestions()

    def _hide_command_suggestions(self):
        self.command_suggestions.hide()
        self.input.suggestions_visible = False

    def open_command_palette(self):
        if self.busy:
            self.show_status('Najprej počakaj ali prekini trenutno opravilo.')
            return
        dialog = CommandPaletteDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.command:
            self.input.setPlainText(dialog.command)
            self.submit_input()

    def open_resume_picker(self):
        if self.busy and self.session_id not in self.jobs:
            self.show_status('Počakaj, da se trenutno dejanje zaključi.')
            return
        if not self.sessions:
            self.send_command('sessions.list')
            self.show_status('Ni shranjenih sej za nadaljevanje.')
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Nadaljuj shranjeno sejo')
        dialog.setMinimumSize(600, 430)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel('Izberi sejo, ki jo želiš nadaljevati.'))
        items = QListWidget()
        for session in self.sessions:
            cwd = session.get('cwd', '')
            folder = Path(cwd).name or cwd
            try:
                created = datetime.fromisoformat(session.get('created_at', '')).astimezone().strftime('%d.%m.%Y %H:%M')
            except (ValueError, TypeError):
                created = 'čas ni znan'
            name = str(session.get('name') or '').strip()
            display_name = name if name and name != 'nova-seja' else folder
            row = QListWidgetItem(f'{display_name}  ·  {session.get("model", "model ni znan")}  ·  {created}')
            row.setData(Qt.ItemDataRole.UserRole, session.get('id'))
            row.setToolTip(f'{display_name}\n{cwd}\n{session.get("id", "")}')
            items.addItem(row)
        layout.addWidget(items, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        resume_button = buttons.addButton('Nadaljuj sejo', QDialogButtonBox.ButtonRole.AcceptRole)
        resume_button.setObjectName('primaryAction')
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        items.itemDoubleClicked.connect(dialog.accept)
        layout.addWidget(buttons)
        items.setCurrentRow(0)
        items.setFocus()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            item = items.currentItem()
            session_id = item.data(Qt.ItemDataRole.UserRole) if item else None
            if session_id:
                self._resume_session(session_id)

    def _header(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName('appHeader')
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(18, 9, 18, 9)
        layout.setSpacing(10)
        icon = QLabel()
        icon_path = Path(__file__).parent / 'resources' / 'mf-cli.svg'
        if icon_path.is_file():
            icon.setPixmap(QIcon(str(icon_path)).pixmap(32, 32))
        icon.setAccessibleName('MikroFix')
        layout.addWidget(icon)
        brand = QLabel('MikroFix')
        brand.setObjectName('brandName')
        layout.addWidget(brand)
        separator = QLabel('|')
        separator.setStyleSheet(f'color: {COLORS["turquoise"]}; font-size: 22pt;')
        layout.addWidget(separator)
        self.header_title = QLabel('Ai Workstation')
        self.header_title.setWordWrap(True)
        title = self.header_title
        title.setObjectName('appName')
        layout.addWidget(title)
        layout.addStretch(1)
        self.header_model = QLabel('Model ni izbran')
        self.header_model.setObjectName('headerMeta')
        self.header_model.setMaximumWidth(250)
        layout.addWidget(self.header_model)
        self.connection_badge = QLabel('Povezovanje …')
        self.connection_badge.setObjectName('connectionBadge')
        layout.addWidget(self.connection_badge)
        self.system_toggle_button = QPushButton('Sistem')
        self.system_toggle_button.setCheckable(True)
        self.system_toggle_button.setAccessibleName('Pokaži ali skrij sistemski panel')
        self.system_toggle_button.setToolTip('Sistemski podatki in orodja')
        self.system_toggle_button.toggled.connect(self._toggle_system_panel)
        layout.addWidget(self.system_toggle_button)
        self.reconnect_button = QPushButton('Znova zaženi')
        self.reconnect_button.setToolTip('Ponovno zaženi izvajalnik Workstationa.')
        self.reconnect_button.clicked.connect(self.restart_runtime)
        self.reconnect_button.hide()
        layout.addWidget(self.reconnect_button)
        theme_label = QLabel('Tema')
        theme_label.setObjectName('muted')
        self.theme_selector = QComboBox()
        self.theme_selector.setAccessibleName('Tema Workstationa')
        self.theme_selector.setToolTip('Spremeni videz in ozadje Workstationa')
        theme_label.setBuddy(self.theme_selector)
        for key, theme in THEMES.items():
            self.theme_selector.addItem(theme.label, key)
        self.theme_selector.setCurrentIndex(self.theme_selector.findData(self.theme_id))
        self.theme_selector.currentIndexChanged.connect(self._change_theme)
        layout.addWidget(theme_label)
        layout.addWidget(self.theme_selector)
        self.settings_button = QPushButton('Nastavitve')
        self.settings_button.setObjectName('secondaryAction')
        self.settings_button.setToolTip('Nastavitve vmesnika · Ctrl+,')
        self.settings_button.clicked.connect(self.open_preferences)
        layout.addWidget(self.settings_button)
        self.help_button = QPushButton('Pomoč')
        self.help_button.clicked.connect(lambda: TextDialog('Pomoč za Workstation', self._help_text(), self).exec())
        layout.addWidget(self.help_button)
        return frame

    def _panel(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        panel = QFrame()
        panel.setObjectName('contentPanel')
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(9)
        label = QLabel(title)
        label.setObjectName('sectionTitle')
        layout.addWidget(label)
        return panel, layout

    def _left_panel(self) -> QWidget:
        panel, layout = self._panel('Delovni prostor')
        panel.setMinimumWidth(230)
        folder_row = QHBoxLayout()
        self.cwd_label = QLabel(str(self.selected_cwd))
        self.cwd_label.setWordWrap(True)
        self.cwd_label.setObjectName('muted')
        self.cwd_label.setToolTip(str(self.selected_cwd))
        folder_row.addWidget(self.cwd_label, 1)
        self.folder_button = QPushButton('Izberi mapo')
        self.folder_button.clicked.connect(self.choose_workspace)
        self.folder_button.setAccessibleName('Izberi delovno mapo za novo sejo')
        folder_row.addWidget(self.folder_button)
        layout.addLayout(folder_row)

        self.new_session_button = QPushButton('＋  Nova seja')
        self.new_session_button.setObjectName('primaryAction')
        self.new_session_button.clicked.connect(self.create_session)
        layout.addWidget(self.new_session_button)

        sessions_label = QLabel('Nedavne seje')
        sessions_label.setObjectName('sectionTitle')
        layout.addWidget(sessions_label)
        self.session_list = QListWidget()
        self.session_list.setAccessibleName('Nedavne seje')
        self.session_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.session_list.itemDoubleClicked.connect(self._resume_session_item)
        self.session_list.setMinimumHeight(75)
        layout.addWidget(self.session_list, 2)
        self.history_hint = QLabel('Za nadaljevanje seje jo dvoklikni.')
        self.history_hint.setObjectName('muted')
        self.history_hint.setWordWrap(True)
        layout.addWidget(self.history_hint)

        skills_label = QLabel('Veščine')
        skills_label.setObjectName('sectionTitle')
        layout.addWidget(skills_label)
        self.skill_search = QLineEdit()
        self.skill_search.setAccessibleName('Iskanje veščin')
        self.skill_search.setPlaceholderText('Išči v knjižnici veščin…')
        self.skill_search.textChanged.connect(self._schedule_skill_search)
        layout.addWidget(self.skill_search)
        self.skill_list = QListWidget()
        self.skill_list.setAccessibleName('Veščine in zadetki knjižnice')
        self.skill_list.setMaximumHeight(210)
        layout.addWidget(self.skill_list, 1)

        commands_label = QLabel('Hitri ukazi')
        commands_label.setObjectName('sectionTitle')
        layout.addWidget(commands_label)
        self.command_list = QListWidget()
        self.command_list.setMaximumHeight(190)
        self.command_list.addItems(['/model', '/skills', '/context', '/goal', '/plan', '/compact', '/new',
                                    '/resume', '/rename', '/clear', '/help', '/commands'])
        self.command_list.itemClicked.connect(self._insert_quick_command)
        layout.addWidget(self.command_list)
        return panel

    def _conversation_panel(self) -> QWidget:
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(10, 0, 10, 0)
        layout.setSpacing(8)
        toolbar = QFrame()
        toolbar.setObjectName('contentPanel')
        row = QHBoxLayout(toolbar)
        row.setContentsMargins(12, 8, 12, 8)
        self.session_title = QLabel('Začni ali nadaljuj sejo')
        self.session_title.setObjectName('sectionTitle')
        row.addWidget(self.session_title, 1)
        self.model_combo = QComboBox()
        self.model_combo.setMinimumWidth(300)
        self.model_combo.setMaximumWidth(360)
        self.model_combo.setPlaceholderText('Izberi lokalni model')
        self.model_combo.setAccessibleName('Izbran lokalni model')
        self.model_combo.currentIndexChanged.connect(self._model_changed)
        row.addWidget(QLabel('Model'))
        row.addWidget(self.model_combo)
        self.refresh_button = QPushButton('Osveži')
        self.refresh_button.clicked.connect(self._refresh_all)
        row.addWidget(self.refresh_button)
        layout.addWidget(toolbar)

        self.plan_banner = QLabel(PLAN_NOTICE)
        self.plan_banner.setObjectName('sectionTitle')
        self.plan_banner.setWordWrap(True)
        self.plan_banner.hide()
        layout.addWidget(self.plan_banner)
        self.goal_banner = QLabel()
        self.goal_banner.setObjectName('sectionTitle')
        self.goal_banner.setTextFormat(Qt.TextFormat.PlainText)
        self.goal_banner.setWordWrap(True)
        self.goal_banner.hide()
        layout.addWidget(self.goal_banner)

        self.runtime_alert = QFrame()
        self.runtime_alert.setObjectName('runtimeAlert')
        alert_layout = QHBoxLayout(self.runtime_alert)
        alert_layout.setContentsMargins(12, 9, 12, 9)
        alert_text = QVBoxLayout()
        self.runtime_alert_title = QLabel('Lokalni AI-izvajalnik ni dosegljiv.')
        self.runtime_alert_title.setObjectName('sectionTitle')
        alert_text.addWidget(self.runtime_alert_title)
        self.runtime_alert_detail = QLabel('Preveri lokalni llama.cpp router. Shranjene seje ostanejo ohranjene.')
        self.runtime_alert_detail.setWordWrap(True)
        self.runtime_alert_detail.setObjectName('muted')
        alert_text.addWidget(self.runtime_alert_detail)
        alert_layout.addLayout(alert_text, 1)
        self.retry_router_button = QPushButton('Preveri znova')
        self.retry_router_button.setObjectName('primaryAction')
        self.retry_router_button.clicked.connect(self.retry_connection)
        alert_layout.addWidget(self.retry_router_button)
        self.alert_configurator_button = QPushButton('Odpri konfigurator')
        self.alert_configurator_button.clicked.connect(self.open_configurator)
        alert_layout.addWidget(self.alert_configurator_button)
        self.alert_diagnostics_button = QPushButton('Diagnostika')
        self.alert_diagnostics_button.clicked.connect(self.show_diagnostics)
        alert_layout.addWidget(self.alert_diagnostics_button)
        self.runtime_alert.hide()
        layout.addWidget(self.runtime_alert)

        self.transcript_scroll = QScrollArea()
        self.transcript_scroll.verticalScrollBar().valueChanged.connect(self._transcript_scroll_changed)
        self.transcript_scroll.setWidgetResizable(True)
        self.transcript_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.transcript_content = ThemeCanvas(self.theme_id, self._theme_texture, scroll=self.transcript_scroll)
        self.transcript_layout = QVBoxLayout(self.transcript_content)
        self.transcript_layout.setContentsMargins(8, 8, 8, 8)
        self.transcript_layout.setSpacing(10)
        self.welcome_card = self._welcome_card()
        self.transcript_layout.addWidget(self.welcome_card)
        self.transcript_layout.addStretch(1)
        self.transcript_scroll.setWidget(self.transcript_content)
        layout.addWidget(self.transcript_scroll, 1)

        self.activity_label = QLabel('Izberi model, nato začni novo sejo ali odpri obstoječo.')
        self.activity_label.setObjectName('muted')
        layout.addWidget(self.activity_label)
        self.queue_button = QPushButton()
        self.queue_button.setAccessibleName('Počisti čakajoča opravila v tej seji')
        self.queue_button.clicked.connect(lambda: self.send_command('turn.queue.clear'))
        self.queue_button.hide()
        layout.addWidget(self.queue_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedHeight(6)
        self.progress.setTextVisible(False)
        self.progress.hide()
        layout.addWidget(self.progress)

        input_row = QHBoxLayout()
        self.input = CommandInput()
        self.input.setPlaceholderText('Napiši nalogo …  Enter pošlje · Shift+Enter doda vrstico\n/ ukaz · $ ukaz v terminalu · // in $$ pošljeta dobesedni začetni znak.')
        self.input.setMinimumHeight(76)
        self.input.setMaximumHeight(132)
        self.input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.input.setAccessibleName('Vnos naloge ali ukaza')
        self.input.submit_requested.connect(lambda: self.submit_input())
        self.input.complete_suggestion.connect(self._complete_command_suggestion)
        self.input.move_suggestion.connect(self._move_command_suggestion)
        self.input.dismiss_suggestions.connect(self._hide_command_suggestions)
        input_row.addWidget(self.input, 1)
        buttons = QVBoxLayout()
        self.send_button = QPushButton('Pošlji')
        self.send_button.setObjectName('primaryAction')
        self.send_button.setMinimumWidth(100)
        self.send_button.clicked.connect(lambda _checked=False: self.submit_input())
        buttons.addWidget(self.send_button)
        self.stop_button = QPushButton('Ustavi')
        self.stop_button.setObjectName('dangerAction')
        self.stop_button.clicked.connect(self.cancel_operation)
        self.stop_button.hide()
        buttons.addWidget(self.stop_button)
        input_row.addLayout(buttons)
        layout.addLayout(input_row)
        self.voice_button = QPushButton('Prepiši WAV')
        self.voice_button.setToolTip('Pretvori zvočno datoteko v urejivo besedilo.')
        self.voice_button.clicked.connect(self._choose_audio_file)
        self.voice_button.hide()
        self.record_button = QPushButton('Snemaj')
        self.record_button.setToolTip('Uporabi privzeti mikrofon. Za očala A01 najprej izberi prostoročni način.')
        self.record_button.clicked.connect(self._record_voice)
        self.record_button.hide()
        voice_row = QHBoxLayout()
        voice_row.addWidget(self.record_button)
        voice_row.addWidget(self.voice_button)
        voice_row.addStretch(1)
        layout.addLayout(voice_row)
        QShortcut(QKeySequence('Ctrl+L'), self.input, activated=self.input.setFocus)
        return container

    def _system_panel(self) -> QWidget:
        panel, layout = self._panel('Sistem in kontekst')
        panel.setMinimumWidth(270)
        self.pipeline_cards = {
            'request': StatusIndicatorCard('Zahteva', 'Pripravljena'),
            'runner': StatusIndicatorCard('Izvajalnik', 'Zaganjam', 'waiting'),
            'router': StatusIndicatorCard('llama.cpp', 'Povezujem', 'waiting'),
            'memory': StatusIndicatorCard('Model v pomnilniku', 'Neznano'),
            'web': StatusIndicatorCard('Spletna orodja', 'Povezujem', 'waiting'),
            'model': StatusIndicatorCard('Stanje modela', 'Ni izbran'),
            'answer': StatusIndicatorCard('Odgovor', 'Čaka na zahtevo'),
            'activity': StatusIndicatorCard('Potek opravila', 'Pripravljen'),
            'tools': StatusIndicatorCard('Klici orodij', 'Pripravljeni'),
        }
        for key in ('request', 'runner', 'router', 'memory', 'web', 'answer', 'activity', 'tools'):
            layout.addWidget(self.pipeline_cards[key])
        self.router_status = self.pipeline_cards['router'].value
        self.web_status = self.pipeline_cards['web'].value
        self.activity_state = self.pipeline_cards['activity'].value
        self.tool_history_empty = QLabel('Klici in njihovi izhodi se bodo pojavili tukaj.')
        self.tool_history_empty.setObjectName('muted')
        self.tool_history_empty.setWordWrap(True)
        self.tool_history_content = QWidget()
        self.tool_history_layout = QVBoxLayout(self.tool_history_content)
        self.tool_history_layout.setContentsMargins(0, 2, 0, 2)
        self.tool_history_layout.setSpacing(8)
        self.tool_history_layout.addWidget(self.tool_history_empty)
        self.tool_history_layout.addStretch(1)
        self.tool_history_scroll = QScrollArea()
        self.tool_history_scroll.setWidgetResizable(True)
        self.tool_history_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.tool_history_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tool_history_scroll.setMinimumHeight(150)
        self.tool_history_scroll.setMaximumHeight(380)
        self.tool_history_scroll.setAccessibleName('Zgodovina klicev in rezultatov orodij')
        self.tool_history_scroll.setWidget(self.tool_history_content)
        layout.addWidget(self.tool_history_scroll, 1)
        self._tool_follow_timer = QTimer(self)
        self._tool_follow_timer.setSingleShot(True)
        self._tool_follow_timer.timeout.connect(self._scroll_tools_to_latest)
        self._follow_latest_tool = False
        self.tool_history_scroll.verticalScrollBar().rangeChanged.connect(self._tool_range_changed)
        self.tool_history_scroll.verticalScrollBar().valueChanged.connect(self._tool_scroll_changed)
        latest = QPushButton('Na zadnje dejanje')
        latest.clicked.connect(self._jump_to_latest)
        layout.addWidget(latest)

        self.system_divider = QFrame()
        self.system_divider.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(self.system_divider)
        self.model_info = QLabel('Model: ni izbran')
        self.model_info.setWordWrap(True)
        self.model_info.setObjectName('sectionTitle')
        layout.addWidget(self.model_info)
        self.model_status_card = self.pipeline_cards['model']
        self.model_status = self.model_status_card.value
        layout.addWidget(self.model_status_card)

        context_label = QLabel('Poraba konteksta')
        context_label.setObjectName('sectionTitle')
        layout.addWidget(context_label)
        self.context_status = QLabel('Dejansko število tokenov še ni preverjeno.')
        self.context_status.setWordWrap(True)
        layout.addWidget(self.context_status)
        self.usage_bar = QProgressBar()
        self.usage_bar.setRange(0, 100)
        self.usage_bar.setValue(0)
        self.usage_bar.setFormat('Neznano')
        layout.addWidget(self.usage_bar)
        self.context_details = QLabel('Vhod, prostor za odgovor in rezerva se prikažejo po preverjanju.')
        self.context_details.setObjectName('muted')
        self.context_details.setWordWrap(True)
        layout.addWidget(self.context_details)
        self.context_button = QPushButton('Preveri kontekst')
        self.context_button.clicked.connect(self.refresh_context)
        layout.addWidget(self.context_button)

        compaction_label = QLabel('Samodejno strnjevanje')
        compaction_label.setObjectName('sectionTitle')
        layout.addWidget(compaction_label)
        self.compaction_enabled = QCheckBox('Vključeno')
        self.compaction_enabled.toggled.connect(self._compaction_edited)
        layout.addWidget(self.compaction_enabled)
        threshold_row = QHBoxLayout()
        threshold_row.addWidget(QLabel('Prag'))
        self.compaction_percent = QSpinBox()
        self.compaction_percent.setRange(1, 95)
        self.compaction_percent.setSuffix(' %')
        self.compaction_percent.setAccessibleName('Odstotek konteksta za samodejno strnjevanje')
        self.compaction_percent.valueChanged.connect(self._compaction_edited)
        threshold_row.addWidget(self.compaction_percent)
        threshold_row.addStretch(1)
        layout.addLayout(threshold_row)
        self.compaction_note = QLabel('Prag se meri glede na dejanski kontekst izbranega modela.')
        self.compaction_note.setObjectName('muted')
        self.compaction_note.setWordWrap(True)
        layout.addWidget(self.compaction_note)
        self.compact_now_button = QPushButton('Strni pogovor zdaj')
        self.compact_now_button.setObjectName('secondaryAction')
        self.compact_now_button.setToolTip('Ročno uporabi obstoječi varen postopek strnjevanja za to sejo.')
        self.compact_now_button.clicked.connect(self.run_manual_compaction)
        layout.addWidget(self.compact_now_button)
        self.compaction_apply = QPushButton('Shrani prag')
        self.compaction_apply.clicked.connect(self.save_compaction)
        layout.addWidget(self.compaction_apply)

        tools_label = QLabel('Veščine v tej seji')
        tools_label.setObjectName('sectionTitle')
        layout.addWidget(tools_label)
        self.session_skill_list = QListWidget()
        self.session_skill_list.setAccessibleName('Klici veščin v tej seji')
        self.session_skill_list.setMaximumHeight(180)
        self.session_skill_list.setWordWrap(True)
        self.session_skill_list.itemActivated.connect(self._open_skill_call)
        self.session_skill_list.itemClicked.connect(self._open_skill_call)
        layout.addWidget(self.session_skill_list, 1)
        self._render_session_skills()
        self.configurator_button = QPushButton('Odpri konfigurator modelov')
        self.configurator_button.clicked.connect(self.open_configurator)
        layout.addWidget(self.configurator_button)
        self.diagnostics_button = QPushButton('Prikaži diagnostiko')
        self.diagnostics_button.clicked.connect(self.show_diagnostics)
        layout.addWidget(self.diagnostics_button)
        self.prompt_button = QPushButton('Uredi sistemski prompt')
        self.prompt_button.setToolTip('Odpri, spremeni in shrani globalna sistemska navodila.')
        self.prompt_button.clicked.connect(self.open_prompt_editor)
        layout.addWidget(self.prompt_button)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(280)
        scroll.setWidget(panel)
        self.system_panel_widget = scroll
        scroll.setVisible(self.show_system_panel)
        return scroll

    def _welcome_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName('welcomeCard')
        layout = QHBoxLayout(card)
        layout.setContentsMargins(30, 26, 26, 26)
        layout.setSpacing(20)
        text_column = QVBoxLayout()
        text_column.setSpacing(12)
        eyebrow = QLabel('MIKROFIX  /  LOKALNA INTELIGENCA')
        eyebrow.setObjectName('sectionEyebrow')
        text_column.addWidget(eyebrow)
        title = QLabel('Tvoj sistem. Tvoja inteligenca.')
        title.setObjectName('welcomeTitle')
        title.setWordWrap(True)
        text_column.addWidget(title)
        subtitle = QLabel('Lokalni modeli. Popoln nadzor.')
        subtitle.setObjectName('welcomeSubtitle')
        subtitle.setWordWrap(True)
        text_column.addWidget(subtitle)
        detail = QLabel('Izberi model in delovno mapo ali nadaljuj shranjeno sejo.')
        detail.setObjectName('muted')
        detail.setWordWrap(True)
        text_column.addWidget(detail)
        actions = QHBoxLayout()
        start = QPushButton('＋  Začni novo sejo')
        start.setObjectName('primaryAction')
        start.clicked.connect(self.create_session)
        actions.addWidget(start)
        choose = QPushButton('Izberi model')
        choose.clicked.connect(self._show_model_picker)
        actions.addWidget(choose)
        resume = QPushButton('Odpri prejšnjo sejo')
        resume.clicked.connect(self.open_resume_picker)
        actions.addWidget(resume)
        actions.addStretch(1)
        text_column.addLayout(actions)
        layout.addLayout(text_column, 1)
        motif = PixelMotif()
        motif.setToolTip('MikroFIX: povezana orodja, modeli in delovni tokovi.')
        layout.addWidget(motif, 0, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
        return card

    def _show_model_picker(self):
        if self.model_combo.count():
            self.model_combo.showPopup()
            self.model_combo.setFocus()
        else:
            self._refresh_all()
            self.show_status('Čakam, da izvajalnik vrne seznam lokalnih modelov.')

    def open_preferences(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('Nastavitve Workstationa')
        dialog.setMinimumWidth(460)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        font_size = QSpinBox()
        font_size.setRange(10, 16)
        font_size.setSuffix(' pt')
        font_size.setValue(self.font_size_pt)
        font_size.setAccessibleName('Velikost pisave vmesnika')
        form.addRow('Velikost pisave', font_size)
        show_system = QCheckBox('Prikaži sistemski in kontekstni panel')
        show_system.setChecked(self.show_system_panel)
        form.addRow('Stranski panel', show_system)
        animations = QCheckBox('Kratki prehodi pri novih sporočilih in orodjih')
        animations.setObjectName('animationsEnabled')
        animations.setAccessibleName('Kratki prehodi v pogovoru')
        animations.setChecked(self.animations_enabled)
        form.addRow('Animacije', animations)
        layout.addLayout(form)
        note = QLabel('Nastavitve se shranijo lokalno za tega uporabnika.')
        note.setObjectName('muted')
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel |
                                   QDialogButtonBox.StandardButton.Save)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Prekliči')
        buttons.button(QDialogButtonBox.StandardButton.Save).setText('Shrani')
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.font_size_pt = font_size.value()
        self.show_system_panel = show_system.isChecked()
        self.animations_enabled = animations.isChecked()
        self.settings.setValue('appearance/font_size_pt', self.font_size_pt)
        self.settings.setValue('appearance/show_system_panel', self.show_system_panel)
        self.settings.setValue('appearance/animations_enabled', self.animations_enabled)
        self.settings.sync()
        apply_theme(QApplication.instance(), font_size_pt=self.font_size_pt, theme_id=self.theme_id)
        self._system_panel_override = None
        self._apply_system_panel_visibility()
        self._refresh_transcript_fonts()
        self.show_status('Nastavitve videza so shranjene.')

    def _change_theme(self, index: int):
        theme_id = self.theme_selector.itemData(index)
        if theme_id not in THEMES or theme_id == self.theme_id:
            return
        self.theme_id = theme_id
        self._theme_texture = theme_background(theme_id)
        self.centralWidget().set_theme(theme_id, self._theme_texture)
        self.transcript_content.set_theme(theme_id, self._theme_texture)
        apply_theme(QApplication.instance(), font_size_pt=self.font_size_pt, theme_id=theme_id)
        self._refresh_transcript_fonts()
        self.settings.setValue('appearance/theme', theme_id)
        self.settings.sync()

    def _refresh_transcript_fonts(self):
        for card in self.transcript_content.findChildren(MessageCard):
            card.refresh_font()
        for card in self.tool_history_content.findChildren(ToolCard):
            card.refresh_font()

    def _apply_system_panel_visibility(self):
        if not hasattr(self, 'system_panel_widget'):
            return
        narrow = self.width() < 1180
        if self._last_width_is_narrow is None or narrow != self._last_width_is_narrow:
            self._last_width_is_narrow = narrow
            self._system_panel_override = None
        visible = self._system_panel_override
        if visible is None:
            visible = self.show_system_panel and not narrow
        self.system_panel_widget.setVisible(visible)
        if hasattr(self, 'system_toggle_button'):
            self.system_toggle_button.blockSignals(True)
            self.system_toggle_button.setChecked(visible)
            self.system_toggle_button.blockSignals(False)

    def _toggle_system_panel(self, visible: bool):
        self._system_panel_override = bool(visible)
        self.show_system_panel = bool(visible)
        self.settings.setValue('appearance/show_system_panel', self.show_system_panel)
        self.settings.sync()
        self._apply_system_panel_visibility()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'header_title'):
            compact_header = self.width() < 1180
            self.header_model.setVisible(not compact_header)
        self._apply_system_panel_visibility()

    def _restore_window(self):
        geometry = self.settings.value('window/geometry')
        if geometry:
            self.restoreGeometry(geometry)
        state = self.settings.value('window/state')
        if state:
            self.restoreState(state)
        sizes = self.settings.value('window/splitter_sizes')
        if isinstance(sizes, (list, tuple)) and len(sizes) == 3:
            try:
                parsed = [int(size) for size in sizes]
            except (TypeError, ValueError):
                parsed = []
            if parsed and all(size >= 0 for size in parsed) and sum(parsed) > 0:
                self.workspace_splitter.setSizes(parsed)

    def _set_controls_enabled(self, enabled: bool):
        self.ready = enabled
        self.refresh_button.setEnabled(enabled)
        self.folder_button.setEnabled(enabled)
        self.new_session_button.setEnabled(enabled)
        self.send_button.setEnabled(enabled and bool(self.session_id)
                                    and (not self.busy or self.session_id in self.jobs))
        self.model_combo.setEnabled(enabled and not self.busy and not self.jobs)
        self.compaction_enabled.setEnabled(enabled and bool(self.session_id) and not self.busy)
        self.compaction_percent.setEnabled(enabled and bool(self.session_id) and not self.busy)
        self.compaction_apply.setEnabled(enabled and bool(self.session_id) and not self.busy)
        self.compact_now_button.setEnabled(enabled and bool(self.session_id) and not self.busy)
        self.context_button.setEnabled(enabled and bool(self.session_id) and not self.busy)
        self._update_history_button()

    def _set_busy(self, busy: bool, message: str | None = None):
        self.busy = busy
        self._set_controls_enabled(self.ready)
        self.model_combo.setEnabled(self.ready and not busy and not self.jobs)
        self.progress.setVisible(busy)
        self.stop_button.setVisible(busy)
        self.activity_label.setText(message or ('Opravilo poteka …' if busy else 'Pripravljen.'))

    def show_status(self, message: str, timeout: int = 5000):
        self.status_bar.showMessage(message, timeout)

    def _refresh_all(self):
        if not self.ready:
            return
        self.send_command('models.list')
        self.send_command('sessions.list')
        self.send_command('runtime.status')
        self.send_command('skills.list')

    def _refresh_status(self):
        if self.ready and not self.busy:
            self.send_command('runtime.status')

    def _model_changed(self, index: int):
        if self._changing_model_combo or index < 0 or not self.ready:
            return
        alias = self.model_combo.itemData(index)
        if not alias or alias == self.selected_model:
            return
        self.send_command('model.select', {'model': alias}, retryable=True,
                          description=f'Preveri in izberi model {alias}')

    def _update_models(self, rows: list[dict]):
        self.models = rows
        self._changing_model_combo = True
        current = self.selected_model
        self.model_combo.clear()
        selected_index = -1
        available_width = max(90, min(330, self.model_combo.width() - 38))
        for model in rows:
            alias = model.get('id', 'unknown')
            status = model.get('status', 'unknown')
            full_label = f'{alias}  ·  {self._status_name(status)}'
            shown = QFontMetrics(self.model_combo.font()).elidedText(
                full_label, Qt.TextElideMode.ElideMiddle, available_width)
            self.model_combo.addItem(shown, alias)
            self.model_combo.setItemData(self.model_combo.count() - 1, full_label,
                                         Qt.ItemDataRole.ToolTipRole)
            if alias == current:
                selected_index = self.model_combo.count() - 1
        if selected_index >= 0:
            self.model_combo.setCurrentIndex(selected_index)
        else:
            self.model_combo.setCurrentIndex(-1)
        self._changing_model_combo = False
        self._update_model_labels()

    @staticmethod
    def _status_name(status: str) -> str:
        return {'loaded': 'v pomnilniku', 'unloaded': 'na disku', 'sleeping': 'speči',
                'loading': 'nalaganje', 'unloading': 'odklapljanje'}.get(status, status or 'neznano')

    def _update_model_labels(self):
        if not self.selected_model:
            self.header_model.setText('Model ni izbran')
            self.header_model.setToolTip('')
            self.model_info.setText('Model: ni izbran')
            if not self.busy:
                self._set_pipeline_status('model', 'error', 'Ni izbran')
            return
        row = next((item for item in self.models if item.get('id') == self.selected_model), {})
        status = row.get('status', 'unknown')
        header_width = self.header_model.width() - 8
        if header_width < 60:
            header_width = 170
        self.header_model.setText(QFontMetrics(self.header_model.font()).elidedText(
            self.selected_model, Qt.TextElideMode.ElideMiddle, min(250, header_width)))
        self.header_model.setToolTip(self.selected_model)
        self.model_info.setText('Model\n' + self.selected_model)
        self.model_info.setToolTip(self.selected_model)
        if not self.busy:
            states = {
                'loaded': ('complete', 'Naložen'),
                'loading': ('waiting', 'Nalagam'),
                'unloading': ('waiting', 'Odklapljam'),
                'unloaded': ('idle', 'Na disku'),
                'sleeping': ('waiting', 'Speči'),
            }
            state, label = states.get(status, ('idle', 'Neznano'))
            self._set_pipeline_status('model', state, label)

    def _update_sessions(self, rows: list[dict]):
        self.sessions = rows
        self.session_list.clear()
        for item in rows:
            identifier = item.get('id', '')
            folder = Path(item.get('cwd', '')).name or item.get('cwd', '')
            name = str(item.get('name') or '').strip()
            display_name = name if name and name != 'nova-seja' else folder
            model = item.get('model') or 'brez modela'
            try:
                created = datetime.fromisoformat(item.get('created_at', '')).astimezone().strftime('%d.%m. %H:%M')
            except (ValueError, TypeError):
                created = ''
            width = max(80, self.session_list.viewport().width() - 24)
            metrics = QFontMetrics(self.session_list.font())
            short_folder = metrics.elidedText(display_name, Qt.TextElideMode.ElideMiddle, width)
            second_line = metrics.elidedText(f'{model}  ·  {created}',
                                             Qt.TextElideMode.ElideMiddle, width)
            label = f'{short_folder}\n{second_line}'
            entry = QListWidgetItem(label)
            entry.setData(Qt.ItemDataRole.UserRole, identifier)
            entry.setToolTip(f'Ime: {display_name}\nModel: {model}\nDelovna mapa: {item.get("cwd", "")}\n'
                             f'Ustvarjeno: {created}\nID: {identifier}')
            self.session_list.addItem(entry)
        self._paint_session_jobs()

    @staticmethod
    def _session_title_text(data: dict) -> str:
        identifier = str(data.get('id') or '')
        name = str(data.get('name') or '').strip()
        if name and name != 'nova-seja':
            return f'{name}  ·  {identifier[:8]}' if identifier else name
        folder = Path(str(data.get('cwd') or '')).name
        return f'Seja {identifier[:8]}' + (f'  ·  {folder}' if folder else '')

    @staticmethod
    def _job_label(state):
        return {'waiting_workspace': 'Čaka na delovno mapo', 'waiting_model': 'Čaka na model',
                'running': 'Opravilo poteka', 'completed': 'Zaključeno', 'cancelled': 'Ustavljeno',
                'error': 'Napaka'}.get(state, '')

    def _current_job_label(self):
        job = self.jobs.get(self.session_id)
        return self._job_label(job['state']) if job else None

    def _paint_session_jobs(self):
        for index in range(self.session_list.count()):
            item = self.session_list.item(index)
            identifier = item.data(Qt.ItemDataRole.UserRole)
            base_label = item.text().splitlines()[:2]
            job = self.jobs.get(identifier)
            status = job['state'] if job else self._job_results.get(identifier)
            if label := self._job_label(status):
                base_label.append(label)
            item.setText('\n'.join(base_label))

    def _resume_session_item(self, item: QListWidgetItem):
        identifier = item.data(Qt.ItemDataRole.UserRole)
        if identifier:
            self._resume_session(identifier)

    def _resume_session(self, identifier: str, cwd: str | None = None):
        if not self.ready or (self.busy and self.session_id not in self.jobs):
            return
        self._set_busy(True, 'Odpiram shranjeno sejo …')
        data = {'session_id': identifier}
        if cwd is not None:
            data['cwd'] = cwd
        self.send_command('session.resume', data, retryable=True, description='Odpri izbrano sejo')

    def _update_skills(self, rows: list[dict]):
        self.skills = rows
        self.skill_list.clear()
        for skill in rows:
            item = QListWidgetItem(skill.get('name', ''))
            item.setToolTip(skill.get('description', ''))
            self.skill_list.addItem(item)

    def _schedule_skill_search(self, _text: str):
        self._skill_search_timer.start()

    def _request_skill_search(self):
        query = self.skill_search.text().strip()
        if len(query) < 2:
            self._skills_search_request_id = self.send_command('skills.list')
            return
        self._skills_search_request_id = self.send_command('skills.search', {'query': query})

    def _record_skill_event(self, event, data):
        call_id = data.get('call_id')
        if not isinstance(call_id, str):
            return
        calls = self._session_skill_calls
        if data.get('name') != 'skills' and call_id not in calls:
            return
        target = calls.get(call_id) or skill_target(data.get('arguments'))
        status = {'tool.requested': 'requested', 'tool.started': 'running',
                  'tool.rejected': (data.get('result') or {}).get('status', 'invalid'), 'tool.unknown': 'unknown'}.get(
                      event, data.get('status', 'unknown'))
        calls.pop(call_id, None)
        calls[call_id] = dict(target, status=status)
        if len(calls) > MAX_SKILL_CALLS:
            calls.pop(next(iter(calls)))
        self._render_session_skills()

    def _render_session_skills(self):
        labels = {'requested': 'Zahtevana', 'running': 'Nalaganje',
                  'ok': 'Naložena po klicu', 'unknown': 'Izid ni potrjen',
                  'not_started': 'Klic ni bil izveden'}
        view = self.session_skill_list
        view.clear()
        heading = QListWidgetItem('Naloženo po klicu')
        heading.setFlags(Qt.ItemFlag.NoItemFlags)
        view.addItem(heading)
        for call_id, row in reversed(self._session_skill_calls.items()):
            path = row['path']
            title = row['name'] + (f' / {path}' if path and path != 'SKILL.md' else '')
            label = labels.get(row['status'], 'Nalaganje ni uspelo')
            item = QListWidgetItem(f'{title} · {label}')
            item.setData(Qt.ItemDataRole.UserRole, call_id)
            item.setToolTip(f'{title} · {label}')
            view.addItem(item)
        if not self._session_skill_calls:
            view.addItem('Model še ni poklical veščine v tej seji.')
        view.scrollToTop()

    def _open_skill_call(self, item):
        if call_id := item.data(Qt.ItemDataRole.UserRole):
            self._jump_to_tool(call_id)

    def _insert_quick_command(self, item: QListWidgetItem):
        self.input.setPlainText(item.text())
        self.input.setFocus()
        cursor = self.input.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.input.setTextCursor(cursor)

    def choose_workspace(self):
        folder = QFileDialog.getExistingDirectory(self, 'Izberi delovno mapo', str(self.selected_cwd))
        if folder:
            self.selected_cwd = Path(folder).resolve()
            self.cwd_label.setText(str(self.selected_cwd))
            self.cwd_label.setToolTip(str(self.selected_cwd))
            self.settings.setValue('workspace/last_cwd', str(self.selected_cwd))
            self.settings.sync()
            if self.session_cwd and self.session_cwd != self.selected_cwd:
                self.show_status('Spremenjena mapa bo uporabljena ob naslednji novi seji.')
            else:
                self.show_status('Delovna mapa je izbrana.')

    def create_session(self):
        if not self.ready:
            return
        if any(action['command'] == 'session.new'
                                            for action in self._retry_actions.values()):
            self.show_status('Odpiranje seje še poteka.')
            return
        if self.busy and self.session_id not in self.jobs:
            dialog = QMessageBox(self)
            dialog.setIcon(QMessageBox.Icon.Question)
            dialog.setWindowTitle('Nova seja')
            dialog.setText('Trenutno opravilo še poteka. Kako želiš nadaljevati?')
            wait_button = dialog.addButton('Počakaj na zaključek', QMessageBox.ButtonRole.ActionRole)
            stop_button = dialog.addButton('Prekini in ustvari novo sejo', QMessageBox.ButtonRole.ActionRole)
            dialog.addButton('Nazaj', QMessageBox.ButtonRole.RejectRole)
            dialog.setDefaultButton(wait_button)
            dialog.exec()
            if dialog.clickedButton() is stop_button:
                if self.busy:
                    self._new_session_after_cancel = True
                    self.cancel_operation()
                    self.show_status('Prekinjam opravilo; nova seja se bo odprla, ko izvajalnik potrdi zaključek.')
                else:
                    QTimer.singleShot(0, self.create_session)
                    self.show_status('Opravilo se je že zaključilo; pripravljam novo sejo.')
            elif dialog.clickedButton() is wait_button:
                self.show_status('Počakaj na zaključek trenutnega opravila, nato ustvari novo sejo.')
            return
        self._set_busy(True, 'Pripravljam novo sejo …')
        self.send_command('session.new', {'model': self.selected_model, 'cwd': str(self.selected_cwd)},
                          retryable=True, description='Ustvari novo sejo')

    def _handle_session_control(self, text: str) -> bool:
        if not self.session_id:
            return False
        phrase = ' '.join(text.casefold().strip().rstrip('.!?').replace(',', ' ').split())
        phrase = phrase.removeprefix('prosim ').removesuffix(' prosim')
        if self.session_cwd == Path('/mnt/ollama-models/Android-GAME') and re.fullmatch(
            r'(?:začni|zacni|zaženi|zazeni) (?:[sz] )?(?:izvajanjem )?p00'
            r'(?: (?:me )?(?:obvesti|sporoči|sporoci) ko (?:je|bo) t0 izpolnjen'
            r'(?: in (?:počakaj|pocakaj) na mojo odobritev za p01)?)?', phrase
        ):
            self._run_development_command('start')
            return True
        stop = re.fullmatch(r'(?:ustavi|prekini)(?: (?:delo|opravilo|izvajanje))?', phrase)
        progress = re.fullmatch(
            r'(?:kako napreduje(?: (?:razvoj|delo|opravilo))?|'
            r'kaj se trenutno dogaja|stanje opravila)', phrase)
        resume = phrase in ('nadaljuj', 'nadaljuj delo', 'nadaljuj kjer si ostal', 'nadaljuj kjer si ostala')
        if not (stop or progress or resume):
            return False

        job = self.jobs.get(self.session_id)
        if stop:
            if job or self.busy:
                self.send_command('turn.cancel', {'clear_queue': True})
                self.show_status('Prekinjam opravilo in odstranjujem čakajoče pozive …')
            else:
                self.show_status('V tej seji trenutno ni opravila za ustavitev.')
        elif progress:
            if job or self.busy:
                summary = self.activity_label.text() or 'Opravilo poteka.'
                if job and job['state'] != 'running':
                    summary = self._job_label(job['state'])
                if job and job.get('queue'):
                    summary += f"\nČakajoči pozivi: {len(job['queue'])}."
            else:
                summary = 'V tej seji trenutno ne poteka opravilo.'
            self._add_message('user', text)
            self._add_message('assistant', summary)
        elif job or self.busy:
            self.show_status('Opravilo v tej seji že poteka.')
        else:
            self._send_turn(
                'Nadaljuj zadnje nedokončano uporabnikovo opravilo iz te seje. '
                'Najprej preveri dejansko stanje in rezultate prejšnjih klicev. '
                'Ne ponavljaj izvedenih posegov. Če ne moreš ugotoviti, kaj je ostalo, '
                'jasno opiši blokado.'
            )
        return True

    def submit_input(self):
        try:
            raw = self.input.toPlainText()
            if not raw.strip():
                self.show_status('Vpiši nalogo ali ukaz, ki ga želiš poslati.')
                self.input.setFocus()
                return
            if self._handle_session_control(raw):
                self.input.clear()
                return
            conversational = (raw.startswith(('//', '$$')) or
                              (not raw.startswith(('/', '$ ')) and raw.strip() != '$'))
            goal_control = raw.strip().casefold() in ('/goal', '/goal status', '/goal pause')
            if self.busy and not goal_control and (self.session_id not in self.jobs or not conversational):
                self.activity_label.setText('Prejšnje opravilo še poteka. Počakaj ali ga ustavi.')
                self.show_status('Prejšnje opravilo še poteka. Počakaj na zaključek ali ga ustavi.')
                return
            if raw.startswith('//'):
                self._send_turn(raw[1:])
            elif raw.startswith('$$'):
                self._send_turn(raw[1:])
            elif raw.startswith('/'):
                self.input.clear()
                self._run_slash_command(raw)
            elif raw.startswith('$ '):
                self.input.clear()
                self._request_shell(raw[2:])
            elif raw.strip() == '$':
                self.input.clear()
                self.show_status('Neposredni ukaz zapiši kot $ ukaz.')
            else:
                self._send_turn(raw)
        except Exception as error:
            try:
                log_failure(Path.home() / '.mf-cli', error, session=self.session_id,
                            stage='gui_submit', model=self.selected_model)
            except Exception:
                pass
            self._set_pipeline_status('request', 'error', 'Napaka pri oddaji')
            self._set_pipeline_status('runner', 'error', 'Preveri izvajalnik')
            self._set_pipeline_status('activity', 'error', 'Oddaja ni uspela')
            self._set_busy(False, 'Pri oddaji je prišlo do napake; besedilo ostaja v vnosu.')
            self.show_status(f'Zahteve ni bilo mogoče oddati ({type(error).__name__}).', 0)

    def _send_turn(self, text: str):
        if not self.session_id:
            self._set_pipeline_status('request', 'error', 'Ni odprte seje')
            self._set_pipeline_status('activity', 'error', 'Odpri sejo')
            QMessageBox.information(self, 'Seja ni odprta', 'Najprej začni novo sejo ali dvoklikni obstoječo.')
            return
        if self.session_id in self.jobs:
            request_id = self.send_command('turn.send', {'text': text}, retryable=True,
                                           description='Dodaj opravilo v čakalno vrsto')
            if request_id:
                self._pending_turn_inputs[request_id] = (self.session_id, self.input.toPlainText())
            return
        card = self._add_message('user', text)
        self._context_request = None
        self._active_turn_user_card = card
        self.pipeline_stage = 'runner'
        self._set_pipeline_status('request', 'waiting', 'Pošiljam')
        self._set_pipeline_status('runner', 'waiting', 'Čakam na sprejem')
        self._set_pipeline_status('answer', 'idle', 'Čaka na model')
        self._set_pipeline_status('activity', 'waiting', 'Pošiljam zahtevo')
        self._set_pipeline_status('tools', 'idle', 'Čaka na klic')
        self._set_busy(True, 'Izvajalnik pripravlja kontekst …')
        request_id = self.send_command('turn.send', {'text': text}, retryable=True,
                                       description='Pošlji nalogo modelu')
        if request_id:
            self._unsent_bubbles[request_id] = card
            self._pending_turn_inputs[request_id] = (self.session_id, self.input.toPlainText())
        else:
            self._set_pipeline_status('request', 'error', 'Ni poslano')
            self._set_pipeline_status('runner', 'error', 'Ni dosegljiv')

    def _save_development_state(self, state):
        path = Path.home() / '.mf-cli' / 'beyond-window-development.json'
        file = QSaveFile(str(path))
        data = json.dumps(state, ensure_ascii=False).encode()
        if not file.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(file.errorString())
        if file.write(data) != len(data) or not file.commit():
            raise OSError(file.errorString())

    def _run_development_command(self, action):
        project = Path('/mnt/ollama-models/Android-GAME')
        if not self.session_id or self.session_cwd != project:
            self.show_status(f'Odpri namensko sejo v {project}.')
            return
        path = Path.home() / '.mf-cli' / 'beyond-window-development.json'
        saved = json.loads(path.read_text()) if path.exists() else {}
        if saved and saved['session'] != self.session_id:
            self.show_status(f"Orkestrator je vezan na sejo {saved['session']}. Odpri jo z /resume.")
            return
        if action == 'stop':
            process = getattr(self, '_development_process', None)
            if process is not None:
                self._save_development_state({**saved, 'status': 'Ustavljeno'})
                process.kill()
            else:
                self.show_status('Razvojni izvajalnik trenutno ne dela.')
            return
        if action == 'status':
            status = saved.get('status', 'Seja še ni povezana')
            if status == 'V teku' and getattr(self, '_development_process', None) is None:
                status = 'Prekinjeno. /development resume ponovi nedokončani bralni popis.'
            TextDialog('Beyond the Window · Razvoj',
                       f"{status}\n\n{saved.get('report', '')}", self).exec()
            return
        if action not in ('start', 'resume'):
            self.show_status('Uporabi /development start, stop, resume ali status.')
            return
        if action == 'resume' and saved.get('status', '').startswith('P00 · Pregled končan'):
            self._run_development_command('status')
            return
        if action == 'resume' and not saved:
            self.show_status('Poveži sejo z /development start.')
            return
        if getattr(self, '_p00_process', None) is not None:
            self.show_status('Pregled P00 že poteka.')
            return
        self._check_beyond_window_p00(inventory=True, development={
            **saved, 'session': self.session_id, 'phase': 'P00',
            'task': 'toolchain-inventory', 'status': 'V teku',
        })

    def _check_beyond_window_p00(self, *, inventory=False, development=None):
        project = Path('/mnt/ollama-models/Android-GAME')
        if (self.session_cwd or self.selected_cwd).resolve() != project:
            self.show_status(f'Za pregled P00 odpri delovno mapo {project}.')
            return
        if getattr(self, '_p00_process', None) is not None:
            self.show_status('Pregled P00 že poteka.')
            return
        entry = Path('/mnt/ollama-models/btw-orchestrator.sDZUiV/project_queue.py')
        if not entry.is_file():
            self.show_status(f'Orkestrator ni dosegljiv: {entry}', 0)
            return
        if development is not None:
            self._save_development_state(development)
        process = QProcess(self)
        self._p00_process = process
        if development is not None:
            self._development_process = process
        timeout = QTimer(process)
        timeout.setSingleShot(True)
        timeout.timeout.connect(process.kill)

        def finish(error=None):
            if self._p00_process is not process:
                return
            timeout.stop()
            self._p00_process = None
            stdout = bytes(process.readAllStandardOutput()).decode(errors='replace')
            stderr = bytes(process.readAllStandardError()).decode(errors='replace')
            status = process.exitCode()
            if error or process.exitStatus() != QProcess.ExitStatus.NormalExit or status:
                report = f'Pregled ni uspel (izhodna koda {status}).\n{error or stderr}'
            else:
                try:
                    result = json.loads(stdout)
                    phase = result['tasks'][0]
                    blockers = '\n'.join(f'• {item}' for item in result['blockers'])
                    if inventory:
                        command_results = '\n\n'.join(
                            f"{label} · izhodna koda {item['exit_code'] if item['exit_code'] is not None else 'ni zagnan'}\n"
                            f"{' '.join(item['command'])}\n{item['stdout']}{item['stderr']}"
                            for label, item in result['inventory'].items()
                        )
                        labels = {'BLOCKED': 'Blokirano', 'DETECTED': 'Zaznano',
                                  'PENDING_EVIDENCE': 'Čaka na dokaz', 'NOT_RUN': 'Ni izvedeno'}
                        gates = '\n'.join(f"{name} · {labels.get(value, value)}"
                                          for name, value in result['t0_checks'].items())
                        blockers += '\n\nMerila T0\n' + gates + '\n\n' + command_results
                    report = (f"Delovna mapa {result['project']}\n"
                              f"Naslednji kandidat {result['next_candidate']}\n"
                              f"Faz v vrsti {len(result['tasks'])}\n"
                              f"P00 še ni sprejet. Produkcijski zagon ni pripravljen.\n\n"
                              f"{blockers}\n\n"
                              f"Obseg P00\n{phase['scope'] if 'scope' in phase else phase['implement']}\n\n"
                              f"Sprejemna merila\n{phase['acceptance']}\n\n"
                              f"Izhodna koda orkestratorja {status}")
                except (ValueError, KeyError, IndexError, TypeError):
                    report = 'Orkestrator ni vrnil veljavnega poročila P00.'
            process.deleteLater()
            if development is not None:
                self._development_process = None
                path = Path.home() / '.mf-cli' / 'beyond-window-development.json'
                current = json.loads(path.read_text())
                if current['status'] == 'Ustavljeno':
                    self.show_status('Razvojni popis je ustavljen.')
                    return
                self._save_development_state({
                    **development,
                    'status': 'P00 · Pregled končan, faza še ni sprejeta' if not error and
                              process.exitStatus() == QProcess.ExitStatus.NormalExit and not status
                              else 'Prekinjeno ali neuspešno',
                    'report': report,
                })
                if self.session_id != development['session'] or self.closing:
                    return
            TextDialog('Beyond the Window · Pregled P00', report, self).exec()

        process.finished.connect(lambda _code, _status: finish())
        process.errorOccurred.connect(
            lambda error: finish(process.errorString())
            if error == QProcess.ProcessError.FailedToStart else None)
        process.setWorkingDirectory(str(project))
        timeout.start(30000)
        mode = '--p00-inventory' if inventory else '--dry-run'
        process.start('/usr/bin/python3', [str(entry), '--project', str(project), mode])
        self.show_status('Izvajam popis P00 …' if inventory else 'Preverjam P00 v načinu suhega teka …')

    def _run_slash_command(self, text: str):
        command, _, argument = text.strip().partition(' ')
        argument = argument.strip()
        if command == '/help':
            TextDialog('Pomoč za Workstation', self._help_text(), self).exec()
        elif command == '/commands':
            self.open_command_palette()
        elif command == '/model':
            if argument:
                self._select_alias(argument)
            else:
                self.model_combo.setFocus()
                self.model_combo.showPopup()
        elif command == '/skills':
            self.send_command('skills.list')
        elif command == '/development':
            self._run_development_command(argument or 'status')
        elif command == '/p00':
            if argument not in ('', 'run'):
                self.show_status('Uporabi /p00 ali /p00 run.')
            else:
                self._check_beyond_window_p00(inventory=argument == 'run')
        elif command == '/context':
            self.refresh_context()
        elif command == '/goal':
            if not self.session_id:
                self.show_status('Najprej odpri sejo.')
                return
            action = argument.casefold()
            self.send_command('session.goal', {
                'session_id': self.session_id,
                'action': action if action in ('done', 'clear', 'status', 'pause', 'resume') else ('set' if argument else 'status'),
                'text': argument,
            })
        elif command == '/plan':
            if not self.session_id:
                self.show_status('Najprej odpri sejo za Plan mode.')
            elif argument.casefold() not in ('', 'on', 'off', 'status'):
                self.show_status('Uporabi /plan, /plan on, /plan off ali /plan status.')
            else:
                self.send_command('plan.mode', {'action': argument.casefold() or 'toggle'})
        elif command == '/compact':
            if not argument:
                self.send_command('compaction.get')
            elif argument.casefold() in ('now', 'zdaj'):
                self.run_manual_compaction()
            elif argument in ('on', 'off'):
                self._set_busy(True, 'Shranjujem nastavitev strnjevanja …')
                self.send_command('compaction.set', {'enabled': argument == 'on'})
            else:
                try:
                    percent = float(argument.replace(',', '.').rstrip('%'))
                except ValueError:
                    self.show_status('Uporaba: /compact ali /compact 70% oziroma /compact on|off')
                    return
                self._set_busy(True, 'Shranjujem prag strnjevanja …')
                self.send_command('compaction.set', {'percent': percent, 'enabled': True})
        elif command == '/new':
            self.create_session()
        elif command == '/resume':
            if argument:
                self._resume_session(argument)
            else:
                self.open_resume_picker()
        elif command == '/rename':
            if not self.session_id:
                self.show_status('Najprej odpri sejo, ki jo želiš preimenovati.')
                return
            if not argument:
                default_name = '' if self.session_name == 'nova-seja' else self.session_name
                argument, accepted = QInputDialog.getText(
                    self, 'Preimenuj sejo', 'Ime seje:', QLineEdit.EchoMode.Normal, default_name)
                if not accepted:
                    return
                argument = argument.strip()
            if not argument:
                self.show_status('Ime seje ni bilo spremenjeno.')
                return
            self._set_busy(True, 'Shranjujem novo ime seje …')
            if not self.send_command('session.rename', {'name': argument}):
                self._set_busy(False, 'Ukaza ni bilo mogoče poslati izvajalniku.')
        elif command == '/clear':
            if argument:
                self.show_status('Uporabi /clear brez dodatnih argumentov.')
            else:
                self._confirm_clear_session()
        elif command == '/prompt':
            self.open_prompt_editor()
        elif command == '/status':
            self.send_command('runtime.status')
        elif command in ('/exit', '/quit'):
            self.close()
        else:
            matches = difflib.get_close_matches(command, [name for name, _ in GUI_COMMANDS], n=2, cutoff=0.45)
            suggestion = (' Morda: ' + ', '.join(matches) + '.') if matches else ''
            self.show_status('Neznan ukaz. Uporabi /help ali Ctrl+K za seznam ukazov.' + suggestion)

    def _confirm_clear_session(self):
        session_id = self.session_id
        if not session_id:
            self.show_status('Najprej odpri sejo, ki jo želiš izprazniti.')
            return
        if self.plan_mode:
            self.show_status('Pred brisanjem izključi Plan mode z /plan off.')
            return
        if self.busy or self.jobs:
            self.show_status('Počakaj, da se aktivna in čakajoča opravila zaključijo.')
            return
        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setWindowTitle('Izprazni sejo')
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(f'Trajno izbrišem pogovor in dnevnik seje »{self.session_name}« ({session_id[:8]})?')
        dialog.setInformativeText(
            f'Izbrisana bosta tudi Omni Memory za projekt v mapi {self.session_cwd} '
            'in skupni predpomnilnik Token Optimizerja v Workstationu.')
        clear_button = dialog.addButton('Trajno izbriši', QMessageBox.ButtonRole.DestructiveRole)
        cancel_button = dialog.addButton('Prekliči', QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel_button)
        dialog.setEscapeButton(cancel_button)
        dialog.exec()
        if dialog.clickedButton() is not clear_button:
            return
        if session_id != self.session_id or self.busy or self.jobs:
            self.show_status('Stanje seje se je spremenilo. Za nov poskus uporabi /clear.')
            return
        self._set_busy(True, 'Praznim sejo in pomnilnika …')
        if not self.send_command('session.clear', {'session_id': session_id, 'confirmed': True}):
            self._set_busy(False, 'Ukaza ni bilo mogoče poslati izvajalniku.')

    def _select_alias(self, alias: str):
        index = self.model_combo.findData(alias)
        if index < 0:
            self.show_status(f'Model {alias} ni na seznamu routerja.')
            return
        self._changing_model_combo = True
        self.model_combo.setCurrentIndex(index)
        self._changing_model_combo = False
        if alias != self.selected_model:
            self._set_busy(True, f'Preverjam strukturirane klice modela {alias} …')
            self.send_command('model.select', {'model': alias}, retryable=True,
                              description=f'Izberi model {alias}')

    def open_prompt_editor(self):
        if self.busy:
            self.show_status('Počakaj na zaključek trenutnega opravila pred urejanjem sistemskega prompta.')
            return
        self.show_status('Nalagam sistemski prompt …')
        self.send_command('prompt.get')

    def _edit_system_prompt(self, data: dict):
        current = data.get('system_prompt')
        digest = data.get('config_digest')
        if not isinstance(current, str) or not isinstance(digest, str):
            self.show_status('Izvajalnik ni vrnil sistemskega prompta in oznake nastavitev.')
            return
        draft = self._prompt_draft_after_error
        notice = self._prompt_draft_notice
        self._prompt_draft_after_error = None
        self._prompt_draft_notice = ''
        dialog = SystemPromptDialog(draft if draft is not None else current,
                                    notice=notice, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        edited = dialog.prompt_text
        if edited == current:
            self.show_status('Sistemski prompt ni bil spremenjen.')
            return
        request_id = self.send_command('prompt.set', {
            'system_prompt': edited,
            'expected_digest': digest,
        })
        if request_id:
            self._pending_prompt_saves[request_id] = edited
        else:
            self._prompt_draft_after_error = edited
            self._prompt_draft_notice = 'Shranjevanje ni bilo poslano; osnutek je ohranjen.'

    def send_command(self, command: str, data: dict | None = None, *, retryable: bool = False,
                     description: str = '') -> str | None:
        request_id = self.client.send(command, data)
        if request_id and retryable:
            self._retry_actions[request_id] = {'command': command, 'data': data or {},
                                               'description': description}
        return request_id

    def handle_event(self, envelope: dict):
        event = envelope.get('event')
        data = envelope.get('data') or {}
        request_id = envelope.get('request_id')
        session_id = envelope.get('session_id')
        if event == 'admin.request':
            self._show_admin_approval(data, session_id)
            return
        if event == 'admin.closed':
            self._close_admin_approval(data.get('approval_id'))
            return
        if event == 'jobs.status':
            self.jobs = {job['session_id']: job for job in data.get('jobs', [])}
            self._paint_session_jobs()
            self.model_combo.setEnabled(self.ready and not self.busy and not self.jobs)
            job = self.jobs.get(self.session_id)
            self._update_turn_queue()
            if job and job['state'] != 'running':
                self._set_busy(True, self._job_label(job['state']))
            else:
                self._set_controls_enabled(self.ready)
            return
        if event == 'turn.queue.cleared':
            for identifier in data.get('ids', []):
                self._job_events.pop(identifier, None)
            self.show_status('Čakajoča opravila so odstranjena.')
            return
        if request_id and event == 'command.accepted' and data.get('job_id'):
            self._job_events.setdefault(request_id, [])
        if not self._replaying_job and request_id in self._job_events:
            if event == 'operation.completed' and data.get('operation') == 'turn':
                self._job_events.pop(request_id, None)
                self._unsent_bubbles.pop(request_id, None)
                if session_id:
                    self._job_results[session_id] = data.get('status')
                    self._paint_session_jobs()
            elif (str(event).startswith(('turn.', 'model.', 'tool.', 'context.')) or
                  event in ('text.delta', 'session.compacted')) and event != 'tool.output':
                events = self._job_events[request_id]
                if event == 'text.delta' and events and events[-1]['event'] == event:
                    events[-1]['data']['text'] += data.get('text', '')
                else:
                    events.append({**envelope, 'data': dict(data)})
        if event in ('context.ready', 'context.unknown') and request_id and not self._replaying_job:
            if request_id != self._context_request and request_id not in self._job_events:
                # Compatibility for manually invoked compaction.
                if not self.busy or not data.get('manual'):
                    return
        if (session_id and self.session_id and session_id != self.session_id and
                (str(event).startswith(('turn.', 'context.', 'tool.')) or event in
                 ('text.delta', 'model.progress', 'model.started', 'model.completed', 'model.waiting', 'model.nudge',
                  'model.available', 'operation.waiting', 'session.changed', 'session.compacted',
                  'session.recovered') or (event == 'operation.completed' and data.get('operation') == 'turn'))):
            return
        if (self.session_id and envelope.get('session_id') not in (None, self.session_id)
                and (event in ('text.delta', 'model.progress') or str(event).startswith('tool.'))):
            return
        if (request_id in self._stale_history_requests
                and event in ('session.history', 'command.error')):
            self._stale_history_requests.discard(request_id)
            return
        if (event in {'tool.requested', 'tool.started', 'tool.completed', 'tool.rejected', 'tool.unknown'}
                and envelope.get('session_id') in (None, self.session_id)):
            self._record_skill_event(event, data)
        if event == 'runtime.ready':
            self._handle_ready(data)
        elif event in ('models.list', 'runtime.status'):
            if event == 'runtime.status' and request_id:
                self._retry_actions.pop(request_id, None)
            rows = data.get('models')
            if event == 'runtime.status' and 'selected_model' in data and self.selected_model != data['selected_model']:
                self.selected_model = data['selected_model']
                self._context_request = None
                if self.session_id:
                    self.refresh_context()
            if isinstance(rows, list):
                self._update_models(rows)
            if event == 'runtime.status':
                self._set_router_status(data)
                self.retry_router_button.setEnabled(True)
        elif event == 'plan.mode' and session_id in (None, self.session_id):
            previous = self.plan_mode
            self._show_plan_mode(data)
            self.show_status(data.get('message', PLAN_NOTICE))
            if previous != self.plan_mode and self.selected_model:
                self.refresh_context()
        elif event == 'session.goal' and session_id == self.session_id:
            goal = data.get('goal')
            self._show_goal(goal)
            if data.get('changed'):
                self._context_request = None
                if self.selected_model:
                    self.refresh_context()
            else:
                content = goal['text'] if goal else 'Seja še nima cilja.'
                if goal and goal.get('reason'):
                    content += '\n\n' + goal['reason']
                TextDialog(self._goal_label(goal) if goal else 'Cilj seje', content, self).exec()
        elif event == 'sessions.list':
            self._update_sessions(data.get('sessions', []))
        elif event == 'skills.list':
            self._update_skills(data.get('skills', []))
        elif event == 'skills.search':
            if request_id and request_id != self._skills_search_request_id:
                return
            self._update_skills(data.get('skills', []))
        elif event == 'session.opened':
            if request_id:
                self._retry_actions.pop(request_id, None)
            self._resume_after_runtime_id = None
            self._open_session_view(data)
        elif event == 'session.cleared':
            view = data['session']
            if view.get('id') == self.session_id:
                self.voice.cancel()
                self._session_drafts.pop(self.session_id, None)
                self.input.clear()
                self._open_session_view(view)
                warning = data.get('warning')
                self.show_status(warning or 'Seja, pomnilnik projekta in predpomnilnik so izpraznjeni.',
                                 0 if warning else 5000)
        elif event == 'session.recovered':
            self._open_session_view(data)
            self.show_status('Seja je bila obnovljena. Nedokončan klic je označen in ni bil ponovljen.')
        elif event == 'session.history':
            self._handle_older_history(request_id, data)
        elif event == 'session.changed':
            self._update_sessions_request()
            previous_name = self.session_name
            self.session_name = str(data.get('name') or 'nova-seja')
            self.session_title.setText(self._session_title_text(data))
            self.session_title.setToolTip(f'ID seje: {data.get("id", "")}')
            if self.session_name != previous_name and self.session_name != 'nova-seja':
                self.show_status(f'Ime seje je posodobljeno: {self.session_name}')
        elif event == 'session.compacted':
            before = data.get('before_tokens', '?')
            after = data.get('after_tokens', '?')
            summary = data.get('summary', '')
            source = 'Ročno' if data.get('manual') else 'Samodejno'
            self._add_message('summary', f'{source} strnjeno: {before} → {after} tokenov.\n\n{summary}')
        elif event == 'turn.started':
            if isinstance(text := data.get('text'), str):
                if not self._active_turn_user_card:
                    self._active_turn_user_card = self._add_message('user', text)
            self.pipeline_stage = 'model'
            self._set_pipeline_status('model', 'active', 'Zahteva pripravljena')
            self._set_pipeline_status('answer', 'waiting', 'Čaka na izhod')
            self._clear_model_step()
            self._set_activity_state('● Naloga poteka', 'active')
        elif event == 'model.selected':
            if request_id:
                self._retry_actions.pop(request_id, None)
            self.selected_model = data.get('model')
            self._update_models(data.get('models', self.models))
            self._set_router_status({'connected': True, 'models': data.get('models', self.models)})
            self._set_controls_enabled(self.ready)
        elif event == 'web.status':
            status = data.get('status', 'unavailable')
            if status == 'ready':
                self._set_pipeline_status('web', 'complete', 'Pripravljena')
                self.web_status.setToolTip('')
                self.show_status('Lokalni spletni orodji sta pripravljeni.')
            elif status == 'connecting':
                self._set_pipeline_status('web', 'waiting', 'Povezujem')
                self.web_status.setToolTip('')
            else:
                self._set_pipeline_status('web', 'error', 'Niso na voljo')
                self.web_status.setToolTip(data.get('error', ''))
                self.show_status('Spletno iskanje trenutno ni na voljo; lokalna orodja ostanejo vključena.')
        elif event == 'model.waiting':
            self.pipeline_stage = 'model'
            self._set_pipeline_status('model', 'waiting', 'Čakam na model')
            self._set_pipeline_status('activity', 'waiting', 'Čakam na model')
        elif event == 'model.available':
            self.pipeline_stage = 'model'
            self._set_pipeline_status('model', 'active', 'Pripravljam kontekst')
            self._set_pipeline_status('activity', 'active', 'Pripravljam kontekst')
        elif event == 'context.checking':
            self.pipeline_stage = 'model'
            self._set_pipeline_status('model', 'active', 'Preverjam kontekst')
            self._set_activity_state('● Preverjanje konteksta', 'active')
        elif event == 'context.ready':
            self._set_pipeline_status('model', 'active', 'Kontekst pripravljen')
            self._set_pipeline_status('activity', 'active', 'Kontekst pripravljen')
            self._show_context(data)
        elif event == 'context.unknown':
            self.pipeline_stage = 'model'
            self._set_pipeline_status('model', 'error', 'Kontekst ni preverjen')
            self._set_pipeline_status('answer', 'error', 'Ni odgovora')
            self._set_context_unknown(data.get('error', 'Števca konteksta ni mogoče preveriti.'))
            self._set_activity_state('● Kontekst ni preverjen', 'error')
            self.show_status('Štetje konteksta ni uspelo. Generiranje je ustavljeno.')
        elif event in ('compaction.ready', 'compaction.updated'):
            self._show_compaction(data)
            if event == 'compaction.updated' and request_id:
                self._set_busy(False)
        elif event == 'compaction.started':
            self.activity_label.setText('Strnujem starejši potek; zadnje navodilo ostane nespremenjeno …')
            self._set_activity_state('● Strnjevanje', 'active')
        elif event == 'compaction.completed':
            self._set_activity_state('● Pripravljen', 'idle')
            if data.get('compacted'):
                self.show_status('Pogovor je varno strnjen; celotna zgodovina seje ostaja shranjena.')
            else:
                self.show_status('Ni dovolj starejšega pogovora za varno strnjevanje.')
        elif event == 'prompt.ready':
            self._edit_system_prompt(data)
        elif event == 'prompt.updated':
            if request_id:
                self._pending_prompt_saves.pop(request_id, None)
            self._prompt_draft_after_error = None
            self._prompt_draft_notice = ''
            self.show_status('Sistemski prompt je shranjen; velja za naslednje zahteve modelu.')
        elif event == 'diagnostics.ready':
            if request_id:
                self._retry_actions.pop(request_id, None)
            events = data.get('events', [])
            content = ('Diagnostični pregled vsebuje samo metapodatke; besedila pozivov in izhodov orodij niso vključena.\n\n'
                       + (json.dumps(events, ensure_ascii=False, indent=2) if events else
                          'Ni zabeleženih diagnostičnih dogodkov.'))
            TextDialog('Diagnostika Workstationa', content, self).exec()
        elif event == 'command.error':
            if request_id and request_id == self._history_request_id:
                self._history_request_id = None
                self._update_history_button()
                self.show_status(f'Starejših sporočil ni bilo mogoče naložiti: {data.get("message", "napaka")}', 0)
                return
            action = self._retry_actions.get(request_id) if request_id else None
            if request_id:
                self._pending_turn_inputs.pop(request_id, None)
            if action and action.get('command') == 'turn.send':
                self.pipeline_stage = 'runner'
                self._set_pipeline_status('request', 'error', 'Zahteva zavrnjena')
                self._set_pipeline_status('runner', 'error', 'Ni sprejel')
                self._set_pipeline_status('answer', 'error', 'Ni odgovora')
                self._set_pipeline_status('activity', 'error', 'Zahteva zavrnjena')
            draft = self._pending_prompt_saves.pop(request_id, None) if request_id else None
            if draft is not None:
                self._prompt_draft_after_error = draft
                if data.get('code') == 'stale_system_prompt':
                    self._prompt_draft_notice = (
                        'Nastavitve so se med urejanjem spremenile. Osnutek je ohranjen; '
                        'preglej trenutno različico in ga ponovno shrani, če želiš uveljaviti osnutek.')
                    title = 'Nastavitve so se spremenile'
                else:
                    self._prompt_draft_notice = 'Shranjevanje ni uspelo. Osnutek je ohranjen za ponovni poskus.'
                    title = 'Sistemskega prompta ni bilo mogoče shraniti'
                QMessageBox.warning(self, title, data.get('message', 'Shranjevanje ni uspelo.'))
                self.send_command('prompt.get')
            self._handle_command_error(request_id, data)
        elif event == 'command.accepted':
            action = self._retry_actions.get(request_id)
            if action and action.get('command') == 'turn.send':
                pending_input = self._pending_turn_inputs.pop(request_id, None)
                if pending_input == (self.session_id, self.input.toPlainText()):
                    self.input.clear()
                if data.get('queued'):
                    self._retry_actions.pop(request_id, None)
                    return
                self.pipeline_stage = 'model'
                self._set_pipeline_status('request', 'complete', 'Sprejeta')
                self._set_pipeline_status('runner', 'complete', 'Naloga prevzeta')
                self._set_pipeline_status('model', 'waiting', 'Preverjam model')
                self._set_pipeline_status('answer', 'waiting', 'Čaka na model')
                self._set_pipeline_status('activity', 'waiting', 'Čakam na model')
            if action and action.get('command') not in ('session.new', 'session.resume', 'model.select'):
                self._retry_actions.pop(request_id, None)
        elif event == 'turn.preparing':
            self.pipeline_stage = 'model'
            self._set_pipeline_status('model', 'waiting', 'Preverjam pripravljenost')
            self._set_pipeline_status('activity', 'waiting', 'Preverjam model')
        elif event == 'turn.ready':
            self.pipeline_stage = 'model'
            self._set_pipeline_status('model', 'active', 'Model pripravljen')
            self._set_pipeline_status('activity', 'active', 'Model pripravljen')
        elif event == 'model.nudge':
            self._reset_model_stream()
            self.pipeline_stage = 'model'
            self._set_pipeline_status('model', 'active', 'Prosim za zaključek')
            self._set_pipeline_status('answer', 'waiting', 'Čaka na končni odgovor')
            self._set_pipeline_status('activity', 'active', 'Prosim za zaključek')
            self.activity_label.setText('Model je končal brez odgovora. Prosim ga za zaključek …')
        elif event == 'text.delta':
            self.pipeline_stage = 'answer'
            self._set_pipeline_status('model', 'active', 'Generira odgovor')
            self._set_pipeline_status('answer', 'active', 'Prejemam tok')
            text = str(data.get('text', ''))
            self._append_stream_text(text)
            # Only the assistant's visible content channel is forwarded here.
            # Private model reasoning is not part of this GUI event stream.
        elif event == 'model.progress':
            kind = data.get('kind')
            if kind == 'reset':
                self._reset_model_stream()
            elif kind == 'retry':
                self.pipeline_stage = 'model'
                self._set_pipeline_status('model', 'waiting', 'Čakam na povezavo')
                message = str(data.get('text') or 'Povezava je prekinjena; ponovno čakam.')
                self.activity_label.setText(message)
                self._set_activity_state('● Ponovna povezava', 'waiting')
            else:
                self.activity_label.setText('Model ustvarja odgovor …')
        elif event == 'model.started':
            self.pipeline_stage = 'model'
            self._set_pipeline_status('model', 'active', 'Model odgovarja')
            self._set_pipeline_status('answer', 'waiting', 'Čaka na tok')
            self._stream_should_follow = True
            self.activity_label.setText('Model ustvarja odgovor …')
            self._set_activity_state('● Model odgovarja', 'active')
        elif event == 'model.completed':
            self._set_pipeline_status('model', 'complete', 'Korak zaključen')
            usage = data.get('usage') or {}
            output_tokens = usage.get('completion_tokens')
            if output_tokens:
                self.activity_label.setText(f'Model je vrnil {output_tokens} izhodnih tokenov.')
        elif event == 'tool.requested':
            self.pipeline_stage = 'tools'
            self._set_pipeline_status('tools', 'waiting', 'Pripravljam klic')
            self._ensure_tool_card(data)
            self._set_activity_state('● Priprava orodja', 'waiting')
        elif event == 'tool.started':
            self.pipeline_stage = 'tools'
            self._set_pipeline_status('tools', 'active', 'Orodje se izvaja')
            card = self._ensure_tool_card(data)
            card.set_started()
            self._inline_tool_cards[card.call_id].update_preview()
            self._set_activity_state('● Orodje se izvaja', 'active')
        elif event == 'tool.output':
            card = self._tool_cards.get(data.get('call_id'))
            if card:
                output = str(data.get('text', ''))
                card.append_output(data.get('stream', 'stdout'), output)
                self._follow_tool_output()
        elif event == 'tool.completed':
            card = self._ensure_tool_card(data)
            result = data.get('result') or {}
            tool_status = data.get('status', 'unknown')
            tool_state, tool_label = {
                'ok': ('complete', 'Zaključeno'),
                'error': ('error', 'Napaka'),
                'invalid': ('error', 'Neveljaven klic'),
                'unknown': ('waiting', 'Izid neznan'),
                'not_started': ('waiting', 'Ni se začelo'),
            }.get(tool_status, ('waiting', 'Izid neznan'))
            self._set_pipeline_status('tools', tool_state, tool_label)
            self._set_tool_result(card, tool_status, result, elapsed_ms=data.get('elapsed_ms'))
            activity_status = data.get('status')
            if activity_status in ('error', 'invalid'):
                self._set_activity_state('● Orodje z napako', 'error')
            elif activity_status in ('unknown', 'not_started'):
                self._set_activity_state('● Izid orodja ni potrjen', 'waiting')
            else:
                self._set_activity_state('● Orodje zaključeno', 'complete')
            self._follow_tool_output()
        elif event == 'tool.rejected':
            self.pipeline_stage = 'tools'
            self._set_pipeline_status('tools', 'error', 'Klic zavrnjen')
            card = self._ensure_tool_card(data)
            result = data.get('result') or {}
            self._set_tool_result(card, result.get('status', 'invalid'), result)
            self._set_activity_state('● Klic orodja zavrnjen', 'error')
        elif event == 'tool.unknown':
            self.pipeline_stage = 'tools'
            self._set_pipeline_status('tools', 'waiting', 'Izid ni potrjen')
            card = self._ensure_tool_card(data)
            self._set_tool_result(card, 'unknown', {'error': 'Izida ni mogoče potrditi; preveri stanje pred nadaljevanjem.'})
            self._set_activity_state('● Izid ni potrjen', 'waiting')
        elif event == 'turn.failed':
            failing_stage = self.pipeline_stage if self.pipeline_stage in (
                'runner', 'model', 'tools', 'answer') else 'model'
            self._set_pipeline_status(failing_stage, 'error', 'Napaka')
            if failing_stage in ('model', 'answer'):
                self._set_pipeline_status('model', 'error', 'Generiranje ni uspelo')
            if failing_stage != 'answer':
                self._set_pipeline_status('answer', 'error', 'Ni odgovora')
            error_message = str(data.get('error') or 'neznana napaka')
            self.activity_label.setText(f'Opravilo je ustavljeno: {error_message[:240]}')
            self._finish_stream()
            self._set_activity_state('● Napaka', 'error')
            if data.get('error_code') in ('empty_model_response', 'final_nudge_failed', 'session_size', 'pending_tool_call',
                                          'truncated_tool_call', 'repeated_tool_call'):
                self.show_status(error_message, 0)
            else:
                self.show_status('Opravilo se ni zaključilo. Podrobnosti napake so zapisane v dnevnik.')
        elif event == 'turn.cancelled':
            if self.pipeline_stage in ('model', 'tools', 'answer'):
                self._set_pipeline_status(self.pipeline_stage, 'cancelled', 'Ustavljeno')
            if self.pipeline_cards['model'].state in ('waiting', 'active'):
                self._set_pipeline_status('model', 'cancelled', 'Ustavljeno')
            self._set_pipeline_status('answer', 'cancelled', 'Ustavljeno')
            self.activity_label.setText('Opravilo je bilo prekinjeno.')
            self._finish_stream()
            self._set_activity_state('● Ustavljeno', 'idle')
            self.show_status('Opravilo je bilo prekinjeno.')
        elif event == 'operation.waiting':
            self.activity_label.setText(f'{data.get("label", "Opravilo")} — še poteka ({data.get("elapsed_seconds", 0)} s)')
            self._set_activity_state('● Čakam na opravilo', 'waiting')
        elif event == 'operation.completed':
            status = str(data.get('status', 'neznano'))
            operation = str(data.get('operation') or '')
            if operation == 'turn':
                if status == 'completed':
                    self._set_pipeline_status('request', 'complete', 'Zaključena')
                    self._set_pipeline_status('runner', 'complete', 'Končano')
                    if self.pipeline_cards['model'].state in ('waiting', 'active'):
                        self._set_pipeline_status('model', 'complete', 'Zaključil')
                    if self.pipeline_cards['answer'].state in ('waiting', 'active'):
                        self._set_pipeline_status('answer', 'complete', 'Zaključeno')
                    if self.pipeline_cards['tools'].state in ('waiting', 'active'):
                        self._set_pipeline_status('tools', 'complete', 'Zaključeno')
                elif status == 'cancelled':
                    self._set_pipeline_status('runner', 'cancelled', 'Ustavljeno')
                    self._set_pipeline_status('request', 'cancelled', 'Prekinjena')
                else:
                    self._set_pipeline_status('runner', 'error', 'Napaka')
                    self._set_pipeline_status('request', 'error', 'Ni zaključena')
                    if self.pipeline_cards['model'].state in ('waiting', 'active'):
                        self._set_pipeline_status('model', 'error', 'Napaka')
                    if self.pipeline_cards['answer'].state in ('waiting', 'active'):
                        self._set_pipeline_status('answer', 'error', 'Brez odgovora')
                self.pipeline_stage = None
                self._finish_stream(final_answer=status == 'completed')
            if operation == 'turn':
                self._set_activity_state('● Zaključeno' if status == 'completed' else '● Ustavljeno',
                                         'complete' if status == 'completed' else 'idle')
            elif status == 'completed':
                self._set_activity_state('● Pripravljen', 'idle')
            elif status == 'cancelled':
                self._set_activity_state('● Ustavljeno', 'idle')
            else:
                self._set_activity_state('● Napaka', 'error')
            if status == 'completed':
                busy_message = 'Pripravljen.'
            elif status == 'cancelled':
                busy_message = 'Opravilo je ustavljeno.'
            else:
                busy_message = 'Opravilo se ni uspešno zaključilo.'
            self._set_busy(False, busy_message)
            self._unsent_bubbles.pop(request_id, None)
            if self._new_session_after_cancel:
                self._new_session_after_cancel = False
                self._refresh_context_after_operation = False
                QTimer.singleShot(0, self.create_session)
            elif self._refresh_context_after_operation or operation == 'turn':
                self._refresh_context_after_operation = False
                if self.session_id:
                    self.refresh_context()
        elif event == 'shell.completed':
            if data.get('status') == 'denied':
                self.show_status('Ukaz ni bil izveden.')
            elif data.get('status') == 'unknown':
                self.show_status('Ukaz je bil prekinjen; preveri posledice in ga ne ponavljaj samodejno.')
            elif data.get('status') == 'error' and data.get('error'):
                self.show_status(data['error'], 0)
            else:
                self.show_status('Neposredni ukaz: ' + str(data.get('status', 'končano')))
            self._set_busy(False)
            if self._new_session_after_cancel:
                self._new_session_after_cancel = False
                self._refresh_context_after_operation = False
                QTimer.singleShot(0, self.create_session)
        elif event == 'runtime.error':
            message = data.get('message', 'Izvajalnik se ni zagnal.')
            self._set_activity_state('● Napaka izvajalnika', 'error')
            self._process_problem(message)
        elif event == 'runtime.stopping':
            self.activity_label.setText('Varno zaključujem …')
        elif event == 'runtime.stopped':
            self.show_status('Izvajalnik je zaprt.')
        elif event == 'protocol.error':
            message = data.get('message', 'Napaka protokola.')
            self._set_activity_state('● Napaka povezave', 'error')
            self._protocol_problem(message)

    def _handle_ready(self, data: dict):
        self.models = data.get('models', [])
        self.selected_model = data.get('selected_model')
        self._update_models(self.models)
        self._update_sessions(data.get('sessions', []))
        self._update_skills(data.get('skills', []))
        library_count = data.get('skill_library_count', 0)
        self.skill_search.setPlaceholderText(f'Išči v knjižnici ({library_count} veščin)…')
        self.selected_cwd = Path(data.get('cwd', str(self.selected_cwd))).expanduser()
        self.cwd_label.setText(str(self.selected_cwd))
        self.cwd_label.setToolTip(str(self.selected_cwd))
        compaction = data.get('compaction') or {}
        self._set_compaction_controls(compaction, self.selected_model)
        web_state = data.get('web_status')
        if web_state == 'ready':
            self._set_pipeline_status('web', 'complete', 'Pripravljena')
        elif web_state == 'connecting':
            self._set_pipeline_status('web', 'waiting', 'Povezujem')
        elif web_state == 'off':
            self._set_pipeline_status('web', 'idle', 'Izključena')
        else:
            self._set_pipeline_status('web', 'error', 'Neznano')
        self._set_pipeline_status('runner', 'complete', 'Pripravljen')
        self._set_router_status({'connected': data.get('connected'), 'error': data.get('router_error'),
                                 'models': self.models})
        self.ready = True
        self.reconnect_button.hide()
        self._set_controls_enabled(True)
        self.activity_label.setText('Nadaljuj pogovor ali začni novo sejo.')
        if data.get('skills_error'):
            self.show_status('Veščin ni mogoče naložiti; podrobnosti so prikazane v namigu seznama.')
            self.skill_list.setToolTip(data['skills_error'])
        if data.get('connected'):
            self.show_status('Lokalni izvajalnik je pripravljen.')
        else:
            self.show_status('llama.cpp trenutno ni dosegljiv. Seje ostanejo na disku; modela ne bom menjal.')
        if self._resume_after_runtime_id:
            identifier = self._resume_after_runtime_id
            self._set_busy(True, 'Obnavljam aktivno sejo po ponovnem zagonu …')
            self.send_command('session.resume', {'session_id': identifier}, retryable=True,
                              description='Obnovi sejo po ponovnem zagonu')

    def _set_router_status(self, data: dict):
        if data.get('connected'):
            models = data.get('models', [])
            loaded = [item['id'] for item in models if item.get('status') == 'loaded']
            selected_status = next((item.get('status') for item in models
                                    if item.get('id') == self.selected_model), None)
            self.router_status.setToolTip('')
            self._set_pipeline_status('router', 'complete', 'Povezan')
            if selected_status in ('loading', 'unloading'):
                self._set_pipeline_status('memory', 'waiting',
                                          'Nalaganje modela' if selected_status == 'loading' else 'Odklapljanje')
            elif not loaded:
                self._set_pipeline_status('memory', 'error', 'Noben ni naložen')
            elif not self.selected_model or self.selected_model in loaded:
                self._set_pipeline_status('memory', 'complete', 'Naložen')
            else:
                self._set_pipeline_status('memory', 'waiting', 'Drug model naložen')
            self.connection_badge.setText('llama.cpp  ·  povezan')
            self.connection_badge.setStyleSheet(f'border-color: {COLORS["turquoise"]};')
            self.runtime_alert.hide()
        else:
            self.router_status.setToolTip(data.get('error', 'Povezava ni preverjena.'))
            self._set_pipeline_status('router', 'error', 'Ni dosegljiv')
            self._set_pipeline_status('memory', 'error', 'Ni preverjeno')
            self.connection_badge.setText('llama.cpp  ·  brez povezave')
            self.connection_badge.setStyleSheet(f'border-color: {COLORS["coral"]};')
            self.runtime_alert_title.setText('Lokalni AI-izvajalnik ni dosegljiv.')
            self.runtime_alert_detail.setText(data.get('error') or
                                              'Preveri, ali lokalni llama.cpp router deluje. Shranjene seje ostanejo ohranjene.')
            self.retry_router_button.setText('Preveri znova')
            self.retry_router_button.setEnabled(True)
            self.runtime_alert.show()
        self._update_model_labels()

    def _open_session_view(self, data: dict):
        previous_id = self.session_id
        self.session_id = data.get('id')
        if previous_id != self.session_id:
            self.voice.cancel()
            if previous_id:
                self._session_drafts[previous_id] = self.input.toPlainText()
            self.input.setPlainText(self._session_drafts.get(self.session_id, ''))
        self._context_request = None
        self.context_status.setText('Kontekst še ni izmerjen.')
        self.context_details.clear()
        self.usage_bar.setValue(0)
        self.usage_bar.setFormat('Neznano')
        self._show_plan_mode({'enabled': data.get('plan_mode')})
        self._show_goal(data.get('goal'))
        self._update_turn_queue()
        self._update_voice_controls()
        self.session_name = str(data.get('name') or 'nova-seja')
        self.session_cwd = Path(data.get('cwd', str(self.selected_cwd)))
        self.selected_cwd = self.session_cwd
        self.settings.setValue('workspace/last_cwd', str(self.selected_cwd))
        self.settings.sync()
        self.cwd_label.setText(str(self.session_cwd))
        self.cwd_label.setToolTip(str(self.session_cwd))
        self.selected_model = data.get('model')
        self._update_models(self.models)
        self.session_title.setText(self._session_title_text(data))
        self.session_title.setToolTip(f'ID seje: {self.session_id}')
        self._clear_transcript()
        self._reset_turn_statuses()
        self.welcome_card.hide()
        history_before = data.get('history_before', 0)
        self._history_before = (history_before if isinstance(history_before, int)
                                and not isinstance(history_before, bool) and history_before >= 0 else 0)
        page_turns = data.get('history_page_turns', 20)
        self._history_page_turns = (page_turns if isinstance(page_turns, int)
                                    and not isinstance(page_turns, bool) and 1 <= page_turns <= 50 else 20)
        messages = data.get('messages', [])
        if not isinstance(messages, list):
            messages = []
        summaries = [message for message in messages
                     if isinstance(message, dict) and message.get('role') == 'summary']
        recent_messages = [message for message in messages
                           if isinstance(message, dict) and message.get('role') != 'summary']
        for message in summaries:
            self._render_saved_message(message)
        if self._history_before:
            self._create_history_button()
        for message in recent_messages:
            self._render_saved_message(message)
        self._set_controls_enabled(self.ready)
        self._set_compaction_controls(data.get('compaction') or {}, self.selected_model)
        self._session_skill_calls = {row['id']: row for row in reversed(data.get('skill_calls', []))}
        self._render_session_skills()
        if job_id := data.get('job_id'):
            self._replaying_job = True
            try:
                for event in self._job_events.get(job_id, []):
                    self.handle_event(event)
            finally:
                self._replaying_job = False
        self._scroll_to_bottom()
        self._follow_tool_output()
        self._refresh_context_after_operation = bool(self.selected_model)
        self.send_command('compaction.get')
        self._update_sessions_request()

    def _create_history_button(self):
        button = QPushButton()
        button.setObjectName('secondaryAction')
        button.setAccessibleName('Naloži starejša sporočila iz seje')
        button.clicked.connect(self._load_older_history)
        self._history_button = button
        self.transcript_layout.insertWidget(max(0, self.transcript_layout.count() - 1), button)
        self._update_history_button()

    def _update_history_button(self):
        button = getattr(self, '_history_button', None)
        if button is None:
            return
        if self._history_before <= 0:
            button.hide()
            return
        if self._history_request_id:
            button.setText('Nalagam starejšo zgodovino …')
            button.setEnabled(False)
        else:
            button.setText(f'Naloži starejša sporočila ({self._history_before})')
            button.setEnabled(self.ready and not self.busy)
        button.setToolTip(f'V seji je še {self._history_before} starejših sporočil.')
        button.show()

    def _load_older_history(self):
        if (not self._history_button or self._history_before <= 0
                or self._history_request_id):
            return
        if self.busy:
            self.show_status('Starejšo zgodovino lahko naložiš, ko se opravilo zaključi.')
            return
        if not self.session_id:
            return
        self._history_button.setEnabled(False)
        self._history_request_id = self.send_command('session.history', {
            'session_id': self.session_id,
            'before': self._history_before,
            'turns': self._history_page_turns,
        })
        if not self._history_request_id:
            self._update_history_button()
            self.show_status('Zahteve za starejšo zgodovino ni bilo mogoče poslati.')
            return
        self._update_history_button()

    def _handle_older_history(self, request_id: str | None, data: dict):
        if not request_id or request_id != self._history_request_id:
            return
        self._history_request_id = None
        messages = data.get('messages')
        history_before = data.get('history_before')
        if (data.get('session_id') != self.session_id or not isinstance(messages, list)
                or isinstance(history_before, bool) or not isinstance(history_before, int)
                or history_before < 0 or history_before >= self._history_before
                or any(not isinstance(message, dict) for message in messages)):
            self._update_history_button()
            self.show_status('Izvajalnik je vrnil neveljaven del zgodovine; trenutni prikaz ostaja nespremenjen.', 0)
            return

        previous_scroll_value = self.transcript_scroll.verticalScrollBar().value()
        previous_scroll_maximum = self.transcript_scroll.verticalScrollBar().maximum()
        was_busy = self.busy
        self._history_insert_index = (self.transcript_layout.indexOf(self._history_button) + 1
                                      if self._history_button else
                                      max(0, self.transcript_layout.count() - 1))
        self._history_tool_insert_index = 1
        self._prepending_history = True
        self._follow_latest_tool = False
        self._tool_follow_timer.stop()
        try:
            for message in messages:
                self._render_saved_message(message)
        finally:
            self._prepending_history = False
            self._history_insert_index = None
        self._history_before = history_before
        self._update_history_button()
        if was_busy:
            def restore_live_position():
                bar = self.transcript_scroll.verticalScrollBar()
                added_height = max(0, bar.maximum() - previous_scroll_maximum)
                bar.setValue(min(bar.maximum(), previous_scroll_value + added_height))

            QTimer.singleShot(0, restore_live_position)
        else:
            QTimer.singleShot(0, self._scroll_to_history_button)

    def _scroll_to_history_button(self):
        if self._history_button and self._history_button.isVisible():
            self.transcript_scroll.verticalScrollBar().setValue(
                max(0, self._history_button.y() - 8))
        else:
            self.transcript_scroll.verticalScrollBar().setValue(0)

    def _render_saved_message(self, message: dict):
        role = message.get('role')
        if role == 'summary':
            self._add_message('summary', message.get('content', ''))
        elif role == 'user':
            self._add_message('user', message.get('content') or '')
        elif role == 'assistant':
            calls = message.get('tool_calls', [])
            if message.get('content'):
                card = self._add_message('assistant', '')
                card.title.setText('Vmesni odgovor' if calls else 'Končni odgovor')
                card.set_content(message['content'], final=True, preview_lines=LIVE_PREVIEW_LINES)
                if not calls:
                    card.add_playback(self.voice.speak)
            for call in calls:
                function = call.get('function', {})
                raw = function.get('arguments', '{}')
                try:
                    arguments = json.loads(raw) if isinstance(raw, str) else raw
                except json.JSONDecodeError:
                    arguments = raw
                self._ensure_tool_card({'call_id': call.get('id'), 'name': function.get('name', 'orodje'),
                                        'arguments': arguments})
        elif role == 'tool':
            call_id = message.get('tool_call_id')
            card = self._tool_cards.get(call_id)
            try:
                result = json.loads(message.get('content') or '{}')
            except json.JSONDecodeError:
                result = {'content': message.get('content', '')}
            if card:
                status = result.get('status') or (
                    'error' if result.get('is_error') or result.get('verified') is False else 'ok')
                if result.get('started', status not in ('invalid', 'not_started')):
                    card.set_started()
                self._set_tool_result(card, status, result)
        elif role == 'system':
            self._add_message('summary', message.get('content') or '')

    def _clear_transcript(self):
        self._follow_latest_tool = True
        self._follow_transcript = True
        self._tool_follow_timer.stop()
        if self._history_request_id:
            self._stale_history_requests.add(self._history_request_id)
        self._history_request_id = None
        self._history_before = 0
        self._history_page_turns = 20
        self._history_button = None
        self._history_insert_index = None
        self._prepending_history = False
        self._history_tool_insert_index = 1
        self._tool_cards.clear()
        self._inline_tool_cards.clear()
        self._active_turn_user_card = None
        self._active_model_card = None
        self._active_model_parts = []
        self._pending_model_parts.clear()
        self._active_preview_text = ''
        self._active_model_chars = 0
        self._stream_flush_timer.stop()
        while self.transcript_layout.count():
            item = self.transcript_layout.takeAt(0)
            widget = item.widget()
            if widget and widget is not self.welcome_card:
                widget.deleteLater()
        self.welcome_card.hide()
        self.transcript_layout.addWidget(self.welcome_card)
        self.transcript_layout.addStretch(1)
        while self.tool_history_layout.count():
            item = self.tool_history_layout.takeAt(0)
            widget = item.widget()
            if widget and widget is not self.tool_history_empty:
                widget.deleteLater()
        self.tool_history_layout.addWidget(self.tool_history_empty)
        self.tool_history_empty.show()
        self.tool_history_layout.addStretch(1)
        self._set_activity_state('● Pripravljen', 'idle')

    def _add_widget(self, widget: QWidget):
        was_at_end = (self._history_insert_index is None and self._transcript_is_at_end())
        if self._history_insert_index is not None:
            self.transcript_layout.insertWidget(self._history_insert_index, widget)
            self._history_insert_index += 1
        else:
            self.transcript_layout.insertWidget(max(0, self.transcript_layout.count() - 1), widget)
        if was_at_end:
            QTimer.singleShot(0, self._scroll_to_bottom)

    def _add_message(self, role: str, content: str, *, streaming: bool = False) -> MessageCard:
        card = MessageCard(role, content, streaming=streaming)
        card.show_full_requested.connect(self._show_full_turn)
        self.welcome_card.hide()
        self._add_widget(card)
        animate_appearance(card, enabled=self.animations_enabled and not self._prepending_history)
        return card

    def _show_full_turn(self, selected_card: MessageCard):
        self._flush_stream_text()
        widgets = [self.transcript_layout.itemAt(index).widget()
                   for index in range(self.transcript_layout.count())]
        widgets = [widget for widget in widgets if widget is not None]
        try:
            selected_index = widgets.index(selected_card)
        except ValueError:
            return
        start = selected_index
        while start > 0:
            previous = widgets[start - 1]
            if isinstance(previous, MessageCard) and previous.role == 'user':
                start -= 1
                break
            start -= 1
        end = len(widgets)
        for index in range(selected_index + 1, len(widgets)):
            candidate = widgets[index]
            if isinstance(candidate, MessageCard) and candidate.role == 'user':
                end = index
                break
        sections = []
        for widget in widgets[start:end]:
            if isinstance(widget, MessageCard):
                sections.append(f'{widget.title.text()}\n{widget.full_content()}')
            elif isinstance(widget, InlineToolCard):
                sections.append(widget.tool.full_transcript())
        divider = '\n\n' + '─' * 64 + '\n\n'
        TextDialog('Celoten vidni potek naloge', divider.join(sections), self).exec()

    def _set_activity_state(self, text: str, state: str):
        label = text.removeprefix('● ').strip()
        self._set_pipeline_status('activity', state, label)

    def _set_pipeline_status(self, key: str, state: str, label: str):
        card = self.pipeline_cards.get(key)
        if card:
            card.set_status(state, label)

    def _reset_turn_statuses(self):
        self.pipeline_stage = None
        self._set_pipeline_status('request', 'idle', 'Pripravljena')
        self._set_pipeline_status('answer', 'idle', 'Čaka na zahtevo')
        self._set_pipeline_status('activity', 'idle', 'Pripravljen')
        self._set_pipeline_status('tools', 'idle', 'Pripravljeni')

    def _reset_model_stream(self):
        if self._active_model_card:
            self.transcript_layout.removeWidget(self._active_model_card)
            self._active_model_card.hide()
            self._active_model_card.deleteLater()
        self._clear_model_step()
        self.activity_label.setText('Model ponovno začenja generiranje …')

    def _append_stream_text(self, text: str):
        if not text:
            return
        self._stream_should_follow = self._transcript_is_at_end()
        if self._active_model_card is None:
            self._active_model_card = self._add_message('assistant', '', streaming=True)
            self._active_model_card.title.setText('Vmesni odgovor')
            self._active_model_card.full_content_provider = self._full_active_content
        self._pending_model_parts.append(text)
        if not self._stream_flush_timer.isActive():
            self._stream_flush_timer.start()

    def _flush_stream_text(self):
        if not self._pending_model_parts or not self._active_model_card:
            return
        batch = ''.join(self._pending_model_parts)
        self._pending_model_parts.clear()
        self._active_model_parts.append(batch)
        self._active_model_chars += len(batch)
        self._active_preview_text = (self._active_preview_text + batch)[-LIVE_PREVIEW_CHARS:]
        self._active_model_card.set_live_preview(
            self._active_preview_text,
            truncated=self._active_model_chars > len(self._active_preview_text))
        if self._stream_should_follow:
            QTimer.singleShot(0, self._scroll_to_bottom)

    def _finish_model_step(self, *, final_answer=False):
        self._stream_flush_timer.stop()
        self._flush_stream_text()
        if self._active_model_card:
            follow = self._transcript_is_at_end()
            full_content = ''.join(self._active_model_parts)
            if final_answer:
                self._active_model_card.title.setText('Končni odgovor')
                if full_content.strip():
                    self._active_model_card.add_playback(self.voice.speak)
            self._active_model_card.set_content(
                full_content, final=True, preview_lines=LIVE_PREVIEW_LINES,
                preview_chars=LIVE_PREVIEW_CHARS)
            if follow:
                QTimer.singleShot(0, self._scroll_to_bottom)
        self._clear_model_step()

    def _clear_model_step(self):
        self._stream_flush_timer.stop()
        self._active_model_card = None
        self._active_model_parts = []
        self._pending_model_parts.clear()
        self._active_preview_text = ''
        self._active_model_chars = 0

    def _finish_stream(self, *, final_answer=False):
        self._finish_model_step(final_answer=final_answer)
        self._active_turn_user_card = None

    def _full_active_content(self) -> str:
        if self._active_model_card:
            self._flush_stream_text()
        return ''.join(self._active_model_parts)

    def _ensure_tool_card(self, data: dict) -> ToolCard:
        call_id = data.get('call_id') or ('unknown-' + str(len(self._tool_cards)))
        if call_id not in self._tool_cards:
            if self._history_insert_index is None and self._active_model_card:
                self._finish_model_step()
            card = ToolCard(call_id, data.get('name', 'orodje'), data.get('arguments', {}))
            jump = QPushButton('Pokaži v pogovoru')
            jump.clicked.connect(lambda _checked=False, identifier=call_id: self._jump_to_tool(identifier))
            card.layout().insertWidget(1, jump)
            self._tool_cards[call_id] = card
            inline = InlineToolCard(card)
            self._inline_tool_cards[call_id] = inline
            self._add_widget(inline)
            self.tool_history_empty.hide()
            if self._prepending_history:
                self.tool_history_layout.insertWidget(self._history_tool_insert_index, card)
                self._history_tool_insert_index += 1
            else:
                self.tool_history_layout.insertWidget(max(0, self.tool_history_layout.count() - 1), card)
                self._follow_tool_output()
            animate_appearance(card, enabled=self.animations_enabled and not self._prepending_history)
        return self._tool_cards[call_id]

    def _set_tool_result(self, card: ToolCard, status: str, result: dict, *, elapsed_ms=None):
        follow = self._history_insert_index is None and self._transcript_is_at_end()
        card.set_result(status, result, elapsed_ms=elapsed_ms)
        self._inline_tool_cards[card.call_id].update_preview(result)
        if follow:
            QTimer.singleShot(0, self._scroll_to_bottom)

    def _handle_command_error(self, request_id: str | None, data: dict):
        code = data.get('code')
        action = self._retry_actions.get(request_id) if request_id else None
        if code == 'session_workspace_missing' and action and action.get('command') == 'session.resume':
            self._retry_actions.pop(request_id, None)
            self._resume_after_runtime_id = None
            self._set_busy(bool(self.session_id in self.jobs), self._current_job_label())
            directory = QFileDialog.getExistingDirectory(
                self, 'Shranjena mapa manjka. Izberi delovno mapo za sejo.', str(self.selected_cwd))
            if directory:
                self._resume_session(action['data']['session_id'], directory)
            else:
                self.show_status(data.get('message', 'Shranjena delovna mapa ni dostopna.'))
            return
        if action and action.get('command') == 'diagnostics.get':
            self._retry_actions.pop(request_id, None)
            self._show_local_diagnostics()
            return
        if action and action.get('command') == 'runtime.status':
            self._retry_actions.pop(request_id, None)
            self.retry_router_button.setEnabled(True)
        fresh_models = (data.get('details') or {}).get('models')
        if code == 'model_preflight_interrupted' and isinstance(fresh_models, list):
            self.models = fresh_models
            self._update_models(fresh_models)
            self._set_router_status({'connected': True, 'models': fresh_models})
        action = self._retry_actions.pop(request_id, None) if request_id else None
        if action and action.get('command') == 'model.select':
            self._restore_model_combo()
        bubble = self._unsent_bubbles.pop(request_id, None)
        if bubble:
            bubble.state.setText('Ni bilo poslano')
        message = data.get('message', 'Zahteva ni uspela.')
        if action and action.get('command') == 'turn.send' and self.session_id in self.jobs and not bubble:
            self.show_status(message)
            return
        if (action and action.get('command') == 'session.resume'
                and action.get('data', {}).get('session_id') == self._resume_after_runtime_id):
            self._resume_after_runtime_id = None
            self.session_id = None
            self.session_title.setText('Prejšnje seje ni bilo mogoče obnoviti')
        self._set_busy(False, message)
        self.show_status(message)
        if code in ('invalid_shell_command', 'model_tool_check_failed'):
            QMessageBox.warning(self, 'Zahteva ni izvedena', message)

    def _restore_model_combo(self):
        self._changing_model_combo = True
        index = self.model_combo.findData(self.selected_model)
        if index >= 0:
            self.model_combo.setCurrentIndex(index)
        self._changing_model_combo = False

    def _show_context(self, data: dict):
        budget = data.get('budget') or {}
        context = budget.get('context')
        input_tokens = budget.get('input')
        if not isinstance(context, int) or context <= 0 or not isinstance(input_tokens, int):
            self.context_status.setText('Kontekst: neznan — API ni vrnil dejanskih meja.')
            self.usage_bar.setFormat('Neznano')
            self.usage_bar.setValue(0)
            return
        percent = min(100, max(0, round(100 * input_tokens / context)))
        self.context_status.setText(f'{input_tokens:,} / {context:,} tokenov  ·  {percent} %'.replace(',', ' '))
        self.usage_bar.setValue(percent)
        self.usage_bar.setFormat(f'{percent} % porabljeno')
        self.context_details.setText(
            f'Vhod: {input_tokens:,}  ·  odgovor: {budget.get("output", "?")}  ·  '
            f'rezerva: {budget.get("margin", "?")}  ·  ostane: {budget.get("remaining", "?")} tokenov'.replace(',', ' '))
        self._set_compaction_controls({'enabled': data.get('compaction_enabled', True),
                                       'trigger_percent': data.get('trigger_percent', 80.0),
                                       'model_percent': {data.get('model'): data.get('trigger_percent', 80.0)}},
                                      data.get('model'))

    def _set_compaction_controls(self, settings: dict, model: str | None):
        enabled = settings.get('enabled', True)
        percent = settings.get('model_percent', {}).get(model, settings.get('trigger_percent', 80.0))
        self.compaction_enabled.blockSignals(True)
        self.compaction_percent.blockSignals(True)
        self.compaction_enabled.setChecked(bool(enabled))
        self.compaction_percent.setValue(int(round(percent)))
        self.compaction_enabled.blockSignals(False)
        self.compaction_percent.blockSignals(False)

    def _compaction_edited(self, *_args):
        self.compaction_apply.setText('Shrani prag *')

    def save_compaction(self):
        if not self.session_id:
            self.show_status('Za shranjevanje odpri ali začni sejo z izbranim modelom.')
            return
        self._set_busy(True, 'Shranjujem nastavitev strnjevanja …')
        self.send_command('compaction.set', {'enabled': self.compaction_enabled.isChecked(),
                                             'percent': self.compaction_percent.value()})

    def _show_compaction(self, data: dict):
        settings = data.get('settings') or {}
        self._set_compaction_controls(settings, data.get('model') or self.selected_model)
        self.compaction_apply.setText('Shrani prag')
        self.compaction_note.setText(
            f'Za {data.get("model") or "izbran model"} se prag izračuna iz dejanskega konteksta modela.')

    def _show_admin_approval(self, data, session_id):
        approval_id, argv = data.get('approval_id'), data.get('argv')
        if not isinstance(approval_id, str) or approval_id in self._admin_dialogs:
            return
        if (self.closing or not isinstance(argv, list) or not argv
                or any(not isinstance(item, str) for item in argv)):
            self.send_command('admin.reply', {'approval_id': approval_id, 'approved': False})
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Skrbniški ukaz')
        dialog.resize(560, 320)
        layout = QVBoxLayout(dialog)
        source = 'Seja'
        if isinstance(session_id, str):
            source += ' · ' + session_id[:8]
        note = QLabel(f'{source} zahteva izvedbo spodnjega programa s skrbniškimi pravicami. '
                      'Po potrditvi vnesi geslo v sistemsko okno PolicyKit.')
        note.setTextFormat(Qt.TextFormat.PlainText)
        note.setWordWrap(True)
        layout.addWidget(note)
        command = QTextEdit()
        command.setReadOnly(True)
        command.setAccessibleName('Program in argumenti za skrbniško odobritev')
        command.setPlainText(json.dumps(argv, indent=2))
        layout.addWidget(command)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        approve = buttons.button(QDialogButtonBox.StandardButton.Ok)
        approve.setText('Nadaljuj v PolicyKit')
        approve.setAutoDefault(False)
        reject = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        reject.setText('Zavrni')
        reject.setDefault(True)
        reject.setFocus()
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        self._admin_dialogs[approval_id] = dialog

        def reply(result):
            self._admin_dialogs.pop(approval_id, None)
            self.send_command('admin.reply', {'approval_id': approval_id,
                                              'approved': result == QDialog.DialogCode.Accepted})
            dialog.deleteLater()

        dialog.finished.connect(reply)
        dialog.open()

    def _close_admin_approval(self, approval_id):
        if isinstance(approval_id, str) and (dialog := self._admin_dialogs.pop(approval_id, None)):
            dialog.blockSignals(True)
            dialog.close()
            dialog.deleteLater()

    def _show_goal(self, goal):
        self.goal_banner.setVisible(bool(goal))
        if goal:
            text = ' '.join(goal['text'].split())
            preview = text if len(text) <= 160 else text[:157] + '…'
            self.goal_banner.setText(f'{self._goal_label(goal)} · {preview}')
            self.goal_banner.setToolTip(goal.get('reason', ''))

    @staticmethod
    def _goal_label(goal):
        if goal.get('done'):
            return 'Dosežen cilj'
        if goal.get('blocked'):
            return 'Blokiran cilj'
        if goal.get('paused'):
            return 'Začasno ustavljen cilj'
        return 'Aktiven cilj'

    def _show_plan_mode(self, data):
        self.plan_mode = data.get('enabled') is True
        self.plan_banner.setVisible(self.plan_mode)

    def _request_shell(self, script: str):
        if self.plan_mode:
            self.show_status('Neposredni ukazi v Plan mode niso na voljo.')
            return
        if not script.strip():
            self.show_status('Vrstica $ potrebuje ukaz za presledkom.')
            return
        if not self.session_id:
            QMessageBox.information(self, 'Seja ni odprta', 'Najprej začni novo sejo.')
            return
        self._set_busy(True, 'Preverjam neposredni ukaz …')
        self.send_command('shell.request', {'script': script}, description='Preveri neposredni ukaz')

    def refresh_context(self):
        if not self.session_id:
            self.show_status('Za pregled konteksta najprej odpri sejo.')
            return
        self.context_status.setText('Preverjam dejanski kontekst izbranega modela …')
        self._context_request = self.send_command('context.get')

    def run_manual_compaction(self):
        if not self.session_id:
            self.show_status('Za ročno strnjevanje najprej odpri sejo.')
            return
        if self.busy:
            self.show_status('Počakaj, da se trenutno opravilo zaključi.')
            return
        answer = QMessageBox.question(
            self, 'Ročno strni pogovor',
            'Izvajalnik bo s povzemalnikom skrajšal aktivni kontekst. Celotna zgodovina seje ostane shranjena. Nadaljujem?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._set_busy(True, 'Preverjam, ali je pogovor varno strniti …')
        self.send_command('compaction.run')

    def _set_context_unknown(self, message: str):
        self.context_status.setText('Kontekst: neznan · meritev ni na voljo.')
        self.context_details.setText(message)
        self.usage_bar.setValue(0)
        self.usage_bar.setFormat('Neznano')

    def _update_sessions_request(self):
        if self.ready:
            self.send_command('sessions.list')

    def _scroll_to_bottom(self):
        if not self._follow_transcript:
            return
        bar = self.transcript_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _transcript_is_at_end(self) -> bool:
        return self._follow_transcript

    def _follow_tool_output(self):
        if self._follow_latest_tool:
            self._tool_follow_timer.start(0)

    def _transcript_scroll_changed(self, value):
        self._follow_transcript = self.transcript_scroll.verticalScrollBar().maximum() - value <= 30

    def _tool_scroll_changed(self, value):
        self._follow_latest_tool = self.tool_history_scroll.verticalScrollBar().maximum() - value <= 30

    def _jump_to_latest(self):
        self._follow_transcript = self._follow_latest_tool = True
        self._scroll_to_bottom()
        self._scroll_tools_to_latest()

    def _jump_to_tool(self, call_id):
        card = self._inline_tool_cards.get(call_id)
        if card:
            self.transcript_scroll.ensureWidgetVisible(card, 0, 12)
            self._follow_transcript = False
            for item in self._inline_tool_cards.values():
                if item is card or item.property('focusedCall'):
                    item.setProperty('focusedCall', item is card)
                    item.style().unpolish(item)
                    item.style().polish(item)

    def _tool_range_changed(self, _minimum: int, maximum: int):
        if self._follow_latest_tool:
            self.tool_history_scroll.verticalScrollBar().setValue(maximum)

    def _scroll_tools_to_latest(self):
        if not self._follow_latest_tool:
            return
        bar = self.tool_history_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _update_turn_queue(self):
        pending = self.jobs.get(self.session_id, {}).get('queue', [])
        self.queue_button.setVisible(bool(pending))
        self.queue_button.setText(f'Čaka: {len(pending)} · Počisti vrsto')
        self.queue_button.setToolTip('\n'.join(f'{i}. {preview}' for i, preview in enumerate(pending, 1)))

    def _update_voice_controls(self, _busy=False):
        self.voice_button.setVisible(bool(self.session_id) or bool(self.voice.mode))
        self.voice_button.setText('Ustavi zvok' if self.voice.mode else 'Prepiši WAV')
        self.record_button.setVisible(bool(self.session_id))
        self.record_button.setEnabled(self.voice.mode in ('', 'record'))
        self.record_button.setText('Končaj snemanje' if self.voice.mode == 'record' else 'Snemaj')

    def _record_voice(self):
        if not self.session_id:
            return
        if self.voice.mode == 'record':
            self.voice.stop_recording()
        elif not self.voice.mode:
            self.voice.record()

    def _choose_audio_file(self):
        if self.voice.mode:
            self.voice.cancel()
            return
        path, _ = QFileDialog.getOpenFileName(self, 'Izberi zvočno datoteko', '', 'Zvok WAV (*.wav *.WAV)')
        if path:
            self.voice.transcribe(path)

    def _insert_transcript(self, transcript):
        if not self.session_id:
            return
        draft = self.input.toPlainText()
        text = f'{draft}\n{transcript}' if draft else transcript
        if text.startswith(('/', '$')):
            text = text[0] + text
        self.input.setPlainText(text)
        self.input.moveCursor(QTextCursor.MoveOperation.End)
        self.input.setFocus()

    def cancel_operation(self):
        if self.busy:
            if self._new_session_after_cancel:
                self.send_command('turn.cancel', {'clear_queue': True})
            else:
                self.send_command('turn.cancel')
            self.activity_label.setText('Prekinjam …')

    def open_configurator(self):
        executable = Path.home() / '.local/bin/model-konfigurator'
        if not executable.is_file() or not os.access(executable, os.X_OK):
            QMessageBox.warning(self, 'Konfigurator ni na voljo', 'Ukaz za konfigurator modelov ni nameščen.')
            return
        started, _pid = QProcess.startDetached(str(executable), [])
        if not started:
            QMessageBox.warning(self, 'Konfigurator se ni zagnal',
                                'Operacijski sistem ni mogel zagnati konfiguratorja modelov.')

    def retry_connection(self):
        if self.client.process.state() == QProcess.ProcessState.NotRunning:
            self.restart_runtime()
            return
        if self.busy:
            self.show_status('Počakaj, da se trenutno opravilo zaključi, nato preveri povezavo.')
            return
        self.retry_router_button.setEnabled(False)
        self.runtime_alert_detail.setText('Preverjam izvajalnik in llama.cpp …')
        self.show_status('Preverjam povezavo z lokalnim llama.cpp …', 0)
        if not self.send_command('runtime.status', retryable=True,
                                 description='Ponovno preveri lokalni router'):
            self.retry_router_button.setEnabled(True)

    def show_diagnostics(self):
        if self.client.process.state() == QProcess.ProcessState.Running and self.ready:
            if self.send_command('diagnostics.get', retryable=True,
                                 description='Prikaži varne diagnostične dogodke'):
                self.show_status('Pridobivam lokalne diagnostične dogodke …')
                return
        self._show_local_diagnostics()

    def _show_local_diagnostics(self):
        state = Path.home() / '.mf-cli'
        settings_path = state / 'settings.json'
        try:
            settings = json.loads(settings_path.read_text(encoding='utf-8'))
            configured_state = settings.get('state_dir')
            if isinstance(configured_state, str) and configured_state:
                state = Path(configured_state).expanduser()
        except (OSError, ValueError, TypeError):
            pass
        events = recent_events(state)
        content = ('Prikazani so omejeni diagnostični metapodatki. Pozivi in izhodi orodij niso vključeni.\n\n'
                   + (json.dumps(events, ensure_ascii=False, indent=2) if events else
                      'Ni zabeleženih diagnostičnih dogodkov.'))
        stderr = redact(bytes(self.client.stderr_tail).decode('utf-8', errors='replace')).strip()
        if stderr and self.client.process.state() != QProcess.ProcessState.Running:
            content += '\n\nZadnji izhod ustavljenega izvajalnika:\n' + stderr[-6000:]
        TextDialog('Diagnostika Workstationa', content, self).exec()

    def _show_runtime_alert(self, title: str, detail: str, *, retry_label: str):
        self.runtime_alert_title.setText(title)
        self.runtime_alert_detail.setText(detail)
        self.retry_router_button.setText(retry_label)
        self.retry_router_button.setEnabled(True)
        self.runtime_alert.show()

    def restart_runtime(self):
        if self.client.process.state() != QProcess.ProcessState.NotRunning:
            self.show_status('Izvajalnik še ni povsem ustavljen; počakaj trenutek.')
            return
        self._resume_after_runtime_id = self.session_id
        self.ready = False
        self.busy = False
        self._retry_actions.clear()
        self._unsent_bubbles.clear()
        self._set_controls_enabled(False)
        self.reconnect_button.hide()
        self.connection_badge.setText('Izvajalnik  ·  ponovni zagon')
        self.status_bar.showMessage('Ponovno zaganjam izvajalnik …')
        self.client.start()

    def _runtime_started(self):
        self.reconnect_button.hide()
        self.show_status('Povezujem lokalni izvajalnik …', 0)

    def _help_text(self) -> str:
        return '''Workstation uporablja trenutno naloženi model prek lokalnega llama.cpp.

Dvoklik na sejo v levem stolpcu nadaljuje pogovor. Sistemski prompt velja za vse seje.

Vnos:
  navadno besedilo   naloga za model
  / ukaz             lokalni ukaz; nikoli se ne pošlje modelu
  $ ukaz             neposredni ukaz v delovni mapi
  //besedilo         dobesedni začetni / v sporočilu modelu
  $$besedilo         dobesedni začetni $ v sporočilu modelu

Ukazi:
  /model [alias]     izberi in preveri lokalni model
  /skills            pokaži naložene veščine
  /context           preveri dejanski kontekst; ob napaki se zahteva ne pošlje
  /goal [cilj]       pokaže ali nastavi cilj seje
  /goal pause|resume   ustavi ali nadaljuje cilj
  /goal done|clear     označi cilj kot dosežen ali ga odstrani
  /plan              preklopi Plan mode za trenutno sejo
  /plan on|off|status  vključi, izključi ali preveri Plan mode
  /compact           pokaži prag strnjevanja
  /compact 70%       nastavi prag za izbrani model
  /compact now       ročno strni potek; celotna zgodovina seje ostane shranjena
  /compact on|off    vključi ali izključi samodejno strnjevanje
  /new               začni novo sejo v izbrani delovni mapi
  /resume [ID]       odpri shranjeno sejo
  /rename [ime]      preimenuj trenutno sejo
  /clear             izprazni sejo, pomnilnik projekta in skupni predpomnilnik
  /prompt            uredi in shrani globalni sistemski prompt
  /status            osveži stanje routerja
  /help, /commands   pokaži to pomoč
  /exit              varno zapri vmesnik

Med odgovorom lahko oddaš naslednje pozive. Seja jih izvede po vrstnem redu.
Ustavi prekine trenutno opravilo. Počisti vrsto odstrani čakajoče pozive.'''

    def _process_problem(self, message: str):
        self.pipeline_stage = 'runner'
        self._set_pipeline_status('runner', 'error', 'Izvajalnik ustavljen')
        if self.pipeline_cards['request'].state == 'waiting':
            self._set_pipeline_status('request', 'waiting', 'Izid ni potrjen')
        self.connection_badge.setText('Izvajalnik  ·  napaka')
        self.pipeline_cards['runner'].setToolTip(message)
        self._show_runtime_alert('Izvajalnik se je ustavil.', message,
                                 retry_label='Znova zaženi')
        self.show_status(message, 0)
        self._set_controls_enabled(False)
        self._new_session_after_cancel = False
        self._refresh_context_after_operation = False
        self._mark_unsent_as_unknown()
        self._set_busy(False, 'Izvajalnik je ustavljen; stanje seje preveri pred nadaljevanjem.')
        self.reconnect_button.show()

    def _mark_unsent_as_unknown(self):
        for approval_id in tuple(self._admin_dialogs):
            self._close_admin_approval(approval_id)
        for bubble in self._unsent_bubbles.values():
            bubble.state.setText('Stanje ni potrjeno; preveri zgodovino seje pred ponovitvijo.')
        self._unsent_bubbles.clear()
        self._pending_turn_inputs.clear()
        self.jobs.clear()
        self._job_events.clear()
        self._update_turn_queue()

    def _protocol_problem(self, message: str):
        self._set_pipeline_status('runner', 'error', 'Napaka povezave')
        self.pipeline_cards['runner'].setToolTip(message)
        self.show_status(message, 0)

    def _process_finished(self, exit_code: int):
        if self.closing:
            QTimer.singleShot(0, self.close)
        elif self.ready:
            prompt_save_interrupted = bool(self._pending_prompt_saves)
            if prompt_save_interrupted:
                self._prompt_draft_after_error = list(self._pending_prompt_saves.values())[-1]
                self._prompt_draft_notice = (
                    'Izvajalnik se je ustavil med shranjevanjem. Osnutek je ohranjen; '
                    'odpri prompt in preveri shranjeno različico.')
                self._pending_prompt_saves.clear()
            self._set_controls_enabled(False)
            self._set_pipeline_status('runner', 'error', 'Izvajalnik zaprt')
            if self.pipeline_cards['request'].state == 'waiting':
                self._set_pipeline_status('request', 'waiting', 'Izid ni potrjen')
            self.connection_badge.setText('Izvajalnik  ·  zaprt')
            message = f'Izvajalnik se je ustavil (koda {exit_code}).'
            if prompt_save_interrupted:
                message += ' Osnutek sistemskega prompta je ohranjen.'
            self._show_runtime_alert('Izvajalnik se je ustavil.',
                                     'Seje ostanejo ohranjene. ' + message,
                                     retry_label='Znova zaženi')
            self.show_status(message, 0)
            self._new_session_after_cancel = False
            self._refresh_context_after_operation = False
            self._mark_unsent_as_unknown()
            self._set_busy(False, 'Izvajalnik je zaprt; stanje seje preveri pred nadaljevanjem.')
            self.reconnect_button.show()

    def closeEvent(self, event: QCloseEvent):
        development = getattr(self, '_development_process', None)
        if development is not None:
            path = Path.home() / '.mf-cli' / 'beyond-window-development.json'
            state = json.loads(path.read_text())
            self._save_development_state({**state, 'status': 'Ustavljeno'})
            development.kill()
        if self.client.process.state() == QProcess.ProcessState.Running:
            if self.busy or self.jobs:
                answer = QMessageBox.question(
                    self, 'Prekini opravilo?',
                    'Opravilo še poteka. Če zapreš okno, bo prekinjeno in morebitni delni poseg označen za preverjanje.',
                    QMessageBox.StandardButton.Close | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel)
                if answer != QMessageBox.StandardButton.Close:
                    event.ignore()
                    return
            self.closing = True
            self.voice.cancel()
            self._set_controls_enabled(False)
            self.activity_label.setText('Varno zaključujem …')
            self.client.request_shutdown()
            event.ignore()
            return
        self.voice.cancel()
        self.settings.setValue('window/geometry', self.saveGeometry())
        self.settings.setValue('window/state', self.saveState())
        if self.width() >= 1180 and self.system_panel_widget.isVisible():
            self.settings.setValue('window/splitter_sizes', self.workspace_splitter.sizes())
        self.settings.sync()
        event.accept()
