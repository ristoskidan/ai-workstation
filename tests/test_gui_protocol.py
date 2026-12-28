import asyncio
from io import StringIO
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from local_agent.agent import Agent
from local_agent.diagnostics import record
from local_agent.gui_protocol import GuiProtocol, ProtocolError, parse_request
from local_agent.session import Session
from local_agent.settings import atomic_json, config_digest, defaults
from local_agent.superior_tools import memory_workspace, storage_lock
from local_agent.tools import ToolInputError, ToolSet, definition
from mf_cli_gui.safe_markdown import safe_markdown


class GuiProtocolTests(unittest.TestCase):
    def test_request_shape_is_checked_without_a_payload_size_cap(self):
        valid = parse_request(b'{"version":1,"id":"req-1","command":"sessions.list","data":{}}')
        self.assertEqual(valid, {'id': 'req-1', 'command': 'sessions.list', 'data': {}})
        for raw in (
            b'not json',
            b'{"version":1,"id":"x","command":"sessions.list","extra":1}',
            b'{"version":1,"id":"x","command":"sessions.list","data":[]}',
        ):
            with self.subTest(raw=raw), self.assertRaises(ProtocolError):
                parse_request(raw)
        large = 'x' * 1_100_000
        accepted = parse_request(json.dumps({'version': 1, 'id': 'big', 'command': 'turn.send',
                                             'data': {'text': large}}).encode())
        self.assertEqual(len(accepted['data']['text']), len(large))

    def test_protocol_emits_complete_event_data(self):
        async def check():
            with tempfile.TemporaryDirectory(prefix='mf-cli-protocol-') as directory:
                root = Path(directory)
                config = root / 'settings.json'
                atomic_json(config, {**defaults(), 'state_dir': str(root / 'state')})
                runtime = GuiProtocol(SimpleNamespace(config=config, cwd=root, no_web=True))
                output = StringIO()
                with patch('local_agent.gui_protocol.sys.stdout', output):
                    await runtime.emit('large', {'content': 'x' * 70_000})
                self.assertEqual(json.loads(output.getvalue())['data']['content'], 'x' * 70_000)
        asyncio.run(check())

    def test_untrusted_markdown_cannot_load_html_or_image_resources(self):
        source = '![oddaljena](https://example.invalid/pixel.png)\n<img src="https://example.invalid/x">\n```html\n<img src="local-code-example">\n```'
        rendered = safe_markdown(source)
        self.assertNotIn('https://example.invalid', rendered)
        self.assertIn('slika: oddaljena', rendered)
        self.assertNotIn('<img', rendered.partition('```')[0])
        self.assertIn('<img src="local-code-example">', rendered)


class DirectShellTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mf-cli-gui-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = defaults()
        self.config['state_dir'] = str(self.root / 'state')
        self.tools = ToolSet(self.config, self.root)
        self.session = Session(self.root / 'state', 'synthetic', self.root)
        self.session.acquire()
        self.addCleanup(self.session.release)
        self.events = []
        self.agent = Agent(self.config, None, self.tools, self.session,
                           emit=lambda _text: None,
                           event_callback=lambda name, data: self.events.append((name, data)))

    async def test_user_shell_is_journaled_and_streams_actual_output(self):
        result = await self.agent.execute_direct_shell('printf "Živjo\n"')
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['stdout'], 'Živjo\n')
        self.assertEqual([item['role'] for item in self.session.data['messages']],
                         ['user', 'assistant', 'tool'])
        streamed = ''.join(data['text'] for name, data in self.events if name == 'tool.output')
        self.assertIn('Živjo', streamed)
        tool_events = [data for name, data in self.events if name.startswith('tool.')]
        self.assertTrue(tool_events)
        self.assertEqual({data['turn_id'] for data in tool_events}, {self.agent.turn_id})
        self.assertIsNone(self.session.data['pending'])
        self.assertFalse(hasattr(self.tools, 'grants'))

    async def test_direct_shell_runs_without_an_application_grant(self):
        file_path = self.root / 'allowed.txt'
        file_path.write_text('temporary test fixture')
        result = await self.agent.execute_direct_shell(f'rm -- {file_path}')
        self.assertEqual(result['status'], 'ok')
        self.assertFalse(file_path.exists())
        tool_results = [json.loads(message['content']) for message in self.session.data['messages']
                        if message['role'] == 'tool']
        self.assertEqual([result['status'] for result in tool_results], ['ok'])


class ShellExecutionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mf-cli-gui-shell-approval-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = defaults()
        self.config['state_dir'] = str(self.root / 'state')
        self.session = Session(self.root / 'state', 'synthetic', self.root)
        self.session.acquire()
        self.addCleanup(self.session.release)
        self.runtime = GuiProtocol(SimpleNamespace(config=self.root / 'settings.json',
                                                   cwd=self.root, no_web=True))
        self.runtime.config = self.config
        self.runtime.state = self.session.state
        self.runtime.session = self.session
        self.runtime.agent = object()
        self.runtime.tools = ToolSet(self.config, self.root)
        self.events = []

        async def emit(event, data=None, request_id=None):
            self.events.append((event, data or {}, request_id))

        self.runtime.emit = emit

    async def test_clear_resets_only_the_active_session_and_workstation_stores(self):
        runtime, session = self.runtime, self.session
        runtime.config = self.config
        (self.root / '.git').touch()
        cwd = self.root / 'nested'
        cwd.mkdir()
        session.data.update(cwd=str(cwd), name='Stalna seja', messages=[{'role': 'user', 'content': 'old'}],
                            compaction={'summary': 'old'}, pending={'id': 'old'}, uncertain_calls=['old'])
        session.save()
        other = Session(session.state, 'synthetic', self.root)
        other.save()
        other_before = other.path.read_bytes()
        session.event('session_start')
        event_log = session.state / 'events' / f'{session.data["id"]}.jsonl'
        active_stores = [memory_workspace(session.state, project) / '.omni-memory' / 'omni.db'
                         for project in (cwd, self.root)]
        active_stores += [session.state / 'superior' / 'token-optimizer' / 'cache' / 'entry']
        other_store = memory_workspace(session.state, self.root / 'other-project') / '.omni-memory' / 'omni.db'
        for path in [*active_stores, other_store]:
            path.parent.mkdir(parents=True)
            path.write_text('fixture')

        identifier = session.data['id']
        request = {'id': 'clear', 'command': 'session.clear',
                   'data': {'session_id': identifier, 'confirmed': True}}
        await runtime.dispatch({**request, 'data': {'session_id': identifier}})
        self.assertEqual(self.events[-1][1]['code'], 'clear_confirmation_required')
        await runtime.dispatch({**request, 'data': {'session_id': other.data['id'], 'confirmed': True}})
        self.assertEqual(self.events[-1][1]['code'], 'clear_confirmation_required')
        session.data['plan_mode'] = True
        await runtime.dispatch(request)
        self.assertEqual(self.events[-1][1]['code'], 'plan_mode_read_only')
        session.data['plan_mode'] = False
        runtime.jobs[identifier] = object()
        await runtime.dispatch(request)
        self.assertEqual(self.events[-1][1]['code'], 'operation_busy')
        runtime.jobs.clear()
        with storage_lock(session.state):
            await runtime.dispatch(request)
            await runtime.active_operation
        self.assertEqual(self.events[-1][1]['status'], 'error')
        with patch.object(session, 'save', side_effect=OSError('fixture write failure')):
            await runtime.dispatch(request)
            await runtime.active_operation
        self.assertEqual(self.events[-1][1]['status'], 'error')
        self.assertEqual(session.data['messages'][0]['content'], 'old')
        self.assertTrue(all(p.is_file() for p in [event_log, *active_stores, other_store]))

        await runtime.dispatch(request)
        await runtime.active_operation
        cleared = next(data['session'] for event, data, _ in self.events if event == 'session.cleared')
        self.assertEqual((cleared['id'], cleared['name'], cleared['messages']), (identifier, 'Stalna seja', []))
        saved = json.loads(session.path.read_text())
        self.assertEqual(saved['messages'], [])
        self.assertIsNone(saved['pending'])
        self.assertNotIn('compaction', saved)
        self.assertNotIn('uncertain_calls', saved)
        self.assertTrue(all(not p.exists() for p in [event_log, *active_stores]))
        self.assertEqual(other.path.read_bytes(), other_before)
        self.assertEqual(other_store.read_text(), 'fixture')
        self.assertEqual(list(session.state.glob('.clear-*')), [])

    async def test_shell_request_executes_directly_without_an_approval_roundtrip(self):
        file_path = self.root / 'to-remove'
        file_path.write_text('temporary')
        self.runtime.agent = Agent(self.config, None, self.runtime.tools, self.session,
                                   emit=lambda _message: None,
                                   event_callback=self.runtime.emit_agent)
        await self.runtime.dispatch({'id': 'shell-request', 'command': 'shell.request',
                                     'data': {'script': f'rm -- {file_path}'}})
        operation = self.runtime.active_operation
        self.assertEqual(self.events[-1][0], 'command.accepted')
        await operation
        self.assertFalse(file_path.exists())
        self.assertEqual(self.events[-1][0], 'shell.completed')
        self.assertEqual(self.events[-1][1]['status'], 'ok')
        self.assertIsNone(self.runtime.active_operation)

    async def test_cancelled_shell_reaps_child_and_reports_uncertain_result(self):
        pid_path = self.root / 'child.pid'
        child_code = ('import os, time; from pathlib import Path; '
                      f'Path({str(pid_path)!r}).write_text(str(os.getpid())); time.sleep(60)')
        script = f'{shlex.quote(sys.executable)} -c {shlex.quote(child_code)}'
        self.runtime.agent = Agent(self.config, None, self.runtime.tools, self.session,
                                   emit=lambda _message: None,
                                   event_callback=self.runtime.emit_agent)

        await self.runtime.dispatch({'id': 'shell-request', 'command': 'shell.request',
                                     'data': {'script': script}})
        operation = self.runtime.active_operation

        for _ in range(200):
            if pid_path.is_file():
                break
            await asyncio.sleep(0.01)
        self.assertTrue(pid_path.is_file(), 'approved shell command did not start its child')
        child_pid = int(pid_path.read_text())

        await self.runtime.dispatch({'id': 'shell-cancel', 'command': 'turn.cancel', 'data': {}})
        await asyncio.wait_for(operation, timeout=5)

        self.assertEqual(self.events[-1][0], 'shell.completed')
        self.assertEqual(self.events[-1][1]['status'], 'unknown')
        self.assertIsNone(self.runtime.active_operation)
        self.assertIsNotNone(self.session.data.get('uncertain_calls'))
        event_names = [event for event, _data, _request in self.events]
        self.assertLess(event_names.index('tool.unknown'), event_names.index('shell.completed'))
        with self.assertRaises(ProcessLookupError):
            os.kill(child_pid, 0)


class GuiRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mf-cli-gui-permissions-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = defaults()
        self.config['state_dir'] = str(self.root / 'state')
        self.session = Session(self.root / 'state', 'synthetic', self.root)
        self.session.acquire()
        self.addCleanup(self.session.release)
        self.runtime = GuiProtocol(SimpleNamespace(config=self.root / 'settings.json',
                                                   cwd=self.root, no_web=True))
        self.runtime.state = self.session.state
        self.runtime.session = self.session
        self.runtime.agent = object()
        self.runtime.tools = ToolSet(self.config, self.root)
        self.events = []
        self.completion_emitted_when_idle = False

        async def emit(event, data=None, request_id=None):
            self.events.append((event, data or {}, request_id))
            if event == 'operation.completed':
                self.completion_emitted_when_idle = self.runtime.active_operation is None

        self.runtime.emit = emit

    async def test_protocol_events_include_active_session_and_request_ids(self):
        output = StringIO()
        with patch('local_agent.gui_protocol.sys.stdout', output):
            await GuiProtocol.emit(self.runtime, 'test.event', {'content': 'x' * 70_000}, 'request-1')

        envelope = json.loads(output.getvalue())
        self.assertEqual(envelope['version'], 1)
        self.assertEqual(envelope['event'], 'test.event')
        self.assertEqual(envelope['session_id'], self.session.data['id'])
        self.assertEqual(envelope['request_id'], 'request-1')
        self.assertEqual(len(envelope['data']['content']), 70_000)

    async def test_diagnostics_command_exposes_only_bounded_metadata(self):
        record(self.runtime.state, 'error', session=self.session.data['id'],
               error_type='RuntimeError', error_code='synthetic_error', prompt='private prompt')
        event_file = self.runtime.state / 'events' / (self.session.data['id'] + '.jsonl')
        with event_file.open('a') as stream:
            stream.write(json.dumps({'timestamp': '0000', 'event': 'manual',
                                     'prompt': 'must not be exposed'}) + '\n')

        await self.runtime.dispatch({'id': 'diag-1', 'command': 'diagnostics.get', 'data': {}})

        self.assertEqual(self.events[-1][0], 'diagnostics.ready')
        rows = self.events[-1][1]['events']
        self.assertLessEqual(len(rows), 40)
        self.assertEqual(rows[-1]['event'], 'error')
        self.assertEqual(rows[-1]['error_code'], 'synthetic_error')
        self.assertNotIn('prompt', json.dumps(rows))
        self.assertNotIn('private prompt', json.dumps(rows))

    async def test_system_prompt_can_be_loaded_saved_and_applied_to_the_open_session(self):
        settings_path = self.runtime.config_path
        atomic_json(settings_path, self.config)
        self.runtime.config = self.config

        await self.runtime.dispatch({'id': 'prompt-read', 'command': 'prompt.get', 'data': {}})
        prompt_event = self.events[-1]
        self.assertEqual(prompt_event[0], 'prompt.ready')
        self.assertEqual(prompt_event[1]['system_prompt'], self.config['system_prompt'])
        self.assertEqual(prompt_event[1]['config_digest'], config_digest(settings_path))

        replacement = 'Odgovori kratko in preveri rezultat.\n'
        await self.runtime.dispatch({'id': 'prompt-save', 'command': 'prompt.set', 'data': {
            'system_prompt': replacement,
            'expected_digest': prompt_event[1]['config_digest'],
        }})

        saved = self.events[-1]
        self.assertEqual(saved[0], 'prompt.updated')
        self.assertTrue(saved[1]['system_prompt'].startswith(replacement))
        self.assertEqual(self.runtime.agent.messages()[0]['content'], saved[1]['system_prompt'])
        self.assertEqual(json.loads(settings_path.read_text())['system_prompt'], saved[1]['system_prompt'])

    async def test_turn_finishes_and_releases_operation_before_completion_event(self):
        class IdleAgent:
            async def turn(self, _text):
                return None

        self.runtime.agent = IdleAgent()
        async def no_switch_guard(_alias):
            return None
        self.runtime._switch_guard = no_switch_guard
        self.runtime.active_operation = asyncio.current_task()
        await self.runtime._run_turn('synthetic turn', 'turn-1')
        self.assertTrue(self.completion_emitted_when_idle)
        changed = next(index for index, event in enumerate(self.events) if event[0] == 'session.changed')
        completed = next(index for index, event in enumerate(self.events)
                         if event[0] == 'operation.completed')
        self.assertLess(changed, completed)
        self.assertIn(('operation.completed', {'operation': 'turn', 'status': 'completed'}, 'turn-1'),
                      self.events)

    async def test_new_session_opens_without_loaded_model(self):
        runtime = self.runtime
        runtime.config = self.config
        before = self.session
        before.data['plan_mode'] = True
        before.save()
        await runtime.dispatch({'id': 'new', 'command': 'session.new', 'data': {'cwd': str(self.root)}})
        await runtime.active_operation
        self.addCleanup(runtime.session.release)
        opened = next(data for event, data, _ in self.events if event == 'session.opened')
        self.assertNotEqual(opened['id'], before.data['id'])
        self.assertIsNone(opened['model'])
        self.assertFalse(opened['plan_mode'])
        self.assertTrue(json.loads(before.path.read_text())['plan_mode'])

    async def test_sudo_waits_for_exact_gui_approval_before_launching_pkexec(self):
        runtime = self.runtime
        runtime.tools.approve_privileged = runtime._approve_privileged
        argv = {'argv': ['sudo', '/usr/bin/true']}
        with patch.object(runtime.tools, 'command', new=AsyncMock(return_value={'status': 'ok'})) as command:
            for approved in (False, True):
                call = asyncio.create_task(runtime.tools.execute('run_command', argv))
                await asyncio.sleep(0)
                event, data, _ = self.events[-1]
                self.assertEqual(event, 'admin.request')
                self.assertEqual(data['argv'], ['/usr/bin/true'])
                self.assertNotIn('role_name', data)
                await runtime.dispatch({'id': 'wrong', 'command': 'admin.reply',
                                        'data': {'approval_id': 'wrong', 'approved': True}})
                self.assertFalse(call.done())
                command.assert_not_awaited()
                await runtime.dispatch({'id': 'reply', 'command': 'admin.reply',
                                        'data': {'approval_id': data['approval_id'], 'approved': approved}})
                result = await asyncio.wait_for(call, 2)
                self.assertEqual(result['status'], 'ok' if approved else 'error')
                self.assertFalse(runtime.admin_requests)
            command.assert_awaited_once()
            executed = command.await_args.args[0]
            self.assertEqual(executed[:2], ['/usr/bin/pkexec', '--disable-internal-agent'])
            self.assertEqual(executed[-1], '/usr/bin/true')
            runtime.tools.plan_mode = True
            with self.assertRaises(ToolInputError):
                await runtime.tools.execute('run_command', argv)
            command.assert_awaited_once()

    async def test_plan_mode_persists_and_enforces_read_and_web_at_execution(self):
        runtime = self.runtime
        runtime.config = self.config
        web_call = AsyncMock(return_value={'status': 'ok'})
        runtime.tools.web = SimpleNamespace(
            schemas=[definition('web_search', 'Search', {'query': {'type': 'string'}}, ['query']),
                     definition('web_publish', 'Publish', {}, [])],
            mapping={'web_search': 'search', 'web_publish': 'publish'}, call=web_call,
        )
        agent = Agent(self.config, None, runtime.tools, self.session, emit=lambda _: None)
        self.assertNotIn('Si v Plan mode', agent.messages()[0]['content'])

        await runtime.dispatch({'id': 'plan', 'command': 'plan.mode', 'data': {'action': 'on'}})
        state = next(data for event, data, _ in self.events if event == 'plan.mode')
        self.assertTrue(state['enabled'])
        self.assertIn('Si v Plan mode', agent.messages()[0]['content'])
        self.assertTrue(json.loads(self.session.path.read_text())['plan_mode'])
        fixture = self.root / 'sample.txt'
        fixture.write_text('primer za branje')
        read = await runtime.tools.execute('read_file', {'path': str(fixture)})
        self.assertIn('primer za branje', read['content'])
        await runtime.tools.execute('web_search', {'query': 'test'})
        web_call.assert_awaited_once_with('web_search', {'query': 'test'})
        for tool, args in [('create_file', {'path': str(fixture), 'content': 'prepis'}),
                           ('run_command', {'argv': ['true']}), ('http_get', {'url': 'http://localhost/'}),
                           ('web_publish', {}), ('omni_remember', {})]:
            with self.assertRaises(ToolInputError) as blocked:
                await runtime.tools.execute(tool, args)
            self.assertEqual(blocked.exception.error_code, 'plan_read_only')
        await runtime.dispatch({'id': 'shell', 'command': 'shell.request', 'data': {'script': 'true'}})
        self.assertEqual(self.events[-1][1]['code'], 'plan_read_only')
        self.assertEqual(fixture.read_text(), 'primer za branje')

        self.session.release()
        resumed = Session.resume(self.session.state, self.session.data['id'])
        self.addCleanup(resumed.release)
        runtime.session = resumed
        self.assertTrue(resumed.plan_mode)
        self.assertTrue(runtime._session_view(resumed)['plan_mode'])
        await runtime.dispatch({'id': 'off', 'command': 'plan.mode', 'data': {'action': 'off'}})
        self.assertFalse(resumed.plan_mode)
        self.assertTrue(any(tool['function']['name'] == 'create_file' for tool in runtime.tools.schemas()))

    async def test_same_session_queues_turns_in_order(self):
        runtime = self.runtime
        runtime.config = self.config
        started = asyncio.Queue()
        release = asyncio.Semaphore(0)

        class TestAgent:
            async def turn(self, text):
                await started.put(text)
                await release.acquire()

        class TestBackend:
            async def models(self):
                return [{'id': 'synthetic', 'status': {'value': 'loaded'}}]

            async def slots(self, _alias):
                return [{'is_processing': False}, {'is_processing': False}]

            async def close(self):
                pass

        async def switch_guard(_alias):
            pass

        runtime.backend = TestBackend()
        runtime._make_agent = lambda *_: TestAgent()
        runtime._switch_guard = switch_guard
        self.addAsyncCleanup(runtime.shutdown)

        for index, text in enumerate(('prvi', 'drugi', 'tretji')):
            await runtime.dispatch({'id': str(index), 'command': 'turn.send', 'data': {'text': text}})
        self.assertEqual(self.events[-1][1]['jobs'][0]['queue'], ['drugi', 'tretji'])
        self.assertEqual(await asyncio.wait_for(started.get(), 2), 'prvi')
        self.assertTrue(started.empty())
        release.release()
        self.assertEqual(await asyncio.wait_for(started.get(), 2), 'drugi')
        self.assertTrue(started.empty())
        release.release()
        self.assertEqual(await asyncio.wait_for(started.get(), 2), 'tretji')

        await runtime.dispatch({'id': 'waiting', 'command': 'turn.send', 'data': {'text': 'za odstranitev'}})
        await runtime.dispatch({'id': 'clear', 'command': 'turn.queue.clear', 'data': {}})
        self.assertIn(('turn.queue.cleared', {'ids': ['waiting']}, 'clear'), self.events)
        self.assertFalse(runtime.pending_turns)
        self.assertTrue(started.empty())


class ModelPreflightTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mf-cli-gui-preflight-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.alias = 'synthetic-model'
        self.runtime = GuiProtocol(SimpleNamespace(config=self.root / 'settings.json',
                                                   cwd=self.root, no_web=True))
        self.runtime.state = self.root / 'state'

        class Backend:
            async def check_tools(_self, _alias):
                raise RuntimeError('server disconnected without sending a response')

            async def models(_self, *, wait_for_router=False):
                return [{'id': 'synthetic-model', 'status': {'value': 'loaded'}}]

        self.runtime.backend = Backend()

        async def no_switch_guard(_alias):
            return None

        self.runtime._switch_guard = no_switch_guard

    async def test_failed_preflight_reports_model_state(self):
        with self.assertRaises(ProtocolError) as caught:
            await self.runtime._preflight_model(self.alias)
        self.assertEqual(caught.exception.code, 'model_preflight_interrupted')
        self.assertEqual(caught.exception.details['status'], 'loaded')
        self.assertEqual(caught.exception.details['models'][0]['id'], self.alias)
        self.assertIsNone(self.runtime.selected_model)
        events = list((self.runtime.state / 'events').glob('*.jsonl'))
        self.assertEqual(len(events), 1)
        self.assertNotIn('server disconnected', events[0].read_text())


class BackgroundCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mf-cli-gui-operations-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runtime = GuiProtocol(SimpleNamespace(config=self.root / 'settings.json',
                                                   cwd=self.root, no_web=True))
        self.events = []

        async def capture(event, data=None, request_id=None):
            self.events.append((event, data or {}, request_id))

        self.runtime.emit = capture

    async def test_manual_compaction_emits_lifecycle_without_changing_session_journal(self):
        self.runtime.session = SimpleNamespace(data={
            'id': 'session-1', 'model': 'synthetic', 'cwd': str(self.root),
            'messages': [], 'compaction': {'count': 0}},
            error=lambda *_args, **_kwargs: None)

        class AgentStub:
            def __init__(self, runtime):
                self.runtime = runtime

            async def compact_now(self):
                self.runtime.emit_agent('context.ready', {'model': 'synthetic'})
                return {'compacted': False, 'budget': {'input': 10, 'context': 100},
                        'compaction': {'count': 0}}

        self.runtime.agent = AgentStub(self.runtime)
        await self.runtime._run_background_command('compaction.run', {}, 'request-2')
        self.assertEqual([event for event, _data, _request in self.events], [
            'compaction.started', 'context.ready', 'compaction.completed', 'operation.completed'])
        self.assertEqual(self.events[-1][1]['status'], 'completed')
        self.assertEqual(self.runtime.session.data['compaction']['count'], 0)

    async def test_shell_completion_is_emitted_after_operation_is_released(self):
        self.runtime.session = SimpleNamespace(data={
            'id': 'session-1', 'model': 'synthetic', 'cwd': str(self.root),
            'messages': [], 'compaction': {'count': 0}})
        self.runtime.tools = SimpleNamespace()
        self.runtime.active_operation = asyncio.current_task()
        self.runtime.active_request_id = 'shell-1'
        emitted_idle = []

        async def capture(event, data=None, request_id=None):
            self.events.append((event, data or {}, request_id))
            if event == 'shell.completed':
                emitted_idle.append(self.runtime.active_operation is None)

        self.runtime.emit = capture

        class AgentStub:
            async def execute_direct_shell(_self, _script):
                return {'status': 'ok', 'stdout': 'done', 'exit_code': 0}

        self.runtime.agent = AgentStub()
        await self.runtime._run_shell('printf done', 'shell-1')

        self.assertIsNone(self.runtime.active_operation)
        self.assertIsNone(self.runtime.active_request_id)
        self.assertEqual(self.events[-1][0], 'shell.completed')
        self.assertEqual(self.events[-1][1]['status'], 'ok')
        self.assertEqual(self.events[-1][2], 'shell-1')
        self.assertEqual(emitted_idle, [True])
        self.assertLess(next(index for index, event in enumerate(self.events)
                             if event[0] == 'session.changed'), len(self.events) - 1)

    async def test_stream_events_are_drained_before_operation_completion(self):
        self.runtime.session = SimpleNamespace(data={
            'id': 'session-1', 'model': 'synthetic', 'cwd': str(self.root),
            'messages': [], 'compaction': {'count': 0}})
        self.runtime.tools = SimpleNamespace()
        self.runtime.active_operation = asyncio.current_task()

        class AgentStub:
            def __init__(self, runtime):
                self.runtime = runtime

            async def turn(self, _text):
                self.runtime.emit_agent('text.delta', {'text': 'final fragment'})

        async def no_switch_guard(_alias):
            return None

        self.runtime.agent = AgentStub(self.runtime)
        self.runtime._switch_guard = no_switch_guard
        await self.runtime._run_turn('synthetic turn', 'turn-stream')

        names = [event for event, _data, _request in self.events]
        self.assertLess(names.index('text.delta'), names.index('session.changed'))
        self.assertLess(names.index('session.changed'), names.index('operation.completed'))
        self.assertEqual(self.events[names.index('text.delta')][1]['text'], 'final fragment')


if __name__ == '__main__':
    unittest.main()

