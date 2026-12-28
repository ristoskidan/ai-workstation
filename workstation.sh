#!/usr/bin/env bash
# ===========================================================================
# workstation.sh - opens the MF-CLI (MikroFix | Ai Workstation) Qt desktop GUI.
#   Call it as `workstation` in any interactive terminal. Works from anywhere:
#   it cd's into the project root and runs the venv python entrypoint, so your
#   current directory is never required.
# Launches:  mf_cli_gui/__main__.py  (PySide6/Qt "MikroFix | Ai Workstation")
#           read from ./.mf-cli/settings.json (now self-contained under the project root)
# ===========================================================================
set -euo pipefail

DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]:-$0}")" >/dev/null 2>&1 && pwd)"
export MF_CLI_HOME="$DIR"                 # config/state is inside the project root (./.mf-cli)

if [ ! -x "$DIR/.venv/bin/python" ]; then
    echo "workstation: no launcher python at $DIR/.venv/bin/python" >&2
    exit 127
fi

# Launch from project root so `python -m mf_cli_gui` resolves (it does not hardcode cwd).
( cd -- "$DIR" && exec "$DIR/.venv/bin/python" -m mf_cli_gui )
