"""Small offscreen GUI contract tests; run with the installed PySide6 environment."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

try:
    from PySide6.QtCore import QCoreApplication, QEvent, QProcess, QSettings, Qt, QTimer
    from PySide6.QtGui import QCloseEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QCheckBox, QDialogButtonBox, QMessageBox, QPushButton
except ImportError as error:  # The backend environment intentionally has no GUI dependency.
    raise unittest.SkipTest(f'PySide6 is not installed in this Python environment: {error}')

from mf_cli_gui.main_window import CommandInput, MFCLIWindow
from mf_cli_gui.protocol_client import ProtocolClient
from mf_cli_gui.components import MessageCard, ToolCard
from mf_cli_gui.theme import DEFAULT_THEME, THEMES


class GuiWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def tearDown(self):
        # Destroy Qt widgets while the event queue and QApplication still exist.
        self.app.processEvents()
        for widget in self.app.topLevelWidgets():
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_clear_requires_confirmation_and_resets_the_active_view(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-clear-') as directory:
            settings = QSettings(str(Path(directory) / 'ui.ini'), QSettings.Format.IniFormat)
            with patch('mf_cli_gui.main_window.QSettings', return_value=settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            session = {'id': 'test-session', 'cwd': directory, 'name': 'Stalna seja'}
            window._open_session_view({**session, 'messages': [{'role': 'user', 'content': 'Old prompt'}]})
            window.input.setPlainText('Old draft')
            window._session_drafts[session['id']] = 'Old stored draft'

            with patch.object(QMessageBox, 'exec'), patch.object(QMessageBox, 'clickedButton', return_value=None), \
                 patch.object(window, 'send_command') as send:
                window._run_slash_command('/clear')
                send.assert_not_called()
            self.assertEqual(window.input.toPlainText(), 'Old draft')

            def choose_clear(dialog):
                self.assertEqual(dialog.defaultButton().text(), 'Prekliči')
                self.assertIn('skupni predpomnilnik', dialog.informativeText())
                return next(button for button in dialog.buttons() if button.text() == 'Trajno izbriši')

            with patch.object(QMessageBox, 'exec'), patch.object(QMessageBox, 'clickedButton', choose_clear), \
                 patch.object(window, 'send_command', return_value='clear') as send:
                window._run_slash_command('/clear')
                send.assert_called_once_with('session.clear', {'session_id': session['id'], 'confirmed': True})
                window.handle_event({'event': 'session.cleared', 'data': {'session': session}})
            self.assertEqual(window.session_id, session['id'])
            self.assertEqual(window.input.toPlainText(), '')
            self.assertNotIn(session['id'], window._session_drafts)
            self.assertEqual(window.transcript_layout.count(), 2)  # Hidden welcome card and stretch.

    def test_offline_status_exposes_recovery_and_narrow_panel_moves_to_toggle(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-window-') as directory:
            root = Path(directory)
            settings_path = root / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            window.show()
            window._handle_ready({
                'connected': False,
                'router_error': 'Connection refused',
                'models': [],
                'selected_model': None,
                'sessions': [],
                'skills': [],
                'cwd': str(root),
                'compaction': {},
                'web_status': 'off',
            })
            self.app.processEvents()

            self.assertTrue(window.runtime_alert.isVisible())
            self.assertIn('brez povezave', window.connection_badge.text())
            self.assertIn('ni dosegljiv', window.router_status.text().casefold())
            self.assertTrue(window.retry_router_button.isEnabled())
            self.assertTrue(window.new_session_button.isEnabled())

            window.handle_event({'event': 'context.ready', 'data': {
                'model': 'synthetic-model', 'budget': {'input': 128, 'context': 81920,
                                                       'output': 2048, 'margin': 1800,
                                                       'remaining': 77992},
                'compaction_enabled': True, 'trigger_percent': 80}})
            self.assertIn('128 / 81 920', window.context_status.text())
            self.assertEqual(window.usage_bar.value(), 0)
            window.handle_event({'event': 'context.unknown', 'data': {'error': 'synthetic unknown'}})
            self.assertIn('neznan', window.context_status.text())
            self.assertEqual(window.usage_bar.format(), 'Neznano')

            window.resize(1100, 740)
            self.app.processEvents()
            self.assertFalse(window.system_panel_widget.isVisible())
            window.system_toggle_button.setChecked(True)
            self.app.processEvents()
            self.assertTrue(window.system_panel_widget.isVisible())

            window.resize(1366, 768)
            self.app.processEvents()
            self.assertTrue(window.system_panel_widget.isVisible())
            window.close()
            self.app.processEvents()

    def test_runtime_disconnect_clears_busy_state_without_replaying_work(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-disconnect-') as directory:
            root = Path(directory)
            settings_path = root / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            window.show()
            window.ready = True
            window.busy = True
            window._new_session_after_cancel = True
            window._refresh_context_after_operation = True

            window.handle_event({'event': 'runtime.error', 'data': {'message': 'synthetic disconnect'}})

            self.assertFalse(window.busy)
            self.assertTrue(window.progress.isHidden())
            self.assertFalse(window._new_session_after_cancel)
            self.assertFalse(window._refresh_context_after_operation)
            self.assertTrue(window.runtime_alert.isVisible())
            self.assertTrue(window.reconnect_button.isVisible())
            window.close()

    def test_runtime_restart_resumes_session_and_loads_older_history(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-resume-') as directory:
            root = Path(directory)
            settings_path = root / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            window.ready = True
            window.session_id = 'session-to-resume'
            window.selected_model = 'synthetic-model'
            commands = []
            def send(command, data=None, **_kwargs):
                commands.append((command, data))
                return 'request-' + command
            window.send_command = send
            window.client.start = lambda: True

            window.restart_runtime()
            self.assertEqual(window._resume_after_runtime_id, 'session-to-resume')
            window.handle_event({'event': 'runtime.ready', 'data': {
                'connected': True,
                'models': [{'id': 'synthetic-model', 'status': 'loaded'}],
                'selected_model': 'synthetic-model',
                'sessions': [], 'skills': [], 'cwd': str(root),
                'compaction': {}, 'web_status': 'off'}})
            self.assertIn(('session.resume', {'session_id': 'session-to-resume'}), commands)

            messages = [{'role': 'user', 'content': f'message {index}'} for index in range(120)]
            window.handle_event({'event': 'session.opened', 'data': {
                'id': 'session-to-resume', 'model': 'synthetic-model', 'cwd': str(root),
                'messages': messages[100:], 'history_before': 100, 'history_page_turns': 20,
                'compaction': {}, 'available_tools': []}})
            window.handle_event({'event': 'operation.completed', 'data': {
                'operation': 'session.resume', 'status': 'completed'}})
            self.assertIn(('context.get', None), commands)
            window.handle_event({'event': 'operation.completed', 'data': {
                'operation': 'context.get', 'status': 'completed'}})

            def shown_messages():
                widgets = (window.transcript_layout.itemAt(index).widget()
                           for index in range(window.transcript_layout.count()))
                return [item.full_content() for item in widgets if isinstance(item, MessageCard)]

            self.assertEqual(shown_messages(), [m['content'] for m in messages[100:]])
            self.assertFalse(window._history_button.isHidden())
            for before in (100, 80, 60, 40, 20):
                window._history_button.click()
                self.assertEqual(commands[-1], ('session.history', {
                    'session_id': 'session-to-resume', 'before': before, 'turns': 20,
                }))
                window.handle_event({
                    'event': 'session.history', 'request_id': 'request-session.history',
                    'data': {'session_id': 'session-to-resume',
                             'messages': messages[before - 20:before], 'history_before': before - 20},
                })
                self.assertEqual(shown_messages(), [m['content'] for m in messages[before - 20:]])
            self.assertTrue(window._history_button.isHidden())
            self.assertFalse(any(command in ('turn.send', 'shell.request')
                                 for command, _data in commands))
            window.close()

    def test_command_input_keeps_shift_enter_and_separates_submit(self):
        editor = CommandInput()
        submitted = []
        editor.submit_requested.connect(lambda: submitted.append(True))
        editor.setPlainText('first')
        cursor = editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        editor.setTextCursor(cursor)

        QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(editor.toPlainText(), 'first\n')
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.assertEqual(len(submitted), 1)
        self.assertEqual(editor.toPlainText(), 'first\n')

        QTest.keyClick(editor, Qt.Key.Key_Enter, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(len(submitted), 2)

    def test_input_prefixes_route_to_agent_local_commands_and_shell(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-input-routing-') as directory:
            root = Path(directory)
            settings_path = root / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            window.ready = True
            window.session_id = 'session-1'
            turns = []
            shell = []
            commands = []
            window._send_turn = turns.append
            window._request_shell = shell.append
            window.send_command = lambda command, data=None, **_kwargs: commands.append((command, data))

            for value in ('hello', '//literal slash', '$$literal dollar', '$ pwd', '/skills'):
                window.input.setPlainText(value)
                window.submit_input()

            self.assertEqual(turns, ['hello', '/literal slash', '$literal dollar'])
            self.assertEqual(shell, ['pwd'])
            self.assertEqual(commands, [('skills.list', None)])

            window.input.setPlainText('/not-a-command')
            window.submit_input()
            self.assertIn('Neznan ukaz', window.status_bar.currentMessage())
            self.assertEqual(turns, ['hello', '/literal slash', '$literal dollar'])
            window.close()

    def test_model_command_opens_the_existing_model_picker(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-model-picker-') as directory:
            root = Path(directory)
            settings_path = root / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            opened = []
            window.model_combo.showPopup = lambda: opened.append(True)

            window._run_slash_command('/model')

            self.assertEqual(opened, [True])
            window.close()

    def test_theme_selector_changes_surfaces_and_backgrounds_and_restores_preference(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'ui.ini')
            settings = QSettings(path, QSettings.Format.IniFormat)
            settings.setValue('appearance/theme', 'unknown-theme')
            with patch('mf_cli_gui.main_window.QSettings', return_value=settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
                window.resize(1024, 720)
                window.show()
                self.assertEqual(window.theme_id, DEFAULT_THEME)
                window.input.setPlainText('Osnutek se ohrani.')
                self.assertEqual(window.theme_selector.count(), 5)
                style_variants = set()
                rendered_backgrounds = set()
                for theme_id in THEMES:
                    window.theme_selector.setCurrentIndex(window.theme_selector.findData(theme_id))
                    self.app.processEvents()
                    self.assertEqual(window.theme_id, theme_id)
                    self.assertFalse(window.transcript_content.texture.isNull())
                    style_variants.add(self.app.styleSheet())
                    background = window.transcript_content.grab().toImage()
                    rendered_backgrounds.add(tuple(background.pixel(x, background.height() - 30)
                                                   for x in range(12, 130, 9)))
                    self.assertEqual(window.input.toPlainText(), 'Osnutek se ohrani.')
                self.assertEqual(len(style_variants), 5)
                self.assertEqual(len(rendered_backgrounds), 5)
                self.assertEqual(settings.value('appearance/theme'), 'titanium')
                window.close()
                reopened = MFCLIWindow()
                self.assertEqual(reopened.theme_selector.currentData(), 'titanium')
                reopened.close()

    def test_appearance_preferences_persist_animation_toggle(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-motion-') as directory:
            settings_path = Path(directory) / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()

            self.assertTrue(window.animations_enabled)
            animated_message = window._add_message('assistant', 'Fade-in check')
            animated_tool = window._ensure_tool_card({
                'call_id': 'motion-check', 'name': 'read_file', 'arguments': {},
            })
            self.assertIsNotNone(animated_message.graphicsEffect())
            self.assertIsNotNone(animated_tool.graphicsEffect())
            self.assertEqual(animated_message._appearance_animation.duration(), 140)
            QTest.qWait(300)
            self.assertIsNone(animated_message.graphicsEffect())
            self.assertIsNone(animated_tool.graphicsEffect())

            result = {}

            def disable_motion_and_save():
                dialog = self.app.activeModalWidget()
                motion = dialog.findChild(QCheckBox, 'animationsEnabled') if dialog else None
                buttons = dialog.findChild(QDialogButtonBox) if dialog else None
                save = buttons.button(QDialogButtonBox.StandardButton.Save) if buttons else None
                if not motion or not save:
                    result['error'] = 'Animation preference or Save action is missing.'
                    if dialog:
                        dialog.reject()
                    return
                motion.setChecked(False)
                save.click()

            QTimer.singleShot(0, disable_motion_and_save)
            window.open_preferences()

            self.assertNotIn('error', result)
            self.assertFalse(window.animations_enabled)
            self.assertFalse(window.settings.value('appearance/animations_enabled', True, type=bool))
            self.assertIsNone(window._add_message('user', 'Test').graphicsEffect())
            window.close()

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                reopened = MFCLIWindow()
            self.assertFalse(reopened.animations_enabled)
            reopened.close()

    def test_stop_button_sends_runtime_cancellation(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-cancel-') as directory:
            root = Path(directory)
            settings_path = root / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            commands = []
            window.busy = True
            window.send_command = lambda command, data=None, **_kwargs: commands.append((command, data))

            window.cancel_operation()

            self.assertEqual(commands, [('turn.cancel', None)])
            self.assertEqual(window.activity_label.text(), 'Prekinjam …')
            window.close()

    def test_new_session_does_not_cancel_active_turn(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-new-during-turn-') as directory:
            root = Path(directory)
            settings = QSettings(str(root / 'ui.ini'), QSettings.Format.IniFormat)
            with patch('mf_cli_gui.main_window.QSettings', return_value=settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            window.session_id = 'role-session'
            window.selected_cwd = root
            window.jobs = {'role-session': {'state': 'running'}}
            window.ready = True
            window._set_busy(True)
            with patch.object(window, 'send_command') as send, patch.object(window, 'cancel_operation') as cancel:
                window.new_session_button.click()
                send.assert_called_once_with('session.new', {'model': None, 'cwd': str(root)},
                                             retryable=True, description='Ustvari novo sejo')
                cancel.assert_not_called()
            window.close()

    def test_busy_new_session_can_wait_without_cancelling(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-wait-session-') as directory:
            root = Path(directory)
            settings_path = root / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            window.ready = True
            window.busy = True
            cancelled = []
            window.cancel_operation = lambda: cancelled.append(True)

            def click_wait():
                dialog = QApplication.activeModalWidget()
                wait_button = next(button for button in dialog.buttons()
                                   if button.text() == 'Počakaj na zaključek')
                wait_button.click()

            QTimer.singleShot(0, click_wait)
            window.create_session()
            self.assertEqual(cancelled, [])
            self.assertFalse(window._new_session_after_cancel)
            window.busy = False
            window.close()

    def test_new_session_after_cancel_waits_for_terminal_event(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-deferred-session-') as directory:
            root = Path(directory)
            settings_path = root / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            window.ready = True
            window.busy = True
            window.selected_model = 'synthetic-model'
            window.selected_cwd = root
            cancelled = []
            commands = []
            window.cancel_operation = lambda: cancelled.append(True)
            window.send_command = lambda command, data=None, **_kwargs: commands.append((command, data))

            def click_cancel_and_create():
                dialog = QApplication.activeModalWidget()
                stop_button = next(button for button in dialog.buttons()
                                   if button.text() == 'Prekini in ustvari novo sejo')
                stop_button.click()

            QTimer.singleShot(0, click_cancel_and_create)
            window.create_session()
            self.assertTrue(window._new_session_after_cancel)
            self.assertEqual(cancelled, [True])

            window.handle_event({'event': 'operation.completed', 'data': {'status': 'cancelled'}})
            self.app.processEvents()
            self.assertFalse(window._new_session_after_cancel)
            self.assertEqual(commands[0][0], 'session.new')
            self.assertEqual(commands[0][1]['model'], 'synthetic-model')
            self.assertTrue(window.busy)
            window.busy = False
            window.close()

    def test_new_session_cancel_choice_handles_operation_finishing_in_dialog(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-finished-dialog-') as directory:
            root = Path(directory)
            settings_path = root / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            window.show()
            window.ready = True
            window.busy = True
            window.selected_model = 'synthetic-model'
            window.selected_cwd = root
            commands = []
            window.send_command = lambda command, data=None, **_kwargs: commands.append((command, data))

            def finish_then_choose_new():
                dialog = QApplication.activeModalWidget()
                window.handle_event({'event': 'operation.completed',
                                     'data': {'operation': 'turn', 'status': 'completed'}})
                stop_button = next(button for button in dialog.buttons()
                                   if button.text() == 'Prekini in ustvari novo sejo')
                stop_button.click()

            QTimer.singleShot(0, finish_then_choose_new)
            window.create_session()
            self.app.processEvents()

            self.assertEqual([command for command, _data in commands], ['session.new'])
            self.assertFalse(window._new_session_after_cancel)
            self.assertTrue(window.busy)
            window.busy = False
            window.close()

    def test_new_session_waits_for_shell_terminal_event(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-shell-session-') as directory:
            root = Path(directory)
            settings_path = root / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            window.ready = True
            window.busy = True
            window.selected_model = 'synthetic-model'
            window.selected_cwd = root
            commands = []
            window.cancel_operation = lambda: None
            window.send_command = lambda command, data=None, **_kwargs: commands.append((command, data))

            def click_cancel_and_create():
                dialog = QApplication.activeModalWidget()
                stop_button = next(button for button in dialog.buttons()
                                   if button.text() == 'Prekini in ustvari novo sejo')
                stop_button.click()

            QTimer.singleShot(0, click_cancel_and_create)
            window.create_session()
            window.handle_event({'event': 'shell.completed', 'data': {'status': 'unknown'}})
            self.app.processEvents()

            self.assertEqual(commands[0][0], 'session.new')
            self.assertFalse(window._new_session_after_cancel)
            self.assertTrue(window.busy)
            window.busy = False
            window.close()

    def test_tool_card_shows_valid_elapsed_duration_only(self):
        card = ToolCard('call-1', 'read_file', {'path': 'sample.txt'})
        card.set_result('ok', {'stdout': 'sample', 'exit_code': 0}, elapsed_ms=1540)
        self.assertEqual(card.duration.text(), '1.54 s')
        self.assertEqual(card.duration.toolTip(), 'Trajanje: 1.54 s')
        self.assertFalse(card.duration.isHidden())

        card.set_result('ok', {}, elapsed_ms=float('nan'))
        self.assertEqual(card.duration.text(), '1.54 s')

    def test_tool_card_keeps_complete_output_and_shows_its_last_five_lines(self):
        card = ToolCard('call-large', 'run_shell', {'script': 'printf output'})
        output = '\n'.join(f'line {index}' for index in range(12))
        card.append_output('stdout', output)

        self.assertEqual(card.output_text, output)
        self.assertTrue(card.details.isHidden())
        self.assertEqual(card.output.toPlainText(), '')
        card.details_button.click()
        self.assertEqual(card.output.toPlainText().splitlines(), [f'line {i}' for i in range(7, 12)])
        self.assertIn(output, card.full_transcript())
        card.set_started()
        self.assertFalse(card.executed_badge.isHidden())

    def test_assistant_card_streams_and_keeps_the_full_answer_visible(self):
        text = '\n'.join(f'vrstica {index}' for index in range(12))
        card = MessageCard('assistant', text, streaming=True)
        self.assertEqual(card.browser.toPlainText().splitlines(), [f'vrstica {i}' for i in range(12)])
        self.assertFalse(card.show_full_button.isHidden())
        card.set_content(text, final=True)
        self.assertEqual(card.content, text)
        self.assertEqual(card.browser.toPlainText().splitlines(), [f'vrstica {i}' for i in range(12)])

    def test_system_prompt_editor_submits_edits_and_reports_saved_state(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-prompt-editor-') as directory:
            settings_path = Path(directory) / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            sent = []

            def capture(command, data=None, **_kwargs):
                sent.append((command, data))
                return 'prompt-save-1'

            window.send_command = capture
            outcome = {}

            def edit_and_save():
                dialog = self.app.activeModalWidget()
                if not dialog or not hasattr(dialog, 'editor'):
                    outcome['error'] = 'Prompt editor was not opened.'
                    if dialog:
                        dialog.reject()
                    return
                dialog.editor.setPlainText('Custom user instructions.')
                dialog.save_button.click()

            QTimer.singleShot(0, edit_and_save)
            window.handle_event({'event': 'prompt.ready', 'data': {
                'system_prompt': 'Original instructions.', 'config_digest': 'a' * 64}})

            self.assertNotIn('error', outcome)
            self.assertEqual(sent, [('prompt.set', {
                'system_prompt': 'Custom user instructions.', 'expected_digest': 'a' * 64})])
            self.assertEqual(window._pending_prompt_saves['prompt-save-1'],
                             'Custom user instructions.')
            window.handle_event({'event': 'prompt.updated', 'request_id': 'prompt-save-1',
                                 'data': {'system_prompt': 'Custom user instructions.'}})
            self.assertFalse(window._pending_prompt_saves)
            self.assertIn('shranjen', window.status_bar.currentMessage())
            window.close()

    def test_transcript_separates_model_steps_tool_calls_and_final_answer(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-live-sidebar-') as directory:
            root = Path(directory)
            settings_path = root / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            window._active_turn_user_card = window._add_message('user', 'popravi skripto')
            window.handle_event({'event': 'turn.started', 'data': {'text': 'popravi skripto'}})
            window.handle_event({'event': 'text.delta', 'data': {'text': 'Odgovor v teku'}})
            response_card = window._active_model_card
            tool = {'call_id': 'call-1', 'name': 'run_shell', 'arguments': {'script': 'printf ok'}}
            window.handle_event({'event': 'tool.requested', 'data': tool})
            window.handle_event({'event': 'tool.started', 'data': tool})
            window.handle_event({'event': 'tool.output', 'data': {
                'call_id': 'call-1', 'stream': 'stdout', 'text': 'ok'}})
            window.handle_event({'event': 'tool.completed', 'data': {
                **tool, 'status': 'ok', 'result': {'stdout': 'ok', 'exit_code': 0}}})
            window._flush_stream_text()
            self.assertEqual(window._active_turn_user_card.full_content(), 'popravi skripto')
            self.assertEqual(response_card.full_content(), 'Odgovor v teku')
            self.assertIsNone(window._active_model_card)
            self.assertIn('ok', window._tool_cards['call-1'].output_text)
            self.assertFalse(window._tool_cards['call-1'].executed_badge.isHidden())
            self.assertGreaterEqual(window.tool_history_layout.indexOf(window._tool_cards['call-1']), 0)
            self.assertLess(window.transcript_layout.indexOf(window._tool_cards['call-1']), 0)
            first_tool = window._inline_tool_cards['call-1']
            self.assertIn('izhodna koda 0', first_tool.label.text())
            self.assertEqual(first_tool.property('toolKind'), 'command')
            self.assertEqual(first_tool.status.property('state'), 'complete')
            window._jump_to_tool('call-1')
            self.assertTrue(first_tool.property('focusedCall'))
            self.assertFalse(window._transcript_is_at_end())
            window._jump_to_latest()
            self.assertTrue(window._transcript_is_at_end())

            window.handle_event({'event': 'text.delta', 'data': {'text': 'Zavržen poskus'}})
            window.handle_event({'event': 'model.progress', 'data': {'kind': 'reset'}})
            window.handle_event({'event': 'text.delta', 'data': {'text': 'Nato preberem datoteko.'}})
            second_response = window._active_model_card
            read_file = {'call_id': 'call-2', 'name': 'read_file', 'arguments': {'path': 'notes.txt'}}
            window.handle_event({'event': 'tool.requested', 'data': read_file})
            window.handle_event({'event': 'tool.started', 'data': read_file})
            window.handle_event({'event': 'tool.completed', 'data': {
                **read_file, 'status': 'ok',
                'result': {'content': '\n'.join(f'file line {index}' for index in range(8)),
                           'total_lines': 8, 'start_line': 1, 'end_line': 8, 'has_more': False}}})
            file_card = window._tool_cards['call-2']
            file_card.details_button.click()
            self.assertEqual(file_card.output.toPlainText().splitlines(),
                             [f'file line {index}' for index in range(3, 8)])
            self.assertIn('file line 0', file_card.full_transcript())
            self.assertIn('total_lines', file_card.full_transcript())
            inline_file = window._inline_tool_cards['call-2']
            self.assertEqual(inline_file.output.text().splitlines(),
                             [f'file line {index}' for index in range(3, 8)])

            window.handle_event({'event': 'text.delta', 'data': {'text': 'Preverjeno.'}})
            final_card = window._active_model_card
            window.handle_event({'event': 'operation.completed', 'data': {
                'operation': 'turn', 'status': 'completed'}})
            self.assertEqual(final_card.title.text(), 'Končni odgovor')
            displayed = [response_card, first_tool, second_response, inline_file, final_card]
            indices = [window.transcript_layout.indexOf(card) for card in displayed]
            self.assertEqual(indices, sorted(set(indices)))
            with patch('mf_cli_gui.main_window.TextDialog') as dialog:
                window._show_full_turn(response_card)
            _, full_turn, _ = dialog.call_args.args
            sequence = ('popravi skripto', 'Odgovor v teku', 'Klic orodja: run_shell',
                        'Nato preberem datoteko.', 'Klic orodja: read_file', 'file line 0', 'Preverjeno.')
            positions = [full_turn.index(text) for text in sequence]
            self.assertEqual(positions, sorted(positions))
            self.assertNotIn('Zavržen poskus', full_turn)
            self.assertEqual(response_card.full_content(), 'Odgovor v teku')

            window._open_session_view({'id': 'saved', 'cwd': str(root), 'messages': [
                {'role': 'user', 'content': 'popravi skripto'},
                {'role': 'assistant', 'content': 'Odgovor v teku', 'tool_calls': [
                    {'id': 'call-1', 'function': {'name': 'run_shell', 'arguments': tool['arguments']}}]},
                {'role': 'tool', 'tool_call_id': 'call-1',
                 'content': json.dumps({'status': 'error', 'exit_code': 2, 'stderr': 'napaka'})},
                {'role': 'assistant', 'content': 'Preverjeno.'}]})
            reopened_tool = window._inline_tool_cards['call-1']
            self.assertIn('izhodna koda 2', reopened_tool.label.text())
            self.assertIn('napaka', reopened_tool.output.text())
            position = window.transcript_layout.indexOf(reopened_tool)
            self.assertEqual(window.transcript_layout.itemAt(position - 1).widget().title.text(), 'Vmesni odgovor')
            self.assertEqual(window.transcript_layout.itemAt(position + 1).widget().title.text(), 'Končni odgovor')

            window.handle_event({'event': 'turn.started', 'data': {'text': 'Preveri izhod.'}})
            window.handle_event({'event': 'tool.rejected', 'data': {
                'call_id': 'skipped', 'name': 'read_file',
                'result': {'status': 'not_started', 'error': 'Preskočeno.'}}})
            skipped = window._inline_tool_cards['skipped']
            self.assertIn('Ni se začelo', skipped.status.text())
            self.assertTrue(skipped.tool.executed_badge.isHidden())
            window.handle_event({'event': 'text.delta', 'data': {'text': 'Delni odgovor.'}})
            partial = window._active_model_card
            window.handle_event({'event': 'turn.cancelled', 'data': {}})
            self.assertEqual(partial.title.text(), 'Vmesni odgovor')
            self.assertEqual(partial.full_content(), 'Delni odgovor.')
            window.close()

    def test_session_switch_restores_inflight_transcript_and_ignores_stale_context(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / 'ui.ini'
            with patch('mf_cli_gui.main_window.QSettings',
                       return_value=QSettings(str(settings_path), QSettings.Format.IniFormat)), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            window.send_command = lambda *args, **kwargs: 'context-new'
            self.assertEqual(window.windowTitle(), 'MikroFix | Ai Workstation')
            session_a = {'id': 'a', 'messages': [], 'cwd': directory}
            session_b = {'id': 'b', 'messages': [], 'cwd': directory}
            window._open_session_view(session_a)
            window.handle_event({'event': 'command.accepted', 'request_id': 'job-a', 'session_id': 'a',
                                 'data': {'command': 'turn.send', 'job_id': 'job-a'}})
            window.handle_event({'event': 'turn.started', 'request_id': 'job-a', 'session_id': 'a',
                                 'data': {'text': 'Naloga A'}})
            window.handle_event({'event': 'text.delta', 'request_id': 'job-a', 'session_id': 'a',
                                 'data': {'text': 'Začetek A'}})
            window._open_session_view(session_b)
            window.refresh_context()
            stale = {'event': 'context.ready', 'request_id': 'context-old', 'session_id': 'b',
                     'data': {'budget': {'input': 6000, 'context': 10000}}}
            window.handle_event(stale)
            self.assertEqual(window.usage_bar.value(), 0)
            window.handle_event({**stale, 'request_id': 'context-new', 'session_id': 'a'})
            self.assertEqual(window.usage_bar.value(), 0)
            window.handle_event({**stale, 'request_id': 'context-new'})
            self.assertEqual(window.usage_bar.value(), 60)
            window.handle_event({'event': 'text.delta', 'request_id': 'job-a', 'session_id': 'a',
                                 'data': {'text': ' in nadaljevanje A'}})
            self.assertIsNone(window._active_model_card)
            window._open_session_view({**session_a, 'job_id': 'job-a'})
            self.assertEqual(window._active_model_card.full_content(), 'Začetek A in nadaljevanje A')
            self.assertEqual(window.usage_bar.value(), 0)
            window.close()

    def test_close_during_work_requires_choice_and_requests_runtime_shutdown(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-close-busy-') as directory:
            root = Path(directory)
            settings_path = root / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            window.ready = True
            window.busy = True
            window.client.process = SimpleNamespace(
                state=lambda: QProcess.ProcessState.Running)
            shutdowns = []
            window.client.request_shutdown = lambda: shutdowns.append(True)

            cancel = QCloseEvent()
            with patch('mf_cli_gui.main_window.QMessageBox.question',
                       return_value=QMessageBox.StandardButton.Cancel):
                window.closeEvent(cancel)
            self.assertFalse(cancel.isAccepted())
            self.assertFalse(window.closing)
            self.assertEqual(shutdowns, [])

            close = QCloseEvent()
            with patch('mf_cli_gui.main_window.QMessageBox.question',
                       return_value=QMessageBox.StandardButton.Close):
                window.closeEvent(close)
            self.assertFalse(close.isAccepted())
            self.assertTrue(window.closing)
            self.assertEqual(shutdowns, [True])

            window.client.process = SimpleNamespace(
                state=lambda: QProcess.ProcessState.NotRunning)
            window.busy = False
            window.close()

    def test_command_palette_shortcut_opens_and_closes_palette(self):
        with tempfile.TemporaryDirectory(prefix='mf-cli-gui-shortcut-') as directory:
            root = Path(directory)
            settings_path = root / 'ui.ini'

            def test_settings(*_args, **_kwargs):
                return QSettings(str(settings_path), QSettings.Format.IniFormat)

            with patch('mf_cli_gui.main_window.QSettings', side_effect=test_settings), \
                 patch.object(ProtocolClient, 'start', return_value=False):
                window = MFCLIWindow()
            window.show()
            window.activateWindow()
            window.input.setFocus()
            self.app.processEvents()
            opened = []

            def close_palette():
                dialog = QApplication.activeModalWidget()
                opened.append(dialog.windowTitle())
                dialog.reject()

            QTimer.singleShot(0, close_palette)
            QTest.keyClick(window.input, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(opened, ['Ukazna paleta'])
            window.close()
