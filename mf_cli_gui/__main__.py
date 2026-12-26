"""Start the MF-CLI Qt desktop application."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .main_window import MFCLIWindow


def main() -> int:
    parser = argparse.ArgumentParser(description='MikroFIX graphical interface for the standalone MF-CLI agent.')
    parser.add_argument('--version', action='version', version='MF-CLI GUI 1.0')
    parser.parse_args(sys.argv[1:])
    app = QApplication([sys.argv[0]])
    app.setApplicationName('MF-CLI')
    app.setApplicationDisplayName('MikroFix | Ai Workstation')
    app.setOrganizationName('MikroFIX')
    icon_path = Path(__file__).parent / 'resources' / 'mf-cli.svg'
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))
    window = MFCLIWindow()
    window.show()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())

