import asyncio
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from local_agent.agent import Agent
from local_agent.diagnostics import AgentError, failure
from local_agent.session import Session
from local_agent.settings import defaults, execution_environment
from local_agent.tools import READ_FILE_MAX_CHARS, READ_FILE_MAX_LINES, ToolSet, ToolInputError
from local_agent.web import WebTools


class Model:
    async def ensure_available(self, alias): pass
    async def budget(self, *args, **kwargs):
        return {'input': 100, 'context': 90000, 'output': 4096, 'margin': 1800, 'remaining': 84004}


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = defaults()
        self.config['state_dir'] = str(self.root / 'state')
        self.tools = ToolSet(self.config, self.root)
        self.session = Session(self.root / 'state', 'synthetic', self.root)
        self.output = []

    def events(self):
        return [json.loads(line) for line in (self.session.state / 'events' / (self.session.data['id'] + '.jsonl')).read_text().splitlines()]

    async def test_defaults_use_mf_cli_owned_skills_and_eighty_percent(self):
        config = defaults()
        skills_root = Path(config['skills_root'])
        self.assertEqual(skills_root, Path.home() / '.mf-cli/skills')
        self.assertEqual(config['compaction']['trigger_percent'], 80)
        self.assertIn('delovna-polica', config['skills'])
        self.assertIn('mf-wideview', config['skills'])
        self.assertEqual(len(config['skills']), len(set(config['skills'])))
        self.assertNotIn('.codex', str(skills_root))

    async def test_path_prepend_finds_user_executable_without_login_shell(self):
        folder = self.root / '.local/bin'
        folder.mkdir(parents=True)
        executable = folder / 'local-runtime-test'
        executable.write_text('#!/bin/sh\nprintf "user-path-ok\\n"\n')
        executable.chmod(0o700)
        with patch('local_agent.settings.Path.home', return_value=self.root), patch.dict(os.environ, {'PATH': '/usr/bin:/bin'}):
            self.assertEqual(execution_environment()['PATH'].split(os.pathsep)[0], str(folder))
            result = await self.tools.execute('run_command', {'argv': ['local-runtime-test']})
        self.assertEqual(result['stdout'], 'user-path-ok\n')
        self.assertEqual(result['status'], 'ok')

    async def test_minimal_desktop_path_still_finds_system_tools(self):
        user_bin = self.root / '.local/bin'
        user_bin.mkdir(parents=True)
        with patch('local_agent.settings.Path.home', return_value=self.root), patch.dict(os.environ, {'PATH': str(user_bin)}):
            environment = execution_environment()
            for executable in ('ls', 'git', 'python3'):
                self.assertIsNotNone(shutil.which(executable, path=environment['PATH']), executable)
            python = await self.tools.command(['python3', '--version'])
            shell = await self.tools.execute('run_shell', {'script': 'command -v ls && command -v git && python3 --version'})
        self.assertEqual(python['status'], 'ok')
        self.assertEqual(shell['status'], 'ok')
        self.assertIn('Python ', shell['stdout'])

    async def test_shell_and_absolute_paths_are_not_filtered_by_tool_policy(self):
        result = await self.tools.execute('run_shell', {'script': 'printf "$HOME\\n" | grep /home'})
        self.assertEqual(result['status'], 'ok')
        direct = await self.tools.execute('run_command', {'argv': ['printf', '%s\\n', '$PATH']})
        self.assertEqual(direct['stdout'], '$PATH\n')

    async def test_shell_pipeline_pipefail_and_no_persistent_export(self):
        result = await self.tools.execute('run_shell', {'script': 'printf "a\\nb\\n" | grep b'})
        self.assertEqual(result['stdout'], 'b\n')
        failed = await self.tools.execute('run_shell', {'script': 'false | cat'})
        self.assertEqual(failed['status'], 'error')
        self.assertNotEqual(failed['exit_code'], 0)
        await self.tools.execute('run_shell', {'script': 'export LOCAL_RUNTIME_TEST_ONLY=abc'})
        self.assertNotIn('LOCAL_RUNTIME_TEST_ONLY', os.environ)
        self.tools.validate('run_shell', {'script': 'rm -- ./test-file'})

    async def test_spawn_failure_is_not_unknown(self):
        result = await self.tools.execute('run_command', {'argv': ['nonexistent-local-agent-test-program']})
        self.assertEqual(result['status'], 'not_started')
        self.assertFalse(result['started'])
        self.assertEqual(result['error_code'], 'process_not_found')

    async def test_missing_python_suggests_available_python3(self):
        with patch('local_agent.settings.Path.home', return_value=self.root), patch.dict(os.environ, {'PATH': '/usr/bin:/bin'}):
            result = await self.tools.command(['python', 'sum.py'])
        self.assertEqual(result['status'], 'not_started')
        self.assertEqual(result['error_code'], 'process_not_found')
        self.assertIn('python3', result['error'])

    async def test_mcp_text_error_is_not_logged_as_success(self):
        class Block:
            type = 'text'
            def model_dump(self, mode): return {'type': 'text', 'text': 'Error: Could not access webpage (503)'}
        class Response:
            isError = False
            content = [Block()]
        class Session:
            async def call_tool(self, name, arguments): return Response()
        web = WebTools({'command': 'unused', 'args': []})
        web.session = Session()
        web.mapping = {'web_fetch_content': 'fetch'}
        result = await web.call('web_fetch_content', {})
        self.assertTrue(result['is_error'])
        self.assertEqual(result['status'], 'error')
        self.assertEqual(result['error_code'], 'mcp_tool_error')

    @unittest.skipUnless(shutil.which('git'), 'git is required for the nested repository check')
    async def test_git_diff_can_target_nested_repository_and_reject_escape(self):
        repository = self.root / 'work/MikroFix'
        repository.mkdir(parents=True)
        initialized = await self.tools.command(['git', 'init', '--quiet'], cwd=repository)
        self.assertEqual(initialized['status'], 'ok')
        result = await self.tools.execute('git_diff', {'path': 'work/MikroFix'})
        self.assertEqual(result['status'], 'ok', result['error'])
        self.assertEqual(result['branch']['status'], 'ok')
        self.assertEqual(result['working_tree']['status'], 'ok')
        external = repository.parent
        outside_result = await self.tools.execute('git_diff', {'path': str(external)})
        self.assertEqual(outside_result['status'], 'error')

    async def test_noop_edit_leaves_file_unchanged(self):
        path = self.root / 'test.py'
        path.write_text('print(3)\n')
        before = path.stat().st_mtime_ns
        with self.assertRaises(ToolInputError) as caught:
            await self.tools.execute('replace_text', {'path': 'test.py', 'old': 'print(3)', 'new': 'print(3)'})
        self.assertEqual(caught.exception.error_code, 'noop_edit')
        self.assertEqual(path.stat().st_mtime_ns, before)

    async def test_default_file_read_can_resume_at_next_line(self):
        count = READ_FILE_MAX_LINES + 2
        (self.root / 'many').write_text('\n'.join(str(i) for i in range(1, count + 1)))
        first = await self.tools.execute('read_file', {'path': 'many'})
        self.assertEqual(first['end_line'], READ_FILE_MAX_LINES)
        self.assertIsNone(first['total_lines'])
        self.assertTrue(first['has_more'])
        self.assertFalse(first['truncated'])
        rest = await self.tools.execute('read_file', {'path': 'many', 'start_line': first['next_line']})
        self.assertEqual(rest['start_line'], READ_FILE_MAX_LINES + 1)
        self.assertEqual(rest['end_line'], count)
        self.assertEqual(rest['total_lines'], count)
        self.assertFalse(rest['has_more'])
        self.assertEqual((first['content'] + '\n' + rest['content']).splitlines(),
                         [f'{number}: {number}' for number in range(1, count + 1)])

    async def test_character_limit_defers_a_line_that_fits_on_the_next_page(self):
        first_line = 'a' * (READ_FILE_MAX_CHARS - 12)
        second_line = 'branje čez mejo strani'
        (self.root / 'wide').write_text(f'{first_line}\n{second_line}')
        first = await self.tools.execute('read_file', {'path': 'wide'})
        self.assertEqual(first['content'], f'1: {first_line}')
        self.assertTrue(first['has_more'])
        self.assertFalse(first['truncated'])
        self.assertEqual(first['next_line'], 2)
        rest = await self.tools.execute('read_file', {'path': 'wide', 'start_line': first['next_line']})
        self.assertEqual(rest['content'], f'2: {second_line}')
        self.assertFalse(rest['has_more'])

    async def test_skill_reference_is_read_only_inside_its_own_directory(self):
        skill_root = self.root / 'skills' / 'sample-skill'
        references = skill_root / 'references'
        references.mkdir(parents=True)
        (skill_root / 'SKILL.md').write_text('---\nname: sample-skill\ndescription: sample\n---\nBody')
        reference = references / 'details.md'
        reference.write_text('reference text')
        config = dict(self.config, skills_root=str(skill_root.parent), skills=['sample-skill'])
        tools = ToolSet(config, self.root)
        result = await tools.execute('skills', {'name': 'sample-skill', 'path': 'references/details.md'})
        self.assertEqual(result['content'], 'reference text')
        with self.assertRaises(ToolInputError):
            await tools.execute('skills', {'name': 'sample-skill', 'path': '../settings.json'})

    async def test_feedback_allows_corrected_call_and_logs_metadata_only(self):
        class Backend(Model):
            def __init__(self): self.count = 0
            async def complete(_, alias, messages, tools):
                _.count += 1
                if _.count == 3:
                    return {'role': 'assistant', 'content': 'Izpis je runner-ok.'}, 'stop', {}
                if _.count == 1:
                    name, args = 'run_shell', {'script': 'printf first; false'}
                else:
                    prior = json.loads(messages[-1]['content'])
                    self.assertEqual(prior['status'], 'error')
                    name, args = 'run_shell', {'script': 'printf "runner-ok\\n" | grep runner-ok'}
                return {'role': 'assistant', 'content': None, 'tool_calls': [{
                    'id': f'call-{_.count}', 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}]}, 'tool_calls', {'prompt_tokens': 100}
        await Agent(self.config, Backend(), self.tools, self.session, emit=self.output.append).turn('PRIVATE_PROMPT_MARKER')
        events = self.events()
        self.assertIn('tool_start', {e['event'] for e in events})
        self.assertEqual(events[-1]['status'], 'completed')
        self.assertTrue(any('Pregled:' in line for line in self.output))
        content = json.dumps(events)
        self.assertNotIn('PRIVATE_PROMPT_MARKER', content)
        self.assertNotIn('runner-ok', content)
        self.assertNotIn('arguments', content)
        self.assertEqual((self.session.state / 'events' / (self.session.data['id'] + '.jsonl')).stat().st_mode & 0o777, 0o600)

    async def test_different_failed_calls_continue_until_the_model_finishes(self):
        class Backend(Model):
            def __init__(self): self.count = 0
            async def complete(_, *args):
                _.count += 1
                if _.count == 5:
                    return {'role': 'assistant', 'content': 'Zaključeno.'}, 'stop', {}
                return {'role': 'assistant', 'content': None, 'tool_calls': [{
                    'id': f'missing-{_.count}', 'type': 'function', 'function': {'name': 'run_command',
                    'arguments': json.dumps({'argv': [f'nonexistent-local-agent-test-program-{_.count}']})}}]}, 'tool_calls', {}
        backend = Backend()
        await Agent(self.config, backend, self.tools, self.session, emit=self.output.append).turn('Test')
        self.assertEqual(backend.count, 5)
        self.assertFalse(self.session.data.get('uncertain_calls'))
        results = [json.loads(m['content']) for m in self.session.data['messages'] if m['role'] == 'tool']
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r['status'] == 'not_started' for r in results))

    async def test_empty_response_finish_and_error_are_recorded(self):
        class Backend(Model):
            def __init__(self):
                self.calls = []

            async def complete(self, alias, messages, tools, **options):
                self.calls.append((tools, options))
                return {'role': 'assistant', 'content': None}, 'stop', {}
        backend = Backend()
        with self.assertRaises(AgentError):
            await Agent(self.config, backend, self.tools, self.session, emit=self.output.append).turn('Test')
        self.assertEqual(len(backend.calls), 2)
        self.assertEqual(backend.calls[1][0], [])
        self.assertFalse(backend.calls[1][1]['retry_transport'])
        events = self.events()
        self.assertTrue(any(e.get('finish_reason') == 'stop' for e in events))
        self.assertTrue(any(e.get('error_code') == 'empty_model_response' for e in events))
        self.assertEqual(events[-1]['status'], 'error')

    async def test_heartbeat_and_cancel_are_recorded(self):
        finished = asyncio.Event()
        class Backend(Model):
            async def complete(_, *args):
                try: await asyncio.sleep(60)
                finally: finished.set()
        with patch('local_agent.agent.HEARTBEAT_SECONDS', .02):
            task = asyncio.create_task(Agent(self.config, Backend(), self.tools, self.session, emit=self.output.append).turn('Test'))
            for _ in range(100):
                if any('še poteka' in line for line in self.output): break
                await asyncio.sleep(.01)
            self.assertTrue(any('še poteka' in line for line in self.output))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task
        self.assertTrue(finished.is_set())
        self.assertEqual(self.events()[-1]['status'], 'cancelled')

    def test_exception_message_and_secret_are_not_in_events(self):
        try: raise ValueError('password=FAKE_PRIVATE_TEST_VALUE')
        except ValueError as error: failure(self.root, error, stage='test')
        raw = (self.root / 'events/runtime.jsonl').read_text()
        self.assertNotIn('FAKE_PRIVATE_TEST_VALUE', raw)
        self.assertIn('ValueError', raw)
        self.assertIn('frames', raw)


    async def test_http_errors_are_not_success_and_curl_fail_is_explicit(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_GET(self):
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'{"error":{"code":400,"message":"model name is missing"}}')
        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            url = f'http://127.0.0.1:{server.server_port}/metrics'
            result = await self.tools.execute('http_get', {'url': url})
            self.assertEqual(result['status'], 'error')
            self.assertEqual(result['http_status'], 400)
            self.assertIn('model name is missing', result['content'])
            curl = await self.tools.execute('run_command', {'argv': ['curl', '--fail-with-body', '-sS', url]})
            self.assertNotEqual(curl['exit_code'], 0)
            self.assertEqual(curl['status'], 'error')
            server.shutdown()

    async def test_desktop_protocol_process_logs_startup_with_minimal_path(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data":[]}')
        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            config = dict(self.config)
            config['base_url'] = f'http://127.0.0.1:{server.server_port}'
            path = self.root / 'settings.json'
            path.write_text(json.dumps(config))
            launcher = Path(__file__).resolve().parents[1] / 'mfcli'
            process = await asyncio.create_subprocess_exec(
                sys.executable, str(launcher), '--gui-protocol', '--config', str(path), '--no-web',
                env={**os.environ, 'PATH': str(Path.home() / '.local/bin')},
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)
            shutdown = json.dumps({'version': 1, 'id': 'stop', 'command': 'runtime.shutdown', 'data': {}})
            stdout, stderr = await asyncio.wait_for(process.communicate((shutdown + '\n').encode()), 15)
            self.assertEqual(process.returncode, 0, stderr.decode())
            await asyncio.to_thread(server.shutdown)
        events = [json.loads(line) for line in stdout.splitlines()]
        self.assertEqual(events[0]['event'], 'runtime.ready')
        self.assertTrue(events[0]['data']['connected'])
        self.assertNotIn('role_data', events[0]['data'])
        self.assertEqual(events[-1]['event'], 'runtime.stopped')
        records = [json.loads(line) for line in (Path(config['state_dir']) / 'events/runtime.jsonl').read_text().splitlines()]
        self.assertTrue(records[0]['path_user_bin'])
        self.assertEqual(records[-1]['event'], 'process_end')

    async def test_tool_loop_can_continue_beyond_twenty_four_rounds(self):
        class Backend(Model):
            def __init__(self): self.count = 0
            async def complete(_, *args):
                _.count += 1
                if _.count > 30:
                    return {'role': 'assistant', 'content': 'Vseh 30 klicev je končanih.'}, 'stop', {}
                call = {'id': f'list-{_.count}', 'type': 'function', 'function': {
                    'name': 'read_file', 'arguments': json.dumps(
                        {'path': 'lines.txt', 'start_line': _.count, 'end_line': _.count})}}
                return {'role': 'assistant', 'content': None, 'tool_calls': [call]}, 'tool_calls', {}
        backend = Backend()
        (self.root / 'lines.txt').write_text('\n'.join(str(number) for number in range(1, 31)))
        await Agent(self.config, backend, self.tools, self.session, emit=self.output.append).turn('Test')
        self.assertEqual(backend.count, 31)
        self.assertEqual(sum(message.get('role') == 'tool' for message in self.session.data['messages']), 30)


if __name__ == '__main__': unittest.main()
