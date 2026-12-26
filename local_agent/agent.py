from __future__ import annotations

import asyncio
import json
import time
import uuid

import httpx

from .session import call_key
from .plan_mode import INSTRUCTIONS as PLAN_INSTRUCTIONS
from .compaction import Compactor
from .diagnostics import AgentError, redact
from .settings import SessionSizeError
from .tools import definition

HEARTBEAT_SECONDS = 15
REPEATED_TOOL_CALL_LIMIT = 3
FINAL_ANSWER_NUDGE = ('Podaj končni odgovor uporabniku na prvotno nalogo na podlagi dosedanjih '
                      'rezultatov. Če podatkov ni dovolj, povej, kaj manjka. '
                      'V tem odgovoru ne zahtevaj orodij in ne izmišljaj si izidov.')
FINAL_ANSWER_NUDGE_SECONDS = 90
MUTATING = ('run_command', 'run_shell', 'create_file', 'replace_text',
            'omni_remember', 'token_cache_store')


def outcome(result):
    if result.get('status'):
        return result['status']
    if result.get('is_error') or result.get('verified') is False:
        return 'error'
    return 'ok'


def action_label(name):
    return {'run_command': 'Izvajam program', 'run_shell': 'Izvajam lupinsko skripto',
            'http_get': 'Preverjam HTTP API', 'read_file': 'Berem datoteko',
            'list_files': 'Pregledujem mapo', 'search_files': 'Iščem po datotekah',
            'replace_text': 'Zapisujem popravek', 'create_file': 'Ustvarjam datoteko',
            'skills': 'Nalagam veščino', 'git_diff': 'Preverjam Git stanje',
            'omni_recall': 'Iščem v pomnilniku projekta', 'omni_remember': 'Zapisujem odločitev projekta',
            'token_count': 'Ocenjujem število tokenov', 'token_cache_store': 'Shranjujem povzetek v predpomnilnik',
            'token_cache_get': 'Berem povzetek iz predpomnilnika'}.get(name, 'Izvajam orodje')


def result_label(name, result):
    status = outcome(result)
    if result.get('timed_out'):
        if name in ('run_command', 'run_shell'):
            return ('Čas za ukaz je potekel. Preglej delni izhod in morebitne posledice. '
                    'Ukaza ne ponavljaj samodejno. Za trajni nadzor izberi enkratni izpis.')
        return ('Orodje je doseglo časovno omejitev; rezultat je nepopoln. Zoži mapo ali iskalni izraz '
                'in nadaljuj šele po pregledu delnega izhoda.')
    if status == 'not_started':
        return 'Proces oziroma klic ni bil začet. Preveri ime programa, pot ali predhodno napako.'
    if status == 'unknown':
        return 'Rezultat posega ni znan. Pred nadaljevanjem preveri posledice; ne ponavljaj ga.'
    if status in ('error', 'invalid'):
        return 'Napaka: ' + redact(str(result.get('error') or result.get('hint') or
            f'izhodna koda {result.get("exit_code")}, HTTP {result.get("http_status")}. Preveri vrnjeno vsebino.'))
    if name in ('replace_text', 'create_file'):
        return 'Zapis je prebran nazaj. Vsebinsko pravilnost je treba preveriti s primernim testom.'
    if name in ('run_command', 'run_shell'):
        label = f'Program se je zaključil z izhodno kodo {result.get("exit_code")}. Izhod je treba vsebinsko preveriti.'
        return label + (' Izhod je bil skrajšan zaradi omejitve velikosti.' if result.get('truncated') else '')
    if name == 'read_file':
        label = f'Prebrane vrstice {result.get("start_line", 1)}–{result.get("end_line", "?")}/{result.get("total_lines", "?")}.'
        if result.get('scan_limited'):
            label += ' Vrstica ali preskok presega omejitev branja; uporabi search_files ali ožji ukazni izpis.'
        elif result.get('truncated'):
            label += ' Izhod je bil skrajšan; uporabi next_line ali manjši razpon.'
        elif result.get('has_more'):
            label += ' Datoteka ima še nadaljevanje.'
        return label
    if name == 'list_files' and result.get('truncated'):
        return 'Seznam mape je omejen na prvih 500 vnosov; po potrebi odpri ožjo podmapo.'
    if result.get('truncated'):
        return 'Izhod orodja je bil skrajšan zaradi omejitve velikosti. Zoži iskanje ali razdeli branje na manjše dele.'
    return 'Orodje je vrnilo podatke. Preveri jih in povej naslednji korak.'


class SessionRuntime:
    def __init__(self, config, backend, tools, session, emit=print, progress=None,
                 event_callback=None):
        self.config, self.backend, self.tools, self.session = config, backend, tools, session
        self.emit = emit
        self.progress = progress
        self.event_callback = event_callback
        self.last_budget = None
        self.compactor = Compactor(config, backend, session, emit)
        self.stage = 'idle'

    def event(self, event_name: str, **payload) -> None:
        if self.event_callback:
            if event_name.startswith('tool.') and getattr(self, 'turn_id', None):
                payload.setdefault('turn_id', self.turn_id)
            self.event_callback(event_name, payload)

    async def wait(self, operation, label):
        task = asyncio.create_task(operation)
        started = time.monotonic()
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=HEARTBEAT_SECONDS)
                if done:
                    return await task
                elapsed = round(time.monotonic() - started)
                self.emit(f'\n{label} — še poteka ({elapsed} s). Ctrl+C prekine.')
                self.event('operation.waiting', label=label, stage=self.stage,
                           elapsed_seconds=elapsed, turn_id=getattr(self, 'turn_id', None))
                self.session.event('waiting', turn=self.turn_id, stage=self.stage, elapsed_ms=elapsed * 1000)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def messages(self):
        prompt = self.config['system_prompt']
        if root := self.config.get('workspace_root'):
            prompt += (f'\n\nProjektno delo izvajaj znotraj {root}. Trenutna delovna mapa je '
                       f'{self.session.data["cwd"]}. Git uporabi samo nad repozitoriji v tem prostoru. '
                       'Lupinski ukazi so lokalni in brez dostopa do skupnih storitev.')
        if self.session.plan_mode:
            prompt += '\n\n' + PLAN_INSTRUCTIONS
        goal = self.session.active_goal
        if goal:
            prompt += ('\n\nTrajni cilj te seje, ki ga je nastavil uporabnik. Upoštevaj ga '
                       'pri delu in poročaj o napredku. Trenutna navodila uporabnika in '
                       'omejitve orodij še vedno veljajo. Dosežen cilj utemelji z rezultati; '
                       'ko je cilj preverjeno dosežen, pokliči goal_status z done in dokazom. '
                       'Če potrebuješ uporabnika ali obstaja konkretna ovira, uporabi blocked z razlogom. '
                       'goal_status spremeni samo stanje cilja, tudi v načinu načrtovanja. '
                       'Ob prekinjenem klicu najprej uporabi shranjene izide.\n' + goal['text'])
        return [{'role': 'system', 'content': prompt}, *self.session.active_messages()]

    def schemas(self):
        schemas = self.tools.schemas()
        if self.session.active_goal:
            schemas = [*schemas, definition(
                'goal_status', 'Zaključi ali blokiraj cilj te seje. Pokliči samostojno, po preverjanju.',
                {'status': {'type': 'string', 'enum': ['done', 'blocked']},
                 'reason': {'type': 'string', 'minLength': 1, 'maxLength': 2000}},
                ['status', 'reason'])]
        return schemas

    def _finish_goal(self, message, call):
        try:
            args = json.loads(call['function']['arguments'])
            status, reason = args['status'], args['reason'].strip()
            if set(args) != {'status', 'reason'} or status not in ('done', 'blocked') or not 1 <= len(reason) <= 2000:
                return None
        except (ValueError, KeyError, TypeError, AttributeError):
            return None
        goal = {**self.session.active_goal, status: True, 'reason': reason}
        final = ('Cilj je dosežen. ' if status == 'done' else 'Cilj je blokiran. ') + reason
        result = {'status': 'ok', 'goal_status': status, 'reason': reason}
        history = self.session.data['messages']
        self.session.save_goal(goal, messages=[
            *history, message, {'role': 'tool', 'tool_call_id': call['id'],
                                'content': json.dumps(result, ensure_ascii=False)},
            {'role': 'assistant', 'content': final},
        ])
        self.event('tool.completed', call_id=call['id'], name='goal_status',
                   arguments=call['function']['arguments'], result=result, status='ok')
        if self.progress:
            self.progress('text', final)
        else:
            self.emit(final)
        return final

    async def compact_now(self) -> dict:
        """Use the existing compactor on completed history, regardless of its auto threshold."""
        if self.session.data.get('pending'):
            raise ValueError('Strnjevanje med nedokončanim klicem orodja ni dovoljeno.')
        previous = self.session.data.get('compaction', {}).get('count', 0)
        self.stage = 'compaction'
        self.event('context.checking', model=self.session.data['model'], manual=True)
        try:
            budget = await self.compactor.prepare(self.messages(), self.schemas(), force=True)
            compact = self.session.data.get('compaction', {})
            changed = compact.get('count', 0) > previous
            if changed:
                self.event('session.compacted', summary=compact.get('summary', ''),
                           before_tokens=compact.get('before_tokens'),
                           after_tokens=compact.get('after_tokens'), count=compact.get('count'), manual=True)
            self.event('context.ready', model=self.session.data['model'], budget=budget,
                       compaction_enabled=self.config.get('compaction', {}).get('enabled', True),
                       trigger_percent=self.config.get('compaction', {}).get('model_percent', {}).get(
                           self.session.data['model'], self.config.get('compaction', {}).get('trigger_percent', 80)),
                       manual=True)
            return {'compacted': changed, 'budget': budget, 'compaction': compact}
        except BaseException as error:
            self.event('context.unknown', model=self.session.data['model'], manual=True,
                       error_type=type(error).__name__, error=str(error))
            raise
        finally:
            self.stage = 'idle'

    async def turn(self, text: str):
        self.turn_id = uuid.uuid4().hex
        started = time.monotonic()
        self.stage = 'input'
        self.session.event('turn_start', turn=self.turn_id, message_count=len(self.session.data['messages']),
                           mode='session')
        self.event('turn.started', turn_id=self.turn_id,
                   message_count=len(self.session.data['messages']), text=text)
        try:
            answer = await self._turn(text)
        except BaseException as error:
            status = 'cancelled' if isinstance(error, asyncio.CancelledError) else 'error'
            try:
                self.session.error(error, turn=self.turn_id, stage=self.stage,
                                   elapsed_ms=round((time.monotonic() - started) * 1000))
                self.session.event('turn_end', turn=self.turn_id, status=status)
                error.agent_logged = True
            except OSError:
                self.emit('Dnevnika napake ni mogoče zapisati; izvajanje je ustavljeno.')
            self.event('turn.cancelled' if status == 'cancelled' else 'turn.failed',
                       turn_id=self.turn_id, stage=self.stage, error_type=type(error).__name__,
                       error=str(error), error_code=getattr(error, 'error_code', None))
            raise
        else:
            self.session.event('turn_end', turn=self.turn_id, status='completed',
                               elapsed_ms=round((time.monotonic() - started) * 1000))
            self.event('turn.completed', turn_id=self.turn_id,
                       elapsed_ms=round((time.monotonic() - started) * 1000))
            return answer
        finally:
            self.stage = 'idle'

    async def execute_tool(self, name: str, arguments: dict, call_id: str, *, direct: bool = False) -> dict:
        """Run one already identified tool through the durable session journal."""
        call = {'type': 'function', 'id': call_id,
                'function': {'name': name, 'arguments': json.dumps(arguments, ensure_ascii=False)}}
        key = call_key(call)
        started = time.monotonic()
        self.event('tool.requested', call_id=call_id, name=name, arguments=arguments)
        try:
            self.tools.validate(name, arguments)
            self.session.data['pending'] = {'id': call_id, 'name': name}
            self.session.save()
            self.session.event('tool_start', turn=getattr(self, 'turn_id', None), tool=name, call_id=call_id)
            self.event('tool.started', call_id=call_id, name=name, arguments=arguments)
            self.emit(action_label(name) + ' …')

            def on_output(stream: str, text: str) -> None:
                self.event('tool.output', call_id=call_id, stream=stream, text=text)

            try:
                options = {'direct': True} if direct else {}
                result = await self.wait(self.tools.execute(name, arguments, on_output=on_output, **options),
                                         action_label(name))
            except asyncio.CancelledError:
                self.session.event('tool_end', turn=getattr(self, 'turn_id', None), tool=name,
                                   call_id=call_id, status='unknown',
                                   elapsed_ms=round((time.monotonic() - started) * 1000))
                self.event('tool.unknown', call_id=call_id, name=name)
                raise
            except (ValueError, UnicodeError) as error:
                result = {'status': 'error', 'error': str(error),
                          'error_type': type(error).__name__,
                          'error_code': getattr(error, 'error_code', 'tool_precondition_failed')}
            except OSError as error:
                result = {'status': 'unknown' if name in MUTATING else 'error',
                          'error': str(error), 'error_type': type(error).__name__,
                          'error_code': 'tool_io_error'}
            except Exception as error:
                result = {'status': 'unknown', 'error_type': type(error).__name__,
                          'error_code': 'tool_runtime_error',
                          'message': 'Najprej preveri stanje; posega ne ponavljaj samodejno.'}
            if name in MUTATING and (result.get('status') == 'unknown' or result.get('timed_out')
                                     or result.get('verified') is False):
                self.session.data.setdefault('uncertain_calls', []).append(key)
            result['runtime_feedback'] = result_label(name, result)
            status = outcome(result)
            self.session.event('tool_end', turn=getattr(self, 'turn_id', None), tool=name,
                               call_id=call_id, status=status, exit_code=result.get('exit_code'),
                               http_status=result.get('http_status'), started=result.get('started'),
                               truncated=result.get('truncated', False), error_type=result.get('error_type'),
                               error_code=result.get('error_code'),
                               elapsed_ms=round((time.monotonic() - started) * 1000))
            self.event('tool.completed', call_id=call_id, name=name, status=status, result=result,
                       feedback=result['runtime_feedback'],
                       elapsed_ms=round((time.monotonic() - started) * 1000))
            return result
        except SessionSizeError:
            raise
        except (ValueError, TypeError, KeyError) as error:
            result = {'status': 'invalid', 'started': False, 'error': str(error),
                      'error_type': type(error).__name__,
                      'error_code': getattr(error, 'error_code', 'invalid_arguments')}
            self.event('tool.rejected', call_id=call_id, name=name, result=result)
            return result

    async def execute_direct_shell(self, script: str) -> dict:
        """Journal and run a user-requested `$ ` command through ToolSet."""
        if self.session.data.get('pending'):
            raise ValueError('V seji je nedokončan klic; najprej jo nadaljuj in preveri stanje.')
        arguments = {'script': script}
        self.tools.validate('run_shell', arguments)
        call_id = 'gui-' + uuid.uuid4().hex
        self.turn_id = uuid.uuid4().hex
        call = {'type': 'function', 'id': call_id,
                'function': {'name': 'run_shell', 'arguments': json.dumps(arguments, ensure_ascii=False)}}
        key = call_key(call)
        if key in self.session.data.get('uncertain_calls', []):
            raise ValueError('Enak ukaz ima neznan prejšnji rezultat. Najprej preveri posledice; ne ponavljaj.')
        history = self.session.data['messages']
        history.append({'role': 'user', 'content': '$ ' + script})
        history.append({'role': 'assistant', 'content': None, 'tool_calls': [call]})
        self.session.save()
        self.session.event('tool_call', turn=self.turn_id, tool='run_shell', call_id=call_id, call_key=key)
        result = await self.execute_tool('run_shell', arguments, call_id, direct=True)
        history.append({'role': 'tool', 'tool_call_id': call_id,
                        'content': json.dumps(result, ensure_ascii=False)})
        self.session.data['pending'] = None
        self.session.save()
        return result

    async def _nudge_final_answer(self, alias, step):
        messages = self.messages()
        messages[0] = {**messages[0], 'content': messages[0]['content'] + '\n\n' + FINAL_ANSWER_NUDGE}
        self.event('model.nudge', turn_id=self.turn_id, model=alias, step=step)
        self.session.event('model_nudge_start', turn=self.turn_id, step=step)
        label = 'Model je končal brez odgovora. Prosim ga za zaključek'
        self.emit(label + ' …')
        try:
            async with asyncio.timeout(FINAL_ANSWER_NUDGE_SECONDS):
                budget = await self.backend.budget(alias, messages, [])
                message, finish, usage = await self.wait(self.backend.complete(
                    alias, messages, [], max_tokens=budget['output'], progress=self.progress,
                    retry_transport=False), label)
        except (httpx.HTTPError, OSError, ValueError) as error:
            reason = ('Čas je potekel.' if isinstance(error, TimeoutError)
                      else redact(str(error)) or type(error).__name__)
            raise AgentError(f'Dodatni poziv za zaključek ni uspel. {reason} '
                             'Rezultati orodij so shranjeni.', 'final_nudge_failed') from error
        self.session.event('model_nudge_end', turn=self.turn_id, step=step, finish_reason=finish,
                           output_tokens=usage.get('completion_tokens'))
        if message.get('tool_calls'):
            raise AgentError('Model je po dodatnem pozivu zahteval orodje. Klic ni bil izveden. '
                             'Prejšnji rezultati orodij so shranjeni.', 'final_nudge_failed')
        if not (message.get('content') or '').strip():
            raise AgentError('Model tudi po dodatnem pozivu ni vrnil odgovora. '
                             'Rezultati orodij so shranjeni.', 'empty_model_response')
        if finish != 'stop':
            raise AgentError('Model tudi po dodatnem pozivu ni dokončal odgovora. '
                             'Rezultati orodij so shranjeni.', 'final_nudge_failed')
        return message, finish, usage

    async def _turn(self, text: str):
        if self.session.data.get('pending'):
            raise AgentError('Seja ima nedokončan klic. Preveri njegov izid pred nadaljevanjem.',
                             'pending_tool_call')
        history = self.session.data['messages']
        candidate = {'role': 'user', 'content': text}
        history.append(candidate)
        try:
            self.session.save()
        except BaseException:
            history.pop()
            raise
        iteration = 0
        previous_call_key = None
        consecutive_calls = 0
        while True:
            iteration += 1
            self.stage = 'availability'
            alias = self.session.data['model']
            self.event('model.waiting', model=alias, phase='availability')
            await self.backend.ensure_available(alias)
            self.event('model.available', model=alias)
            schemas = self.schemas()
            self.emit(f'Čakam model {alias} … Ctrl+C prekine izvajanje.')
            self.stage = 'context'
            self.event('context.checking', model=alias)
            previous_compaction_count = self.session.data.get('compaction', {}).get('count', 0)
            try:
                self.last_budget = await self.wait(self.compactor.prepare(self.messages(), schemas), 'Preverjanje konteksta oziroma strnjevanje')
            except BaseException as error:
                self.event('context.unknown', model=alias, error_type=type(error).__name__,
                           error=str(error))
                raise
            updated_compaction = self.session.data.get('compaction', {})
            if updated_compaction.get('count', 0) > previous_compaction_count:
                self.event('session.compacted', summary=updated_compaction.get('summary', ''),
                           before_tokens=updated_compaction.get('before_tokens'),
                           after_tokens=updated_compaction.get('after_tokens'),
                           count=updated_compaction.get('count'))
            selected_policy = self.compactor.config.get('compaction', {})
            self.event('context.ready', model=alias, budget=self.last_budget,
                       compaction_enabled=selected_policy.get('enabled', True),
                       trigger_percent=selected_policy.get('model_percent', {}).get(
                           alias, selected_policy.get('trigger_percent', 80.0)))
            self.emit(f'Kontekst: {self.last_budget["input"]}/{self.last_budget["context"]}; '
                      f'odgovor do {self.last_budget["output"]} tokenov.')
            kwargs = {'progress': self.progress} if self.progress else {}
            self.stage = 'model'
            request_started = time.monotonic()
            self.session.event('model_start', turn=self.turn_id, step=iteration,
                               input_tokens=self.last_budget['input'], context=self.last_budget['context'])
            self.event('model.started', turn_id=self.turn_id, model=alias, step=iteration,
                       context=self.last_budget)
            message, finish, usage = await self.wait(self.backend.complete(alias, self.messages(), schemas, **kwargs), 'Odgovor modela')
            self.session.event('model_end', turn=self.turn_id, step=iteration, finish_reason=finish,
                               input_tokens=usage.get('prompt_tokens'), output_tokens=usage.get('completion_tokens'),
                               elapsed_ms=round((time.monotonic() - request_started) * 1000))
            self.event('model.completed', turn_id=self.turn_id, model=alias, step=iteration,
                       finish_reason=finish, usage=usage,
                       elapsed_ms=round((time.monotonic() - request_started) * 1000))
            if self.progress:
                self.emit('')
            calls = message.get('tool_calls', [])
            if not calls and not (message.get('content') or '').strip():
                if finish == 'length':
                    raise AgentError('Model je dosegel omejitev dolžine, preden je podal vidni odgovor. '
                                     'Rezultati orodij so shranjeni.', 'empty_model_response')
                if finish != 'stop':
                    raise AgentError('Model ni vrnil odgovora ali klica orodja. '
                                     'Prejšnji rezultati orodij so shranjeni; ni samodejne ponovitve.', 'empty_model_response')
                message, finish, usage = await self._nudge_final_answer(alias, iteration + 1)
            if message.get('content') and not self.progress:
                self.emit('\n' + message['content'])
            if finish == 'length' and calls:
                raise AgentError('Odgovor s klici je odrezan. Zadnji klic ni bil izveden.', 'truncated_tool_call')
            ids = [call.get('id') for call in calls]
            existing = {c['id'] for m in history for c in m.get('tool_calls', [])}
            if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids) or existing.intersection(ids):
                raise ValueError('Model je vrnil neveljavne ali ponovljene ID-je klicev. Nič ni izvedeno.')
            if (self.session.active_goal and len(calls) == 1 and calls[0].get('type') == 'function'
                    and calls[0].get('function', {}).get('name') == 'goal_status'):
                final = self._finish_goal(message, calls[0])
                if final is not None:
                    return final
            history.append(message)
            self.session.data['last_usage'] = usage
            self.session.save()
            if not calls:
                if finish == 'length':
                    self.emit('Odgovor je dosegel omejitev dolžine.')
                return message.get('content') or ''
            for index, call in enumerate(calls):
                self.stage = 'tool'
                function = call.get('function', {})
                name = function.get('name', '')
                key = call_key(call)
                consecutive_calls = consecutive_calls + 1 if key == previous_call_key else 1
                previous_call_key = key
                if consecutive_calls >= REPEATED_TOOL_CALL_LIMIT:
                    error = AgentError(f'Model je trikrat zapored zahteval isti klic ({name}). '
                                       'Generiranje je ustavljeno.', 'repeated_tool_call')
                    result = {'status': 'not_started', 'started': False, 'error': str(error),
                              'error_code': error.error_code,
                              'runtime_feedback': 'Zaznana je zanka. Pri naslednjem pozivu uporabi že '
                              'pridobljene rezultate in izberi drug pristop. Če ne moreš nadaljevati, '
                              'pojasni oviro uporabniku.'}
                    serialized = json.dumps(result, ensure_ascii=False)
                    # Keep tool-call/result pairs complete for the next turn.
                    history.append({'role': 'tool', 'tool_call_id': call['id'], 'content': serialized})
                    skipped_result = {'status': 'not_started', 'started': False, 'error_code': error.error_code,
                                      'error': 'Klic je preskočen, ker je varovalo ustavilo odgovor.'}
                    for skipped in calls[index + 1:]:
                        history.append({'role': 'tool', 'tool_call_id': skipped['id'],
                                        'content': json.dumps(skipped_result, ensure_ascii=False)})
                    self.session.save()
                    self.event('tool.rejected', call_id=call['id'], name=name,
                               arguments=function.get('arguments'), result=result)
                    for skipped in calls[index + 1:]:
                        skipped_function = skipped.get('function', {})
                        self.event('tool.rejected', call_id=skipped['id'], name=skipped_function.get('name', ''),
                                   arguments=skipped_function.get('arguments'), result=skipped_result)
                    raise error
                self.emit(f'Preverjam klic orodja {name} …')
                shown_arguments = redact(str(function.get('arguments', '')))
                self.emit(f'\n→ {name} {shown_arguments}')
                self.session.event('tool_call', turn=self.turn_id, tool=name, call_id=call['id'], call_key=key)
                try:
                    if call.get('type') != 'function':
                        raise ValueError('Nepodprt tip klica.')
                    arguments = json.loads(function.get('arguments', ''))
                    self.tools.validate(name, arguments)
                    if key in self.session.data.get('uncertain_calls', []):
                        raise AgentError('Ta poseg ima neznan predhodni rezultat in je blokiran. '
                                         'Preveri stanje z bralnimi orodji; ponovitev zahteva novo sejo po uporabnikovem pregledu.', 'uncertain_action_blocked')
                except (ValueError, TypeError, KeyError) as error:
                    result = {'status': 'invalid', 'error': str(error),
                              'started': False, 'error_type': type(error).__name__,
                              'error_code': getattr(error, 'error_code', 'invalid_arguments')}
                    self.event('tool.rejected', call_id=call['id'], name=name,
                               arguments=function.get('arguments'), result=result)
                else:
                    result = await self.execute_tool(name, arguments, call['id'])
                status = outcome(result)
                result['runtime_feedback'] = result_label(name, result)
                serialized = json.dumps(result, ensure_ascii=False)
                self.emit('← ' + redact(serialized))
                self.emit('Pregled: ' + result['runtime_feedback'])
                history.append({'role': 'tool', 'tool_call_id': call['id'], 'content': serialized})
                self.session.data['pending'] = None
                self.session.save()


# Compatibility for existing Python callers of the session runtime.
Agent = SessionRuntime
