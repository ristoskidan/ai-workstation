"""Presentation widgets for conversation, tool calls, and user-visible history."""

from __future__ import annotations

import json
import re
from datetime import datetime

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QFrame, QGraphicsOpacityEffect, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QPlainTextEdit, QTextBrowser, QVBoxLayout, QWidget,
)

from .theme import COLORS, font_families
from .safe_markdown import safe_markdown

LIVE_PREVIEW_LINES = 16
LIVE_PREVIEW_CHARS = 4_000
STREAM_RENDER_INTERVAL_MS = 150
TOOL_PREVIEW_LINES = 5
TOOL_PREVIEW_CHARS = 4_000
TOOL_RENDER_INTERVAL_MS = 150
TOOL_OUTPUT_STORAGE_CHARS = 256 * 1024
_CODE_BLOCK = re.compile(r'(?ms)^(`{3,}|~{3,})([^\n]*)\n(.*?)^\1[ \t]*$')


def _markdown_preserving_lines(text: str) -> str:
    return safe_markdown('\n'.join(line + '  ' if line else '' for line in text.split('\n')))


def _tail_preview(text: str, *, lines: int, chars: int) -> tuple[str, bool]:
    tail = text[-chars:]
    split_lines = tail.splitlines()
    truncated = len(text) > chars or len(split_lines) > lines
    preview = '\n'.join(split_lines[-lines:])
    return preview, truncated


def animate_appearance(widget, *, enabled: bool = True):
    """Fade in a newly added transcript card without blocking the UI thread."""
    if not enabled:
        return None

    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.82)
    widget.setGraphicsEffect(effect)
    animation = QPropertyAnimation(effect, b'opacity', widget)
    animation.setDuration(140)
    animation.setStartValue(0.82)
    animation.setEndValue(1.0)
    animation.setEasingCurve(QEasingCurve.Type.OutCubic)

    def clear_effect():
        if widget.graphicsEffect() is effect:
            widget.setGraphicsEffect(None)
        widget._appearance_animation = None

    animation.finished.connect(clear_effect)
    widget._appearance_animation = animation
    animation.start()
    return animation


class StatusIndicatorCard(QFrame):
    """Compact, accessible status row with a color-coded state light."""

    STATES = {'idle', 'waiting', 'active', 'complete', 'error', 'cancelled'}

    def __init__(self, title: str, value: str = 'Pripravljen', state: str = 'idle', parent=None):
        super().__init__(parent)
        self.title_text = title
        self.state = 'idle'
        self.setObjectName('statusIndicatorCard')
        self.setAccessibleName(title)
        row = QHBoxLayout(self)
        row.setContentsMargins(9, 5, 9, 5)
        row.setSpacing(8)
        self.title = QLabel(title)
        self.title.setObjectName('statusIndicatorTitle')
        self.title.setWordWrap(True)
        self.title.setMinimumWidth(0)
        row.addWidget(self.title, 1)
        self.value = QLabel()
        self.value.setObjectName('statusIndicatorValue')
        self.value.setWordWrap(True)
        self.value.setMinimumWidth(0)
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.value)
        self.light = QLabel('●')
        self.light.setObjectName('statusIndicatorLight')
        self.light.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.light.setAccessibleName(f'{title} lučka stanja')
        row.addWidget(self.light)
        self.set_status(state, value)

    def set_status(self, state: str, value: str):
        if state not in self.STATES:
            state = 'idle'
        self.state = state
        self.value.setText(value)
        for widget in (self.value, self.light):
            widget.setProperty('state', state)
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        description = f'{self.title_text}: {value}'
        self.setAccessibleName(description)
        self.setToolTip(description)


def _scaled_font(system_font):
    font = QFontDatabase.systemFont(system_font)
    sans, mono = font_families()
    font.setFamily(mono if system_font == QFontDatabase.SystemFont.FixedFont else sans)
    app = QApplication.instance()
    if app:
        font.setPointSizeF(float(app.property('mf_cli_font_size_pt') or font.pointSizeF()))
    return font


class PixelMotif(QWidget):
    """Small, quiet pixel-grid accent for the empty conversation state."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('pixelMotif')
        self.setAccessibleName('Pikseliziran MikroFIX vzorec')
        self.setFixedSize(180, 126)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        cell, gap, left, top = 10, 5, 4, 8
        nodes = {(0, 2), (1, 2), (2, 1), (2, 2), (2, 3), (3, 2), (4, 2),
                 (5, 1), (5, 2), (5, 3), (6, 2), (7, 2), (8, 1), (8, 2), (8, 3),
                 (9, 2), (10, 2)}
        joints = {(2, 2), (5, 2), (8, 2)}
        step = cell + gap
        painter.setPen(QPen(QColor(COLORS['border']), 2))
        painter.drawLine(left + step + cell // 2, top + 2 * step + cell // 2,
                         left + 10 * step + cell // 2, top + 2 * step + cell // 2)
        painter.drawLine(left + 2 * step + cell // 2, top + step + cell // 2,
                         left + 2 * step + cell // 2, top + 3 * step + cell // 2)
        painter.drawLine(left + 5 * step + cell // 2, top + step + cell // 2,
                         left + 5 * step + cell // 2, top + 3 * step + cell // 2)
        painter.drawLine(left + 8 * step + cell // 2, top + step + cell // 2,
                         left + 8 * step + cell // 2, top + 3 * step + cell // 2)
        colors = (COLORS['neutral'], COLORS['blue'], COLORS['turquoise'])
        for index, (column, row) in enumerate(sorted(nodes, key=lambda point: (point[1], point[0]))):
            color = QColor(COLORS['turquoise'] if (column, row) in joints else colors[index % len(colors)])
            if (column + row) % 3 == 0:
                color.setAlpha(170)
            painter.fillRect(left + column * step, top + row * step, cell, cell, color)
        painter.end()


class _PaletteFilter(QLineEdit):
    move_selection = Signal(int)
    accept_selection = Signal()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Up:
            self.move_selection.emit(-1)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Down:
            self.move_selection.emit(1)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.accept_selection.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class CommandPaletteDialog(QDialog):
    """Filter and choose one of the GUI commands supported by this version."""

    COMMANDS = (
        ('/model', 'Izberi in preveri lokalni model'),
        ('/skills', 'Prikaži razpoložljive veščine'),
        ('/context', 'Preveri dejanski kontekst'),
        ('/p00', 'Beyond the Window · bralni pregled faze P00'),
        ('/p00 run', 'Beyond the Window · izvedi popis orodij P00'),
        ('/development start', 'Beyond the Window · poveži sejo in zaženi'),
        ('/development stop', 'Beyond the Window · ustavi izvajanje'),
        ('/development resume', 'Beyond the Window · nadaljuj'),
        ('/development status', 'Beyond the Window · odpri shranjeni rezultat'),
        ('/goal', 'Pokaže ali nastavi trajni cilj seje'),
        ('/plan', 'Preklopi med načrtovanjem in izvajanjem'),
        ('/compact', 'Prikaži ali spremeni samodejni prag'),
        ('/compact now', 'Ročno strni pogovor, zgodovina ostane shranjena'),
        ('/new', 'Začni novo sejo'),
        ('/resume', 'Odpri shranjeno sejo'),
        ('/rename', 'Preimenuj trenutno sejo'),
        ('/clear', 'Izprazni sejo, projektni pomnilnik in skupni predpomnilnik'),
        ('/prompt', 'Uredi in shrani sistemski prompt'),
        ('/status', 'Osveži stanje izvajalnika'),
        ('/help', 'Pokaži pomoč in bližnjice'),
        ('/exit', 'Varno zapri aplikacijo'),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.command = None
        self.setWindowTitle('Ukazna paleta')
        self.setMinimumSize(520, 430)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('Izberi ukaz; začni tipkati za filtriranje.'))
        self.filter = _PaletteFilter()
        self.filter.setPlaceholderText('Išči ukaz …')
        self.filter.setAccessibleName('Iskanje ukazov')
        layout.addWidget(self.filter)
        self.items = QListWidget()
        self.items.setAccessibleName('Podprti ukazi')
        layout.addWidget(self.items, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.run_button = buttons.addButton('Izberi ukaz', QDialogButtonBox.ButtonRole.AcceptRole)
        self.run_button.setObjectName('primaryAction')
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self._accept_current)
        layout.addWidget(buttons)
        self.filter.textChanged.connect(self._populate)
        self.filter.move_selection.connect(self._move_selection)
        self.filter.accept_selection.connect(self._accept_current)
        self.items.itemActivated.connect(lambda _item: self._accept_current())
        self._populate('')
        self.filter.setFocus()

    def _populate(self, query: str):
        needle = query.strip().casefold()
        self.items.clear()
        for command, description in self.COMMANDS:
            if needle and needle not in (command + ' ' + description).casefold():
                continue
            item = QListWidgetItem(f'{command}  —  {description}')
            item.setData(Qt.ItemDataRole.UserRole, command)
            self.items.addItem(item)
        self.items.setCurrentRow(0 if self.items.count() else -1)
        self.run_button.setEnabled(self.items.count() > 0)

    def _move_selection(self, delta: int):
        count = self.items.count()
        if count:
            self.items.setCurrentRow(min(count - 1, max(0, self.items.currentRow() + delta)))

    def _accept_current(self):
        item = self.items.currentItem()
        if item:
            self.command = item.data(Qt.ItemDataRole.UserRole)
            self.accept()


class MessageCard(QFrame):
    show_full_requested = Signal(object)

    def __init__(self, role: str, content: str = '', *, streaming: bool = False, parent=None):
        super().__init__(parent)
        self.role = role
        self.content = content
        self.display_content = content
        self.streaming = streaming
        self.preview_lines: int | None = None
        self.preview_chars = LIVE_PREVIEW_CHARS
        self.preview_truncated = False
        self._preview_height = 0
        self.full_content_provider = None
        self.setObjectName({'user': 'messageCardUser', 'assistant': 'messageCardAssistant',
                            'summary': 'messageCardSummary'}.get(role, 'messageCardAssistant'))
        self.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(6)
        header = self.header = QHBoxLayout()
        self.title = QLabel({'user': 'Ti', 'assistant': 'Odgovor', 'summary': 'Povzetek starejšega poteka'}.get(role, 'Sporočilo'))
        self.title.setObjectName('sectionTitle')
        header.addWidget(self.title)
        header.addStretch(1)
        self.state = QLabel('Odgovor v teku' if streaming else '')
        self.state.setObjectName('muted')
        header.addWidget(self.state)
        self.copy_button = QPushButton('Kopiraj')
        self.copy_button.setFixedWidth(82)
        self.copy_button.setAccessibleName('Kopiraj besedilo sporočila')
        self.copy_button.clicked.connect(self.copy_text)
        header.addWidget(self.copy_button)
        self.copy_code_button = QPushButton('Kopiraj kodo')
        self.copy_code_button.setAccessibleName('Kopiraj kodo iz sporočila')
        self.copy_code_button.clicked.connect(self.copy_code)
        self.copy_code_button.hide()
        header.addWidget(self.copy_code_button)
        self.show_full_button = QPushButton('Pokaži vse')
        self.show_full_button.setAccessibleName('Pokaži celoten potek te naloge')
        self.show_full_button.clicked.connect(lambda: self.show_full_requested.emit(self))
        self.show_full_button.hide()
        header.addWidget(self.show_full_button)
        layout.addLayout(header)
        self.browser = QTextBrowser()
        self.browser.setOpenLinks(False)
        self.browser.setOpenExternalLinks(False)
        self.browser.setSearchPaths([])
        self.browser.anchorClicked.connect(lambda _url: None)
        self.browser.setFrameShape(QFrame.Shape.NoFrame)
        self.browser.setMinimumHeight(54)
        self.browser.setMaximumHeight(16777215)
        self.browser.setStyleSheet('background: transparent; border: 0; padding: 0;')
        layout.addWidget(self.browser)
        self._preview_scroll_timer = QTimer(self)
        self._preview_scroll_timer.setSingleShot(True)
        self._preview_scroll_timer.timeout.connect(self._scroll_preview_to_latest)
        self.refresh_font()
        self.set_content(content, final=not streaming)

    def refresh_font(self):
        self.browser.document().setDefaultFont(_scaled_font(QFontDatabase.SystemFont.GeneralFont))
        fixed = _scaled_font(QFontDatabase.SystemFont.FixedFont)
        self.browser.document().setDefaultStyleSheet(
            f'pre, code {{ font-family: "{fixed.family()}"; font-size: {fixed.pointSizeF():g}pt; }} '
            f'pre {{ background-color: {COLORS["graphite"]}; color: {COLORS["graphite_text"]}; '
            'padding: 8px; border-radius: 5px; }}')
        self.show_full_button.setVisible(self.role == 'assistant')
        if self.streaming:
            self.browser.setPlainText(self.display_content)
        else:
            self.browser.setMarkdown(_markdown_preserving_lines(self.display_content))
        if self.preview_lines is None:
            QTimer.singleShot(0, self._fit_text)
        else:
            self._fit_preview()

    def add_playback(self, play):
        button = QPushButton('Preberi')
        button.setAccessibleName('Predvajaj končni odgovor')
        button.clicked.connect(lambda: play(self.full_content()))
        self.header.insertWidget(self.header.indexOf(self.copy_button), button)

    def set_content(self, content: str, *, final: bool, preview_lines: int | None = None,
                    preview_chars: int = LIVE_PREVIEW_CHARS):
        self.content = content
        self.preview_lines = preview_lines
        self.preview_chars = preview_chars
        self.streaming = not final
        if preview_lines is None:
            self.display_content = content
            self.preview_truncated = False
        else:
            self.display_content, self.preview_truncated = _tail_preview(
                content, lines=preview_lines, chars=preview_chars)
        if self.streaming:
            self.state.setText('Odgovor v teku · starejši del skrit' if self.preview_truncated
                               else 'Odgovor v teku')
            self.copy_code_button.hide()
        else:
            self.state.setText('Prikazan je zadnji del' if self.preview_truncated else '')
            self.copy_code_button.setVisible(bool(_CODE_BLOCK.search(content)))
            self.full_content_provider = None
        self.show_full_button.setVisible(self.role == 'assistant')
        if final:
            self.browser.setMarkdown(_markdown_preserving_lines(self.display_content))
        else:
            self.browser.setPlainText(self.display_content)
        if preview_lines is None:
            QTimer.singleShot(0, self._fit_text)
        else:
            self._fit_preview()

    def set_live_preview(self, text: str, *, truncated: bool):
        self.content = text
        self.display_content, tail_truncated = _tail_preview(
            text, lines=LIVE_PREVIEW_LINES, chars=LIVE_PREVIEW_CHARS)
        self.preview_lines = LIVE_PREVIEW_LINES
        self.preview_chars = LIVE_PREVIEW_CHARS
        self.preview_truncated = truncated or tail_truncated
        self.streaming = True
        self.state.setText('Odgovor v teku · starejši del skrit' if self.preview_truncated
                           else 'Odgovor v teku')
        self.copy_code_button.hide()
        self.show_full_button.setVisible(self.role == 'assistant')
        self.browser.setPlainText(self.display_content)
        self._fit_preview()

    def full_content(self) -> str:
        if callable(self.full_content_provider):
            return self.full_content_provider()
        return self.content

    def _fit_preview(self):
        lines = self.preview_lines or LIVE_PREVIEW_LINES
        height = self.browser.fontMetrics().lineSpacing() * lines + 22
        height = max(64, height)
        if height != self._preview_height:
            self.browser.setFixedHeight(height)
            self._preview_height = height
        # Replacing the document resets its scroll position. Wrapped lines
        # can still overflow even when the text contains few line breaks.
        self._preview_scroll_timer.start(0)

    def _scroll_preview_to_latest(self):
        if self.preview_lines is None:
            return
        bar = self.browser.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _fit_text(self):
        # A full-text fit may have been queued before streaming began.
        if self.preview_lines is not None:
            return
        width = self.browser.viewport().width()
        if width > 80:
            self.browser.document().setTextWidth(width - 12)
        height = int(self.browser.document().size().height()) + 18
        self.browser.setFixedHeight(max(64, height))

    def copy_text(self):
        QApplication.clipboard().setText(self.full_content())
        self.copy_button.setText('Kopirano')
        QTimer.singleShot(1200, lambda: self.copy_button.setText('Kopiraj'))

    def copy_code(self):
        blocks = [(match.group(2).strip(), match.group(3).rstrip('\n'))
                  for match in _CODE_BLOCK.finditer(self.full_content())]
        if not blocks:
            return
        if len(blocks) == 1:
            index = 0
        else:
            labels = [f'Blok {i + 1}' + (f' · {language}' if language else '')
                      for i, (language, _code) in enumerate(blocks)]
            selected, accepted = QInputDialog.getItem(self, 'Kopiraj kode',
                                                       'Izberi blok kode:', labels, 0, False)
            if not accepted:
                return
            index = labels.index(selected)
        QApplication.clipboard().setText(blocks[index][1])
        self.copy_code_button.setText('Koda kopirana')
        QTimer.singleShot(1400, lambda: self.copy_code_button.setText('Kopiraj kodo'))


class ToolCard(QFrame):
    def __init__(self, call_id: str, name: str, arguments: dict | str, parent=None):
        super().__init__(parent)
        self.call_id = call_id
        self.name = name
        self.arguments = arguments
        self._output_text_cache = ''
        self._output_preview_source = ''
        self.output_truncated = False
        self._output_render_timer = QTimer(self)
        self._output_render_timer.setSingleShot(True)
        self._output_render_timer.setInterval(TOOL_RENDER_INTERVAL_MS)
        self._output_render_timer.timeout.connect(self._flush_output_preview)
        self.result_metadata = ''
        self.has_streamed_output = False
        self.requested_at = datetime.now().astimezone().strftime('%H:%M:%S')
        self.started_at: str | None = None
        self.completed_at: str | None = None
        self.elapsed_ms: int | float | None = None
        self.status_value = 'waiting'
        self.setObjectName('toolCard')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 10)
        layout.setSpacing(6)
        header = QVBoxLayout()
        title_row = QHBoxLayout()
        icon = QLabel('↳')
        icon.setStyleSheet(f'color: {COLORS["blue"]}; font-size: 16pt; font-weight: 700;')
        title_row.addWidget(icon)
        self.title = QLabel(name)
        self.title.setObjectName('sectionTitle')
        self.title.setMinimumWidth(0)
        title_row.addWidget(self.title, 1)
        self.status = QLabel('◦ Pripravljeno')
        self.status.setObjectName('toolStatus')
        self.status.setProperty('state', 'waiting')
        title_row.addWidget(self.status)
        header.addLayout(title_row)

        meta_row = QHBoxLayout()
        self.executed_badge = QLabel('Klic izveden')
        self.executed_badge.setObjectName('successBadge')
        self.executed_badge.setToolTip('Klic orodja je bil izveden.')
        self.executed_badge.hide()
        meta_row.addWidget(self.executed_badge)
        self.duration = QLabel('')
        self.duration.setObjectName('muted')
        self.duration.hide()
        meta_row.addWidget(self.duration)
        meta_row.addStretch(1)
        header.addLayout(meta_row)

        action_row = QHBoxLayout()
        self.details_button = QPushButton('Podrobnosti')
        self.details_button.setObjectName('quietAction')
        self.details_button.setCheckable(True)
        self.details_button.setAccessibleName(f'Prikaži argumente in izhod orodja {name}')
        self.details_button.toggled.connect(self._toggle_details)
        action_row.addWidget(self.details_button)
        self.copy_button = QPushButton('Kopiraj')
        self.copy_button.setFixedWidth(82)
        self.copy_button.setAccessibleName(f'Kopiraj celoten izhod orodja {name}')
        self.copy_button.setToolTip('Kopiraj celoten izhod orodja')
        self.copy_button.clicked.connect(self.copy_output)
        action_row.addWidget(self.copy_button)
        action_row.addStretch(1)
        header.addLayout(action_row)
        layout.addLayout(header)
        self.details = QFrame()
        self.details.setObjectName('toolDetails')
        detail_layout = QVBoxLayout(self.details)
        detail_layout.setContentsMargins(0, 4, 0, 0)
        detail_layout.setSpacing(7)
        arguments_label = QLabel('Argumenti')
        arguments_label.setObjectName('muted')
        detail_layout.addWidget(arguments_label)
        self.args_view = QPlainTextEdit()
        self.args_view.setReadOnly(True)
        self.args_view.setMinimumHeight(46)
        self.args_view.setMaximumHeight(150)
        self.args_view.setAccessibleName(f'Argumenti orodja {name}')
        self.args_view.setPlaceholderText('Brez argumentov')
        self.args_view.setPlainText(arguments if isinstance(arguments, str) else
                                    json.dumps(arguments, ensure_ascii=False, indent=2))
        mono = _scaled_font(QFontDatabase.SystemFont.FixedFont)
        self.args_view.setFont(mono)
        detail_layout.addWidget(self.args_view)
        output_label = QLabel(f'Izhod · zadnjih {TOOL_PREVIEW_LINES} vrstic')
        output_label.setObjectName('muted')
        detail_layout.addWidget(output_label)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setMinimumHeight(96)
        self.output.setMaximumHeight(380)
        self.output.setFont(mono)
        self.output.setPlaceholderText('Čakam na rezultat orodja …')
        detail_layout.addWidget(self.output)
        layout.addWidget(self.details)
        self.details.hide()

    def _toggle_details(self, expanded: bool):
        self.details.setVisible(expanded)
        self.details_button.setText('Skrij' if expanded else 'Podrobnosti')
        self.details_button.setAccessibleName(
            f'{"Skrij" if expanded else "Prikaži"} argumente in izhod orodja {self.name}')
        if expanded:
            self._flush_output_preview()

    def append_output(self, stream: str, text: str):
        prefix = '[stderr] ' if stream == 'stderr' else ''
        chunk = prefix + text
        combined = self._output_text_cache + chunk
        if len(combined) > TOOL_OUTPUT_STORAGE_CHARS:
            self.output_truncated = True
            combined = combined[-TOOL_OUTPUT_STORAGE_CHARS:]
        self._output_text_cache = combined
        self._output_preview_source = (self._output_preview_source + chunk)[-TOOL_PREVIEW_CHARS:]
        self.has_streamed_output = True
        if not self._output_render_timer.isActive():
            self._output_render_timer.start()
        self._set_status('● Izvaja se', 'active', 'running')

    @property
    def output_text(self) -> str:
        if self.output_truncated:
            return '[Starejši del izhoda je izpuščen zaradi omejitve pomnilnika.]\n' + self._output_text_cache
        return self._output_text_cache

    @output_text.setter
    def output_text(self, text: str):
        if len(text) > TOOL_OUTPUT_STORAGE_CHARS:
            self.output_truncated = True
            text = text[-TOOL_OUTPUT_STORAGE_CHARS:]
        self._output_text_cache = text
        self._output_preview_source = text[-TOOL_PREVIEW_CHARS:]

    def _flush_output_preview(self):
        self._render_output()

    def _render_output(self):
        if not self.details_button.isChecked():
            return
        preview, _ = _tail_preview(self._output_preview_source,
                                   lines=TOOL_PREVIEW_LINES, chars=TOOL_PREVIEW_CHARS)
        self.output.setPlainText(preview)
        cursor = self.output.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.output.setTextCursor(cursor)

    def set_started(self):
        self.started_at = self.started_at or datetime.now().astimezone().strftime('%H:%M:%S')
        self._set_status('● Izvaja se', 'active', 'running')
        self.executed_badge.show()

    def _set_status(self, text: str, state: str, value: str):
        self.status.setText(text)
        self.status.setProperty('state', state)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status_value = value

    def refresh_font(self):
        mono = _scaled_font(QFontDatabase.SystemFont.FixedFont)
        self.args_view.setFont(mono)
        self.output.setFont(mono)

    def set_result(self, status: str, result: dict, elapsed_ms: int | float | None = None):
        self._output_render_timer.stop()
        self._flush_output_preview()
        self.output_truncated = self.output_truncated or bool(result.get('truncated'))
        labels = {
            'ok': ('✓ Končano', 'complete', 'complete'),
            'error': ('! Napaka', 'error', 'error'),
            'invalid': ('! Neveljaven klic', 'error', 'error'),
            'not_started': ('— Ni se začelo', 'waiting', 'not_started'),
            'unknown': ('? Izid neznan', 'waiting', 'unknown'),
        }
        label, state, value = labels.get(status, (status, 'waiting', status))
        if status == 'ok' and self.output_truncated:
            label = '✓ Končano · izhod omejen'
        self._set_status(label, state, value)
        self.completed_at = datetime.now().astimezone().strftime('%H:%M:%S')
        self.elapsed_ms = elapsed_ms
        if (isinstance(elapsed_ms, (int, float)) and not isinstance(elapsed_ms, bool)
                and 0 <= elapsed_ms <= 604_800_000):
            self.duration.setText(f'{elapsed_ms / 1000:.2f} s')
            self.duration.setToolTip(f'Trajanje: {elapsed_ms / 1000:.2f} s')
            self.duration.show()
        output_parts = []
        consumed = set()
        for key in ('stdout', 'stderr', 'content', 'diff', 'error'):
            value = result.get(key)
            if isinstance(value, str) and value:
                output_parts.append((f'[{key}]\n' if key in ('stderr', 'error') else '') + value)
                consumed.add(key)
            elif isinstance(value, list):
                text_blocks = [str(item.get('text', '')) if isinstance(item, dict) else str(item)
                               for item in value]
                text = '\n'.join(item for item in text_blocks if item)
                if text:
                    output_parts.append(text)
                    consumed.add(key)
        if not output_parts and isinstance(result.get('entries'), list):
            output_parts.append('\n'.join(str(entry) for entry in result['entries']))
            consumed.add('entries')
        if not output_parts:
            consumed.update(key for key in result if key != 'runtime_feedback')
        details = {key: value for key, value in result.items()
                   if key not in consumed and key != 'runtime_feedback'}
        if self.has_streamed_output and (result.get('stdout') or result.get('stderr')):
            details['status'] = status
            details['exit_code'] = result.get('exit_code')
        self.result_metadata = json.dumps(details, ensure_ascii=False, indent=2, default=str) if details else ''
        if not self._output_text_cache:
            self.output_text = '\n\n'.join(output_parts) or json.dumps(
                result, ensure_ascii=False, indent=2, default=str)
        self._output_preview_source = self.output_text[-TOOL_PREVIEW_CHARS:]
        self._render_output()

    def full_transcript(self) -> str:
        arguments = self.arguments if isinstance(self.arguments, str) else json.dumps(
            self.arguments, ensure_ascii=False, indent=2, default=str)
        details = [f'Klic orodja: {self.name}', f'ID: {self.call_id}',
                   f'Stanje: {self.status_value}', f'Zabeleženo: {self.requested_at}']
        if self.started_at:
            details.append(f'Začelo se je: {self.started_at}')
        if self.completed_at:
            details.append(f'Zaključilo se je: {self.completed_at}')
        if self.elapsed_ms is not None:
            details.append(f'Trajanje: {self.elapsed_ms} ms')
        transcript = ('\n'.join(details) + f'\nArgumenti:\n{arguments}\n\nIzhod:\n{self.output_text}')
        if self.result_metadata:
            transcript += '\n\nPodatki rezultata:\n' + self.result_metadata
        return transcript

    def copy_output(self):
        QApplication.clipboard().setText(self.output_text)
        self.copy_button.setText('Kopirano')
        QTimer.singleShot(1200, lambda: self.copy_button.setText('Kopiraj'))


class InlineToolCard(QFrame):
    """Compact transcript view of the same call shown in the sidebar."""

    def __init__(self, tool: ToolCard, parent=None):
        super().__init__(parent)
        self.tool = tool
        self.setObjectName('toolCard')
        kind = {'run_command': 'command', 'run_shell': 'command', 'read_file': 'read',
                'list_files': 'read', 'search_files': 'read', 'git_diff': 'read',
                'create_file': 'write', 'replace_text': 'write'}.get(tool.name, 'other')
        self.setProperty('toolKind', kind)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 10)
        row = QHBoxLayout()
        self.label = QLabel()
        self.label.setObjectName('sectionTitle')
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)
        row.addWidget(self.label, 1)
        details = QPushButton('Podrobnosti')
        details.clicked.connect(self.show_details)
        row.addWidget(details)
        layout.addLayout(row)
        self.status = QLabel()
        self.status.setObjectName('toolStatus')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.output = QLabel()
        self.output.setTextFormat(Qt.TextFormat.PlainText)
        self.output.setWordWrap(True)
        self.output.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.output)
        self.update_preview()

    def update_preview(self, result=None):
        arguments = self.tool.arguments
        if isinstance(arguments, dict):
            target = next((arguments[key] for key in ('path', 'query', 'argv', 'script', 'name')
                           if arguments.get(key)), '')
            if 'start_line' in arguments or 'end_line' in arguments:
                target = f'{target} · vrstice {arguments.get("start_line", 1)}–{arguments.get("end_line", "…")}'
        else:
            target = arguments
        target = ' '.join(str(target).split())
        if len(target) > 140:
            target = target[:139] + '…'
        title = self.tool.name
        if target:
            title += f' · {target}'
        if isinstance(result, dict) and isinstance(result.get('exit_code'), int):
            title += f' · izhodna koda {result["exit_code"]}'
        self.label.setText(title)
        self.status.setText(self.tool.status.text())
        self.status.setProperty('state', self.tool.status.property('state'))
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        preview, _ = _tail_preview(self.tool.output_text, lines=TOOL_PREVIEW_LINES, chars=1000)
        self.output.setText(preview)
        self.output.setVisible(bool(preview))

    def show_details(self):
        TextDialog('Podrobnosti klica orodja', self.tool.full_transcript(), self).exec()


class TextDialog(QDialog):
    def __init__(self, title: str, text: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(780, 620)
        layout = QVBoxLayout(self)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(text)
        view.setFont(_scaled_font(QFontDatabase.SystemFont.FixedFont))
        layout.addWidget(view)
        buttons = QHBoxLayout()
        copy = QPushButton('Kopiraj vse')
        copy.setObjectName('secondaryAction')
        copy.clicked.connect(lambda: QApplication.clipboard().setText(text))
        buttons.addWidget(copy)
        buttons.addStretch(1)
        close = QPushButton('Zapri')
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)


class SystemPromptDialog(QDialog):
    def __init__(self, system_prompt: str, *, notice: str = '', parent=None):
        super().__init__(parent)
        self.setWindowTitle('Uredi sistemski prompt')
        self.resize(780, 620)
        self.setMinimumSize(620, 460)
        layout = QVBoxLayout(self)
        description = QLabel(
            'Ta globalna navodila se uporabljajo pri naslednjih zahtevah modelu. '
            'Zgodovina seje in veščine se nalagajo ločeno. Če odstraniš naslov '
            '»Dogovor izvajanja orodij«, izvajalnik doda standardna pravila za orodja.')
        description.setWordWrap(True)
        description.setObjectName('muted')
        layout.addWidget(description)
        self.notice = QLabel(notice)
        self.notice.setWordWrap(True)
        self.notice.setObjectName('warningText')
        self.notice.setStyleSheet(f'color: {COLORS["amber"]};')
        self.notice.setVisible(bool(notice))
        layout.addWidget(self.notice)
        self.editor = QPlainTextEdit()
        self.editor.setAccessibleName('Urejanje sistemskega prompta')
        self.editor.setPlaceholderText('Sistemska navodila …')
        self.editor.setPlainText(system_prompt)
        self.editor.setFont(_scaled_font(QFontDatabase.SystemFont.FixedFont))
        layout.addWidget(self.editor, 1)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.save_button = self.buttons.button(QDialogButtonBox.StandardButton.Save)
        self.save_button.setText('Shrani prompt')
        self.save_button.setObjectName('primaryAction')
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Prekliči')
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.editor.textChanged.connect(self._update_save_button)
        self._update_save_button()

    @property
    def prompt_text(self) -> str:
        return self.editor.toPlainText()

    def _update_save_button(self):
        self.save_button.setEnabled(bool(self.prompt_text.strip()))

