from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from local_agent.agent import Agent
from local_agent.diagnostics import AgentError
from local_agent.gui_protocol import GuiProtocol
from local_agent.session import Session
from local_agent.settings import defaults
from local_agent.tools import ToolSet


class GoalTests(unittest.IsolatedAsyncioTestCase):
    async def test_goal_survives_resume_and_compacted_history(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            protocol = GuiProtocol(SimpleNamespace(config=root / 'settings.json', cwd=root, no_web=True))
            session = Session(root, 'test', root)
            protocol.backend = None
            protocol.session = session
            protocol.tools = ToolSet(defaults(), root)
            protocol.agent = Agent(defaults(), None, protocol.tools, session, emit=lambda _: None)
            protocol.emit = AsyncMock()

            async def goal(action, **data):
                await protocol.dispatch({
                    'id': 'goal-test', 'command': 'session.goal',
                    'data': {'session_id': session.data['id'], 'action': action, **data},
                })
                event, payload, _ = protocol.emit.await_args.args
                self.assertEqual(event, 'session.goal', payload)
                return payload['goal']

            await goal('set', text='Preveri igro')
            session.data['compaction'] = {'summary': 'Stari pogovor', 'covered': 0}
            session.save()
            reopened = Session.resume(root, session.data['id'])
            try:
                protocol.session = reopened
                agent = Agent(defaults(), None, protocol.tools, reopened, emit=lambda _: None)
                protocol.agent = agent
                self.assertIn('Preveri igro', agent.messages()[0]['content'])
                self.assertIn('Stari pogovor', agent.messages()[1]['content'])
                self.assertEqual(await goal('status'), {'text': 'Preveri igro', 'done': False})
                self.assertTrue((await goal('done'))['done'])
                self.assertNotIn('Preveri igro', agent.messages()[0]['content'])
                self.assertIsNone(await goal('clear'))
            finally:
                reopened.release()

    async def test_truncated_call_is_discarded_and_goal_can_finish(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            session = Session(root, 'test', root)
            session.save_goal({'text': 'Preveri igro', 'done': False})
            tools = ToolSet(defaults(), root)
            backend = SimpleNamespace(ensure_available=AsyncMock(), complete=AsyncMock())
            agent = Agent(defaults(), backend, tools, session, emit=lambda _: None)
            agent.compactor.prepare = AsyncMock(return_value={'input': 80, 'context': 4096, 'output': 128})
            backend.complete.side_effect = [
                ({'role': 'assistant', 'tool_calls': [{'function': {'name': 'run_shell'}}]}, 'length', {}),
                ({'role': 'assistant', 'tool_calls': [{'id': 'goal-1', 'type': 'function',
                   'function': {'name': 'goal_status',
                                'arguments': '{"status":"done","reason":"Preverjeno."}'}}]}, 'tool_calls', {}),
            ]
            self.assertIn('goal_status', [tool['function']['name'] for tool in agent.schemas()])
            with self.assertRaises(AgentError) as failed:
                await agent.turn('Začni.')
            self.assertEqual(failed.exception.error_code, 'truncated_tool_call')
            self.assertFalse(any(message.get('tool_calls') for message in session.data['messages']))
            self.assertIn('Preverjeno.', await agent.turn('Nadaljuj.'))
            self.assertIsNone(session.active_goal)
            self.assertEqual(session.data['goal']['reason'], 'Preverjeno.')
            self.assertEqual(session.data['messages'][-2]['tool_call_id'], 'goal-1')
            self.assertNotIn('goal_status', [tool['function']['name'] for tool in agent.schemas()])

    async def test_scheduler_queues_retry_and_stops_after_repeated_failures(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            session = Session(root, 'test', root)
            session.save_goal({'text': 'Preveri igro', 'done': False})
            runtime = GuiProtocol(SimpleNamespace(config=root / 'settings.json', cwd=root, no_web=True))
            runtime.session = session
            runtime.tools = ToolSet(defaults(), root)
            runtime.backend = SimpleNamespace(models=AsyncMock(return_value=[
                {'id': 'test', 'status': {'value': 'loaded'}}]))
            runtime.emit = AsyncMock()
            runtime._ensure_dispatcher = Mock()
            self.assertTrue(await runtime._wake_goal(session, runtime.tools))
            for iteration in range(3):
                job = runtime.jobs[session.data['id']]
                runtime._checkpoint_goal(session, 'error', 'truncated_tool_call', 'Odrezan klic.', 0)
                await runtime._complete_job(job, 'error')
                self.assertEqual(bool(runtime.jobs), iteration < 2)
            self.assertTrue(session.data['goal']['blocked'])
            self.assertEqual(session.data['goal']['reason'], 'Odrezan klic.')
            self.assertIsNone(runtime._lifecycle_lock)

    def test_goal_progress_uses_actual_success_and_unique_arguments(self):
        def call(identifier, path):
            return {'role': 'assistant', 'tool_calls': [
                {'id': identifier, 'function': {'name': 'read_file',
                                               'arguments': f'{{"path":"{path}"}}'}}]}

        old = call('old', 'a.txt')
        repeated = call('repeat', 'a.txt')
        new = call('new', 'b.txt')
        repeated_result = {'role': 'tool', 'tool_call_id': 'repeat', 'content': '{"content":"a"}'}
        new_result = {'role': 'tool', 'tool_call_id': 'new', 'content': '{"content":"b"}'}
        self.assertFalse(GuiProtocol._goal_progress([old, repeated, repeated_result], 1))
        self.assertTrue(GuiProtocol._goal_progress([old, new, new_result], 1))
        new_result['content'] = '{"status":"error"}'
        self.assertFalse(GuiProtocol._goal_progress([old, new, new_result], 1))

    def test_model_block_reason_is_persisted_without_losing_goal(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            session = Session(root, 'test', root)
            session.save_goal({'text': 'Preveri igro', 'done': False})
            agent = Agent(defaults(), None, ToolSet(defaults(), root), session, emit=lambda _: None)
            call = {'id': 'goal-block', 'type': 'function', 'function': {
                'name': 'goal_status', 'arguments': '{"status":"blocked","reason":"Manjka testna naprava."}'}}
            answer = agent._finish_goal({'role': 'assistant', 'tool_calls': [call]}, call)
            self.assertIn('Manjka testna naprava.', answer)
            restored = Session.resume(root, session.data['id'])
            try:
                self.assertIsNone(restored.active_goal)
                self.assertTrue(restored.data['goal']['blocked'])
                self.assertEqual(restored.data['goal']['text'], 'Preveri igro')
            finally:
                restored.release()
