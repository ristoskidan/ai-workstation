import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from local_agent.cline_gateway import ClineCompactor, ContextError, make_app


class ClineRelayTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_workspace_and_stale_model_do_not_block_relay(self):
        alias = 'gemma'
        available = {'data': [
            {'id': alias, 'status': {'value': 'loaded'}},
            {'id': 'ornith', 'status': {'value': 'unloaded'}},
        ]}
        seen = []

        def upstream(request):
            path = request.url.path
            if path in ('/models', '/v1/models'):
                return httpx.Response(200, json=available)
            seen.append(path)
            self.assertEqual(request.url.params['autoload'], 'false')
            if path == '/slots':
                self.assertEqual(request.url.params['model'], alias)
                return httpx.Response(200, json=[{'n_ctx': 160512}])
            self.assertEqual(json.loads(request.content)['model'], alias)
            if path.endswith('/input_tokens'):
                return httpx.Response(200, json={'input_tokens': 80})
            self.assertEqual(path, '/v1/chat/completions')
            return httpx.Response(200, json={'model': alias})

        with TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            settings = json.dumps({'version': 1, 'base_url': 'http://127.0.0.1:11434',
                                   'profiles': str(path.with_name('models.ini')),
                                   'workspace_root': str(path.with_name('missing-workspace'))})
            path.write_text(settings)
            backend = httpx.AsyncClient(transport=httpx.MockTransport(upstream), base_url='http://127.0.0.1:11434')
            with patch('local_agent.cline_gateway.httpx.AsyncClient', return_value=backend):
                app = make_app(path)
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://relay'
            ) as client:
                models = await client.get('/v1/models')
                self.assertEqual(models.json(), available)
                body = {'model': 'ornith', 'messages': [{'role': 'user', 'content': 'Test'}]}
                reply = await client.post('/v1/chat/completions', json=body)
                self.assertEqual(reply.json(), {'model': alias})
                self.assertEqual(seen, ['/slots', '/v1/chat/completions/input_tokens', '/v1/chat/completions'])
                available['data'][0]['status']['value'] = 'unloaded'
                unavailable = await client.post('/v1/chat/completions', json=body)
                self.assertEqual(unavailable.status_code, 503)
                self.assertEqual(unavailable.json()['error']['type'], 'model_unavailable')
                self.assertEqual(len(seen), 3)
            self.assertEqual(path.read_text(), settings)


class ClineCompactionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.compactor = ClineCompactor(None)
        self.compactor.limits = AsyncMock(return_value={'context': 160512, 'output': 4096, 'margin': 3210})
        self.compactor.summarize = AsyncMock(return_value='Earlier work was verified.')
        self.settings = {'cline_compaction': {'enabled': True, 'trigger_percent': 80, 'model_percent': {}}}
        self.messages = [
            {'role': 'system', 'content': 'Preserve system instructions.'},
            {'role': 'user', 'content': 'Keep this request.'},
        ]
        for index in range(4):
            call_id = f'call_{index}'
            self.messages.extend([
                {'role': 'assistant', 'tool_calls': [{'id': call_id}]},
                {'role': 'tool', 'tool_call_id': call_id, 'content': f'Result {index}'},
            ])
        self.messages.append({'role': 'user', 'content': '<hook_context>Loop warning</hook_context>'})
        self.body = {'model': 'local', 'messages': self.messages, 'tools': [{'type': 'function'}], 'stream': True}

    async def test_remeasures_preserving_latest_request_and_tool_batches(self):
        self.compactor.count = AsyncMock(side_effect=[160822, 34000, 34150])
        body, result = await self.compactor.prepare(self.settings, self.body)

        self.assertEqual(result, (160822, 34150))
        self.assertEqual(body['messages'][0], self.messages[0])
        self.assertEqual(body['messages'][2:], [self.messages[1], *self.messages[6:]])
        self.assertIs(body['tools'], self.body['tools'])
        self.assertTrue(body['stream'])
        self.assertEqual(self.compactor.summarize.await_args.args[1], self.messages[2:6])
        self.assertIs(self.body['messages'], self.messages)

    async def test_rejects_when_recount_still_exceeds_the_budget(self):
        self.compactor.count = AsyncMock(side_effect=[160822, 150000, 160000])
        with self.assertRaisesRegex(ContextError, 'Po strnjevanju'):
            await self.compactor.prepare(self.settings, self.body)

    async def test_disabled_compaction_does_not_forward_overflow(self):
        self.settings['cline_compaction']['enabled'] = False
        self.compactor.count = AsyncMock(return_value=160822)
        with self.assertRaisesRegex(ContextError, 'izklopljeno'):
            await self.compactor.prepare(self.settings, self.body)
        self.compactor.summarize.assert_not_awaited()
