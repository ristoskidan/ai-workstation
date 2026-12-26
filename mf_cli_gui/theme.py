"""MikroFIX visual tokens and the shared dark Qt theme for MF-CLI."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import QApplication, QScrollArea, QWidget

RESOURCES = Path(__file__).parent / 'resources'

# The first five values are the approved MikroFIX identity colors. The other
# entries are supporting graphite surfaces and readable text colors.
COLORS = {
    'neutral': '#929CAA',
    'blue': '#4EA3E3',
    'turquoise': '#35C9C1',
    'amber': '#F2B84B',
    'coral': '#FF6B67',
    'background': '#19191A',
    'surface': '#232324',
    'surface_raised': '#303031',
    'surface_hover': '#3D3D3F',
    'surface_deep': '#141415',
    'activity': '#1B1B1C',
    'border': '#525254',
    'metal_edge': '#777779',
    'text': '#E8EDF2',
    'muted': '#B2B2B5',
    'selection': '#464648',
    'warning_surface': '#302A1D',
    'error_surface': '#302224',
    'graphite': '#202021',
    'graphite_text': '#E8EDF2',
}


@dataclass(frozen=True)
class Theme:
    label: str
    background: str
    finish: str
    surfaces: dict[str, str] = field(default_factory=dict)


DEFAULT_THEME = 'oil_slick'
THEMES = {
    DEFAULT_THEME: Theme('Oljni preliv', 'weave', 'iridescent'),
    'carbon_matrix': Theme('Carbon Matrix', 'wallpaper', 'steel', {
        'background': '#111820', 'surface': '#182027', 'surface_raised': '#26323C',
        'activity': '#131B23', 'border': '#465764', 'selection': '#314857',
    }),
    'graphite': Theme('Grafit', 'dots', 'matte', {
        'background': '#151516', 'surface': '#202022', 'surface_raised': '#2B2B2D',
        'activity': '#171719', 'border': '#49494B', 'selection': '#3B3B40',
    }),
    'blueprint': Theme('Tehnični načrt', 'grid', 'cyan', {
        'background': '#102226', 'surface': '#172C30', 'surface_raised': '#1D3A3E',
        'activity': '#13272A', 'border': '#395D60', 'selection': '#285050',
    }),
    'titanium': Theme('Brušeni titan', 'brush', 'titanium', {
        'background': '#24272A', 'surface': '#2C3033', 'surface_raised': '#3D4247',
        'activity': '#202426', 'border': '#5E666E', 'selection': '#47525E',
    }),
}


def theme_background(theme_id: str) -> QPixmap:
    theme = THEMES[theme_id]
    if theme.background == 'wallpaper':
        return QPixmap(str(RESOURCES / 'carbon-matrix-blue.png'))
    if theme.background == 'weave':
        texture = QPixmap(str(RESOURCES / 'carbon-fiber.png'))
        if not texture.isNull():
            with QPainter(texture) as painter:
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
                painter.fillRect(texture.rect(), QColor(0, 10, 26))
        return texture

    size = {'dots': 16, 'grid': 64, 'brush': 64}[theme.background]
    texture = QPixmap(size, size)
    texture.fill(QColor(theme.surfaces['background']))
    with QPainter(texture) as painter:
        if theme.background == 'dots':
            painter.setPen(QColor('#353537'))
            painter.drawPoint(4, 4)
            painter.drawPoint(12, 12)
        elif theme.background == 'grid':
            for offset in range(0, size, 16):
                painter.setPen(QColor('#294345' if offset == 0 else '#1C3134'))
                painter.drawLine(offset, 0, offset, size - 1)
                painter.drawLine(0, offset, size - 1, offset)
        else:
            for row in range(size):
                tone = 31 + (row * 13 % 17)
                painter.setPen(QColor(tone, tone + 3, tone + 6))
                painter.drawLine(0, row, size - 1, row)
    return texture


class ThemeCanvas(QWidget):
    def __init__(self, theme_id, texture, *, scroll: QScrollArea | None = None):
        super().__init__()
        self.scroll = scroll
        self.set_theme(theme_id, texture)
        if scroll:
            scroll.verticalScrollBar().valueChanged.connect(lambda _value: self.update())
            scroll.horizontalScrollBar().valueChanged.connect(lambda _value: self.update())

    def set_theme(self, theme_id, texture):
        theme = THEMES[theme_id]
        self.texture = texture
        self.cover = theme.background == 'wallpaper'
        self.base = QColor(theme.surfaces.get('background', COLORS['background']))
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            if self.texture.isNull():
                painter.fillRect(event.rect(), self.base)
            elif self.cover:
                target = self.rect()
                if self.scroll:
                    viewport = self.scroll.viewport()
                    target = QRect(self.mapFrom(viewport, QPoint()), viewport.size())
                if target.isEmpty():
                    return
                width, height = self.texture.width(), self.texture.height()
                ratio = target.width() / target.height()
                crop_width = min(width, round(height * ratio))
                crop_height = min(height, round(width / ratio))
                source = QRect((width - crop_width) // 2, (height - crop_height) // 2,
                               crop_width, crop_height)
                painter.drawPixmap(target, self.texture, source)
            else:
                painter.drawTiledPixmap(self.rect(), self.texture)


def _font_family(candidates: tuple[str, ...], fallback: str) -> str:
    families = {family.casefold(): family for family in QFontDatabase.families()}
    return next((families[name.casefold()] for name in candidates if name.casefold() in families), fallback)


def font_families() -> tuple[str, str]:
    return (_font_family(('Noto Sans', 'DejaVu Sans', 'Liberation Sans'), 'Sans Serif'),
            _font_family(('JetBrains Mono', 'DejaVu Sans Mono', 'Liberation Mono'), 'Monospace'))


def _theme_surface(colors: dict, finish: str, base: str, strength: float) -> str:
    """Blend approved accent colors into uneven bands on the graphite base."""
    graphite = QColor(colors[base])
    if finish == 'matte':
        return graphite.name()
    bands = {
        'iridescent': (
            (0.00, 'neutral', 0.07), (0.10, 'blue', 0.25), (0.25, 'turquoise', 0.18),
            (0.38, 'neutral', 0.06), (0.53, 'turquoise', 0.19), (0.61, 'neutral', 0.18),
            (0.73, 'blue', 0.24), (0.86, 'turquoise', 0.15), (1.00, 'neutral', 0.06),
        ),
        'steel': ((0, 'neutral', 0.25), (0.22, 'neutral', 0.15), (0.44, 'blue', 0.12),
                  (0.52, 'neutral', 0.04), (1, 'neutral', 0.02)),
        'cyan': ((0, 'turquoise', 0.20), (0.33, 'turquoise', 0.10),
                 (0.84, 'blue', 0.05), (1, 'blue', 0.12)),
        'titanium': ((0, 'neutral', 0.29), (0.31, 'neutral', 0.10), (0.47, 'neutral', 0.30),
                     (0.54, 'neutral', 0.07), (1, 'neutral', 0.02)),
    }[finish]
    stops = []
    for position, name, opacity in bands:
        accent = QColor(colors[name])
        amount = strength * opacity
        channels = [round(base_channel + (accent_channel - base_channel) * amount)
                    for base_channel, accent_channel in zip(graphite.getRgb()[:3], accent.getRgb()[:3])]
        stops.append(f'stop:{position:g} {QColor(*channels).name()}')
    direction = 'x2:0, y2:1' if finish in ('steel', 'titanium') else 'x2:1, y2:0.78'
    return f'qlineargradient(x1:0, y1:0, {direction}, ' + ', '.join(stops) + ')'


def apply_theme(app: QApplication, *, font_size_pt: float = 11, theme_id: str = DEFAULT_THEME) -> None:
    """Apply the shared, DPI-friendly dark palette and widget styling."""
    font_size_pt = min(16.0, max(10.0, float(font_size_pt)))
    scale = font_size_pt / 11.0
    point = lambda value: f'{value * scale:.1f}'.rstrip('0').rstrip('.')
    sans, mono = font_families()
    theme = THEMES[theme_id]
    colors = {**COLORS, **theme.surfaces}
    metal = _theme_surface(colors, theme.finish, 'surface', 0.85)
    raised_metal = _theme_surface(colors, theme.finish, 'surface_raised', 1.15)
    subdued_metal = _theme_surface(colors, theme.finish, 'surface', 0.58)
    recessed_metal = _theme_surface(colors, theme.finish, 'activity', 0.55)
    highlighted_metal = _theme_surface(colors, theme.finish, 'surface_hover', 1.35)

    app.setStyle('Fusion')
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(colors['background']))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(colors['text']))
    palette.setColor(QPalette.ColorRole.Base, QColor(colors['surface']))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(colors['surface_raised']))
    palette.setColor(QPalette.ColorRole.Text, QColor(colors['text']))
    palette.setColor(QPalette.ColorRole.Button, QColor(colors['surface_raised']))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(colors['text']))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(colors['selection']))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(colors['text']))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(colors['surface_raised']))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(colors['text']))
    palette.setColor(QPalette.ColorRole.Link, QColor(colors['blue']))
    palette.setColor(QPalette.ColorRole.BrightText, QColor(colors['coral']))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(colors['muted']))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(colors['muted']))
    app.setPalette(palette)

    font = QFont(sans)
    font.setPointSizeF(font_size_pt)
    app.setFont(font)
    app.setProperty('mf_cli_font_size_pt', font_size_pt)
    app.setStyleSheet(f"""
        QWidget {{ color: {colors['text']}; font-family: "{sans}"; }}
        QMainWindow {{ background: {colors['background']}; }}
        QFrame#appHeader {{ background: {raised_metal};
            border: 0; border-top: 1px solid {colors['metal_edge']};
            border-bottom: 1px solid {colors['surface_deep']}; }}
        QLabel#brandName {{ color: {colors['text']}; font-size: {point(17)}pt; font-weight: 700; }}
        QLabel#appName {{ color: {colors['muted']}; font-size: {point(10.5)}pt; font-weight: 600; }}
        QLabel#headerMeta {{ color: {colors['text']}; font-weight: 600; }}
        QLabel#connectionBadge {{ color: {colors['neutral']};
            border: 1px solid {colors['border']}; border-radius: 12px; padding: 6px 11px; font-weight: 600;
            background: {subdued_metal}; }}
        QLabel#connectionBadge[state="connected"] {{ color: {colors['turquoise']}; border-color: {colors['turquoise']}; }}
        QLabel#connectionBadge[state="disconnected"] {{ color: {colors['coral']}; border-color: {colors['coral']}; }}
        QLabel#connectionBadge[state="active"] {{ color: {colors['blue']}; border-color: {colors['blue']}; }}
        QFrame#messageCardAssistant, QFrame#messageCardSummary,
        QFrame#toolCard {{ background: {subdued_metal}; border: 1px solid {colors['border']};
            border-radius: 10px; }}
        QFrame#contentPanel {{ background: {metal};
            border: 1px solid {colors['border']}; border-top-color: {colors['metal_edge']};
            border-bottom-color: {colors['surface_deep']}; border-radius: 10px; }}
        QFrame#messageCardUser {{ background: {metal};
            border: 1px solid {colors['border']}; border-left: 3px solid {colors['blue']}; border-radius: 10px; }}
        QFrame#messageCardAssistant {{ border-left: 3px solid {colors['turquoise']}; }}
        QFrame#messageCardSummary {{ border-left: 3px solid {colors['neutral']}; }}
        QFrame#toolCard {{ border-radius: 9px; }}
        QFrame#toolCard[toolKind="command"] {{ border-left: 3px solid {colors['blue']}; }}
        QFrame#toolCard[toolKind="read"] {{ border-left: 3px solid {colors['turquoise']}; }}
        QFrame#toolCard[toolKind="write"] {{ border-left: 3px solid {colors['amber']}; }}
        QFrame#toolCard[toolKind="other"] {{ border-left: 3px solid {colors['neutral']}; }}
        QFrame#toolCard[focusedCall="true"] {{ border-color: {colors['blue']}; }}
        QFrame#toolDetails {{ background: {recessed_metal}; border: 1px solid {colors['border']};
            border-radius: 8px; }}
        QFrame#runtimeAlert {{ background: {colors['warning_surface']};
            border: 1px solid {colors['amber']}; border-radius: 10px; }}
        QFrame#runtimeAlert[state="error"] {{ background: {colors['error_surface']}; border-color: {colors['coral']}; }}
        QFrame#statusIndicatorCard {{ background: {subdued_metal};
            border: 1px solid {colors['border']}; border-radius: 8px; }}
        QLabel#statusIndicatorTitle {{ color: {colors['text']}; font-weight: 600; }}
        QLabel#statusIndicatorValue {{ color: {colors['muted']}; }}
        QLabel#statusIndicatorLight {{ color: {colors['neutral']}; font-size: {point(13)}pt; }}
        QLabel#statusIndicatorValue[state="waiting"], QLabel#statusIndicatorLight[state="waiting"] {{ color: {colors['amber']}; }}
        QLabel#statusIndicatorValue[state="active"], QLabel#statusIndicatorLight[state="active"] {{ color: {colors['blue']}; }}
        QLabel#statusIndicatorValue[state="complete"], QLabel#statusIndicatorLight[state="complete"] {{ color: {colors['turquoise']}; }}
        QLabel#statusIndicatorValue[state="error"], QLabel#statusIndicatorLight[state="error"] {{ color: {colors['coral']}; }}
        QLabel#statusIndicatorValue[state="cancelled"], QLabel#statusIndicatorLight[state="cancelled"] {{ color: {colors['amber']}; }}
        QDialog, QFrame#dialogCard {{ background: {metal}; }}
        QFrame#dialogCard {{ border: 1px solid {colors['border']}; border-radius: 12px; }}
        QLabel#sectionTitle {{ color: {colors['text']}; font-size: {point(10.5)}pt; font-weight: 700; }}
        QLabel#sectionEyebrow {{ color: {colors['turquoise']}; font-size: {point(9)}pt; font-weight: 700; letter-spacing: 1px; }}
        QLabel#welcomeTitle {{ color: {colors['text']}; font-size: {point(23)}pt; font-weight: 700; }}
        QLabel#welcomeSubtitle {{ color: {colors['muted']}; font-size: {point(12)}pt; }}
        QFrame#welcomeCard {{ background: {raised_metal};
            border: 1px solid {colors['border']}; border-radius: 12px; }}
        QLabel#muted {{ color: {colors['muted']}; }}
        QLabel#successBadge {{ color: {colors['turquoise']}; background: {colors['activity']};
            border: 1px solid {colors['turquoise']}; border-radius: 9px; padding: 3px 8px; font-weight: 700; }}
        QLabel#activityState {{ color: {colors['neutral']}; font-size: {point(9)}pt; font-weight: 700; }}
        QLabel#activityState[state="active"] {{ color: {colors['blue']}; }}
        QLabel#activityState[state="complete"] {{ color: {colors['turquoise']}; }}
        QLabel#activityState[state="waiting"] {{ color: {colors['amber']}; }}
        QLabel#activityState[state="error"] {{ color: {colors['coral']}; }}
        QLabel#toolStatus {{ color: {colors['neutral']}; font-weight: 700; }}
        QLabel#toolStatus[state="active"] {{ color: {colors['blue']}; }}
        QLabel#toolStatus[state="complete"] {{ color: {colors['turquoise']}; }}
        QLabel#toolStatus[state="waiting"] {{ color: {colors['amber']}; }}
        QLabel#toolStatus[state="error"] {{ color: {colors['coral']}; }}
        QPushButton {{ min-height: 34px; padding: 5px 12px; border: 1px solid {colors['border']};
            border-radius: 8px; background: {subdued_metal}; color: {colors['text']}; }}
        QPushButton:hover {{ background: {highlighted_metal}; border-color: {colors['blue']}; }}
        QPushButton:pressed {{ background: {colors['selection']}; }}
        QPushButton:focus {{ border: 2px solid {colors['turquoise']}; }}
        QPushButton#primaryAction {{ background: {raised_metal}; border: 1px solid {colors['metal_edge']};
            color: {colors['text']}; font-weight: 700; }}
        QPushButton#primaryAction:hover, QPushButton#primaryAction:focus {{
            background: {highlighted_metal}; border-color: {colors['blue']}; }}
        QPushButton#primaryAction:disabled {{ background: {subdued_metal};
            border-color: {colors['border']}; color: {colors['muted']}; }}
        QPushButton#dangerAction {{ background: {colors['coral']}; border-color: {colors['coral']};
            color: {colors['surface_deep']}; font-weight: 700; }}
        QPushButton#dangerAction:disabled {{ background: {colors['surface']};
            border-color: {colors['border']}; color: {colors['muted']}; }}
        QPushButton#secondaryAction {{ border-color: {colors['metal_edge']}; color: {colors['text']}; font-weight: 600; }}
        QPushButton#secondaryAction:focus {{ border-color: {colors['turquoise']}; }}
        QPushButton#quietAction {{ background: transparent; border-color: transparent; color: {colors['muted']}; }}
        QPushButton#quietAction:hover {{ color: {colors['text']}; background: {colors['surface_hover']}; }}
        QPushButton:disabled {{ color: {colors['muted']}; background: {subdued_metal}; border-color: {colors['border']}; }}
        QLineEdit, QComboBox, QTextEdit, QPlainTextEdit {{ min-height: 32px; padding: 6px 9px;
            border: 1px solid {colors['border']}; border-radius: 8px; background: {recessed_metal};
            color: {colors['text']}; selection-background-color: {colors['selection']};
            selection-color: {colors['text']}; }}
        QTextEdit#liveActivityStream {{ background: {colors['surface_deep']}; color: {colors['text']};
            border: 1px solid {colors['border']}; font-family: "{mono}"; font-size: {point(9.5)}pt; }}
        QLineEdit:focus, QComboBox:focus, QTextEdit:focus, QPlainTextEdit:focus {{ border: 1px solid {colors['turquoise']}; }}
        QComboBox::drop-down {{ border: 0; width: 24px; }}
        QComboBox QAbstractItemView {{ background: {metal}; color: {colors['text']};
            border: 1px solid {colors['border']}; selection-background-color: {colors['selection']};
            selection-color: {colors['text']}; outline: 0; }}
        QCheckBox, QRadioButton {{ spacing: 8px; color: {colors['text']}; }}
        QCheckBox::indicator, QRadioButton::indicator {{ width: 16px; height: 16px; }}
        QSpinBox {{ min-height: 32px; padding: 4px 7px; border: 1px solid {colors['border']};
            border-radius: 7px; background: {recessed_metal}; color: {colors['text']}; }}
        QListWidget {{ background: {recessed_metal}; border: 1px solid {colors['border']};
            border-radius: 8px; padding: 4px; outline: none; }}
        QListWidget::item {{ min-height: 30px; padding: 5px 8px; border-radius: 6px; }}
        QListWidget::item:hover {{ background: {colors['surface_hover']}; }}
        QListWidget::item:selected {{ background: {highlighted_metal}; color: {colors['text']};
            border-left: 2px solid {colors['turquoise']}; font-weight: 700; }}
        QListWidget::item:focus {{ border: 1px solid {colors['blue']}; }}
        QScrollArea {{ border: 0; background: transparent; }}
        QScrollBar:vertical {{ width: 9px; background: {colors['background']}; margin: 2px; border-radius: 4px; }}
        QScrollBar::handle:vertical {{ min-height: 24px; background: {colors['border']}; border-radius: 4px; }}
        QScrollBar::handle:vertical:hover {{ background: {colors['neutral']}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar:horizontal {{ height: 9px; background: {colors['background']}; margin: 2px; border-radius: 4px; }}
        QScrollBar::handle:horizontal {{ min-width: 24px; background: {colors['border']}; border-radius: 4px; }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
        QSplitter::handle {{ background: {colors['border']}; }}
        QSplitter::handle:horizontal {{ width: 5px; margin: 4px 1px; border-radius: 2px; }}
        QStatusBar {{ background: {metal}; color: {colors['muted']}; border-top: 1px solid {colors['border']}; }}
        QProgressBar {{ border: 1px solid {colors['border']}; border-radius: 5px; background: {colors['activity']};
            color: {colors['muted']}; text-align: center; min-height: 14px; }}
        QProgressBar::chunk {{ background: {colors['turquoise']}; border-radius: 4px; }}
        QToolTip {{ background: {colors['surface_raised']}; color: {colors['text']};
            border: 1px solid {colors['border']}; padding: 5px 8px; }}
        QMenu {{ background: {raised_metal}; color: {colors['text']}; border: 1px solid {colors['border']}; }}
        QMenu::item:selected {{ background: {colors['selection']}; }}
    """)
