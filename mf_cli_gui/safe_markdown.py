"""Strip resource-loading HTML from untrusted Markdown before Qt rendering."""

from __future__ import annotations

import re

_FENCED_BLOCKS = re.compile(r'(?ms)^(```[^\n]*\n.*?^```[ \t]*$|~~~[^\n]*\n.*?^~~~[ \t]*$)')
_IMAGE = re.compile(r'!\[([^\]]*)\](?:\([^)]*\)|\[[^]]*\])?')
_ACTIVE_HTML = re.compile(r'(?is)<(script|style|iframe|object|svg|math)\b[^>]*>.*?</\1\s*>')
_HTML_TAG = re.compile(r'(?s)<[^>]*>')


def safe_markdown(text: str) -> str:
    """Keep ordinary Markdown, but remove inline HTML and image fetching outside code."""
    parts = _FENCED_BLOCKS.split(text)
    for index in range(0, len(parts), 2):
        value = _ACTIVE_HTML.sub('', parts[index])
        value = _IMAGE.sub(lambda match: f'[slika: {match.group(1)}]' if match.group(1) else '[slika]', value)
        parts[index] = _HTML_TAG.sub('', value)
    return ''.join(parts)

