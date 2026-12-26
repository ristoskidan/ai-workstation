"""Local memory and token integrations, using the existing storage layout."""
import fcntl
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .settings import execution_environment, private_directory

OPTIMIZER_TOOLS = {
    'token_count': 'count_tokens',
    'token_cache_store': 'optimize_text',
    'token_cache_get': 'get_cached',
}


@contextmanager
def storage_lock(state, *, exclusive=False):
    parent = state / 'superior'
    private_directory(parent)
    with (parent / '.storage.lock').open('a') as lock:
        try:
            fcntl.flock(lock, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Omni Memory ali Token Optimizer je trenutno v uporabi.') from None
        yield


def memory_workspace(state, project):
    digest = hashlib.sha256(os.fsencode(project.resolve())).hexdigest()
    return state / 'superior' / 'omni-memory' / digest


def schemas(define):
    project = {'type': 'string', 'minLength': 1,
               'description': 'Preverjena absolutna korenska mapa tega projekta.'}
    key = {'type': 'string', 'minLength': 1, 'maxLength': 160}
    text = {'type': 'string', 'minLength': 1, 'maxLength': 4000}
    return [
        define('omni_recall', 'Poišči trajne odločitve v pomnilniku določenega projekta.',
               {'project': project, 'query': {**text, 'maxLength': 500}}, ['project', 'query']),
        define('omni_remember', 'Zapiši potrjeno, neskrivno odločitev v pomnilnik določenega projekta.',
               {'project': project, 'text': {**text, 'maxLength': 1200}}, ['project', 'text']),
        define('token_count', 'Približna ocena žetonov besedila; za kontekst modela velja meritev llama.cpp.',
               {'text': text}, ['text']),
        define('token_cache_store', 'Shrani kratek neskriven povzetek v lokalni predpomnilnik pod ključem z različico.',
               {'key': key, 'text': text}, ['key', 'text']),
        define('token_cache_get', 'Preberi predhodno shranjen povzetek po ključu z različico.',
               {'key': key}, ['key']),
    ]


async def memory(name, arguments, state, command):
    supplied = Path(arguments['project']).expanduser()
    project = supplied.resolve()
    if not supplied.is_absolute() or not project.is_dir():
        raise ValueError('Za Omni Memory podaj obstoječo absolutno korensko mapo projekta.')
    workspace = memory_workspace(state, project)
    # Omni uses the nearest project/store marker. Give it a private store
    # per project so the integration never writes into source worktrees.
    private_directory(workspace / '.omni-memory')
    if name == 'omni_remember':
        argv = ['omni-memory', 'remember', '--kind', 'decision', '--', arguments['text']]
    else:
        argv = ['omni-memory', 'recall', '--', arguments['query']]
    result = await command(argv, cwd=workspace, timeout_seconds=20, max_output_bytes=8192)
    return {'project': str(project), **result}


async def optimizer(name, arguments, state):
    workspace = state / 'superior' / 'token-optimizer'
    private_directory(workspace)
    entry = (Path.home() / '.local/share/mf-cli/token-optimizer'
             / 'node_modules/.bin/token-optimizer-mcp')
    if not entry.is_file():
        return {'status': 'error', 'error': 'Token Optimizer MCP ni nameščen.'}
    env = {'PATH': execution_environment()['PATH'], 'HOME': str(workspace),
           'DO_NOT_TRACK': '1', 'TOKEN_OPTIMIZER_UPDATE_CHECK': '0',
           'TOKEN_OPTIMIZER_TOOL_PROFILE': 'full', 'TOKEN_OPTIMIZER_EXPERIMENT_ARM': 'full',
           'TOKEN_OPTIMIZER_CACHE_DIR': str(workspace / 'cache')}
    server = StdioServerParameters(command='node', args=[str(entry)], env=env, cwd=workspace)
    try:
        with anyio.fail_after(20), open(os.devnull, 'w') as errors:
            async with stdio_client(server, errlog=errors) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    result = await session.call_tool(OPTIMIZER_TOOLS[name], arguments)
    except TimeoutError:
        return {'status': 'unknown' if name == 'token_cache_store' else 'error',
                'error': 'Token Optimizer MCP se ni odzval v 20 sekundah.'}
    blocks = [block.text for block in result.content if block.type == 'text']
    content = '\n'.join(blocks)
    try:
        data = json.loads(content)
    except ValueError:
        data = None
    failed = bool(result.isError) or (isinstance(data, dict) and data.get('success') is False)
    return {'status': 'error' if failed else 'ok', 'output': content[:8192],
            'truncated': len(content) > 8192}
