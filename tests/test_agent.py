import asyncio
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import unittest

import httpx

from local_agent.agent import Agent
from local_agent.backend import Backend
from local_agent.diagnostics import AgentError
from local_agent.session import Session, call_key
from local_agent.settings import defaults, profile
from local_agent.tools import COMMAND_MAX_OUTPUT_BYTES, ToolSet


class Fixture(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='local-agent-tests-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = defaults()
        self.config['state_dir'] = str(self.root / 'state')
        self.config['profiles'] = str(self.root / 'models.ini')
        Path(self.config['profiles']).write_text('version=1\n[*]\nctx-size=90000\nfit=on\nfit-ctx=80000\nn-predict=4096\n[synthetic]\nmodel=/unused\n')
        self.tools = ToolSet(self.config, self.root)
        self.session = Session(self.root / 'state', 'synthetic', self.root)

    async def test_edit_run_and_stale_edit(self):
        path = self.root / 'sum.py'
        path.write_text('print(2 - 1)\n')
        read = await self.tools.execute('read_file', {'path': 'sum.py'})
        self.assertIn('print(2 - 1)', read['content'])
        edit = await self.tools.execute('replace_text', {'path': 'sum.py', 'old': '2 - 1', 'new': '2 + 1'})
        self.assertTrue(edit['verified'])
        self.assertIn('+print(2 + 1)', edit['diff'])
        run = await self.tools.execute('run_command', {'argv': [sys.executable, 'sum.py']})
        self.assertEqual(run['exit_code'], 0)
        self.assertEqual(run['stdout'].strip(), '3')
        with self.assertRaises(ValueError):
            await self.tools.execute('replace_text', {'path': 'sum.py', 'old': '2 - 1', 'new': 'bad'})

    async def test_invalid_args_and_unknown_tool(self):
        for name, args in [('run_command', {'argv': 'rm -rf .'}), ('missing', {}),
                           ('create_file', {'path': 'a', 'content': 'x', 'unexpected': True})]:
            with self.assertRaises(ValueError):
                await self.tools.execute(name, args)
        self.assertFalse((self.root / 'a').exists())

    async def test_paths_and_existing_file(self):
        outside = self.root.parent / f'{self.root.name}-outside.txt'
        outside.write_text('outside workspace')
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        read = await self.tools.execute('read_file', {'path': str(outside)})
        self.assertIn('outside workspace', read['content'])
        await self.tools.execute('create_file', {'path': 'a', 'content': 'original'})
        await self.tools.execute('create_file', {'path': 'nested/a', 'content': 'overwrite'})
        self.assertEqual((self.root / 'nested/a').read_text(), 'overwrite')

    async def test_skill_lazy_loading(self):
        schema = json.dumps(self.tools.schemas())
        self.assertIn('delovna-polica', schema)
        self.assertNotIn('Vrni na polico.', schema)
        skill = await self.tools.execute('skills', {'name': 'delovna-polica'})
        self.assertIn('POLICA', skill['content'])
        self.assertEqual(set(self.tools.skills), set(self.config['skills']))

    async def test_tool_arguments_are_structurally_checked_without_operation_grants(self):
        with self.assertRaises(ValueError):
            self.tools.validate('run_command', {'argv': []})
        self.tools.validate('run_shell', {'script': 'printf ok; rm -- file'})

    async def test_command_has_no_short_execution_timeout(self):
        result = await self.tools.command([sys.executable, '-c', 'import time; time.sleep(.1)'])
        self.assertFalse(result['timed_out'])
        self.assertEqual(result['exit_code'], 0)

    async def test_cancel_kills_child(self):
        pidfile = self.root / 'pid'
        task = asyncio.create_task(self.tools.command([sys.executable, '-c',
               'import os,time; from pathlib import Path; Path("pid").write_text(str(os.getpid())); time.sleep(60)']))
        for _ in range(100):
            if pidfile.exists():
                break
            await asyncio.sleep(.02)
        self.assertTrue(pidfile.exists())
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pidfile.read_text()), 0)

    async def test_command_caps_output_without_losing_exit_status(self):
        for length in (COMMAND_MAX_OUTPUT_BYTES, COMMAND_MAX_OUTPUT_BYTES + 1):
            with self.subTest(length=length):
                result = await self.tools.command(
                    [sys.executable, '-c', f'import sys; sys.stdout.write("x" * {length})'])
                self.assertEqual(result['exit_code'], 0)
                self.assertEqual(result['truncated'], length > COMMAND_MAX_OUTPUT_BYTES)
                self.assertEqual(result['stdout'], 'x' * COMMAND_MAX_OUTPUT_BYTES)

    async def test_search_includes_hidden_and_gitignored_files(self):
        (self.root / '.hidden-config').write_text('target phrase hidden')
        (self.root / '.gitignore').write_text('ignored.txt\n')
        (self.root / 'ignored.txt').write_text('target phrase ignored')
        result = await self.tools.execute('search_files', {
            'query': 'target phrase', 'path': str(self.root)})

        self.assertEqual(result['status'], 'ok')
        self.assertIn('.hidden-config', result['stdout'])
        self.assertIn('ignored.txt', result['stdout'])

    async def test_resume_never_replays_pending_batch(self):
        self.session.data['messages'] = [
            {'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': 'one', 'function': {'name': 'create_file', 'arguments': '{"path":"x","content":"y"}'}},
                {'id': 'two', 'function': {'name': 'run_command', 'arguments': '{"argv":["touch","z"]}'}}]}]
        self.session.data['pending'] = {'id': 'one', 'name': 'create_file'}
        self.session.save()
        restored = Session.resume(self.session.state, self.session.data['id'])
        self.addCleanup(restored.release)
        statuses = [json.loads(m['content'])['status'] for m in restored.data['messages'] if m['role'] == 'tool']
        self.assertEqual(statuses, ['unknown', 'not_started'])
        self.assertIsNone(restored.data['pending'])
        self.assertFalse((self.root / 'x').exists())
        self.assertFalse((self.root / 'z').exists())
        self.assertEqual(restored.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(restored.path.parent.stat().st_mode & 0o777, 0o700)

    async def test_session_lock(self):
        self.session.save()
        self.session.acquire()
        self.addCleanup(self.session.release)
        with self.assertRaises(ValueError):
            Session.resume(self.session.state, self.session.data['id'])

    async def test_tool_loop_and_request_prompt(self):
        calls = []
        class Fake:
            async def ensure_available(_, alias): pass
            async def budget(_, alias, messages, tools, **kwargs):
                calls.append(messages.copy())
                return {'input': 100, 'context': 80000, 'output': 4096, 'margin': 1600, 'remaining': 74204}
            async def complete(_, alias, messages, tools):
                if len(calls) == 1:
                    return {'role': 'assistant', 'content': None, 'tool_calls': [{
                        'type': 'function', 'id': 'create', 'function': {'name': 'create_file',
                        'arguments': json.dumps({'path': 'created', 'content': 'works'})}}]}, 'tool_calls', {}
                return {'role': 'assistant', 'content': 'Preverjeno.'}, 'stop', {}
        agent = Agent(self.config, Fake(), self.tools, self.session, emit=lambda *_: None)
        await agent.turn('Ustvari datoteko.')
        self.assertEqual((self.root / 'created').read_text(), 'works')
        self.assertEqual(calls[1][-1]['role'], 'tool')
        prompt = calls[0][0]['content']
        self.assertNotIn('You are Codex', prompt)
        self.assertIsNone(self.session.data['pending'])

    async def test_invalid_call_does_not_execute(self):
        class Fake:
            async def ensure_available(_, alias): pass
            async def budget(_, *args, **kwargs): return {'input': 1, 'context': 90000, 'output': 4096, 'margin': 1800, 'remaining': 84103}
            async def complete(_, alias, messages, tools):
                if messages[-1]['role'] == 'tool':
                    return {'role': 'assistant', 'content': 'Error acknowledged'}, 'stop', {}
                return {'role': 'assistant', 'content': None, 'tool_calls': [{
                    'id': 'bad', 'type': 'function', 'function': {'name': 'run_command', 'arguments': '{broken'}}]}, 'tool_calls', {}
        await Agent(self.config, Fake(), self.tools, self.session, emit=lambda *_: None).turn('Test')
        self.assertEqual(json.loads(self.session.data['messages'][-2]['content'])['status'], 'invalid')

    async def test_repeated_tool_calls_stop_before_third_and_leave_session_usable(self):
        (self.root / 'note').write_text('prva\ndruga\n')

        def read(identifier, arguments):
            return {'id': identifier, 'type': 'function',
                    'function': {'name': 'read_file', 'arguments': arguments}}

        first_line = '{"path":"note","start_line":1}'
        second_line = '{"path":"note","start_line":2}'
        reordered = '{"start_line":1, "path":"note"}'
        batches = iter([
            [read('a1', first_line), read('a2', first_line), read('b1', second_line),
             read('a3', first_line)],
            [read('a4', reordered), read('a5', first_line), read('b2', second_line)],
        ])

        class Fake:
            async def ensure_available(_, alias): pass

            async def budget(_, *args, **kwargs):
                return {'input': 1, 'context': 90000, 'output': 4096, 'margin': 1800, 'remaining': 84103}

            async def complete(_, *args):
                return {'role': 'assistant', 'content': None, 'tool_calls': next(batches)}, 'tool_calls', {}

        agent = Agent(self.config, Fake(), self.tools, self.session, emit=lambda *_: None)
        with self.assertRaises(AgentError) as caught:
            await agent.turn('Preberi datoteko.')
        self.assertEqual(caught.exception.error_code, 'repeated_tool_call')
        messages = json.loads(self.session.path.read_text())['messages']
        results = {m['tool_call_id']: json.loads(m['content']) for m in messages if m['role'] == 'tool'}
        self.assertEqual(set(results), {'a1', 'a2', 'b1', 'a3', 'a4', 'a5', 'b2'})
        self.assertIn('prva', results['a4']['content'])
        for identifier in ('a5', 'b2'):
            self.assertEqual(results[identifier]['status'], 'not_started')
            self.assertFalse(results[identifier]['started'])

        class FollowUp(Fake):
            async def complete(_, alias, messages, tools):
                if messages[-1]['role'] == 'user':
                    warning = next(m for m in messages if m.get('tool_call_id') == 'a5')
                    self.assertIn('izberi drug pristop', json.loads(warning['content'])['runtime_feedback'])
                    return {'role': 'assistant', 'content': None,
                            'tool_calls': [read('b3', second_line)]}, 'tool_calls', {}
                return {'role': 'assistant', 'content': 'Prebrano.'}, 'stop', {}

        agent.backend = FollowUp()
        await agent.turn('Preberi še enkrat.')
        self.assertIn('druga', json.loads(self.session.data['messages'][-2]['content'])['content'])

    async def test_uncertain_action_is_blocked(self):
        call = {'id': 'repeated', 'type': 'function', 'function': {'name': 'create_file',
                'arguments': json.dumps({'path': 'must-not-exist', 'content': 'no'})}}
        self.session.data['uncertain_calls'] = [call_key(call)]
        class Fake:
            async def ensure_available(_, alias): pass
            async def budget(_, *args, **kwargs): return {'input': 1, 'context': 90000, 'output': 4096, 'margin': 1800, 'remaining': 84103}
            async def complete(_, alias, messages, tools):
                if messages[-1]['role'] == 'tool':
                    return {'role': 'assistant', 'content': 'Preveril bom stanje.'}, 'stop', {}
                return {'role': 'assistant', 'content': None, 'tool_calls': [call]}, 'tool_calls', {}
        await Agent(self.config, Fake(), self.tools, self.session, emit=lambda *_: None).turn('Nadaljuj')
        self.assertFalse((self.root / 'must-not-exist').exists())
        self.assertIn('blokiran', self.session.data['messages'][-2]['content'])

    async def test_context_uses_actual_limit_and_tools(self):
        backend = Backend(self.config)
        await backend.client.aclose()
        def handler(request):
            if request.url.path.endswith('input_tokens'):
                payload = json.loads(request.content)
                self.assertTrue(payload['tools'])
                self.assertEqual(payload['messages'][-1]['role'], 'user')
                return httpx.Response(200, json={'input_tokens': 75000})
            return httpx.Response(200, json={'default_generation_settings': {'n_ctx': 78000}})
        backend.client = httpx.AsyncClient(base_url='http://test', transport=httpx.MockTransport(handler))
        try:
            with self.assertRaisesRegex(ValueError, 'Premalo konteksta'):
                await backend.budget('synthetic', [], self.tools.schemas())
        finally:
            await backend.close()
        self.assertEqual(profile(Path(self.config['profiles']), 'synthetic')['context'], 80000)

    async def test_remote_protocol_disconnect_uses_exact_loaded_model_fallback_once(self):
        calls = []
        backend = Backend(self.config)
        await backend.client.aclose()

        def handler(request):
            calls.append((request.method, request.url.path))
            if request.url.path == '/v1/chat/completions/input_tokens':
                self.assertEqual(json.loads(request.content)['chat_template_kwargs'], {'enable_thinking': False})
                raise httpx.RemoteProtocolError('synthetic router disconnect')
            if request.url.path == '/models':
                return httpx.Response(200, json={'data': [
                    {'id': 'synthetic', 'status': {'value': 'loaded'}}]})
            if request.url.path == '/apply-template':
                body = json.loads(request.content)
                self.assertEqual(body['tool_choice'], 'none')
                self.assertEqual(body['chat_template_kwargs'], {'enable_thinking': False})
                return httpx.Response(200, json={'prompt': 'formatted request'})
            if request.url.path == '/tokenize':
                return httpx.Response(200, json={'tokens': list(range(41))})
            if request.url.path == '/props':
                return httpx.Response(200, json={'default_generation_settings': {'n_ctx': 78000}})
            if request.url.path == '/slots':
                self.assertEqual(request.url.params['model'], 'synthetic')
                return httpx.Response(200, json=[{'n_ctx': 76000}])
            raise AssertionError(f'unexpected request: {request.method} {request.url.path}')

        backend.client = httpx.AsyncClient(base_url='http://test', transport=httpx.MockTransport(handler))
        try:
            result = await backend.budget('synthetic', [{'role': 'user', 'content': 'Hello'}], [])
        finally:
            await backend.close()
        self.assertEqual(result['input'], 41)
        self.assertEqual(result['context'], 76000)
        self.assertEqual(result['token_count_method'], 'apply_template_tokenize_fallback')
        self.assertEqual(calls.count(('POST', '/v1/chat/completions/input_tokens')), 1)
        self.assertEqual(calls.count(('POST', '/apply-template')), 1)
        self.assertEqual(calls.count(('POST', '/tokenize')), 1)

    async def test_remote_protocol_disconnect_does_not_fallback_unloaded_model(self):
        calls = []
        backend = Backend(self.config)
        await backend.client.aclose()

        def handler(request):
            calls.append((request.method, request.url.path))
            if request.url.path == '/v1/chat/completions/input_tokens':
                raise httpx.RemoteProtocolError('synthetic router disconnect')
            if request.url.path == '/models':
                return httpx.Response(200, json={'data': [
                    {'id': 'synthetic', 'status': {'value': 'sleeping'}}]})
            raise AssertionError(f'unexpected request: {request.method} {request.url.path}')

        backend.client = httpx.AsyncClient(base_url='http://test', transport=httpx.MockTransport(handler))
        try:
            with self.assertRaisesRegex(ValueError, 'model je v stanju sleeping'):
                await backend.budget('synthetic', [{'role': 'user', 'content': 'Hello'}], [])
        finally:
            await backend.close()
        self.assertNotIn(('POST', '/apply-template'), calls)
        self.assertNotIn(('POST', '/tokenize'), calls)
        self.assertNotIn(('GET', '/props'), calls)

    async def test_busy_model_prevents_request(self):
        backend = Backend(self.config)
        await backend.client.aclose()
        def handler(request):
            if request.url.path == '/models':
                return httpx.Response(200, json={'data': [{'id': 'synthetic', 'status': {'value': 'loaded'}}]})
            return httpx.Response(200, json=[{'is_processing': True}])
        backend.client = httpx.AsyncClient(base_url='http://test', transport=httpx.MockTransport(handler))
        try:
            task = asyncio.create_task(backend.ensure_available('synthetic'))
            await asyncio.sleep(.03)
            self.assertFalse(task.done())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        finally:
            await backend.close()

    async def test_safe_generation_retries_transport_disconnect(self):
        count = 0
        backend = Backend(self.config)
        await backend.client.aclose()
        def handler(request):
            nonlocal count
            count += 1
            if count < 3:
                raise httpx.RemoteProtocolError('synthetic server disconnected')
            return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant',
                'content': 'recovered'}, 'finish_reason': 'stop'}], 'usage': {}})
        backend.client = httpx.AsyncClient(base_url='http://test', transport=httpx.MockTransport(handler))
        try:
            message, _finish, _usage = await backend.complete('synthetic', [], [])
            self.assertEqual(message['content'], 'recovered')
            self.assertEqual(count, 3)
        finally:
            await backend.close()

    async def test_streamed_tool_fragments_and_prompt(self):
        backend = Backend(self.config)
        await backend.client.aclose()
        def handler(request):
            body = json.loads(request.content)
            self.assertTrue(body['stream'])
            self.assertEqual(body['chat_template_kwargs'], {'enable_thinking': False})
            self.assertEqual(body['messages'][0]['content'], self.config['system_prompt'])
            events = [
                {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'stream-call',
                    'function': {'name': 'skills', 'arguments': '{"na'}}]}, 'finish_reason': None}]},
                {'choices': [{'delta': {'tool_calls': [{'index': 0,
                    'function': {'arguments': 'me":"delovna-polica"}'}}]}, 'finish_reason': 'tool_calls'}]},
                {'choices': [], 'usage': {'prompt_tokens': 100}},
            ]
            text = ''.join('data: ' + json.dumps(e) + '\n\n' for e in events) + 'data: [DONE]\n\n'
            return httpx.Response(200, text=text, headers={'content-type': 'text/event-stream'})
        backend.client = httpx.AsyncClient(base_url='http://test', transport=httpx.MockTransport(handler))
        try:
            message, finish, usage = await backend.complete('synthetic',
                [{'role': 'system', 'content': self.config['system_prompt']}], self.tools.schemas(), progress=lambda *_: None)
            call = message['tool_calls'][0]
            self.assertEqual(json.loads(call['function']['arguments']), {'name': 'delovna-polica'})
            self.assertEqual(call['id'], 'stream-call')
            self.assertEqual(finish, 'tool_calls')
            self.assertEqual(usage['prompt_tokens'], 100)
        finally:
            await backend.close()

    async def test_broken_stream_is_reset_and_retried_before_tools_can_run(self):
        backend = Backend(self.config)
        await backend.client.aclose()
        count = 0
        def handler(_request):
            nonlocal count
            count += 1
            if count == 1:
                return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')
            body = {'choices': [{'delta': {'content': 'complete'}, 'finish_reason': 'stop'}]}
            return httpx.Response(200, text='data: ' + json.dumps(body) + '\n\ndata: [DONE]\n\n')
        backend.client = httpx.AsyncClient(base_url='http://test', transport=httpx.MockTransport(handler))
        progress = []
        try:
            message, _finish, _usage = await backend.complete(
                'synthetic', [], [], progress=lambda *event: progress.append(event))
            self.assertEqual(message['content'], 'complete')
            self.assertEqual(count, 2)
            self.assertIn(('reset', ''), progress)
            self.assertTrue(any(item[0] == 'retry' for item in progress))
        finally:
            await backend.close()

    async def test_empty_answer_is_not_success(self):
        completions = []

        class Fake:
            async def ensure_available(_, alias): pass
            async def budget(_, *args, **kwargs): return {'input': 1, 'context': 90000, 'output': 4096, 'margin': 1800, 'remaining': 84103}
            async def complete(_, *args, **kwargs):
                completions.append((args, kwargs))
                return {'role': 'assistant', 'content': None}, 'stop', {}
        agent = Agent(self.config, Fake(), self.tools, self.session, emit=lambda *_: None)
        with self.assertRaisesRegex(ValueError, 'ni vrnil odgovora'):
            await agent.turn('Test')
        self.assertEqual(len(self.session.data['messages']), 1)
        self.assertEqual(len(completions), 2)
        self.assertEqual(completions[-1][0][2], [])
        self.assertFalse(completions[-1][1]['retry_transport'])

    async def test_nudge_uses_completed_tool_results_and_saves_only_final_answer(self):
        target = self.root / 'evidence.txt'
        calls = []
        events = []
        replies = iter([
            ({'role': 'assistant', 'content': None, 'tool_calls': [{
                'id': 'write-once', 'type': 'function', 'function': {'name': 'create_file',
                    'arguments': json.dumps({'path': str(target), 'content': 'evidence'})},
            }]}, 'tool_calls', {}),
            ({'role': 'assistant', 'content': ' \n '}, 'stop', {}),
            ({'role': 'assistant', 'content': 'Datoteka je pripravljena.'}, 'stop', {}),
        ])

        class Fake:
            async def ensure_available(_, alias): pass
            async def budget(_, *args, **kwargs):
                return {'input': 1, 'context': 90000, 'output': 4096, 'margin': 1800, 'remaining': 84103}
            async def complete(_, alias, messages, tools, **kwargs):
                calls.append((list(messages), tools, kwargs))
                return next(replies)

        agent = Agent(self.config, Fake(), self.tools, self.session, emit=lambda *_: None,
                      event_callback=lambda event, data: events.append((event, data)))
        await agent.turn('Pripravi datoteko.')

        messages, schemas, kwargs = calls[-1]
        self.assertEqual(len(calls), 3)
        self.assertEqual(schemas, [])
        self.assertFalse(kwargs['retry_transport'])
        self.assertIn('Podaj končni odgovor', messages[0]['content'])
        self.assertEqual([message['role'] for message in messages], ['system', 'user', 'assistant', 'tool'])
        self.assertEqual(messages[-1]['tool_call_id'], 'write-once')
        self.assertEqual(target.read_text(), 'evidence')
        self.assertEqual(sum(event == 'tool.started' for event, _ in events), 1)
        self.assertEqual(sum(event == 'model.nudge' for event, _ in events), 1)
        stored = json.loads(self.session.path.read_text())['messages']
        self.assertEqual(stored[-1]['content'], 'Datoteka je pripravljena.')
        self.assertEqual([message['role'] for message in stored], ['user', 'assistant', 'tool', 'assistant'])

    async def test_output_limit_does_not_nudge(self):
        completions = []

        class Fake:
            async def ensure_available(_, alias): pass
            async def budget(_, *args, **kwargs):
                return {'input': 1, 'context': 90000, 'output': 4096, 'margin': 1800, 'remaining': 84103}
            async def complete(_, *args, **kwargs):
                completions.append(args)
                return {'role': 'assistant', 'content': None}, 'length', {}

        agent = Agent(self.config, Fake(), self.tools, self.session, emit=lambda *_: None)
        with self.assertRaises(AgentError) as caught:
            await agent.turn('Test')
        self.assertEqual(caught.exception.error_code, 'empty_model_response')
        self.assertEqual(len(completions), 1)

    async def test_tool_call_returned_by_nudge_is_not_executed(self):
        target = self.root / 'must-not-exist'
        replies = iter([
            ({'role': 'assistant', 'content': None}, 'stop', {}),
            ({'role': 'assistant', 'content': None, 'tool_calls': [{
                'id': 'unexpected', 'type': 'function', 'function': {'name': 'create_file',
                    'arguments': json.dumps({'path': str(target), 'content': 'unexpected'})},
            }]}, 'tool_calls', {}),
        ])

        class Fake:
            async def ensure_available(_, alias): pass
            async def budget(_, *args, **kwargs):
                return {'input': 1, 'context': 90000, 'output': 4096, 'margin': 1800, 'remaining': 84103}
            async def complete(_, *args, **kwargs): return next(replies)

        agent = Agent(self.config, Fake(), self.tools, self.session, emit=lambda *_: None)
        with self.assertRaises(AgentError) as caught:
            await agent.turn('Test')
        self.assertEqual(caught.exception.error_code, 'final_nudge_failed')
        self.assertFalse(target.exists())
        self.assertEqual([message['role'] for message in self.session.data['messages']], ['user'])

    async def test_session_survives_interrupted_tool(self):
        class Fake:
            async def ensure_available(_, alias): pass
            async def budget(_, *args, **kwargs): return {'input': 1, 'context': 90000, 'output': 4096, 'margin': 1800, 'remaining': 84103}
            async def complete(_, *args):
                return {'role': 'assistant', 'content': None, 'tool_calls': [{
                    'id': 'interrupted', 'type': 'function', 'function': {'name': 'run_command',
                    'arguments': json.dumps({'argv': [sys.executable, '-c', 'import time; time.sleep(60)']})}}]}, 'tool_calls', {}
        agent = Agent(self.config, Fake(), self.tools, self.session, emit=lambda *_: None)
        task = asyncio.create_task(agent.turn('Test'))
        for _ in range(100):
            if self.session.data['pending']:
                break
            await asyncio.sleep(.02)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        restored = Session.resume(self.session.state, self.session.data['id'])
        self.addCleanup(restored.release)
        self.assertEqual(json.loads(restored.data['messages'][-1]['content'])['status'], 'unknown')
        self.assertEqual(len(restored.data['uncertain_calls']), 1)


if __name__ == '__main__':
    unittest.main()
