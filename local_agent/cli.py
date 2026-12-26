"""Private process entry point for the MF-CLI desktop GUI."""
from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from .settings import CONFIG


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='Notranji izvajalnik MF-CLI GUI.')
    parser.add_argument('--gui-protocol', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--config', type=Path, default=CONFIG, help=argparse.SUPPRESS)
    parser.add_argument('--cwd', type=Path, default=None, help=argparse.SUPPRESS)
    parser.add_argument('--no-web', action='store_true', help=argparse.SUPPRESS)
    options = parser.parse_args(argv)
    if not options.gui_protocol:
        parser.error('Ta proces je namenjen MF-CLI GUI. Začni aplikacijo z ukazom mf-cli-gui.')
    return options


def main(argv=None):
    options = parse_args(argv)
    from .gui_protocol import run as run_gui_protocol
    return asyncio.run(run_gui_protocol(options))
