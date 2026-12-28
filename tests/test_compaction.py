import asyncio
import copy
import json
import math
from pathlib import Path
import tempfile
import unittest

from local_agent.compaction import Compactor, policy
from local_agent.agent import Agent
from local_agent.session import Session
from local_agent.settings import defaults, load_settings, set_compaction, valid_percent


class FakeBackend:
    def __init__(self, finish='stop'):
        self.requests = []
        self.finish = finish

    async def ensure_available(self, alias):
        pass

    async def budget(self, alias, messages, tools, *, enforce=True, output_tokens=None):
        tokens = math.ceil(len(json.dumps(messages, ensure_ascii=False)) / 4) + len(tools) * 50
        output = output_tokens or 256
        result = {'input': tokens, 'context': 4000, 'output': output, 'margin': 512,
                  'remaining': 4000 - tokens - output - 512}
        if enforce and result['remaining'] < 0:
            raise ValueError('Too large')
        return result

    async def complete(self, alias, messages, tools, **kwargs):
        self.requests.append((messages, tools, kwargs))
        return {'role': 'assistant', 'content': 'Cilj: nadaljuj delo. Preverjeni izhod skripte: 3. '
                'Neznanih posegov ne ponavljaj; najprej preveri stanje.'}, self.finish, {}


class CompactionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = defaults()
        self.session = Session(self.root / 'state', 'synthetic', self.root)
        self.session.data['messages'] = [
            {'role': 'user', 'content': 'Cilj: popravi skripto.'},
            {'role': 'assistant', 'content': 'Prejšnji potek ' * 1600},
            {'role': 'user', 'content': 'Nadaljuj; ne briši datotek.'},
        ]
        self.backend = FakeBackend()
        self.compactor = Compactor(self.config, self.backend, self.session, lambda *_: None)

    def messages(self):
        return [{'role': 'system', 'content': self.config['system_prompt']}, *self.session.active_messages()]

    async def test_chunked_summary_and_resume_preserve_full_history(self):
        original = copy.deepcopy(self.session.data['messages'])
        self.session.data['uncertain_calls'] = ['blocked-hash']
        result = await self.compactor.prepare(self.messages(), [{'function': {}}])
        self.assertLess(result['input'], 2800)
        self.assertEqual(self.session.data['messages'], original)
        self.assertGreater(len(self.backend.requests), 1)
        for messages, tools, kwargs in self.backend.requests:
            self.assertEqual(tools, [])
            self.assertFalse(kwargs['thinking'])
            budget = await self.backend.budget('synthetic', messages, tools, output_tokens=kwargs['max_tokens'])
            self.assertGreaterEqual(budget['remaining'], 0)
        self.assertEqual(self.session.active_messages()[-1], original[-1])
        restored = Session.resume(self.session.state, self.session.data['id'])
        self.addCleanup(restored.release)
        self.assertEqual(restored.data['messages'], original)
        self.assertEqual(restored.data['uncertain_calls'], ['blocked-hash'])
        self.assertEqual(restored.active_messages(), self.session.active_messages())

    async def test_complete_tool_batch_is_compacted_and_latest_user_pinned(self):
        self.session.data['messages'] = [
            {'role': 'user', 'content': 'Preveri skripto, ne ponavljaj neznanih posegov.'},
            {'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': 'tool-1', 'function': {'name': 'run_command', 'arguments': '{"argv":["python3","a.py"]}'}}]},
            {'role': 'tool', 'tool_call_id': 'tool-1', 'content': '3\n' + 'x' * 14000},
        ]
        await self.compactor.prepare(self.messages(), [])
        active = self.session.active_messages()
        self.assertEqual(active[-1], self.session.data['messages'][0])
        self.assertFalse(any(m['role'] == 'tool' for m in active))
        self.assertEqual(self.session.data['compaction']['covered'], 3)

    async def test_repeated_compaction_merges_prior_summary(self):
        await self.compactor.prepare(self.messages(), [])
        first = self.session.data['compaction']['summary']
        self.session.data['messages'].extend([
            {'role': 'assistant', 'content': 'Nov potek ' * 1800},
            {'role': 'user', 'content': 'Naslednji korak.'}])
        await self.compactor.prepare(self.messages(), [])
        self.assertIn(first, self.backend.requests[-1][0][-1]['content'])
        self.assertEqual(self.session.data['compaction']['count'], 2)

    async def test_incomplete_or_empty_summary_is_not_committed(self):
        original = copy.deepcopy(self.session.data)
        self.backend.finish = 'length'
        with self.assertRaisesRegex(ValueError, 'popolnega povzetka'):
            await self.compactor.prepare(self.messages(), [])
        self.assertEqual(self.session.data, original)

    async def test_cancel_leaves_original_history(self):
        original = copy.deepcopy(self.session.data)
        async def cancelled(*args, **kwargs):
            raise asyncio.CancelledError()
        self.backend.complete = cancelled
        with self.assertRaises(asyncio.CancelledError):
            await self.compactor.prepare(self.messages(), [])
        self.assertEqual(self.session.data, original)

    async def test_save_failure_rolls_back_summary(self):
        def broken_save():
            raise OSError('synthetic full disk')
        self.session.save = broken_save
        with self.assertRaises(OSError):
            await self.compactor.prepare(self.messages(), [])
        self.assertNotIn('compaction', self.session.data)

    async def test_pending_tool_is_not_compacted(self):
        self.session.data['pending'] = {'id': 'tool-1'}
        with self.assertRaisesRegex(ValueError, 'nedokončanim'):
            await self.compactor.prepare(self.messages(), [])
        self.assertFalse(self.backend.requests)

    async def test_disabled_does_not_submit_overfull_history(self):
        self.config['compaction']['enabled'] = False
        with self.assertRaisesRegex(ValueError, 'izključeno'):
            await self.compactor.prepare(self.messages(), [])
        self.assertFalse(self.backend.requests)

    async def test_irreducible_last_input_is_not_summarized(self):
        self.session.data['messages'][-1]['content'] = 'z' * 15000
        with self.assertRaisesRegex(ValueError, 'zadnji uporabnikov vnos'):
            await self.compactor.prepare(self.messages(), [])
        self.assertFalse(self.backend.requests)

    async def test_below_threshold_does_not_summarize(self):
        self.session.data['messages'] = [{'role': 'user', 'content': 'Pozdrav.'}]
        await self.compactor.prepare(self.messages(), [])
        self.assertFalse(self.backend.requests)

    async def test_manual_compaction_bypasses_auto_setting_and_keeps_history(self):
        original = [
            {'role': 'user', 'content': 'Začni urejanje skripte in ohrani datoteke.'},
            {'role': 'assistant', 'content': 'Preteklo preverjeno delo. ' * 150},
            {'role': 'user', 'content': 'Nadaljuj samo z varnim popravkom.'},
        ]
        self.session.data['messages'] = copy.deepcopy(original)
        self.config['compaction']['enabled'] = False
        tools = type('Tools', (), {'schemas': lambda _self: []})()
        events = []
        agent = Agent(self.config, self.backend, tools, self.session, emit=lambda *_: None,
                      event_callback=lambda name, data: events.append((name, data)))
        before = await self.backend.budget('synthetic', agent.messages(), [])
        self.assertLess(before['input'], 80 / 100 * before['context'])

        result = await agent.compact_now()

        self.assertTrue(result['compacted'])
        self.assertEqual(self.session.data['messages'], original)
        self.assertEqual(self.session.data['compaction']['count'], 1)
        self.assertEqual(self.session.active_messages()[-1], original[-1])
        self.assertFalse(self.config['compaction']['enabled'])
        self.assertIn('session.compacted', [name for name, _data in events])
        self.assertIn('context.ready', [name for name, _data in events])

    async def test_agent_automatically_uses_compacted_view(self):
        class Tools:
            def schemas(self): return []
        original = copy.deepcopy(self.session.data['messages'])
        await Agent(self.config, self.backend, Tools(), self.session, emit=lambda *_: None).turn('Povej naslednji korak.')
        submitted = self.backend.requests[-1][0]
        self.assertEqual(submitted[-1]['content'], 'Povej naslednji korak.')
        self.assertIn('Povzetek prejšnjega poteka', submitted[1]['content'])
        self.assertEqual(self.session.data['messages'][:len(original)], original)
        self.assertIn('compaction', self.session.data)

    def test_per_model_percent_and_safe_reserve(self):
        self.config['compaction']['model_percent']['other'] = 65
        budget = {'context': 32000, 'output': 4096, 'margin': 640}
        self.assertEqual(policy(self.config, 'other', budget)['trigger_tokens'], 20800)
        self.assertEqual(policy(self.config, 'default', budget)['trigger_tokens'], 25600)
        budget['context'] = 90000
        budget['margin'] = 1800
        self.assertEqual(policy(self.config, 'other', budget)['trigger_tokens'], 58500)
        self.config['compaction']['model_percent']['other'] = 95
        self.assertEqual(policy(self.config, 'other', budget)['trigger_tokens'], 84104)

    def test_default_eighty_percent_scales_with_120k_context(self):
        budget = {'context': 120000, 'output': 8192, 'margin': 2400}
        result = policy(self.config, 'unconfigured-model', budget)
        self.assertEqual(result['trigger_percent'], 80)
        self.assertEqual(result['trigger_tokens'], 96000)

    def test_settings_migration_validation_and_preservation(self):
        path = self.root / 'settings.json'
        original = defaults()
        original.pop('compaction')
        original['unrelated'] = {'keep': True}
        path.write_text(json.dumps(original))
        self.assertEqual(load_settings(path)['compaction']['trigger_percent'], 80)
        set_compaction(path, 'one', percent=62.5, enabled=True)
        set_compaction(path, 'two', percent=80)
        updated = json.loads(path.read_text())
        self.assertEqual(updated['unrelated'], original['unrelated'])
        self.assertEqual(updated['compaction']['model_percent'], {'one': 62.5, 'two': 80.0})
        for value in [True, float('nan'), 0, 96, '70']:
            with self.assertRaises(ValueError):
                valid_percent(value)


if __name__ == '__main__':
    unittest.main()
