from __future__ import annotations

import hashlib
import json
import asyncio
from pathlib import Path

import httpx

from .settings import atomic_json, profile
from .diagnostics import ApiError


class Backend:
    def __init__(self, config: dict):
        self.config = config
        self.client = httpx.AsyncClient(base_url=config['base_url'].rstrip('/'),
                                        timeout=None)

    async def close(self):
        await self.client.aclose()

    async def request(self, method: str, path: str, *, retry_transport: bool = False, **kwargs):
        while True:
            try:
                response = await self.client.request(method, path, **kwargs)
                break
            except httpx.TransportError:
                if not retry_transport:
                    raise
                await asyncio.sleep(1)
        if response.status_code >= 400:
            # Do not print request bodies or provider error echoes.
            raise ApiError(f'API {path}: HTTP {response.status_code}.', response.status_code)
        return response.json()

    async def models(self, *, wait_for_router: bool = False) -> list[dict]:
        return (await self.request('GET', '/models', timeout=5,
                                   retry_transport=wait_for_router))['data']

    async def slots(self, alias: str) -> list[dict]:
        slots = await self.request('GET', '/slots', params={'model': alias}, timeout=5)
        if not isinstance(slots, list) or not slots or not all(isinstance(slot, dict) for slot in slots):
            raise ValueError('Router je vrnil neveljaven seznam izvajalnih mest.')
        return slots

    async def ensure_available(self, alias: str) -> None:
        while True:
            try:
                models = await self.models(wait_for_router=True)
                target = next((item for item in models if item.get('id') == alias), None)
                if target is None:
                    raise ValueError('Model ni na seznamu routerja.')
                state = target.get('status', {}).get('value', 'loaded')
                if state in ('loading', 'unloading'):
                    await asyncio.sleep(1)
                    continue
                if state == 'loaded':
                    try:
                        slots = await self.slots(alias)
                    except ApiError as error:
                        if error.http_status >= 500:
                            await asyncio.sleep(1)
                            continue
                        raise
                    if all(s.get('is_processing', True) for s in slots):
                        await asyncio.sleep(1)
                        continue
                return
            except httpx.TransportError:
                await asyncio.sleep(1)

    def _get_sync_limits(self, alias: str) -> dict | None:
        return profile(Path(self.config['profiles']).expanduser(), alias)

    async def get_limits(self, alias: str) -> dict:
        sync_limits = self._get_sync_limits(alias)
        if sync_limits is not None:
            return sync_limits
        
        try:
            response = await self._retry_response('GET', '/props', params={'model': alias})
            if response.status_code != 200:
                raise ApiError(f'API {alias} props: HTTP {response.status_code}.', response.status_code)
            actual = response.json().get('default_generation_settings', {}).get('n_ctx')
            if not isinstance(actual, int) or actual <= 0:
                raise ValueError('API ne sporoča dejanskega n_ctx.')
            return {
                'context': actual,
                'output': 4096,
                'temperature': 0.8,
                'thinking': False
            }
        except Exception as error:
            raise ValueError(f'Ni mogoče pridobiti profil modela iz serverja: {error}') from error

    @staticmethod
    def _chat_payload(alias: str, messages: list, tools: list, thinking=False) -> dict:
        payload = {'model': alias, 'messages': messages, 'tools': tools,
                   'tool_choice': 'auto' if tools else 'none'}
        if thinking is not None:
            payload['chat_template_kwargs'] = {'enable_thinking': thinking}
        return payload

    async def budget(self, alias: str, messages: list, tools: list, *, enforce=True, output_tokens=None) -> dict:
        limits = await self.get_limits(alias)
        if output_tokens is not None:
            limits['output'] = output_tokens
        counting_messages = list(messages)
        if not counting_messages or counting_messages[-1]['role'] not in ('user', 'tool'):
            # /context also works before the first turn and after a completed
            # answer. Templates require a user/tool ending for generation.
            counting_messages.append({'role': 'user', 'content': ''})
        payload = self._chat_payload(alias, counting_messages, tools, limits.get("thinking", False))
        # Count the actual templated request, including tool schemas. If this
        # server lacks input_tokens, apply-template + tokenize is equivalent.
        counter_source = 'chat_completions_input_tokens'
        try:
            response = await self.client.post('/v1/chat/completions/input_tokens', json=payload)
        except httpx.TransportError as error:
            # If the router drops this read-only request while waking a model,
            # use llama.cpp's template + tokenizer endpoints after checking state.
            try:
                rows = await self.models()
            except Exception:
                raise ValueError('Router je prekinil štetje tokenov; povezava in kontekst nista potrjena.') from error
            state = next((item.get('status', {}).get('value') for item in rows
                          if item.get('id') == alias), 'unknown')
            if state != 'loaded':
                raise ValueError(f'Router je prekinil štetje tokenov; model je v stanju {state}. '
                                 'Kontekst ni potrjen in zahteva modelu ni bila poslana.') from error
            counter_source = 'apply_template_tokenize_fallback'
            tokens = await self._template_token_count(alias, payload)
        else:
            if response.status_code == 200:
                count = response.json()
                tokens = count.get('input_tokens', count.get('tokens'))
                if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
                    raise ValueError('Nepričakovan odgovor števca tokenov.')
            elif response.status_code in (404, 405):
                counter_source = 'apply_template_tokenize_fallback'
                tokens = await self._template_token_count(alias, payload)
            else:
                raise ApiError(f'Štetje tokenov: HTTP {response.status_code}.', response.status_code)
        # A loaded server may fit below its configured maximum. Its actual
        # per-slot limit is authoritative; GET does not load another model.
        response = await self._retry_response('GET', '/props', params={'model': alias})
        if response.status_code != 200:
            raise ValueError('Dejanskega konteksta modela ni mogoče preveriti.')
        actual = response.json().get('default_generation_settings', {}).get('n_ctx')
        if not isinstance(actual, int) or actual <= 0:
            raise ValueError('API ne sporoča dejanskega n_ctx.')
        try:
            reported = [slot.get('n_ctx') for slot in await self.slots(alias)]
        except (ApiError, httpx.TransportError, ValueError):
            reported = []
        if reported and all(type(n) is int and n > 0 for n in reported):
            actual = min(actual, *reported)
        context = min(limits['context'], actual)
        margin = max(512, context // 50)
        result = {**limits, 'context': context, 'input': tokens, 'margin': margin,
                  'token_count_method': counter_source,
                  'remaining': context - tokens - limits['output'] - margin}
        if enforce and result['remaining'] < 0:
            raise ValueError(f'Premalo konteksta: vhod {tokens}, odgovor {limits["output"]}, '
                             f'rezerva {margin}, kontekst {context}. Začni /new; zgodovina je shranjena.')
        return result

    async def _template_token_count(self, alias: str, payload: dict) -> int:
        formatted = await self.request('POST', '/apply-template', json=payload, retry_transport=True)
        prompt = formatted.get('prompt')
        if not isinstance(prompt, str):
            raise ValueError('llama.cpp ni vrnil oblikovanega poziva za štetje tokenov.')
        count = await self.request('POST', '/tokenize', json={
            'model': alias, 'content': prompt, 'add_special': False}, retry_transport=True)
        tokens = count.get('tokens')
        if not isinstance(tokens, list):
            raise ValueError('llama.cpp ni vrnil seznama tokenov.')
        return len(tokens)

    async def _retry_response(self, method: str, path: str, **kwargs):
        while True:
            try:
                return await self.client.request(method, path, **kwargs)
            except httpx.TransportError:
                await asyncio.sleep(1)

    async def complete(self, alias: str, messages: list, tools: list, max_tokens: int | None = None,
                       progress=None, thinking=None, *, retry_transport=True):
        limits = await self.get_limits(alias)
        if thinking is None:
            thinking = limits.get("thinking", False)
        payload = {
            **self._chat_payload(alias, messages, tools, thinking),
            'max_tokens': max_tokens or limits['output'], 'temperature': limits['temperature'],
            'stream': progress is not None,
        }
        if progress is not None:
            payload['stream_options'] = {'include_usage': True}
            while True:
                content, calls, usage, finish = '', {}, {}, None
                chunks = 0
                try:
                    async with self.client.stream('POST', '/v1/chat/completions', json=payload) as response:
                        if response.status_code != 200:
                            raise ApiError(f'API generiranja: HTTP {response.status_code}.', response.status_code)
                        async for line in response.aiter_lines():
                            if not line.startswith('data: '):
                                continue
                            raw = line[6:]
                            if raw == '[DONE]':
                                break
                            event = json.loads(raw)
                            if event.get('usage'):
                                usage = event['usage']
                            for choice in event.get('choices', []):
                                delta = choice.get('delta', {})
                                chunks += 1
                                if delta.get('content'):
                                    content += delta['content']
                                    progress('text', delta['content'])
                                elif chunks % 100 == 0:
                                    progress('progress', chunks)
                                for call in delta.get('tool_calls', []):
                                    if not isinstance(call.get('index'), int) or call['index'] < 0:
                                        raise ValueError('Neveljaven indeks pretočenega klica orodja.')
                                    item = calls.setdefault(call['index'], {'type': 'function', 'id': '',
                                                            'function': {'name': '', 'arguments': ''}})
                                    if call.get('id'):
                                        item['id'] = call['id']
                                    function = call.get('function', {})
                                    item['function']['name'] += function.get('name') or ''
                                    item['function']['arguments'] += function.get('arguments') or ''
                                if choice.get('finish_reason'):
                                    finish = choice['finish_reason']
                    if finish is None:
                        raise httpx.RemoteProtocolError('Pretočni odgovor nima zaključka.')
                    if finish not in ('stop', 'tool_calls', 'length'):
                        raise ValueError('Model ni normalno zaključil odgovora. Klici niso izvedeni.')
                    break
                except httpx.TransportError:
                    if not retry_transport:
                        raise
                    progress('reset', '')
                    progress('retry', 'Povezava do modela je bila prekinjena; nadaljujem čakanje in ponovim samo zahtevo modela.')
                    await asyncio.sleep(1)
            message = {'role': 'assistant', 'content': content or None}
            if calls:
                message['tool_calls'] = [calls[key] for key in sorted(calls)]
            return message, finish, usage
        response = await self.request('POST', '/v1/chat/completions', json=payload, retry_transport=retry_transport)
        choice = response['choices'][0]
        message = choice['message']
        result = {'role': 'assistant', 'content': message.get('content')}
        if message.get('tool_calls'):
            result['tool_calls'] = message['tool_calls']
        return result, choice.get('finish_reason'), response.get('usage', {})

    async def check_tools(self, alias: str) -> dict:
        await self.ensure_available(alias)
        schema = {'type': 'function', 'function': {'name': 'probe',
                  'description': 'Return the supplied integer.',
                  'parameters': {'type': 'object', 'properties': {'value': {'type': 'integer'}},
                                 'required': ['value'], 'additionalProperties': False}}}
        messages = [{'role': 'system', 'content': 'Use the provided tool when requested.'},
                    {'role': 'user', 'content': 'Call probe with value 7. Do not answer with text.'}]
        await self.budget(alias, messages, [schema])
        # The desktop agent streams every user-facing generation. Probe that
        # exact response path so a model that only emits structured calls in
        # non-streaming mode cannot pass preflight and then print tool JSON as
        # ordinary answer text in the GUI.
        message, finish, usage = await self.complete(
            alias, messages, [schema], 256, progress=lambda *_: None)
        calls = message.get('tool_calls', [])
        ok = (len(calls) == 1 and calls[0].get('type') == 'function'
              and calls[0].get('function', {}).get('name') == 'probe')
        if ok:
            try:
                ok = json.loads(calls[0]['function']['arguments']) == {'value': 7}
            except (ValueError, KeyError, TypeError):
                ok = False
        result = {'model': alias, 'passed': ok, 'finish_reason': finish,
                  'profile': await self.get_limits(alias)}
        state = Path(self.config['state_dir']).expanduser()
        fingerprint = hashlib.sha256(alias.encode()).hexdigest()[:16]
        atomic_json(state / 'checks' / (fingerprint + '.json'), result)
        return result
