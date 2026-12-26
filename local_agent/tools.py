from __future__ import annotations

import asyncio
import codecs
import difflib
from functools import partial
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sys
from urllib.parse import urlsplit

import httpx

from jsonschema import Draft202012Validator
import yaml
from . import superior_tools
from .plan_mode import READ_TOOLS as PLAN_READ_TOOLS, WEB_TOOLS as PLAN_WEB_TOOLS
from .privileged import PKEXEC, privileged_command
from .settings import execution_environment, workspace_root

HTTP_TOTAL_TIMEOUT_SECONDS = 30
HTTP_RETRIES = 1
HTTP_MAX_RESPONSE_BYTES = 512 * 1024
COMMAND_MAX_OUTPUT_BYTES = 256 * 1024
COMMAND_TIMEOUT_SECONDS = 120
SEARCH_MAX_OUTPUT_BYTES = 64 * 1024
SEARCH_TIMEOUT_SECONDS = 60
LIST_FILES_LIMIT = 500
LIST_FILES_TIMEOUT_SECONDS = 20
READ_FILE_MAX_LINES = 150
READ_FILE_MAX_CHARS = 16 * 1024
READ_FILE_MAX_LINE_BYTES = 16 * 1024
READ_FILE_MAX_SCAN_BYTES = 8 * 1024 * 1024


class ToolInputError(ValueError):
    """A rejected call that has definitely not crossed the execution boundary."""
    def __init__(self, message, code='invalid_tool_input'):
        super().__init__(message)
        self.error_code = code


def read_bounded_line(stream, keep: bool, max_bytes: int) -> tuple[bytes, int, bool, bool, bool]:
    """Read one line with bounded memory and report whether its end was reached."""
    kept = bytearray()
    consumed = 0
    ended = False
    eof = False
    while consumed < max_bytes:
        chunk = stream.readline(min(8192, max_bytes - consumed))
        if not chunk:
            eof = True
            break
        consumed += len(chunk)
        if keep and len(kept) < READ_FILE_MAX_LINE_BYTES:
            kept.extend(chunk[:READ_FILE_MAX_LINE_BYTES - len(kept)])
        if chunk.endswith(b'\n'):
            ended = True
            break
    limited = not ended and not eof
    return bytes(kept), consumed, ended, eof, limited


def definition(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {'type': 'function', 'function': {'name': name, 'description': description,
            'parameters': {'type': 'object', 'properties': properties,
                           'required': required, 'additionalProperties': False}}}


class ToolSet:
    def __init__(self, config: dict, cwd: Path):
        self.config = config
        self.cwd = cwd.resolve()
        self.workspace_root = workspace_root(config)
        if self.workspace_root and not self.cwd.is_relative_to(self.workspace_root):
            raise ToolInputError('Delovna mapa mora biti znotraj omejenega delovnega prostora.', 'workspace_outside')
        self.skills = self.read_skills()
        self.library_skills = self.read_library_skills()
        self.all_skills = {**self.library_skills, **self.skills}
        self.web = None
        self.plan_mode = False
        self.approve_privileged = None
        self.integration_state: Path | None = None

    def path(self, value: str) -> Path:
        requested = Path(value).expanduser()
        resolved = (requested if requested.is_absolute() else self.cwd / requested).resolve()
        if self.workspace_root and not resolved.is_relative_to(self.workspace_root):
            raise ToolInputError('Pot je zunaj omejenega delovnega prostora.', 'workspace_outside')
        return resolved

    def read_skills(self) -> dict:
        root = Path(self.config['skills_root']).expanduser()
        result = {}
        for name in self.config['skills']:
            if not re.fullmatch(r'[a-z0-9-]+', name):
                raise ValueError('Neveljavno ime veščine v konfiguraciji.')
            path = root / name / 'SKILL.md'
            text = path.read_text()
            pieces = text.split('---', 2)
            if len(pieces) != 3 or pieces[0].strip():
                raise ValueError(f'Veščina {name} nima pravilne glave YAML.')
            meta = yaml.safe_load(pieces[1])
            if not isinstance(meta, dict) or not isinstance(meta.get('description'), str):
                raise ValueError(f'Veščina {name} nima opisa.')
            result[name] = {'description': meta['description'], 'path': path}
        return result

    def read_library_skills(self) -> dict:
        """Read optional skills without adding their descriptions to every request."""
        root = Path(self.config['skills_root']).expanduser().resolve() / 'library'
        result = {}
        if not root.is_dir():
            return result
        for path in sorted(root.glob('*/SKILL.md')):
            try:
                resolved = path.resolve(strict=True)
                if not resolved.is_relative_to(root) or not resolved.is_file():
                    continue
                text = resolved.read_text(encoding='utf-8')
                pieces = text.split('---', 2)
                if len(pieces) != 3 or pieces[0].strip():
                    continue
                meta = yaml.safe_load(pieces[1])
                name = meta.get('name') if isinstance(meta, dict) else None
                description = meta.get('description') if isinstance(meta, dict) else None
                if (not isinstance(name, str) or not re.fullmatch(r'[a-z0-9-]+', name)
                        or not isinstance(description, str) or not description.strip()
                        or name in self.skills):
                    continue
                result[name] = {'description': description.strip(), 'path': resolved}
            except (OSError, UnicodeError, yaml.YAMLError):
                continue
        return result

    def search_skills(self, query: str, limit: int = 8) -> list[dict]:
        """Return a small, ranked slice of the optional skill library."""
        normalized = ' '.join(query.casefold().split())
        if len(normalized) < 2:
            return []
        terms = set(re.findall(r'[^\W_]+', normalized, flags=re.UNICODE))
        scored = []
        for name, skill in self.library_skills.items():
            description = skill['description']
            searchable = f'{name.replace("-", " ")} {description}'.casefold()
            name_text = name.replace('-', ' ').casefold()
            overlap = sum(1 for term in terms if term in searchable)
            similarity = difflib.SequenceMatcher(None, normalized, name_text).ratio()
            score = overlap + (5 if normalized in name_text else 0)
            score += 3 if normalized in description.casefold() else 0
            score += similarity
            if overlap or normalized in description.casefold() or similarity >= 0.65:
                scored.append((score, name, description))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [{'name': name, 'description': description}
                for _score, name, description in scored[:limit]]

    def schemas(self) -> list[dict]:
        string = {'type': 'string'}
        path = {'type': 'string', 'description': 'Absolutna pot ali pot glede na trenutno delovno mapo.'}
        catalog = '\n'.join(f'{name}: {s["description"]}' for name, s in self.skills.items())
        tools = [
            definition('list_files', f'Seznam največ {LIST_FILES_LIMIT} vnosov v eni mapi, brez rekurzije; največ {LIST_FILES_TIMEOUT_SECONDS} s.', {'path': path}, ['path']),
            definition('read_file', f'Preberi besedilno datoteko po vrsticah. Klic vrne največ {READ_FILE_MAX_LINES} vrstic oziroma {READ_FILE_MAX_CHARS} znakov; številke vrstic se začnejo z 1.',
                       {'path': path, 'start_line': {'type': 'integer', 'minimum': 1},
                        'end_line': {'type': 'integer', 'minimum': 1}}, ['path']),
            definition('search_files', f'Poišči dobesedno besedilo tudi v skritih in prezrtih datotekah. Preskoči datoteke nad 2 MiB in dnevniške mape; največ {SEARCH_TIMEOUT_SECONDS} s in {SEARCH_MAX_OUTPUT_BYTES} bajtov rezultatov.',
                       {'query': string, 'path': path}, ['query', 'path']),
            definition('create_file', 'Ustvari ali prepiše besedilno datoteko.',
                       {'path': path, 'content': string}, ['path', 'content']),
            definition('replace_text', 'Zamenjaj natanko eno pojavitev prej prebranega besedila. Prikaže diff.',
                       {'path': path, 'old': {'type': 'string', 'minLength': 1}, 'new': string}, ['path', 'old', 'new']),
            definition('git_diff', 'Preglej vejo, stanje in diff v podani mapi.',
                       {'path': path}, []),
            definition('run_command', f'Izvedi program z ločenimi argumenti. Modelski klic ima {COMMAND_TIMEOUT_SECONDS} s in največ {COMMAND_MAX_OUTPUT_BYTES} bajtov izhoda. Za trajni nadzor uporabi enkratni izpis.',
                       {'argv': {'type': 'array', 'items': string, 'minItems': 1}}, ['argv']),
            definition('run_shell', f'Izvedi lupinsko skripto v bash brez login/profilov. Modelski klic ima {COMMAND_TIMEOUT_SECONDS} s in največ {COMMAND_MAX_OUTPUT_BYTES} bajtov izhoda.',
                       {'script': {'type': 'string', 'minLength': 1}}, ['script']),
            definition('http_get', 'Preberi HTTP API z metodo GET; največ 30 s, en ponovni poskus, odgovor do 512 KiB.',
                       {'url': {'type': 'string', 'minLength': 1}}, ['url']),
            definition('search_skills', f'Poišči veščine v samostojni MF-CLI knjižnici ({len(self.library_skills)} veščin); vrne kratek seznam zadetkov. Nato uporabi orodje skills za nalaganje izbrane veščine.',
                       {'query': {'type': 'string', 'minLength': 2}}, ['query']),
            definition('skills', 'Naloži veščino iz lastne mape skills. Uporabi ime iz kataloga spodaj ali iz rezultata search_skills. `path` je neobvezna relativna pot do dodatne datoteke znotraj veščine.\n' + catalog,
                       {'name': {'type': 'string', 'pattern': '^[a-z0-9-]+$'},
                        'path': {'type': 'string', 'minLength': 1}}, ['name']),
        ]
        if self.plan_mode:
            return [tool for tool in tools if tool['function']['name'] in PLAN_READ_TOOLS] + [
                tool for tool in (self.web.schemas if self.web else [])
                if tool['function']['name'] in PLAN_WEB_TOOLS]
        if self.integration_state is not None:
            tools.extend(superior_tools.schemas(definition))
        if self.workspace_root:
            tools = [tool for tool in tools if tool['function']['name'] != 'http_get']
        if self.web:
            tools.extend(self.web.schemas)
        return tools

    def validate(self, name: str, arguments: dict) -> None:
        matches = [s['function'] for s in self.schemas() if s['function']['name'] == name]
        if not matches:
            if self.plan_mode:
                raise ToolInputError('Plan mode dovoljuje branje in splet. To orodje ni na voljo.', 'plan_read_only')
            raise ValueError('Neznano orodje.')
        errors = list(Draft202012Validator(matches[0]['parameters']).iter_errors(arguments))
        if errors:
            raise ValueError('Argumenti ne ustrezajo shemi orodja: ' + errors[0].validator)
        if name == 'http_get':
            parsed = urlsplit(arguments['url'])
            if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
                raise ToolInputError('Uporabi URL http/https brez vgrajenih poverilnic.')
        elif name == 'git_diff':
            if not self.path(arguments.get('path', '.')).is_dir():
                raise ToolInputError('Mapa za git_diff ne obstaja ali ni mapa.')

    @staticmethod
    def shell_argv(script):
        return ['/bin/bash', '--noprofile', '--norc', '-o', 'pipefail', '-c', script]

    def isolated_argv(self, argv, cwd):
        root = self.workspace_root
        work = self.path(str(cwd))
        project_venv = root / '.venvs/mikrofix-py313/bin'
        return [
            '/usr/bin/bwrap', '--unshare-all', '--die-with-parent', '--clearenv',
            '--ro-bind', '/usr', '/usr', '--ro-bind', '/etc', '/etc',
            '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/sbin', '/sbin',
            '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
            '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp', '--dir', '/run',
            '--bind', str(root), str(root), '--chdir', str(work),
            '--setenv', 'HOME', '/tmp', '--setenv', 'TMPDIR', '/tmp',
            '--setenv', 'LANG', 'C.UTF-8',
            '--setenv', 'PATH', f'{project_venv}:/usr/bin:/bin',
            '--setenv', 'GIT_CONFIG_NOSYSTEM', '1', '--setenv', 'GIT_CONFIG_GLOBAL', '/dev/null',
            '--setenv', 'GIT_CEILING_DIRECTORIES', str(root.parent), '--', *argv,
        ]

    async def command(self, argv: list[str], *, cwd: Path | None = None, on_output=None,
                      timeout_seconds: int | float | None = None,
                      max_output_bytes: int = COMMAND_MAX_OUTPUT_BYTES,
                      stop_on_output_limit: bool = False, isolated: bool = True) -> dict:
        if (isinstance(max_output_bytes, bool) or not isinstance(max_output_bytes, int)
                or max_output_bytes < 1):
            raise ValueError('Omejitev izhoda mora biti pozitivno celo število bajtov.')
        if (timeout_seconds is not None and
                (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
                 or timeout_seconds <= 0)):
            raise ValueError('Časovna omejitev mora biti pozitivna.')
        environment = execution_environment()
        run_cwd = cwd or self.cwd
        if self.workspace_root and isolated:
            argv = self.isolated_argv(argv, run_cwd)
        try:
            process = await asyncio.create_subprocess_exec(*argv, cwd=run_cwd, env=environment,
                        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE, start_new_session=True)
        except OSError as error:
            hint = None
            if isinstance(error, FileNotFoundError) and Path(argv[0]).parent == Path('.'):
                replacement = {'python': 'python3', 'python3': 'python',
                               'pip': 'pip3', 'pip3': 'pip',
                               'node': 'nodejs', 'nodejs': 'node'}.get(argv[0])
                if replacement and shutil.which(replacement, path=environment.get('PATH')):
                    hint = f"Ukaza {argv[0]} ni v PATH-u; na voljo je {replacement}."
            return {'status': 'not_started', 'started': False, 'exit_code': None,
                    'error_type': type(error).__name__,
                    'error': hint or f"Programa {argv[0]} ni bilo mogoče zagnati. Preveri ime, pot in dovoljenja.",
                    'hint': hint,
                    'error_code': 'process_not_found' if isinstance(error, FileNotFoundError) else 'process_start_failed',
                    'stdout': '', 'stderr': '', 'timed_out': False, 'truncated': False}
        buffers = [bytearray(), bytearray()]
        captured_bytes = 0
        output_truncated = False
        limit_stop_task = None

        async def stop():
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                await asyncio.wait_for(process.wait(), 2)
            except asyncio.TimeoutError:
                pass
            # Reap descendants that ignored TERM even if the leader has exited.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

        async def drain(stream, index):
            nonlocal captured_bytes, output_truncated, limit_stop_task
            decoder = codecs.getincrementaldecoder('utf-8')('replace')
            while data := await stream.read(8192):
                remaining = max_output_bytes - captured_bytes
                accepted = data[:remaining]
                buffers[index].extend(accepted)
                captured_bytes += len(accepted)
                if len(accepted) < len(data):
                    output_truncated = True
                    if stop_on_output_limit and limit_stop_task is None:
                        limit_stop_task = asyncio.create_task(stop())
                text = decoder.decode(accepted)
                if text and on_output:
                    on_output(('stdout', 'stderr')[index], text)
                if not accepted:
                    continue
            tail = decoder.decode(b'', final=True)
            if tail and on_output:
                on_output(('stdout', 'stderr')[index], tail)

        readers = [asyncio.create_task(drain(process.stdout, 0)), asyncio.create_task(drain(process.stderr, 1))]
        process_waiter = asyncio.create_task(process.wait())
        timed_out = False
        try:
            watched = {process_waiter, *readers}
            if timeout_seconds is None:
                await asyncio.gather(*watched)
            else:
                done, pending = await asyncio.wait(watched, timeout=float(timeout_seconds))
                if pending:
                    timed_out = True
                    await stop()
                    drained, _ = await asyncio.wait(pending, timeout=1)
                    done |= drained
                for task in done:
                    task.result()
            if limit_stop_task is not None:
                await limit_stop_task
        except asyncio.CancelledError:
            await stop()
            raise
        except Exception:
            await stop()
            raise
        finally:
            for task in readers:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            if not process_waiter.done():
                process_waiter.cancel()
            await asyncio.gather(process_waiter, return_exceptions=True)
            if limit_stop_task is not None:
                await asyncio.gather(limit_stop_task, return_exceptions=True)
        stdout = buffers[0].decode(errors='replace')
        http_status = None
        api_error = False
        try:
            if timed_out or output_truncated:
                raise ValueError('Delni izhod ni veljaven celoten JSON odgovor.')
            document = json.loads(stdout)
            api_error = isinstance(document, dict) and bool(document.get('error'))
            if api_error and isinstance(document['error'], dict):
                code = document['error'].get('code')
                if isinstance(code, int) and 400 <= code <= 599:
                    http_status = code
        except ValueError:
            pass
        output_limited = bool(limit_stop_task)
        status = ('error' if timed_out else
                  'ok' if output_limited else
                  'ok' if process.returncode == 0 and not api_error else 'error')
        error_code = ('process_timeout' if timed_out else 'api_response_error' if api_error else
                      'process_exit' if process.returncode and not output_limited else None)
        return {'status': status,
                'error_code': error_code,
                'error': f'Proces je presegel časovno omejitev {timeout_seconds} s.' if timed_out else None,
                'started': True, 'exit_code': process.returncode, 'timed_out': timed_out,
                'http_status': http_status, 'api_error': api_error,
                'stdout': stdout, 'stderr': buffers[1].decode(errors='replace'),
                'truncated': output_truncated,
                'output_limit_bytes': max_output_bytes,
                'limit_reached': output_limited}

    async def execute(self, name: str, arguments: dict, *, on_output=None,
                      direct: bool = False) -> dict:
        self.validate(name, arguments)
        if elevated := privileged_command(name, arguments):
            if self.workspace_root:
                raise ToolInputError('Skrbniški ukazi v omejenem delovnem prostoru niso na voljo.',
                                     'workspace_privileged')
            if self.approve_privileged is None or not os.path.isfile(PKEXEC):
                raise ToolInputError('Grafična odobritev skrbniškega ukaza ni na voljo.', 'admin_unavailable')
            if not await self.approve_privileged(elevated):
                return {'status': 'error', 'error_code': 'admin_declined',
                        'error': 'Skrbniški ukaz ni bil odobren. Ukaza ne ponovi samodejno.'}
            return await self.command([PKEXEC, '--disable-internal-agent', '/usr/bin/timeout',
                                       '--kill-after=2s', '90s', *elevated],
                                      on_output=on_output, timeout_seconds=COMMAND_TIMEOUT_SECONDS)
        if self.integration_state is not None:
            if name in ('omni_recall', 'omni_remember'):
                command = self.command
                if self.workspace_root:
                    self.path(arguments['project'])
                    command = partial(self.command, isolated=False)
                with superior_tools.storage_lock(self.integration_state):
                    return await superior_tools.memory(name, arguments, self.integration_state, command)
            if name in superior_tools.OPTIMIZER_TOOLS:
                with superior_tools.storage_lock(self.integration_state):
                    return await superior_tools.optimizer(name, arguments, self.integration_state)
        if self.web and name in self.web.mapping:
            return await self.web.call(name, arguments)
        if name == 'search_skills':
            query = arguments['query']
            matches = self.search_skills(query)
            return {'query': query, 'count': len(matches),
                    'library_count': len(self.library_skills), 'matches': matches}
        if name == 'skills':
            skill = self.all_skills.get(arguments['name'])
            if skill is None:
                raise ToolInputError('Veščina ni najdena. Najprej poišči ime z search_skills.')
            skill_root = skill['path'].parent.resolve()
            relative = arguments.get('path', 'SKILL.md')
            target = (skill_root / relative).resolve()
            if not target.is_relative_to(skill_root) or not target.is_file():
                raise ToolInputError('Datoteka veščine mora obstajati znotraj njene mape.')
            content = target.read_text(encoding='utf-8')
            if arguments['name'] in self.library_skills and relative == 'SKILL.md':
                content += ('\n\n## Prilagoditev za MF-CLI\n'
                            'Uporabljaj samo orodja, ki jih MF-CLI dejansko ponuja: '
                            'list_files, read_file, search_files, create_file, replace_text, '
                            'git_diff, run_command, run_shell, http_get, search_skills in skills. '
                            'Ukazov ali API-jev drugega izvajalnika ne kliči in ne zaženi podagentov; večstopenjsko delo '
                            'izvedi zaporedno z razpoložljivimi orodji.\n')
            return {'path': str(target), 'content': content}
        if name == 'run_command':
            return await self.command(arguments['argv'], on_output=on_output,
                                      timeout_seconds=None if direct else COMMAND_TIMEOUT_SECONDS)
        if name == 'run_shell':
            return await self.command(self.shell_argv(arguments['script']), on_output=on_output,
                                      timeout_seconds=None if direct else COMMAND_TIMEOUT_SECONDS)
        if name == 'http_get':
            async def request():
                last_error = None
                for attempt in range(HTTP_RETRIES + 1):
                    try:
                        timeout = httpx.Timeout(12.0, connect=5.0, write=5.0, pool=5.0)
                        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                            async with client.stream('GET', arguments['url']) as response:
                                content = bytearray()
                                async for chunk in response.aiter_bytes():
                                    remaining = HTTP_MAX_RESPONSE_BYTES - len(content)
                                    content.extend(chunk[:remaining])
                                    if len(chunk) > remaining:
                                        text = content.decode(errors='replace')
                                        return {'status': 'error', 'error_code': 'response_too_large',
                                                'http_status': response.status_code, 'content': text,
                                                'truncated': True,
                                                'error': 'Odgovor presega omejitev 512 KiB; prikazan je samo začetek.'}
                                text = content.decode(errors='replace')
                                failed = response.status_code >= 400
                                return {'status': 'error' if failed else 'ok',
                                        'error_code': 'http_error' if failed else None,
                                        'http_status': response.status_code, 'content': text,
                                        'truncated': False,
                                        'hint': 'Preberi sporočilo napake API in popravi URL ali parametre; ne ugibaj novih končnih točk.' if failed else ''}
                    except httpx.TransportError as error:
                        last_error = error
                        if attempt >= HTTP_RETRIES:
                            break
                        await asyncio.sleep(0.5)
                if isinstance(last_error, httpx.TimeoutException):
                    return {'status': 'error', 'error_type': type(last_error).__name__,
                            'error_code': 'http_timeout', 'http_status': None,
                            'error': 'HTTP API se ni odzval v omejenem času; izveden je bil en ponovni poskus.',
                            'content': '', 'truncated': False}
                return {'status': 'error', 'error_type': type(last_error).__name__ if last_error else None,
                        'error_code': 'http_connection_error',
                        'error': 'HTTP zahteva ni uspela niti po enem ponovnem poskusu.'}

            try:
                return await asyncio.wait_for(request(), timeout=HTTP_TOTAL_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                return {'status': 'error', 'error_type': 'TimeoutError',
                        'error_code': 'http_timeout', 'http_status': None,
                        'error': f'HTTP zahteva je presegla časovno omejitev {HTTP_TOTAL_TIMEOUT_SECONDS} s.',
                        'content': '', 'truncated': False}
            except httpx.HTTPError as error:
                return {'status': 'error', 'error_type': type(error).__name__,
                        'error_code': 'http_connection_error',
                        'error': 'HTTP zahteva ni uspela.'}
        if name == 'git_diff':
            repository = self.path(arguments.get('path', '.'))
            results = {key: await self.command(argv, cwd=repository, on_output=on_output) for key, argv in (
                ('branch', ['git', 'branch', '--show-current']),
                ('working_tree', ['git', 'status', '--short']),
                ('diff', ['git', 'diff', '--no-ext-diff']))}
            failures = {key: result for key, result in results.items() if result.get('status') != 'ok'}
            error = '; '.join(f"{key}: {result.get('stderr') or result.get('error') or 'ukaz Git ni uspel'}"
                              for key, result in failures.items())
            return {'status': 'error' if failures else 'ok',
                    'error_code': 'git_command_failed' if failures else None,
                    'error': error or None, 'repository': str(repository), **results}
        path = self.path(arguments['path'])
        if name == 'list_files':
            script = (
                'import json, os, sys\n'
                'try:\n'
                '    entries = []\n'
                '    truncated = False\n'
                '    with os.scandir(sys.argv[1]) as items:\n'
                f'        for index, item in enumerate(items):\n'
                f'            if index >= {LIST_FILES_LIMIT}:\n'
                '                truncated = True\n'
                '                break\n'
                "            entries.append(item.name + ('/' if item.is_dir(follow_symlinks=False) else ''))\n"
                '    print(json.dumps({"entries": sorted(entries), "truncated": truncated}, ensure_ascii=False))\n'
                'except OSError as error:\n'
                '    print(json.dumps({"error": str(error)}, ensure_ascii=False))\n'
                '    sys.exit(1)\n'
            )
            python_flags = ['-I', '-S'] if self.plan_mode else []
            interpreter = '/usr/bin/python3' if self.workspace_root else sys.executable
            result = await self.command([interpreter, *python_flags, '-c', script, str(path)],
                                        timeout_seconds=LIST_FILES_TIMEOUT_SECONDS,
                                        max_output_bytes=1024 * 1024,
                                        on_output=on_output)
            if result.get('status') != 'ok':
                return result
            try:
                listing = json.loads(result.get('stdout', ''))
            except ValueError:
                return {'status': 'error', 'error_code': 'invalid_directory_result',
                        'error': 'Seznama mape ni bilo mogoče varno prebrati.'}
            return {'status': 'error' if listing.get('error') else 'ok',
                    'error_code': 'directory_read_failed' if listing.get('error') else None,
                    **listing}
        if name == 'search_files':
            config_flags = ['--no-config'] if self.plan_mode else []
            argv = ['rg', *config_flags, '--hidden', '--no-ignore', '--max-filesize', '2M',
                    '--max-count', '30', '--max-columns', '1000', '--max-columns-preview',
                    '-g', '!**/.git/**', '-g', '!**/.mf-cli/sessions/**',
                    '-g', '!**/.mf-cli/events/**',
                    '-g', '!**/.local/state/lokalni-agent/sessions/**',
                    '-g', '!**/.local/state/lokalni-agent/events/**',
                    '-g', '!**/.venv/**', '-g', '!**/node_modules/**',
                    '-g', '!**/__pycache__/**', '-n', '-F', '--',
                    arguments['query'], str(path)]
            result = await self.command(argv, on_output=on_output,
                                        timeout_seconds=SEARCH_TIMEOUT_SECONDS,
                                        max_output_bytes=SEARCH_MAX_OUTPUT_BYTES,
                                        stop_on_output_limit=True)
            if result.get('exit_code') == 1 and not result.get('timed_out'):
                result['status'] = 'ok'
            return result
        if name == 'read_file':
            if not path.is_file():
                raise ValueError('Datoteka ne obstaja ali ni navadna datoteka.')
            start = arguments.get('start_line', 1)
            requested_end = arguments.get('end_line')
            if requested_end is not None and requested_end < start:
                raise ValueError('end_line mora biti vsaj start_line.')
            last_requested = min(requested_end if requested_end is not None else start + READ_FILE_MAX_LINES - 1,
                                 start + READ_FILE_MAX_LINES - 1)
            line_number = 0
            scan_bytes = 0
            output_chars = 0
            content = []
            returned_first = None
            returned_last = None
            eof = False
            truncated = False
            scan_limited = False
            with path.open('rb') as stream:
                while line_number < last_requested:
                    remaining_scan = READ_FILE_MAX_SCAN_BYTES - scan_bytes
                    if remaining_scan <= 0:
                        truncated = scan_limited = True
                        break
                    next_number = line_number + 1
                    keep = next_number >= start
                    raw, consumed, ended, line_eof, limited = read_bounded_line(
                        stream, keep, remaining_scan)
                    scan_bytes += consumed
                    if line_eof and not raw and consumed == 0:
                        eof = True
                        break
                    line_number = next_number
                    if keep:
                        text = raw.decode('utf-8', errors='replace').rstrip('\r\n')
                        prefix = f'{line_number}: '
                        line_was_cut = consumed > len(raw) or (not ended and not line_eof)
                        cut_marker = ' … [vrstica skrajšana]'
                        marker = cut_marker if line_was_cut else ''
                        separator_chars = 1 if content else 0
                        available = READ_FILE_MAX_CHARS - output_chars - separator_chars
                        if content and len(prefix) + len(text) + len(marker) > available:
                            # Retry this entire line as the first line on the next page.
                            break
                        if available <= len(prefix):
                            truncated = True
                            break
                        body_limit = available - len(prefix)
                        if len(text) + len(marker) > body_limit:
                            marker = cut_marker
                            if body_limit >= len(marker):
                                text = text[:body_limit - len(marker)]
                            else:
                                marker = marker[:body_limit]
                                text = ''
                            line_was_cut = truncated = True
                        content.append(prefix + text + (marker if line_was_cut else ''))
                        output_chars += len(content[-1]) + separator_chars
                        returned_first = returned_first or line_number
                        returned_last = line_number
                        truncated = truncated or line_was_cut
                    if limited:
                        truncated = scan_limited = True
                        break
                    if line_eof:
                        eof = True
                        break
                has_more = not eof
                if returned_last == line_number and line_number >= last_requested and not eof:
                    has_more = bool(stream.read(1))
                    eof = not has_more
            return {'content': '\n'.join(content),
                    'total_lines': line_number if eof else None,
                    'start_line': returned_first or start,
                    'end_line': returned_last if returned_last is not None else line_number,
                    'next_line': (returned_last if scan_limited else
                                  returned_last + 1 if returned_last is not None else line_number),
                    'has_more': has_more, 'truncated': truncated,
                    'scan_limited': scan_limited,
                    'max_lines': READ_FILE_MAX_LINES,
                    'max_chars': READ_FILE_MAX_CHARS}
        if name == 'create_file':
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('w') as stream:
                stream.write(arguments['content'])
                stream.flush()
                os.fsync(stream.fileno())
            return {'created': str(path), 'verified': path.read_text() == arguments['content']}
        if name == 'replace_text':
            if arguments['old'] == arguments['new']:
                raise ToolInputError('Staro in novo besedilo sta enaka. Sprememba ni bila izvedena; pripravi dejanski popravek.', 'noop_edit')
            if not path.is_file():
                raise ValueError('Datoteka ne obstaja.')
            old_text = path.read_text()
            if old_text.count(arguments['old']) != 1:
                raise ValueError('Staro besedilo mora biti prisotno natanko enkrat; ponovno preberi datoteko.')
            new_text = old_text.replace(arguments['old'], arguments['new'], 1)
            # Keep inode/mode and avoid replacing a symlink itself. Detect
            # concurrent changes before opening for update.
            with path.open('r+') as stream:
                if stream.read() != old_text:
                    raise ValueError('Datoteka se je vmes spremenila.')
                stream.seek(0)
                stream.write(new_text)
                stream.truncate()
                stream.flush()
                os.fsync(stream.fileno())
            diff = ''.join(difflib.unified_diff(old_text.splitlines(True), new_text.splitlines(True),
                                              fromfile=str(path), tofile=str(path)))
            return {'diff': diff, 'verified': path.read_text() == new_text, 'changed': True,
                    'verification_scope': 'Samo zapis in ponovno branje; vsebinska pravilnost ni preverjena.',
                    'truncated': False}
        raise ValueError('Neznano orodje.')
