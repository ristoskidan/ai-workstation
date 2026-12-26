"""Small skill activity rows derived from the session's existing tool journal."""
import json

MAX_SKILL_CALLS = 100


def skill_target(arguments):
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            arguments = None
    if not isinstance(arguments, dict):
        arguments = {}
    name = arguments.get('name')
    path = arguments.get('path', 'SKILL.md')
    return {
        'name': name[:100] if isinstance(name, str) and name else '(brez imena)',
        'path': path[:300] if isinstance(path, str) else '',
    }


def saved_skill_calls(messages):
    calls = {}
    for message in reversed(messages):
        for call in reversed(message.get('tool_calls') or []):
            function = call.get('function', {})
            if function.get('name') == 'skills' and isinstance(call.get('id'), str):
                calls[call['id']] = dict(skill_target(function.get('arguments')),
                                         id=call['id'], status='unknown')
                if len(calls) == MAX_SKILL_CALLS:
                    break
        if len(calls) == MAX_SKILL_CALLS:
            break
    if calls:
        for message in messages:
            if message.get('role') != 'tool' or message.get('tool_call_id') not in calls:
                continue
            row = calls[message['tool_call_id']]
            try:
                result = json.loads(message.get('content') or '{}')
            except (ValueError, TypeError):
                continue
            if isinstance(result, dict):
                row['status'] = result.get('status') or (
                    'ok' if isinstance(result.get('content'), str) and isinstance(result.get('path'), str)
                    else 'unknown')
    return list(calls.values())
