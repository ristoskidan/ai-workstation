import asyncio
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from local_agent.gui_protocol import GuiProtocol
from local_agent.session import Session
from local_agent.settings import atomic_json, defaults


class Router:
    def __init__(self):
        self.requests = []
        self.budgets = []
        self.overflow = False
        self.loaded = 'fixture'

    async def ensure_available(self, _alias):
        pass

    async def check_tools(self, _alias):
        self.loaded = _alias
        return {'passed': True}

    async def models(self, **_options):
        return [{'id': self.loaded, 'status': {'value': 'loaded'}}]

    async def slots(self, alias):
        return [{'is_processing': False, 'n_ctx': 32000}]

    async def close(self):
        pass

    async def budget(self, alias, messages, tools, **_options):
        self.budgets.append(copy.deepcopy(messages))
        size = 500 + sum(len(str(m['content'])) for m in messages) // 4
        return dict(input=size, context=32000, output=1000, margin=100,
                    remaining=-1 if self.overflow else 30900-size)

    async def complete(self, alias, messages, tools, progress=None, **_options):
        self.requests.append((alias, copy.deepcopy(messages), tools))
        if tools and messages[-1]['role'] == 'user' and messages[-1]['content'] == 'Beri':
            call = dict(id=f'fixture-{len(self.requests)}', type='function',
                        function=dict(name='read_file', arguments=json.dumps({'path': 'file.txt'})))
            return dict(role='assistant', content=None, tool_calls=[call]), 'tool_calls', {}
        reply = 'Povzetek za nadaljevanje' if not tools else 'Končano'
        if progress:
            progress('text', reply)
        return dict(role='assistant', content=reply), 'stop', {}


class SessionTransitionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.workspace = self.state / 'fixtures'
        self.workspace.mkdir()
        (self.workspace / 'file.txt').write_text('izolirana vsebina\n')
        self.config_path = self.state / 'settings.json'
        atomic_json(self.config_path, {
            **defaults(), 'state_dir': str(self.state), 'skills': [],
        })
        self.router = Router()
        self.make_runtime()

    def make_runtime(self):
        self.events = []
        self.runtime = GuiProtocol(SimpleNamespace(config=self.config_path, cwd=self.workspace, no_web=True))
        self.runtime.backend = self.router
        self.runtime.selected_model = 'fixture'
        self.runtime.web_status = 'off'

        async def emit(event, data, request=None):
            self.events.append((event, data))
        self.runtime.emit = emit

    async def command(self, cmd, data):
        start = len(self.events)
        await self.runtime.dispatch(dict(command=cmd, id='test', data=data))
        if cmd == 'turn.send':
            async with asyncio.timeout(3):
                while not any(name == 'command.error' or (name == 'operation.completed' and data.get('operation') == 'turn')
                              for name, data in self.events[start:]):
                    await asyncio.sleep(0.01)
            return next(event for event in self.events[start:] if event[0] in ('command.error', 'operation.completed'))
        if self.runtime.active_operation:
            await self.runtime.active_operation
        return self.events[-1]

    async def test_parallel_sessions_isolate_events_cancel_and_serialize_workspace(self):
        separate = self.state / 'other-project'
        separate.mkdir()
        sessions = []
        for folder in (self.workspace, separate, self.workspace):
            session = Session(self.state, 'fixture', folder)
            session.save()
            sessions.append(session.data['id'])
        first, second, same = sessions
        entered = {text: asyncio.Event() for text in ('coder request', 'tester request', 'same workspace')}
        resume = asyncio.Event()

        async def slots(_alias):
            return [{'is_processing': False}, {'is_processing': False}]

        async def complete(_alias, messages, tools, progress=None, **_options):
            text = messages[-1]['content']
            progress('text', text)
            entered[text].set()
            await resume.wait()
            return {'role': 'assistant', 'content': text}, 'stop', {}

        self.router.complete = complete
        self.router.slots = slots
        output = []

        async def emit(name, data, request=None):
            self.events.append((name, data))
            scope = self.runtime._event_scope.get()
            output.append((name, data, scope[0].data['id'] if scope else None,
                           request or (scope[1] if scope else None)))

        self.runtime.emit = emit

        async def send_session(sid, text, identifier):
            await self.command('session.resume', {'session_id': sid})
            await self.runtime.dispatch({'command': 'turn.send', 'id': identifier, 'data': {'text': text}})

        self.addAsyncCleanup(self.runtime.shutdown)
        await send_session(first, 'coder request', 'coder')
        await asyncio.wait_for(entered['coder request'].wait(), 3)
        await send_session(second, 'tester request', 'tester')
        await asyncio.wait_for(entered['tester request'].wait(), 3)
        await send_session(same, 'same workspace', 'same')
        await asyncio.sleep(0.3)
        self.assertFalse(entered['same workspace'].is_set())
        self.assertIn('waiting_workspace', {job.state for job in self.runtime.jobs.values()})
        await self.command('session.resume', {'session_id': first})
        await self.runtime.dispatch({'command': 'turn.cancel', 'id': 'stop', 'data': {}})
        await asyncio.wait_for(entered['same workspace'].wait(), 3)
        self.assertFalse(next(job.task for job in self.runtime.jobs.values() if job.request_id == 'tester').done())
        resume.set()
        await asyncio.gather(*(job.task for job in list(self.runtime.jobs.values()) if job.task))
        self.assertIn(('text.delta', {'text': 'tester request', 'kind': 'text'}, second, 'tester'), output)
        self.assertIn(('operation.completed', {'operation': 'turn', 'status': 'cancelled'}, first, 'coder'), output)
        self.assertIn(('operation.completed', {'operation': 'turn', 'status': 'completed'}, second, 'tester'), output)
        self.assertEqual(self.runtime.jobs, {})

        async def single_slot(_alias):
            return [{'is_processing': False}]

        self.router.slots = single_slot
        resume.clear()
        for event in entered.values():
            event.clear()
        await send_session(first, 'coder request', 'coder-single')
        await asyncio.wait_for(entered['coder request'].wait(), 3)
        await send_session(second, 'tester request', 'tester-single')
        self.assertFalse(entered['tester request'].is_set())
        self.assertIn('waiting_model', {job.state for job in self.runtime.jobs.values()})
        resume.set()
        await asyncio.wait_for(entered['tester request'].wait(), 3)


    async def test_existing_role_session_opens_as_ordinary_session(self):
        saved = Session(self.state, 'previous-model', self.workspace)
        saved.data['messages'] = [{'role': 'user', 'content': 'Obstoječe vprašanje'},
                                  {'role': 'assistant', 'content': 'Obstoječi odgovor'}]
        saved.save()
        original = saved.path.read_bytes()
        registry = self.state / 'roles.json'
        registry.write_text('obsolete role registry')
        self.addAsyncCleanup(self.runtime.shutdown)

        await self.command('session.new', {'cwd': str(self.workspace)})
        self.assertEqual((await self.command('turn.send', {'text': 'Prvi'}))[1]['status'], 'completed')
        schemas = self.router.requests[-1][2]
        prompt = self.router.requests[-1][1][0]
        self.assertIn('omni_recall', [tool['function']['name'] for tool in schemas])
        self.assertIn('token_count', [tool['function']['name'] for tool in schemas])
        self.assertNotIn('delegate_role', [tool['function']['name'] for tool in schemas])

        await self.command('session.resume', {'session_id': saved.data['id']})
        self.assertEqual(saved.path.read_bytes(), original)
        self.assertEqual(self.runtime.session.data['messages'], saved.data['messages'])
        self.assertEqual((await self.command('turn.send', {'text': 'Beri'}))[1]['status'], 'completed')
        self.assertTrue(any(event == 'tool.completed' and data.get('name') == 'read_file'
                            for event, data in self.events))
        self.assertEqual(self.router.requests[-1][1][0], prompt)
        self.assertEqual(self.router.requests[-1][2], schemas)
        self.assertEqual([message for message in self.router.requests[-1][1] if message['role'] == 'system'],
                         [prompt])
        await self.runtime.dispatch({'id': 'context', 'command': 'context.get', 'data': {}})
        await asyncio.gather(*self.runtime.measurements)
        self.assertEqual(self.router.budgets[-1][0], prompt)
        self.assertEqual(registry.read_text(), 'obsolete role registry')

    async def test_missing_workspace_can_be_replaced_without_changing_session_id(self):
        saved = Session(self.state, 'fixture', self.workspace / 'missing')
        saved.save()
        original = saved.path.read_bytes()
        self.addAsyncCleanup(self.runtime.shutdown)
        await self.command('session.resume', {'session_id': saved.data['id']})
        error = next(data for name, data in self.events if name == 'command.error')
        self.assertEqual(error['code'], 'session_workspace_missing')
        self.assertEqual(saved.path.read_bytes(), original)
        await self.command('session.resume', {'session_id': saved.data['id'], 'cwd': str(self.workspace)})
        self.assertEqual(self.runtime.session.data['id'], saved.data['id'])
        self.assertEqual(json.loads(saved.path.read_text())['cwd'], str(self.workspace))

    async def test_size_limit_keeps_previous_file(self):
        session = Session(self.state, 'fixture', self.workspace)
        session.save()
        before = session.path.read_bytes()
        session.data['messages'].append({'role': 'user', 'content': 'a' * 2000})
        with patch('local_agent.session.MAX_RESUMABLE_SESSION_BYTES', len(before) + 100):
            with self.assertRaisesRegex(ValueError, '64 MiB'):
                session.save()
        self.assertEqual(session.path.read_bytes(), before)
