"""Private metadata-only events. Never serialize prompts, arguments or outputs."""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import traceback

from .settings import private_directory

FIELDS = {'turn', 'stage', 'model', 'step', 'tool', 'call_id', 'call_key', 'elapsed_ms',
          'status', 'exit_code', 'http_status', 'finish_reason', 'input_tokens',
          'output_tokens', 'context', 'error_type', 'error_code', 'frames',
          'path_user_bin', 'started', 'truncated', 'session', 'message_count'}


class ApiError(ValueError):
    def __init__(self, message, http_status):
        super().__init__(message)
        self.http_status = http_status
        self.error_code = 'api_http_error'


class AgentError(ValueError):
    def __init__(self, message, error_code):
        super().__init__(message)
        self.error_code = error_code


def redact(text: str) -> str:
    text = re.sub(r'\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,})\b', '[REDACTED]', str(text))
    text = re.sub(r'(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]+', r'\1[REDACTED]', text)
    text = re.sub(r'(?i)(--(?:api-key|password|secret|token)(?:=|\s+))\S+', r'\1[REDACTED]', text)
    return re.sub(r'(?i)((?:api[_-]?key|password|passwd|secret|access_token|refresh_token)[\"\x27]?\s*[=:]\s*[\"\x27]?)[^\s,;\"\x27]+',
                  r'\1[REDACTED]', text)


def record(state: Path, event: str, session=None, **metadata) -> None:
    directory = state / 'events'
    private_directory(directory)
    identifier = session if session and re.fullmatch('[0-9a-f]{32}', session) else 'runtime'
    entry = {'timestamp': datetime.now(timezone.utc).isoformat(), 'event': event,
             **{k: redact(v)[:256] if isinstance(v, str) else v for k, v in metadata.items() if k in FIELDS}}
    if session:
        entry['session'] = session
    data = (json.dumps(entry, ensure_ascii=False) + '\n').encode()
    fd = os.open(directory / (identifier + '.jsonl'), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        with os.fdopen(fd, 'ab', closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(fd)


def failure(state: Path, error: BaseException, *, session=None, **metadata):
    frames = [{'file': Path(frame.filename).name, 'function': frame.name, 'line': frame.lineno}
              for frame in traceback.extract_tb(error.__traceback__)[-12:]]
    record(state, 'error', session, error_type=type(error).__name__,
           error_code=getattr(error, 'error_code', 'runtime_error'),
           http_status=getattr(error, 'http_status', None), frames=frames, **metadata)


def recent_events(state: Path, limit: int = 40) -> list[dict]:
    """Return bounded, metadata-only diagnostics suitable for a local UI."""
    limit = min(100, max(1, int(limit)))
    directory = Path(state) / 'events'
    try:
        files = sorted((path for path in directory.glob('*.jsonl')
                        if not path.is_symlink() and path.is_file()),
                       key=lambda path: path.stat().st_mtime_ns, reverse=True)[:8]
    except OSError:
        return []

    visible_fields = {'timestamp', 'event', 'stage', 'model', 'step', 'tool', 'elapsed_ms',
                      'status', 'exit_code', 'http_status', 'finish_reason', 'input_tokens',
                      'output_tokens', 'context', 'error_type', 'error_code', 'frames',
                      'path_user_bin', 'started', 'truncated', 'message_count'}
    events = []
    for path in files:
        try:
            size = path.stat().st_size
            with path.open('rb') as stream:
                if size > 65_536:
                    stream.seek(size - 65_536)
                    stream.readline()
                lines = stream.readlines()[-limit:]
        except OSError:
            continue
        for line in lines:
            try:
                item = json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(item, dict) or not isinstance(item.get('event'), str):
                continue
            row = {}
            for key, value in item.items():
                if key not in visible_fields:
                    continue
                if key == 'frames' and isinstance(value, list):
                    row[key] = [{field: frame.get(field) for field in ('file', 'function', 'line')
                                 if isinstance(frame, dict) and field in frame}
                                for frame in value[-12:] if isinstance(frame, dict)]
                elif value is None or isinstance(value, (bool, int, float)):
                    row[key] = value
                elif isinstance(value, str):
                    row[key] = redact(value)[:256]
            events.append(row)
    events.sort(key=lambda item: str(item.get('timestamp', '')))
    return events[-limit:]
