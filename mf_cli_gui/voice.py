"""Asynchronous offline transcription and playback for Workstation."""

import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import wave

from PySide6.QtCore import QObject, QProcess, QTimer, Signal
from PySide6.QtGui import QTextDocument


VOICE_DIR = Path.home() / '.local/share/mf-cli/voice'
WHISPER = VOICE_DIR / 'whisper.cpp/build/bin/whisper-cli'
WHISPER_MODEL = VOICE_DIR / 'ggml-small-q5_1.bin'
PIPER = VOICE_DIR / 'piper/bin/python'
PIPER_MODEL = VOICE_DIR / 'sl_SI-artur-medium.onnx'
PLAYER = Path('/usr/bin/paplay')
RECORDER = Path('/usr/bin/parec')
PULSE_CTL = Path('/usr/bin/pactl')
SAMPLE_RATE = 16000


class VoiceController(QObject):
    status = Signal(str)
    transcript_ready = Signal(str)
    busy_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.mode = ''
        self._temporary = None
        self._cancel_reason = ''
        self._recording_complete = False
        self._recorded_pcm = bytearray()
        self.process = QProcess(self)
        self.process.setStandardErrorFile(QProcess.nullDevice())
        self.process.readyReadStandardOutput.connect(self._drain_audio)
        self.process.errorOccurred.connect(self._process_error)
        self.process.finished.connect(self._finished)
        self.timeout = QTimer(self, singleShot=True)
        self.timeout.timeout.connect(self._on_timeout)

    def _prepare(self, mode, files):
        if self.mode:
            return False
        if not all(path.is_file() for path in files):
            self.status.emit('Glasovne komponente niso v celoti nameščene.')
            return False
        runtime = Path(os.environ.get('XDG_RUNTIME_DIR') or '/dev/shm')
        try:
            self._temporary = TemporaryDirectory(prefix='mf-voice-', dir=runtime)
        except OSError:
            self.status.emit('Za glas ni mogoče odpreti začasne delovne mape.')
            return False
        self._directory = Path(self._temporary.name)
        self.mode = mode
        self.busy_changed.emit(True)
        return True

    def transcribe(self, source):
        if not self._prepare('transcribe', (WHISPER, WHISPER_MODEL)):
            return
        self._start_transcription(source)

    def _start_transcription(self, source):
        self.status.emit('Prepisujem zvočno datoteko …')
        self.timeout.start(300_000)
        self.process.start(str(WHISPER), ['-ng', '-t', '2', '-l', 'sl', '-np', '-otxt',
                                          '-of', str(self._directory / 'transcript'), '-m',
                                          str(WHISPER_MODEL), '-f', str(source)])

    def record(self):
        if not self._prepare('input', (WHISPER, WHISPER_MODEL, RECORDER, PULSE_CTL)):
            return
        self.status.emit('Preverjam zvočni vhod …')
        self.timeout.start(4000)
        self.process.start(str(PULSE_CTL), ['get-default-source'])

    def stop_recording(self):
        if self.mode == 'record':
            self._recording_complete = True
            self.process.terminate()
            self.timeout.start(2000)

    def _on_timeout(self):
        if self.mode == 'record' and not self._recording_complete:
            self.stop_recording()
        elif self.mode == 'record':
            self.process.kill()
        else:
            self.cancel('Glasovna operacija je presegla časovno omejitev.')

    def _drain_audio(self):
        if self.mode != 'input':
            data = self.process.readAllStandardOutput()
            if self.mode == 'record':
                self._recorded_pcm.extend(bytes(data))

    def _start_recording(self, source):
        if not source or source.endswith('.monitor'):
            self._reset('Izberi mikrofon v sistemu. Za A01 izberi Mikrofon ali Slušalke in mikrofon v aplikaciji Očala A01.')
            return
        self.mode = 'record'
        self.busy_changed.emit(True)
        self.status.emit('Snemam mikrofon. Končaj s klikom na Končaj snemanje.')
        self.timeout.start(60_000)
        self.process.start(str(RECORDER), [f'--device={source}', '--raw',
                                          f'--rate={SAMPLE_RATE}', '--channels=1', '--format=s16le',
                                          '--latency-msec=100'])

    def _transcribe_recording(self):
        self._drain_audio()
        pcm = self._recorded_pcm
        if len(pcm) % 2:
            pcm.pop()
        if len(pcm) < SAMPLE_RATE or not any(abs(sample) > 64 for sample in memoryview(pcm).cast('h')):
            self._reset('Posnetek je prekratek ali tih. Preveri izbrani mikrofon in utišanje.')
            return
        path = self._directory / 'capture.wav'
        try:
            with wave.open(str(path), 'wb') as output:
                output.setparams((1, 2, SAMPLE_RATE, 0, 'NONE', ''))
                output.writeframes(pcm)
        except OSError:
            self._reset('Posnetka ni bilo mogoče pripraviti za prepis.')
            return
        self._recorded_pcm = bytearray()
        self.mode = 'transcribe'
        self.busy_changed.emit(True)
        self._start_transcription(path)

    def speak(self, content):
        document = QTextDocument()
        document.setMarkdown(re.sub(r'(?ms)^```[^\n]*\n.*?^```[^\n]*$', '', content))
        text = document.toPlainText().strip()
        if not text:
            self.status.emit('V odgovoru ni besedila za branje.')
            return
        if not self._prepare('synthesize', (PIPER, PIPER_MODEL,
                                            PIPER_MODEL.with_suffix('.onnx.json'), PLAYER)):
            return
        source = self._directory / 'text.txt'
        try:
            source.write_text(text, encoding='utf-8')
        except OSError:
            self._reset('Besedila za predvajanje ni bilo mogoče pripraviti.')
            return
        self.status.emit('Pripravljam glasovni odgovor …')
        self.timeout.start(120_000)
        self.process.start(str(PIPER), ['-m', 'piper', '-m', str(PIPER_MODEL),
                                        '-i', str(source), '-f', str(self._directory / 'answer.wav')])

    def cancel(self, reason='Glasovna operacija ustavljena.'):
        if self.mode:
            self._cancel_reason = reason
            self.process.kill()

    def _process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self._reset('Glasovnega programa ni bilo mogoče zagnati.')

    def _finished(self, code, exit_status):
        if not self.mode:
            return
        self.timeout.stop()
        if self._cancel_reason:
            self._reset(self._cancel_reason)
        elif self.mode == 'record' and self._recording_complete:
            self._transcribe_recording()
        elif code or exit_status != QProcess.ExitStatus.NormalExit:
            stage = {'input': 'Preverjanje mikrofona', 'record': 'Snemanje', 'transcribe': 'Prepis',
                     'synthesize': 'Priprava glasu', 'play': 'Predvajanje'}[self.mode]
            self._reset(f'{stage} ni uspel (izhodna koda {code}).')
        elif self.mode == 'input':
            source = bytes(self.process.readAllStandardOutput()).decode(errors='replace').strip()
            self._start_recording(source)
        elif self.mode == 'record':
            self._reset('Mikrofon je prekinil snemanje.')
        elif self.mode == 'transcribe':
            try:
                result = (self._directory / 'transcript.txt').read_text(encoding='utf-8').strip()
            except (OSError, UnicodeError):
                result = ''
            self._reset('Prepis je pripravljen za pregled.' if result else 'Prepis ne vsebuje besedila.')
            if result:
                self.transcript_ready.emit(result)
        elif self.mode == 'synthesize':
            self.mode = 'play'
            self.status.emit('Predvajam končni odgovor …')
            self.process.start(str(PLAYER), [str(self._directory / 'answer.wav')])
        else:
            self._reset('Predvajanje je zaključeno.')

    def _reset(self, message):
        self.timeout.stop()
        self.mode = ''
        self._cancel_reason = ''
        self._recording_complete = False
        self._recorded_pcm = bytearray()
        if self._temporary:
            self._temporary.cleanup()
            self._temporary = None
        self.busy_changed.emit(False)
        self.status.emit(message)
