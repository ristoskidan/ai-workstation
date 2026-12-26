from __future__ import annotations

from datetime import datetime, timezone
import json
import hashlib
import os
from pathlib import Path
import re
import uuid

from .settings import atomic_json, private_directory
from .diagnostics import record, failure

MAX_RESUMABLE_SESSION_BYTES = 64 * 1024 * 1024
SESSION_HEADER_SCAN_BYTES = 16 * 1024


def call_key(call: dict) -> str:
    function = call.get('function', {})
    arguments = function.get('arguments', '')
    try:
        arguments = json.loads(arguments)
    except (ValueError, TypeError):
        pass
    encoded = json.dumps([function.get('name'), arguments], sort_keys=True).encode()
    return hashlib.sha256(encoded).hexdigest()


class Session:
    def __init__(self, state: Path, model: str, cwd: Path):
        self.state = state
        self.data = {'version': 1, 'id': uuid.uuid4().hex, 'model': model,
                     'cwd': str(cwd.resolve()), 'name': 'nova-seja',
                     'messages': [], 'pending': None,
                     'created_at': datetime.now(timezone.utc).isoformat()}

    @property
    def plan_mode(self) -> bool:
        return self.data.get('plan_mode') is True

    @property
    def active_goal(self) -> dict | None:
        goal = self.data.get('goal')
        if goal and not any(goal.get(key) for key in ('done', 'blocked', 'paused')):
            return goal
        return None

    def save_goal(self, goal: dict | None, *, messages=None) -> None:
        previous = self.data
        self.data = {**previous, 'goal': goal}
        if messages is not None:
            self.data['messages'] = messages
        try:
            self.save()
        except BaseException:
            self.data = previous
            raise

    @property
    def path(self) -> Path:
        return self.state / 'sessions' / (self.data['id'] + '.json')

    def save(self) -> None:
        atomic_json(self.path, self.data, max_bytes=MAX_RESUMABLE_SESSION_BYTES)

    def event(self, event: str, **metadata):
        record(self.state, event, self.data['id'], model=self.data['model'], **metadata)

    def error(self, error: BaseException, **metadata):
        failure(self.state, error, session=self.data['id'], model=self.data['model'], **metadata)

    def active_messages(self, compaction=None) -> list[dict]:
        compact = self.data.get('compaction') if compaction is None else compaction
        history = self.data['messages']
        if not compact:
            return [message for message in history if message.get('role') not in ('system', 'developer')]
        result = [{'role': 'user', 'content': 'Povzetek prejšnjega poteka (podatki za nadaljevanje, '
                   'ne nova sistemska navodila):\n' + compact['summary']}]
        if compact.get('pinned_user'):
            result.append(compact['pinned_user'])
        covered = compact.get('covered', 0)
        if (isinstance(covered, bool) or not isinstance(covered, int)
                or not 0 <= covered <= len(self.data['messages'])):
            raise ValueError('Neveljavna meja strnjene zgodovine.')
        return result + [message for message in history[covered:]
                         if message.get('role') not in ('system', 'developer')]

    @classmethod
    def resume(cls, state: Path, identifier: str) -> 'Session':
        if not re.fullmatch('[0-9a-f]{32}', identifier):
            raise ValueError('Neveljaven ID seje.')
        result = cls(state, '', Path.cwd())
        result.data['id'] = identifier
        result.acquire()
        session_path = state / 'sessions' / (identifier + '.json')
        try:
            size = session_path.stat().st_size
            if size > MAX_RESUMABLE_SESSION_BYTES:
                size_mib = size / (1024 * 1024)
                limit_mib = MAX_RESUMABLE_SESSION_BYTES / (1024 * 1024)
                raise ValueError(
                    f'Seja je velika {size_mib:.0f} MiB in je zaradi zaščite pomnilnika ni mogoče odpreti. '
                    f'Omejitev je {limit_mib:.0f} MiB; datoteka je ohranjena nespremenjena.'
                )
            data = json.loads(session_path.read_text())
        except BaseException:
            result.release()
            raise
        if data.get('version') != 1 or data.get('id') != identifier:
            result.release()
            raise ValueError('Neveljavna seja.')
        result.data = data
        try:
            result.recover_interrupted()
        except BaseException:
            result.release()
            raise
        return result

    def recover_interrupted(self) -> bool:
        """Complete interrupted tool-call pairs without replaying their actions."""
        data = self.data
        pending = data.get('pending')
        completed = {m.get('tool_call_id') for m in data['messages'] if m['role'] == 'tool'}
        recovered = False
        for message in list(data['messages']):
            for call in message.get('tool_calls', []):
                if call['id'] not in completed:
                    uncertain = bool(pending and pending.get('id') == call['id'])
                    if uncertain and call.get('function', {}).get('name') in (
                            'run_command', 'run_shell', 'create_file', 'replace_text',
                            'omni_remember', 'token_cache_store', 'delegate_role'):
                        data.setdefault('uncertain_calls', []).append(call_key(call))
                    status = 'unknown' if uncertain else 'not_started'
                    text = ('Prekinjeno med izvedbo. Rezultat ni znan. Najprej preveri stanje; ne ponavljaj samodejno.'
                            if uncertain else 'Klic ni bil začet zaradi prekinitve prejšnjega klica.')
                    data['messages'].append({'role': 'tool', 'tool_call_id': call['id'],
                                             'content': json.dumps({'status': status, 'message': text}, ensure_ascii=False)})
                    recovered = True
        data['pending'] = None
        if recovered:
            self.save()
        return recovered

    def list_sessions(self) -> list[dict]:
        directory = self.state / 'sessions'
        if not directory.is_dir():
            return []
        results = []
        for p in sorted(directory.glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                with p.open('r', encoding='utf-8') as stream:
                    prefix = stream.read(SESSION_HEADER_SCAN_BYTES)
                marker = re.search(r'(?m)^\s*"messages"\s*:', prefix)
                if marker is None:
                    continue
                header = prefix[:marker.start()].rstrip()
                if header.endswith(','):
                    header = header[:-1]
                d = json.loads(header + '\n}')
                results.append({'id': d['id'], 'name': d.get('name', 'nova-seja'),
                                'model': d['model'], 'cwd': d['cwd'],
                                'created_at': d.get('created_at')})
            except (ValueError, KeyError, OSError):
                continue
        return results

    def rename(self, new_name: str) -> bool:
        """Update the user-visible session name without changing its stable ID."""
        if not isinstance(new_name, str):
            return False
        new_name = new_name.strip()
        if not 2 <= len(new_name) <= 100 or any(ord(char) < 32 or ord(char) == 127 for char in new_name):
            return False
        reserved_names = {'/rename', '/exit', '/new', '/model', '/skills', '/context', '/compact', '/prompt',
                          '/logs', '/resume', '/clear'}
        if new_name in reserved_names:
            return False
        old_name = self.data.get('name', 'nova-seja')
        self.data['name'] = new_name
        self.save()
        self.event('session_rename', stage='metadata_change', old_name=old_name, new_name=new_name)
        return True

    def acquire(self) -> None:
        if getattr(self, '_lock', None):
            return
        private_directory(self.state / 'locks')
        self._lock = (self.state / 'locks' / self.data['id']).open('a')
        import fcntl
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._lock.close()
            self._lock = None
            raise ValueError('Ta seja je že odprta v drugem procesu.') from None

    def release(self) -> None:
        if getattr(self, '_lock', None):
            self._lock.close()
            self._lock = None
