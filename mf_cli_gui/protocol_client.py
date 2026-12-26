"""Non-blocking QProcess client for the MF-CLI JSON Lines runtime."""

from __future__ import annotations

import json
import os
from pathlib import Path
import uuid

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

# APP_ROOT is the project root that also owns local_agent/, the private worker entrypoint
# `mfcli`, and the launch venv. Derive it from this file (it lives in mf_cli_gui/) so workstation
# never drifts onto a missing ~/.local/share/mf-cli/.venv or an old ~/.mf-cli/mfcli after a move.
APP_ROOT = Path(__file__).resolve().parent.parent
BACKEND_PYTHON = APP_ROOT / '.venv' / 'bin' / 'python'
MF_CLI_ENTRY = APP_ROOT / 'mfcli'  # worker entrypoint (executable; backed up before this change)


class ProtocolClient(QObject):
    event_received = Signal(dict)
    protocol_error = Signal(str)
    process_error = Signal(str)
    process_finished = Signal(int)
    started = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self.process.readyReadStandardOutput.connect(self._read_stdout)
        self.process.readyReadStandardError.connect(self._read_stderr)
        self.process.errorOccurred.connect(self._process_error)
        self.process.started.connect(self.started)
        self.process.finished.connect(self._finished)
        self.buffer = bytearray()
        self.stderr_tail = bytearray()
        self._shutdown_timer = QTimer(self)
        self._shutdown_timer.setSingleShot(True)
        self._shutdown_timer.timeout.connect(self._force_terminate)
        self._kill_timer = QTimer(self)
        self._kill_timer.setSingleShot(True)
        self._kill_timer.timeout.connect(self._kill_process)

    def start(self):
        if self.process.state() != QProcess.ProcessState.NotRunning:
            return False
        if not BACKEND_PYTHON.is_file() or not MF_CLI_ENTRY.is_file():
            self.process_error.emit('Notranji izvajalnik MF-CLI ni nameščen. Zaženi MF-CLI GUI prek njegove bližnjice.')
            return False
        self.buffer.clear()
        self.stderr_tail.clear()
        self._shutdown_timer.stop()
        self._kill_timer.stop()
        environment = QProcessEnvironment.systemEnvironment()
        existing = environment.value('PATH', '')
        paths = [str(Path(APP_ROOT).parent / '.local/bin'), *existing.split(os.pathsep),
                 '/usr/local/bin', '/usr/bin', '/bin']
        environment.insert('PATH', os.pathsep.join(dict.fromkeys(p for p in paths if p)))
        # The worker entrypoint imports `from local_agent.cli import main`, so the project root
        # must be importable; also inherit any existing PYTHONPATH.
        environment.insert('PYTHONPATH', str(APP_ROOT) + os.pathsep + environment.value('PYTHONPATH', ''))
        environment.insert('PYTHONUNBUFFERED', '1')
        self.process.setProcessEnvironment(environment)
        # HOME-equivalent is the real user root (APP_ROOT.parent = ~/.ai-workstation's parent);
        # the worker itself resolves config/skills via absolute paths in settings.json + PYTHONPATH.
        self.process.setWorkingDirectory(str(Path(APP_ROOT).parent))
        self.process.start(str(BACKEND_PYTHON), ['-u', str(MF_CLI_ENTRY), '--gui-protocol'])
        return True

    def send(self, command: str, data: dict | None = None) -> str | None:
        if self.process.state() != QProcess.ProcessState.Running:
            self.process_error.emit('Izvajalnik MF-CLI ne teče.')
            return None
        request_id = uuid.uuid4().hex
        payload = {'version': 1, 'id': request_id, 'command': command, 'data': data or {}}
        try:
            line = (json.dumps(payload, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
        except (TypeError, ValueError) as error:
            self.protocol_error.emit(f'Zahteve ni mogoče pripraviti ({type(error).__name__}).')
            return None
        if self.process.write(line) != len(line):
            self.process_error.emit('Zahteve ni bilo mogoče poslati izvajalniku.')
            return None
        return request_id

    def request_shutdown(self):
        if self.process.state() == QProcess.ProcessState.Running:
            self.send('runtime.shutdown')
            self._shutdown_timer.start(5000)

    def terminate(self):
        if self.process.state() == QProcess.ProcessState.Running:
            self.process.terminate()
            self._kill_timer.start(2000)

    def _read_stdout(self):
        self.buffer.extend(bytes(self.process.readAllStandardOutput()))
        while True:
            newline = self.buffer.find(b'\n')
            if newline < 0:
                break
            line = bytes(self.buffer[:newline])
            del self.buffer[:newline + 1]
            if not line:
                continue
            try:
                event = json.loads(line.decode('utf-8'))
                if not isinstance(event, dict) or event.get('version') != 1 or not isinstance(event.get('event'), str):
                    raise ValueError('neveljavna ovojnica')
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
                self.protocol_error.emit(f'Neveljaven dogodek izvajalnika ({type(error).__name__}).')
                self.terminate()
                return
            self.event_received.emit(event)

    def _read_stderr(self):
        self.stderr_tail.extend(bytes(self.process.readAllStandardError()))
        if len(self.stderr_tail) > 16_384:
            del self.stderr_tail[:-16_384]

    def _process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.process_error.emit('MF-CLI izvajalnika ni bilo mogoče zagnati. Preveri namestitev.')
        elif error == QProcess.ProcessError.Crashed:
            self.process_error.emit('MF-CLI izvajalnik se je nepričakovano ustavil.')

    def _finished(self, exit_code: int, _exit_status):
        self._shutdown_timer.stop()
        self._kill_timer.stop()
        self.process_finished.emit(exit_code)

    def _force_terminate(self):
        self.terminate()

    def _kill_process(self):
        if self.process.state() == QProcess.ProcessState.Running:
            self.process.kill()

