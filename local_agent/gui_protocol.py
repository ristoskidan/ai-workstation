"""Private JSON Lines bridge used only by the MF-CLI desktop application."""
from __future__ import annotations

import asyncio
from collections import deque
import fcntl
from contextvars import ContextVar
from dataclasses import dataclass
import json
import os
from pathlib import Path
from uuid import uuid4
import sys
import httpx

from .agent import SessionRuntime, outcome
from .backend import Backend
from .clear_session import clear_session
from .diagnostics import ApiError, failure, recent_events, record, redact
from .gui_port_selector import detect_llama_ports, get_preferred_port
from .plan_mode import NOTICE as PLAN_NOTICE
from .session import Session, call_key
from .skill_activity import saved_skill_calls
from .settings import (
    CONFIG, SessionSizeError, StaleConfigError, config_digest, execution_environment, load_settings,
    private_directory, set_compaction, set_system_prompt, valid_percent, workspace_root,
)
from .tools import ToolSet
from .web import WebTools

PROTOCOL_VERSION = 1
HISTORY_PAGE_TURNS = 20
GOAL_STALL_LIMIT = 3
GOAL_RETRYABLE_ERRORS = {'truncated_tool_call', 'empty_model_response', 'final_nudge_failed', 'model_transport_interrupted'}
GOAL_CONTINUE = ('Nadaljuj aktivni cilj z naslednjim preverljivim korakom. Uporabi že pridobljene '
                 'izide in ne ponavljaj izvedenih posegov. Če je bil klic odrezan, razdeli ga '
                 'na krajše korake. Ko je cilj dosežen ali blokiran, pokliči goal_status.')
MAX_VISIBLE_TOOL_CONTENT_CHARS = 64 * 1024


@dataclass
class TurnJob:
    session: Session
    tools: ToolSet
    request_id: str
    text: str
    alias: str
    workspace: Path
    view: dict
    state: str = 'waiting_model'
    task: asyncio.Task | None = None


def workspace_key(cwd: str) -> Path:
    path = Path(cwd).resolve()
    return next((base for base in (path, *path.parents) if (base / '.git').exists()), path)


def workspaces_overlap(first: Path, second: Path) -> bool:
    return first.is_relative_to(second) or second.is_relative_to(first)


def _history_page_start(messages: list[dict], before: int, turns: int) -> int:
    """Return a user-turn boundary for a bounded older-history page."""
    boundary = None
    seen = 0
    for index in range(before - 1, -1, -1):
        if messages[index].get('role') != 'user':
            continue
        seen += 1
        if seen == turns:
            boundary = index
        elif seen > turns:
            return boundary
    return 0


def _visible_messages(messages: list[dict]) -> list[dict]:
    fields = ('role', 'content', 'tool_call_id', 'tool_calls')
    visible = []
    for message in messages:
        item = {key: message[key] for key in fields if key in message}
        content = item.get('content')
        if (item.get('role') == 'tool' and isinstance(content, str)
                and len(content) > MAX_VISIBLE_TOOL_CONTENT_CHARS):
            try:
                result = json.loads(content)
            except ValueError:
                result = {}
            if not isinstance(result, dict):
                result = {}
            retained = {key: result[key] for key in
                        ('status', 'started', 'exit_code', 'is_error', 'verified', 'error_code')
                        if key in result}
            excerpts = {key: result[key][-4000:] for key in
                        ('stdout', 'stderr', 'content', 'diff', 'error')
                        if isinstance(result.get(key), str)}
            item['content'] = json.dumps({**retained, **excerpts, 'truncated': True,
                                          'original_characters': len(content)}, ensure_ascii=False)
        visible.append(item)
    return visible


class ProtocolError(ValueError):
    def __init__(self, message: str, code: str = 'invalid_request', details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def parse_request(raw: bytes) -> dict:
    try:
        request = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ProtocolError('Vhod ni veljaven JSON UTF-8 zapis.', 'invalid_json') from None
    if not isinstance(request, dict) or request.get('version') != PROTOCOL_VERSION:
        raise ProtocolError('Nepodprta različica protokola.', 'unsupported_protocol')
    if set(request) - {'version', 'id', 'command', 'data'}:
        raise ProtocolError('Zahteva vsebuje nepričakovana polja.', 'unexpected_fields')
    request_id = request.get('id')
    command = request.get('command')
    data = request.get('data', {})
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
        raise ProtocolError('Manjka veljaven ID zahteve.', 'invalid_request_id')
    if not isinstance(command, str) or not 1 <= len(command) <= 80:
        raise ProtocolError('Manjka veljaven ukaz.', 'invalid_command')
    if not isinstance(data, dict):
        raise ProtocolError('Polje data mora biti objekt.', 'invalid_payload')
    return {'id': request_id, 'command': command, 'data': data}


class GuiProtocol:
    def __init__(self, options):
        self.options = options
        self.config_path = options.config.expanduser()
        
        # Load settings FIRST to establish self.config and self.state
        try:
            self.config = load_settings(self.config_path)
            self.state = Path(self.config['state_dir']).expanduser()
            private_directory(self.state)
        except Exception as e:
            raise RuntimeError(f'Ne morem naložiti nastavitev: {e}') from e
        
        self.backend = None
        self.web = None
        self.web_task = None
        self.session = None
        self.tools = None
        self.agent = None
        self.models = []
        self.selected_model = None
        self.default_cwd = (options.cwd or Path.cwd()).expanduser().resolve()
        self.active_operation: asyncio.Task | None = None
        self.active_request_id: str | None = None
        self.jobs: dict[str, TurnJob] = {}
        self.pending_turns: dict[str, deque[TurnJob]] = {}
        self.admin_requests: dict[str, asyncio.Future[bool]] = {}
        self.dispatcher: asyncio.Task | None = None
        self.measurements: set[asyncio.Task] = set()
        self._lifecycle_lock = None
        self._event_scope = ContextVar('workstation_event_scope', default=None)
        self._pending_agent_emits: set[asyncio.Task] = set()
        self.closed = False
        self._stdout_lock = asyncio.Lock()
        
        # Now initialize backend with self.config
        self._init_backend()
    
    def _init_backend(self):
        """Initialize backend against the detected llama-server."""
        # Start with the configured base_url or the default
        base_url = self.config.get('base_url') or 'http://127.0.0.1:8080'

        # If port auto-detection is enabled, try to find an active llama-server
        gui_config = self.config.get('gui', {})
        if gui_config.get('port_selector_enabled', False):
            active_port = get_preferred_port()
            if active_port:
                base_url = f"http://127.0.0.1:{active_port}"

        # Update the config so the Backend instance uses the correctly discovered URL
        self.config['base_url'] = base_url.rstrip('/')

        # Initialize backend with the determined base_url
        self.backend = Backend(self.config)

    async def emit(self, event: str, data: dict | None = None, request_id: str | None = None):
        envelope = {'version': PROTOCOL_VERSION, 'event': event, 'data': data or {}}
        scope = self._event_scope.get()
        session = scope[0] if scope else self.session
        request_id = request_id if request_id is not None else (scope[1] if scope else None)
        session_data = getattr(session, 'data', None)
        if event == 'session.opened' and isinstance((data or {}).get('id'), str):
            envelope['session_id'] = data['id']
        elif isinstance(session_data, dict) and isinstance(session_data.get('id'), str):
            envelope['session_id'] = session_data['id']
        if request_id is not None:
            envelope['request_id'] = request_id
        encoded = json.dumps(envelope, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        async with self._stdout_lock:
            sys.stdout.write(encoded + '\n')
            sys.stdout.flush()

    def emit_agent(self, event: str, data: dict):
        """Synchronous callback for Agent and subprocess output events."""
        task = asyncio.create_task(self.emit(event, data))
        self._pending_agent_emits.add(task)
        task.add_done_callback(self._agent_emit_finished)

    def _agent_emit_finished(self, task: asyncio.Task):
        self._pending_agent_emits.discard(task)
        self._report_emit_failure(task)

    async def _flush_agent_emits(self):
        while self._pending_agent_emits:
            pending = tuple(self._pending_agent_emits)
            await asyncio.gather(*pending, return_exceptions=True)
            self._pending_agent_emits.difference_update(pending)

    @staticmethod
    def _report_emit_failure(task: asyncio.Task):
        if task.cancelled():
            return
        error = task.exception()
        if error:
            print(f'MF-CLI GUI protocol output failed: {type(error).__name__}', file=sys.stderr)

    async def start(self):
        os.umask(0o077)
        os.environ['PATH'] = execution_environment()['PATH']
        self.config = load_settings(self.config_path)
        self.state = Path(self.config['state_dir']).expanduser()
        private_directory(self.state)
        self.backend = Backend(self.config)
        root = workspace_root(self.config)
        fallback = root or self.options.cwd or Path.home()
        configured_cwd = Path(self.config.get('launch_directory', fallback)).expanduser().resolve()
        if configured_cwd.is_dir() and (root is None or configured_cwd.is_relative_to(root)):
            fallback = configured_cwd
        self.default_cwd = self._valid_cwd(fallback)
        record(self.state, 'process_start', stage='gui_protocol', path_user_bin=True)

        router_error = None
        try:
            self.models = await self.backend.models()
        except Exception as error:
            router_error = self._error_text(error)
        skills_error = None
        try:
            skill_tools = ToolSet(self.config, self.default_cwd)
            skills = [{'name': name, 'description': item['description']}
                      for name, item in skill_tools.skills.items()]
            skill_library_count = len(skill_tools.library_skills)
        except Exception as error:
            skills = []
            skill_library_count = 0
            skills_error = self._error_text(error)
        self.selected_model = self._loaded_model()
        self.web_status = 'off' if self.options.no_web else 'connecting'
        await self.emit('runtime.ready', {
            'connected': router_error is None,
            'router_error': router_error,
            'models': self._model_rows(),
            'selected_model': self.selected_model,
            'sessions': self._sessions(),
            'skills': skills,
            'skill_library_count': skill_library_count,
            'skills_error': skills_error,
            'cwd': str(self.default_cwd),
            'web_status': self.web_status,
            'compaction': self.config.get('compaction', {}),
            'commands': ['/model', '/skills', '/context', '/goal', '/plan', '/compact', '/prompt', '/rename', '/clear', '/new',
                         '/resume', '/exit', '/help', '/status', '/commands'],
        })
        if not self.options.no_web:
            self.web_task = asyncio.create_task(self._start_web())

    def _valid_cwd(self, value: Path) -> Path:
        cwd = value.expanduser().resolve()
        if not cwd.is_dir():
            raise ProtocolError('Delovna mapa ne obstaja.', 'invalid_workspace')
        root = workspace_root(self.config)
        if root and not cwd.is_relative_to(root):
            raise ProtocolError(f'Izberi delovno mapo znotraj {root}.', 'workspace_outside')
        return cwd

    def _loaded_model(self) -> str | None:
        # Ferro follows the Ollama-router contract and exposes a model as available
        # the moment it is present in its /v1/models list; it never emits a transient
        # load 'status' value, so the old `== 'loaded'` filter always missed it.
        # Here "loaded" == "ferro lists it". Empty list -> nothing to run (None).
        present = [item['id'] for item in self.models if isinstance(item.get('id'), str)]
        return present[0] if present else None

    def _model_rows(self) -> list[dict]:
        # Same rule on the wire: a model ferro lists is loaded/available, so it is shown
        # as active instead of "na disku" / unknown (the pre-relocation false-negative).
        return [{'id': item['id'], 'status': 'loaded'}
                for item in self.models if isinstance(item.get('id'), str)]

    def _sessions(self) -> list[dict]:
        return Session(self.state, '', self.default_cwd).list_sessions()

    async def _start_web(self):
        web = WebTools(self.config['web'])
        try:
            await web.start()
        except asyncio.CancelledError:
            await web.close()
            raise
        except Exception as error:
            self.web_status = 'error'
            if self.session:
                self.session.error(error, stage='web_setup')
            else:
                failure(self.state, error, stage='web_setup')
            await web.close()
            await self.emit('web.status', {'status': 'unavailable', 'error': self._error_text(error)})
            return
        self.web = web
        if self.tools:
            self.tools.web = web
        self.web_status = 'ready'
        await self.emit('web.status', {
            'status': 'ready', 'tools': [schema['function']['name'] for schema in web.schemas]})
        if self.tools:
            await self.emit('tools.updated', {'tools': self._tool_names(self.tools)})

    def _agent(self, session: Session, tools: ToolSet) -> SessionRuntime:
        self.session, self.tools = session, tools
        return self._make_agent(session, tools)

    def _make_agent(self, session: Session, tools: ToolSet) -> SessionRuntime:
        tools.web = self.web
        tools.plan_mode = session.plan_mode
        tools.approve_privileged = self._approve_privileged
        tools.integration_state = self.state
        progress_events = {'text': 'text.delta', 'reset': 'model.progress',
                           'retry': 'model.progress', 'progress': 'model.progress'}
        return SessionRuntime(self.config, self.backend, tools, session,
                     emit=lambda _message: None,
                     progress=lambda kind, value: self.emit_agent(
                         progress_events.get(kind, 'model.progress'), {'text': value, 'kind': kind}),
                     event_callback=self.emit_agent)

    async def _approve_privileged(self, argv: list[str]) -> bool:
        if self.closed:
            return False
        approval_id = uuid4().hex
        pending = asyncio.get_running_loop().create_future()
        self.admin_requests[approval_id] = pending
        scope = self._event_scope.get()
        request_id = scope[1] if scope else self.active_request_id
        try:
            await self.emit('admin.request', {'approval_id': approval_id, 'argv': argv}, request_id)
            return await asyncio.wait_for(pending, timeout=90)
        except TimeoutError:
            return False
        finally:
            self.admin_requests.pop(approval_id, None)
            await self.emit('admin.closed', {'approval_id': approval_id}, request_id)

    async def _switch_guard(self, alias: str):
        await self.backend.ensure_available(alias)

    async def _preflight_model(self, alias: str):
        await self._switch_guard(alias)
        try:
            result = await self.backend.check_tools(alias)
        except Exception as error:
            try:
                self.models = await self.backend.models()
            except Exception:
                self.models = []
            status = next((item.get('status', {}).get('value', 'unknown')
                           for item in self.models if item.get('id') == alias), 'unknown')
            if status in ('loading', 'unloading'):
                message = f'Model {alias} se še nalaga ali odklaplja. Preverjanje ni bilo ponovljeno.'
            elif status == 'loaded':
                message = (f'Router kaže model {alias} kot naložen, vendar se je preflight prekinil. '
                           'Zahteva ni bila ponovljena; preveri stanje in poskusi znova.')
            else:
                message = ('Povezava se je prekinila med preverjanjem modela. Stanje routerja ni potrjeno; '
                           'zahteva ni bila ponovljena.')
            failure(self.state, error, stage='gui_model_preflight')
            raise ProtocolError(message, 'model_preflight_interrupted', {
                'model': alias, 'status': status, 'models': self._model_rows()}) from error
        if not result.get('passed'):
            raise ProtocolError('Model ni uspešno izvedel preizkusa strukturiranega klica orodja.',
                                'model_tool_check_failed', {'model': alias,
                                                            'finish_reason': result.get('finish_reason')})
        self.models = await self.backend.models(wait_for_router=True)
        self.selected_model = alias

    async def _open_session(self, session: Session, request_id: str | None = None, *, persist=True):
        job = self.jobs.get(session.data['id'])
        try:
            cwd = self._valid_cwd(Path(session.data['cwd']))
            tools = job.tools if job else ToolSet(self.config, cwd)
            session.event('session_start', stage='gui', path_user_bin=True,
                          message_count=len(session.data['messages']))
            if persist and not job:
                session.save()
        except BaseException:
            if not job:
                session.release()
            raise
        if self.session and self.session is not session and self.session.data['id'] not in self.jobs:
            self.session.release()
        self.agent = self._agent(session, tools)
        view = dict(job.view, job_id=job.request_id) if job else self._session_view(session)
        await self.emit('session.opened', view, request_id)
        await self._emit_runtime_status(request_id)
        if not job:
            await self._wake_goal(session, tools)

    def _session_view(self, session: Session, *, tools: ToolSet | None = None) -> dict:
        data = session.data
        tools = tools if tools is not None else self.tools
        messages = data.get('messages', [])
        history_before = _history_page_start(messages, len(messages), HISTORY_PAGE_TURNS)
        visible = []
        compact = data.get('compaction')
        if compact and compact.get('summary'):
            visible.append({'role': 'summary', 'content': compact['summary']})
        visible.extend(_visible_messages(messages[history_before:]))
        return {'id': data['id'], 'name': data.get('name', 'nova-seja'),
                'model': self._loaded_model(), 'cwd': data['cwd'],
                'created_at': data.get('created_at'), 'message_count': len(messages),
                'pending': data.get('pending'), 'compaction': compact or {}, 'messages': visible,
                'plan_mode': session.plan_mode, 'goal': data.get('goal'),
                'skill_calls': saved_skill_calls(messages),
                'history_before': history_before, 'history_page_turns': HISTORY_PAGE_TURNS,
                'available_tools': self._tool_names(tools) if tools else []}

    @staticmethod
    def _tool_names(tools: ToolSet) -> list[str]:
        return [item['function']['name'] for item in tools.schemas()]

    async def _emit_runtime_status(self, request_id: str | None = None):
        try:
            self.models = await self.backend.models()
            status = {'connected': True, 'models': self._model_rows(),
                      'selected_model': self._loaded_model(), 'web_status': self.web_status}
        except Exception as error:
            status = {'connected': False, 'models': self._model_rows(),
                      'selected_model': self.selected_model, 'web_status': self.web_status,
                      'error': self._error_text(error)}
        await self.emit('runtime.status', status, request_id)

    async def dispatch(self, request: dict):
        command, data, request_id = request['command'], request['data'], request['id']
        if command in {'session.new', 'session.resume', 'model.select',
                       'compaction.run', 'session.rename', 'session.clear'}:
            await self._start_background_command(command, data, request_id)
            return
        try:
            if command == 'models.list':
                self.models = await self.backend.models()
                await self.emit('models.list', {'models': self._model_rows()}, request_id)
            elif command == 'sessions.list':
                await self.emit('sessions.list', {'sessions': self._sessions()}, request_id)
            elif command == 'session.history':
                self._require_session()
                session_id = data.get('session_id')
                before = data.get('before')
                turns = data.get('turns', HISTORY_PAGE_TURNS)
                messages = self.session.data.get('messages', [])
                if session_id != self.session.data['id']:
                    raise ProtocolError('Zahteva za starejšo zgodovino pripada drugi seji.',
                                        'history_session_mismatch')
                if (isinstance(before, bool) or not isinstance(before, int)
                        or before < 0 or before > len(messages)):
                    raise ProtocolError('Neveljavno mesto v zgodovini seje.', 'invalid_history_cursor')
                if 0 < before < len(messages):
                    cursor_message = messages[before]
                    if (not isinstance(cursor_message, dict)
                            or cursor_message.get('role') != 'user'):
                        raise ProtocolError(
                            'Kazalec zgodovine mora biti na začetku uporabniškega opravila.',
                            'invalid_history_cursor')
                if isinstance(turns, bool) or not isinstance(turns, int) or not 1 <= turns <= 50:
                    raise ProtocolError('Velikost strani mora biti med 1 in 50 uporabniškimi opravili.',
                                        'invalid_history_page_size')
                start = _history_page_start(messages, before, turns)
                await self.emit('session.history', {
                    'session_id': session_id, 'messages': _visible_messages(messages[start:before]),
                    'history_before': start,
                }, request_id)
            elif command == 'skills.list':
                tools = self.tools or ToolSet(self.config, self.default_cwd)
                await self.emit('skills.list', {'skills': [
                    {'name': name, 'description': item['description']}
                    for name, item in tools.skills.items()]}, request_id)
            elif command == 'skills.search':
                query = data.get('query', '')
                if not isinstance(query, str) or len(query) > 200:
                    raise ProtocolError('Iskalni izraz mora biti besedilo do 200 znakov.', 'invalid_skill_query')
                tools = self.tools or ToolSet(self.config, self.default_cwd)
                matches = tools.search_skills(query)
                await self.emit('skills.search', {'skills': matches, 'count': len(matches),
                    'library_count': len(tools.library_skills), 'query': query}, request_id)
            elif command == 'compaction.set':
                self._require_session()
                self._require_idle()
                alias = self.session.data['model']
                percent = data.get('percent')
                enabled = data.get('enabled')
                if percent is not None:
                    percent = valid_percent(percent)
                if enabled is not None and not isinstance(enabled, bool):
                    raise ProtocolError('Vrednost enabled mora biti true ali false.', 'invalid_compaction')
                updated = set_compaction(self.config_path, alias, percent=percent, enabled=enabled)
                self.config = load_settings(self.config_path)
                self.agent = self._agent(self.session, self.tools)
                await self.emit('compaction.updated', {'model': alias, 'settings': updated}, request_id)
            elif command == 'compaction.get':
                alias = self._loaded_model()
                value = self.config.get('compaction', {})
                await self.emit('compaction.ready', {'model': alias, 'settings': value}, request_id)
            elif command == 'prompt.get':
                self._require_idle()
                current = load_settings(self.config_path)
                self.config['system_prompt'] = current['system_prompt']
                if self.session and self.tools:
                    self.agent = self._agent(self.session, self.tools)
                await self.emit('prompt.ready', {
                    'system_prompt': current['system_prompt'],
                    'config_digest': config_digest(self.config_path),
                }, request_id)
            elif command == 'prompt.set':
                self._require_idle()
                prompt = data.get('system_prompt')
                expected_digest = data.get('expected_digest')
                try:
                    updated = set_system_prompt(self.config_path, prompt,
                                                expected_digest=expected_digest)
                except StaleConfigError as error:
                    raise ProtocolError(str(error), 'stale_system_prompt') from error
                except ValueError as error:
                    raise ProtocolError(str(error), 'invalid_system_prompt') from error
                self.config['system_prompt'] = updated['system_prompt']
                if self.session and self.tools:
                    self.agent = self._agent(self.session, self.tools)
                await self.emit('prompt.updated', {
                    'system_prompt': updated['system_prompt'],
                    'config_digest': config_digest(self.config_path),
                }, request_id)
            elif command == 'runtime.status':
                await self._emit_runtime_status(request_id)
                if self.session and self._loaded_model() and not self.active_operation:
                    await self._wake_goal(self.session, self.tools, self._loaded_model())
            elif command == 'diagnostics.get':
                await self.emit('diagnostics.ready', {'events': recent_events(self.state)}, request_id)
            elif command == 'context.get':
                self._require_session()
                await self._request_context(request_id)
            elif command == 'session.goal':
                await self._goal(data, request_id)
            elif command == 'plan.mode':
                await self._plan_mode(data.get('action', 'toggle'), request_id)
            elif command == 'admin.reply':
                approval_id, approved = data.get('approval_id'), data.get('approved')
                pending = self.admin_requests.get(approval_id) if isinstance(approval_id, str) else None
                if pending is not None and not pending.done() and isinstance(approved, bool):
                    pending.set_result(approved)
            elif command == 'turn.send':
                self._require_session()
                self._require_idle()
                text = data.get('text')
                if not isinstance(text, str) or not text.strip():
                    raise ProtocolError('Vnos je prazen.', 'invalid_user_text')
                session = self.session
                sid = session.data['id']
                current = self.jobs.get(sid)
                self._lock_model_lifecycle()
                try:
                    if not current:
                        self.models = await self.backend.models()
                    alias = current.alias if current else self._loaded_model()
                    if not alias:
                        raise ProtocolError('Najprej naloži en model v llama.cpp.', 'model_required')
                    job = TurnJob(session, self.tools, request_id, text, alias,
                                  workspace_key(session.data['cwd']), {} if current else self._session_view(session))
                except BaseException:
                    self._unlock_model_if_idle()
                    raise
                if current:
                    self.pending_turns.setdefault(sid, deque()).append(job)
                else:
                    self.jobs[sid] = job
                await self.emit('command.accepted', {'command': command, 'job_id': request_id,
                                                    'queued': bool(current)}, request_id)
                await self._emit_jobs()
                self._ensure_dispatcher()
            elif command == 'turn.queue.clear':
                self._require_session()
                discarded = self.pending_turns.pop(self.session.data['id'], ())
                await self.emit('turn.queue.cleared', {'ids': [job.request_id for job in discarded]}, request_id)
                await self._emit_jobs()
            elif command == 'turn.cancel':
                job = self.jobs.get(self.session.data['id']) if self.session else None
                if job:
                    if job.session.active_goal:
                        job.session.save_goal({**job.session.active_goal, 'paused': True})
                        await self.emit('session.goal', {'goal': job.session.data['goal'], 'changed': True}, request_id)
                    if data.get('clear_queue') is True:
                        discarded = self.pending_turns.pop(job.session.data['id'], ())
                        await self.emit('turn.queue.cleared', {'ids': [item.request_id for item in discarded]}, request_id)
                    if job.task:
                        job.task.cancel()
                    else:
                        await self._complete_job(job, 'cancelled')
                elif self.active_operation:
                    self.active_operation.cancel()
                else:
                    raise ProtocolError('Trenutno ni aktivnega opravila.', 'nothing_to_cancel')
                await self.emit('command.accepted', {'command': command}, request_id)
            elif command == 'shell.request':
                self._require_session()
                if self.session.plan_mode:
                    raise ProtocolError('Neposredni ukazi v Plan mode niso na voljo.', 'plan_read_only')
                self._require_idle()
                if self.jobs:
                    raise ProtocolError('Neposredni ukaz je na voljo po zaključku opravil.', 'operation_busy')
                script = data.get('script')
                if not isinstance(script, str) or not script.strip():
                    raise ProtocolError('Ukaz je prazen.', 'invalid_shell_command')
                self.tools.validate('run_shell', {'script': script})
                self.active_request_id = request_id
                self.active_operation = asyncio.create_task(self._run_shell(script, request_id))
                await self.emit('command.accepted', {'command': command}, request_id)
            elif command == 'runtime.shutdown':
                await self.emit('runtime.stopping', {}, request_id)
                await self.shutdown(request_id)
            else:
                raise ProtocolError('Neznan protokolarni ukaz.', 'unknown_command')
        except ProtocolError as error:
            await self.emit('command.error', {'code': error.code, 'message': redact(str(error)),
                                               'details': error.details}, request_id)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if self.session and command in ('session.new', 'session.resume', 'session.rename', 'model.select',
                                            'context.get', 'compaction.set', 'turn.send', 'shell.request'):
                self.session.error(error, stage='gui_control')
            await self.emit('command.error', {'code': getattr(error, 'error_code', 'operation_failed'),
                                              'message': self._error_text(error)}, request_id)

    async def _goal(self, data, request_id):
        self._require_session()
        session = self.session
        identifier = session.data['id']
        if data.get('session_id') != identifier:
            raise ProtocolError('Cilj mora pripadati trenutno odprti seji.', 'stale_session')
        action = data.get('action')
        goal = session.data.get('goal')
        if action != 'status':
            self._require_idle()
            if identifier in self.jobs and action != 'pause':
                raise ProtocolError('Cilj lahko spremeniš po zaključku opravil te seje.', 'operation_busy')
            if action == 'set':
                value = data.get('text')
                if not isinstance(value, str) or not 1 <= len(value.strip()) <= 4000:
                    raise ProtocolError('Cilj mora imeti od 1 do 4000 znakov.', 'invalid_goal')
                goal = {'text': value.strip(), 'done': False}
            elif action == 'done' and goal:
                goal = {'text': goal['text'], 'done': True}
            elif action == 'resume' and goal and not goal.get('done'):
                goal = {'text': goal['text'], 'done': False}
            elif action == 'pause' and session.active_goal:
                goal = {**goal, 'paused': True}
            elif action == 'clear':
                goal = None
            else:
                raise ProtocolError('Najprej nastavi cilj z /goal <cilj>.', 'invalid_goal')
            session.save_goal(goal)
        await self.emit('session.goal', {'goal': goal, 'changed': action != 'status'}, request_id)
        if action in ('set', 'resume'):
            await self._wake_goal(session, self.tools)
        elif action == 'pause' and (job := self.jobs.get(identifier)):
            if job.task:
                job.task.cancel()
            else:
                await self._complete_job(job, 'cancelled')

    async def _wake_goal(self, session, tools, alias=None):
        sid = session.data['id']
        if self.closed or sid in self.jobs or not session.active_goal or not self.backend:
            return False
        if session.data.get('pending') or session.data.get('uncertain_calls'):
            session.save_goal({**session.active_goal, 'blocked': True,
                               'reason': 'Najprej preveri izid prekinjenega klica orodja.'})
            await self.emit('session.goal', {'goal': session.data['goal'], 'changed': True})
            return False
        try:
            self._lock_model_lifecycle()
            if alias is None:
                self.models = await self.backend.models()
                alias = self._loaded_model()
            if not alias:
                return False
            request_id = uuid4().hex
            goal = session.active_goal
            if goal is None or sid in self.jobs:
                return False
            text = GOAL_CONTINUE
            if not session.data['messages']:
                text = 'Začni delo na tem cilju:\n' + goal['text'] + '\n\n' + text
            self.jobs[sid] = TurnJob(session, tools, request_id, text, alias,
                                     workspace_key(session.data['cwd']), self._session_view(session, tools=tools))
        except (ApiError, OSError, ProtocolError, httpx.HTTPError):
            return False
        finally:
            self._unlock_model_if_idle()
        await self.emit('command.accepted', {'command': 'turn.send', 'job_id': request_id}, request_id)
        await self._emit_jobs()
        self._ensure_dispatcher()
        return True

    @staticmethod
    def _goal_progress(messages, start):
        old = {call_key(call) for message in messages[:start] for call in message.get('tool_calls', [])}
        calls = {call['id']: call_key(call) for message in messages[start:]
                 for call in message.get('tool_calls', [])}
        for message in messages[start:]:
            key = calls.get(message.get('tool_call_id'))
            if not key or key in old:
                continue
            try:
                result = json.loads(message.get('content', ''))
                if isinstance(result, dict) and outcome(result) == 'ok':
                    return True
            except (TypeError, ValueError):
                continue
        return False

    def _checkpoint_goal(self, session, status, code, message, start):
        goal = session.active_goal
        if not goal or self.closed or status == 'cancelled':
            return
        if status == 'error' and code not in GOAL_RETRYABLE_ERRORS:
            session.save_goal({**goal, 'blocked': True, 'reason': message or 'Izvajanje se je ustavilo.'})
            return
        progress = status == 'completed' and self._goal_progress(session.data['messages'], start)
        stalls = 0 if progress else goal.get('stalls', 0) + 1
        updated = {**goal, 'stalls': stalls}
        if stalls >= GOAL_STALL_LIMIT:
            updated.update(blocked=True, reason=message or 'Trije zaporedni koraki brez novega uspešnega klica.')
        if updated != goal:
            session.save_goal(updated)

    async def _plan_mode(self, action, request_id):
        self._require_session()
        if action not in ('toggle', 'on', 'off', 'status'):
            raise ProtocolError('Uporabi /plan, /plan on, /plan off ali /plan status.', 'invalid_plan_action')
        session = self.session
        if action != 'status':
            self._require_idle()
            if session.data['id'] in self.jobs:
                raise ProtocolError('Plan mode lahko spremeniš v trenutni seji, ko se njena opravila zaključijo.',
                                    'operation_busy')
            enabled = not session.plan_mode if action == 'toggle' else action == 'on'
            if enabled != session.plan_mode:
                previous = session.data
                session.data = {**previous, 'plan_mode': enabled}
                try:
                    session.save()
                except BaseException:
                    session.data = previous
                    raise
                self.tools.plan_mode = enabled
        await self.emit('plan.mode', {'enabled': session.plan_mode,
                                      'message': PLAN_NOTICE if session.plan_mode else 'Plan mode je izključen.',
                                      'tools': self._tool_names(self.tools)}, request_id)

    async def _start_background_command(self, command: str, data: dict, request_id: str):
        try:
            self._require_idle()
            if self.jobs and command in {'model.select', 'compaction.run', 'session.clear'}:
                raise ProtocolError('Počakaj, da se aktivna in čakajoča opravila zaključijo.', 'operation_busy')
            if command == 'session.rename' and self.session and self.session.data['id'] in self.jobs:
                raise ProtocolError('Sejo lahko urediš po zaključku njenega opravila.', 'operation_busy')
            if command in {'context.get', 'compaction.run', 'session.rename', 'session.clear'}:
                self._require_session()
            if command == 'model.select' and not isinstance(data.get('model'), str):
                raise ProtocolError('Manjka alias modela.', 'model_required')
            if command == 'session.resume' and not isinstance(data.get('session_id'), str):
                raise ProtocolError('Manjka ID seje.', 'session_id_required')
            if command == 'session.rename' and not isinstance(data.get('name'), str):
                raise ProtocolError('Manjka ime seje.', 'session_name_required')
            if command == 'session.clear':
                if data.get('confirmed') is not True or data.get('session_id') != self.session.data['id']:
                    raise ProtocolError('Brisanje mora biti potrjeno za trenutno odprto sejo.',
                                        'clear_confirmation_required')
                if self.session.plan_mode:
                    raise ProtocolError('Pred brisanjem izključi Plan mode z /plan off.', 'plan_mode_read_only')
            if command == 'session.new':
                if data.get('model') is not None and not isinstance(data['model'], str):
                    raise ProtocolError('Neveljaven alias modela.', 'invalid_model')
                self._valid_cwd(Path(data.get('cwd') or self.default_cwd))
            self.active_request_id = request_id
            self.active_operation = asyncio.create_task(
                self._run_background_command(command, data, request_id))
            await self.emit('command.accepted', {'command': command}, request_id)
        except ProtocolError as error:
            await self.emit('command.error', {'code': error.code, 'message': redact(str(error)),
                                               'details': error.details}, request_id)
        except Exception as error:
            await self.emit('command.error', {'code': getattr(error, 'error_code', 'operation_failed'),
                                              'message': self._error_text(error)}, request_id)

    async def _run_background_command(self, command: str, data: dict, request_id: str):
        status = 'completed'
        try:
            if command == 'session.new':
                alias = self._loaded_model() or data.get('model') or ''
                cwd = self._valid_cwd(Path(data.get('cwd') or self.default_cwd))
                session = Session(self.state, alias, cwd)
                session.acquire()
                await self._open_session(session, request_id=request_id)
            elif command == 'session.resume':
                identifier = data['session_id']
                if self.session and self.session.data['id'] == identifier:
                    job = self.jobs.get(identifier)
                    view = dict(job.view, job_id=job.request_id) if job else self._session_view(self.session)
                    await self.emit('session.opened', view, request_id)
                    if not job:
                        await self._wake_goal(self.session, self.tools)
                else:
                    job = self.jobs.get(identifier)
                    session = job.session if job else Session.resume(self.state, identifier)
                    saved_cwd = session.data['cwd']
                    try:
                        cwd = data.get('cwd', saved_cwd)
                        if not isinstance(cwd, str) or not cwd.strip():
                            raise ProtocolError('Izberi obstoječo delovno mapo.', 'invalid_workspace')
                        if not job:
                            session.data['cwd'] = str(self._valid_cwd(Path(cwd)))
                    except BaseException as error:
                        if not job:
                            session.release()
                        if isinstance(error, ProtocolError) and error.code == 'invalid_workspace':
                            raise ProtocolError('Shranjena delovna mapa ni dostopna. Izberi novo mapo.',
                                                'session_workspace_missing',
                                                {'session_id': identifier, 'cwd': saved_cwd}) from error
                        raise
                    await self._open_session(session, request_id=request_id,
                                             persist='cwd' in data and session.data['cwd'] != saved_cwd)
            elif command == 'session.rename':
                if not self.session.rename(data['name']):
                    raise ProtocolError('Ime seje mora vsebovati 2–100 znakov brez kontrolnih znakov.',
                                        'invalid_session_name')
                await self.emit('session.changed', self._session_summary(), request_id)
            elif command == 'session.clear':
                cwd = self.session.data['cwd']
                warning = clear_session(self.session, {Path(cwd).resolve(), workspace_key(cwd)})
                self.agent = self._agent(self.session, self.tools)
                await self.emit('session.cleared', {'session': self._session_view(self.session),
                                                    'warning': warning}, request_id)
            elif command == 'model.select':
                alias = data['model']
                await self._preflight_model(alias)
                if self.session:
                    self.session.data['model'] = alias
                    self.session.save()
                    self.agent = self._agent(self.session, self.tools)
                await self.emit('model.selected', {'model': alias, 'models': self._model_rows()}, request_id)
                if self.session:
                    await self.emit('session.changed', self._session_summary(), request_id)
                    await self._wake_goal(self.session, self.tools, alias)
            elif command == 'compaction.run':
                if alias := self._loaded_model():
                    self.session.data['model'] = alias
                await self.emit('compaction.started', {'model': self.session.data['model']}, request_id)
                result = await self.agent.compact_now()
                await self._flush_agent_emits()
                await self.emit('compaction.completed', result, request_id)
                if result.get('compacted'):
                    await self.emit('session.changed', self._session_summary(), request_id)
        except asyncio.CancelledError:
            status = 'cancelled'
            if self.session and self.session.recover_interrupted():
                await self.emit('session.recovered', self._session_view(self.session), request_id)
            try:
                self.models = await self.backend.models()
                if not self.session:
                    self.selected_model = self._loaded_model()
            except Exception:
                pass
            await self._emit_runtime_status(request_id)
        except ProtocolError as error:
            status = 'error'
            await self.emit('command.error', {'code': error.code, 'message': redact(str(error)),
                                               'details': error.details}, request_id)
        except Exception as error:
            status = 'error'
            if self.session and command in ('session.new', 'session.resume', 'session.rename', 'model.select',
                                            'context.get', 'compaction.run'):
                self.session.error(error, stage='gui_control')
            await self.emit('command.error', {'code': getattr(error, 'error_code', 'operation_failed'),
                                              'message': self._error_text(error)}, request_id)
        finally:
            try:
                await self._flush_agent_emits()
            finally:
                self.active_operation = None
                self.active_request_id = None
                await self.emit('operation.completed', {'operation': command, 'status': status}, request_id)

    async def _emit_jobs(self):
        await self.emit('jobs.status', {'jobs': [{
            'id': job.request_id, 'session_id': job.session.data['id'],
            'state': job.state,
            'queue': [item.text[:100] for item in self.pending_turns.get(job.session.data['id'], ())],
        } for job in self.jobs.values()]})

    def _ensure_dispatcher(self):
        if not self.closed and (not self.dispatcher or self.dispatcher.done()):
            self.dispatcher = asyncio.create_task(self._dispatch_turns())

    def _lock_model_lifecycle(self):
        if self._lifecycle_lock:
            return
        lock = (self.config_path.parent / '.model-lifecycle.lock').open('a')
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            raise ProtocolError('Model se nalaga ali odklaplja. Poskusi po zaključku.', 'operation_busy') from None
        self._lifecycle_lock = lock

    def _unlock_model_if_idle(self):
        if not self.jobs and self._lifecycle_lock:
            self._lifecycle_lock.close()
            self._lifecycle_lock = None

    async def _dispatch_turns(self):
        while self.jobs and not self.closed:
            waiting = [job for job in self.jobs.values() if not job.task]
            if not waiting:
                return
            try:
                self.models = await self.backend.models()
                alias = self._loaded_model()
                slots = await self.backend.slots(alias) if alias else []
            except (ValueError, OSError, ApiError, httpx.HTTPError) as error:
                for job in waiting:
                    if self.jobs.get(job.session.data['id']) is job:
                        await self._complete_job(job, 'error', self._error_text(error))
                continue
            active = [job for job in self.jobs.values() if job.task]
            free = sum(slot.get('is_processing') is False for slot in slots)
            capacity = min(2, len(slots))
            changed = False
            for job in waiting:
                if self.closed or self.jobs.get(job.session.data['id']) is not job:
                    continue
                if job.alias != alias:
                    await self._complete_job(job, 'error', 'Naloženi model se je med čakanjem spremenil.')
                    continue
                conflict = any(workspaces_overlap(job.workspace, other.workspace) for other in active)
                state = 'waiting_workspace' if conflict else 'waiting_model'
                if not conflict and free and len(active) < capacity:
                    free -= 1
                    active.append(job)
                    state = 'running'
                    job.task = asyncio.create_task(self._run_turn(job.text, job.request_id, job))
                changed |= job.state != state
                job.state = state
            if changed:
                await self._emit_jobs()
            await asyncio.sleep(0.25)

    async def _complete_job(self, job, status, error=None):
        session = job.session
        sid = session.data['id']
        token = self._event_scope.set((session, job.request_id))
        try:
            if error:
                await self.emit('turn.failed', {'error': error})
            await self.emit('operation.completed', {'operation': 'turn', 'status': status})
            self.jobs.pop(sid, None)
            pending = self.pending_turns.get(sid)
            if pending and not self.closed:
                next_job = pending.popleft()
                next_job.view = self._session_view(session)
                self.jobs[sid] = next_job
                if not pending:
                    self.pending_turns.pop(sid, None)
                self._ensure_dispatcher()
            else:
                if error and session.active_goal and not self.closed:
                    session.save_goal({**session.active_goal, 'blocked': True, 'reason': error})
                    await self.emit('session.goal', {'goal': session.data['goal'], 'changed': True})
                woken = status != 'cancelled' and await self._wake_goal(session, job.tools, job.alias)
                if not woken and session is not self.session:
                    session.release()
            self._unlock_model_if_idle()
            await self._emit_jobs()
        finally:
            self._event_scope.reset(token)

    async def _request_context(self, request_id):
        session = self.session
        alias = self._loaded_model()
        messages, schemas = self.agent.messages(), self.agent.schemas()

        async def measure():
            token = self._event_scope.set((session, request_id))
            try:
                if not alias:
                    raise ValueError('Trenutno ni naloženega modela.')
                budget = await asyncio.wait_for(self.backend.budget(alias, messages, schemas, enforce=False), 12)
            except Exception as error:
                await self.emit('context.unknown', {'model': alias, 'error': self._error_text(error)})
            else:
                selected = self.config.get('compaction', {})
                await self.emit('context.ready', {'model': alias, 'budget': budget,
                    'compaction_enabled': selected.get('enabled', True),
                    'trigger_percent': selected.get('model_percent', {}).get(
                        alias, selected.get('trigger_percent', 80.0))})
            finally:
                self._event_scope.reset(token)

        task = asyncio.create_task(measure())
        self.measurements.add(task)
        task.add_done_callback(self.measurements.discard)

    async def _run_turn(self, text: str, request_id: str, job=None):
        status = 'completed'
        answer = ''
        session = job.session if job else self.session
        tools = job.tools if job else self.tools
        scope = self._event_scope.set((session, request_id)) if job else None
        start = len(session.data['messages']) if session else 0
        code = None
        last_goal = session.data.get('goal') if session else None
        try:
            if job:
                session.data['model'] = job.alias
            agent = self._make_agent(session, tools) if job else self.agent
            await self.emit('turn.preparing', {'model': session.data['model']}, request_id)
            await self._switch_guard(session.data['model'])
            await self.emit('turn.ready', {'model': session.data['model']}, request_id)
            answer = await agent.turn(text)
        except asyncio.CancelledError:
            status = 'cancelled'
            if session and session.recover_interrupted():
                await self.emit('session.recovered', self._session_view(session), request_id)
        except Exception as error:
            status = 'error'
            answer = self._error_text(error)
            code = ('model_transport_interrupted' if isinstance(error, httpx.TransportError)
                    else getattr(error, 'error_code', None))
            if isinstance(error, SessionSizeError) and session and session.path.is_file():
                # The failed atomic write left the previous checkpoint intact.
                session.data = json.loads(session.path.read_text())
            # Agent emits the detailed structured failure and records it once.
            if not getattr(error, 'agent_logged', False):
                await self.emit('turn.failed', {'error': self._error_text(error),
                                                'error_type': type(error).__name__,
                                                'error_code': getattr(error, 'error_code', None)}, request_id)
        finally:
            try:
                await self._flush_agent_emits()
                if session:
                    if job:
                        try:
                            self._checkpoint_goal(session, status, code, answer if status == 'error' else '', start)
                        except (OSError, ValueError) as error:
                            await self.emit('turn.failed', {'error': self._error_text(error)}, request_id)
                            status = 'cancelled'
                    goal = session.data.get('goal')
                    if goal != last_goal and not session.active_goal:
                        await self.emit('session.goal', {'goal': goal, 'changed': True}, request_id)
                    await self.emit('session.changed', self._session_summary(session), request_id)
            finally:
                if job:
                    try:
                        await self._complete_job(job, status)
                    finally:
                        self._event_scope.reset(scope)
                else:
                    self.active_operation = None
                    self.active_request_id = None
                    await self.emit('operation.completed', {'operation': 'turn', 'status': status}, request_id)
        return status, answer

    async def _run_shell(self, script: str, request_id: str):
        status = 'completed'
        completion = {'status': 'unknown'}
        try:
            result = await self.agent.execute_direct_shell(script)
            status = result.get('status', 'unknown')
            completion = {'status': status, 'result': result}
        except asyncio.CancelledError:
            status = 'unknown'
            if self.session and self.session.recover_interrupted():
                await self.emit('session.recovered', self._session_view(self.session), request_id)
            completion = {'status': status,
                          'message': 'Ukaz je bil prekinjen; posledice je treba preveriti.'}
        except Exception as error:
            status = 'error'
            if isinstance(error, SessionSizeError) and self.session and self.session.path.is_file():
                self.session.data = json.loads(self.session.path.read_text())
            completion = {'status': status, 'error': self._error_text(error)}
        finally:
            try:
                await self._flush_agent_emits()
                if self.session:
                    await self.emit('session.changed', self._session_summary(), request_id)
            finally:
                self.active_operation = None
                self.active_request_id = None
                await self.emit('shell.completed', completion, request_id)

    def _session_summary(self, session=None):
        session = session or self.session
        if not session:
            return {}
        data = session.data
        return {'id': data['id'], 'name': data.get('name', 'nova-seja'),
                'model': data['model'], 'cwd': data['cwd'],
                'message_count': len(data['messages']), 'compaction': data.get('compaction') or {}}

    def _require_session(self):
        if not self.session or not self.agent or not self.tools:
            raise ProtocolError('Najprej odpri novo ali obstoječo sejo.', 'session_required')

    def _require_idle(self):
        if self.active_operation and not self.active_operation.done():
            raise ProtocolError('Prejšnje opravilo še poteka.', 'operation_busy')

    @staticmethod
    def _error_text(error: BaseException) -> str:
        if isinstance(error, ApiError):
            return redact(str(error))
        return redact(str(error)) or type(error).__name__

    async def input_loop(self):
        loop = asyncio.get_running_loop()
        fd = sys.stdin.fileno()
        was_blocking = os.get_blocking(fd)
        os.set_blocking(fd, False)
        queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        buffer = bytearray()

        def readable():
            try:
                data = os.read(fd, 65536)
            except BlockingIOError:
                return
            except OSError:
                queue.put_nowait(None)
                return
            if not data:
                if buffer:
                    queue.put_nowait(bytes(buffer))
                    buffer.clear()
                queue.put_nowait(None)
                return
            buffer.extend(data)
            while True:
                newline = buffer.find(b'\n')
                if newline < 0:
                    break
                line = bytes(buffer[:newline])
                del buffer[:newline + 1]
                queue.put_nowait(line)

        loop.add_reader(fd, readable)
        try:
            while not self.closed:
                raw = await queue.get()
                if raw is None:
                    break
                try:
                    request = parse_request(raw)
                except ProtocolError as error:
                    await self.emit('protocol.error', {'code': error.code, 'message': str(error)})
                    continue
                await self.dispatch(request)
        finally:
            loop.remove_reader(fd)
            os.set_blocking(fd, was_blocking)

    async def shutdown(self, request_id: str | None = None):
        self.closed = True
        self.pending_turns.clear()
        if self.dispatcher:
            self.dispatcher.cancel()
            await asyncio.gather(self.dispatcher, return_exceptions=True)
        jobs = list(self.jobs.values())
        for job in jobs:
            if job.task:
                job.task.cancel()
            else:
                await self._complete_job(job, 'cancelled')
        await asyncio.gather(*(job.task for job in jobs if job.task), return_exceptions=True)
        for job in list(self.jobs.values()):
            await self._complete_job(job, 'cancelled')
        measurements = tuple(self.measurements)
        for task in measurements:
            task.cancel()
        await asyncio.gather(*measurements, return_exceptions=True)
        if self.active_operation and not self.active_operation.done():
            self.active_operation.cancel()
            await asyncio.gather(self.active_operation, return_exceptions=True)
        if self.session:
            try:
                self.session.event('session_end', stage='gui_shutdown', status='closed')
            finally:
                self.session.release()
                self.session = None
        if self.tools:
            self.tools = None
        if self.web_task:
            self.web_task.cancel()
            await asyncio.gather(self.web_task, return_exceptions=True)
            self.web_task = None
        if self.web:
            await self.web.close()
            self.web = None
        if self.backend:
            await self.backend.close()
            self.backend = None
        if self.state:
            record(self.state, 'process_end', stage='gui_shutdown', status='closed')
        await self.emit('runtime.stopped', {}, request_id)


async def run(options) -> int:
    runtime = GuiProtocol(options)
    try:
        await runtime.start()
        await runtime.input_loop()
        if not runtime.closed:
            await runtime.shutdown()
        return 0
    except BaseException as error:
        if runtime.state:
            failure(runtime.state, error, stage='gui_protocol')
        await runtime.emit('runtime.error', {'error_type': type(error).__name__,
                                              'message': runtime._error_text(error)})
        await runtime.shutdown()
        if isinstance(error, asyncio.CancelledError):
            raise
        return 1

