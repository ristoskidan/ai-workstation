"""Expose the local SearXNG service and Lynx through Workstation's MCP client."""

import asyncio
from contextlib import suppress
from typing import Annotated
from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import Field

SEARXNG_SEARCH = 'http://127.0.0.1:8888/search'
LYNX = '/usr/bin/lynx'
PAGE_BYTE_LIMIT = 128 * 1024
mcp = FastMCP('Lokalni splet')


def is_web_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return (parts.scheme in {'http', 'https'} and bool(parts.hostname)
                and parts.username is None and parts.password is None)
    except ValueError:
        return False


@mcp.tool()
async def search(
    query: Annotated[str, Field(min_length=1, max_length=500)],
    max_results: Annotated[int, Field(ge=1, le=20)] = 8,
    region: Annotated[str, Field(max_length=16)] = '',
) -> str:
    """Search the web via local SearXNG and return titles, links and excerpts."""
    if not query.strip():
        raise ToolError('Iskalni izraz je prazen.')
    params = {'q': query.strip(), 'format': 'json'}
    if region and region.lower() != 'wt-wt':
        params['language'] = region
    try:
        async with httpx.AsyncClient(timeout=12, trust_env=False) as client:
            response = await client.get(SEARXNG_SEARCH, params=params)
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise ToolError(f'Lokalni SearXNG ni vrnil veljavnega odgovora ({type(error).__name__}).') from error

    results = []
    for item in payload['results']:
        url = item.get('url', '')
        if not is_web_url(url):
            continue
        title = ' '.join(item.get('title', '').split())[:250]
        snippet = ' '.join(item.get('content', '').split())[:450]
        results.append(f'{len(results) + 1}. {title}\n{url}\n{snippet}'.rstrip())
        if len(results) == max_results:
            break
    if results:
        return '\n\n'.join(results)
    if failures := payload.get('unresponsive_engines'):
        engines = ', '.join(name for name, _ in failures)
        raise ToolError(f'SearXNG je ostal brez zadetkov. Neodzivni viri: {engines}.')
    return 'SearXNG ni našel zadetkov z veljavno spletno povezavo.'


@mcp.tool()
async def fetch_content(
    url: Annotated[str, Field(max_length=4096)],
    start_index: Annotated[int, Field(ge=0)] = 0,
    max_length: Annotated[int, Field(ge=1, le=24000)] = 8000,
) -> str:
    """Read the text of a known HTTP or HTTPS page using Lynx."""
    if not is_web_url(url):
        raise ToolError('Za branje podaj veljaven URL HTTP ali HTTPS brez prijavnih podatkov.')
    try:
        process = await asyncio.create_subprocess_exec(
            LYNX, '-dump', '-nolist', '-nopause', '-display_charset=utf-8',
            '-read_timeout=12', '-restrictions=all',
            url.strip(), stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as error:
        raise ToolError('Lynxa ni bilo mogoče zagnati.') from error
    try:
        async with asyncio.timeout(16):
            try:
                raw = await process.stdout.readexactly(PAGE_BYTE_LIMIT)
            except asyncio.IncompleteReadError as error:
                raw = error.partial
                if await process.wait() != 0:
                    raise ToolError('Lynx strani ni mogel prebrati.')
    except TimeoutError as error:
        raise ToolError('Lynx strani ni prebral v 16 sekundah.') from error
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.communicate()

    page = raw.decode('utf-8', errors='replace').strip()
    end = min(start_index + max_length, len(page))
    if start_index >= end:
        return 'V zahtevanem delu strani ni besedila.'
    suffix = f'\n\nNadaljevanje: start_index={end}.' if end < len(page) else ''
    if len(raw) == PAGE_BYTE_LIMIT:
        suffix += '\nLynx je dosegel mejo 128 KiB izpisa.'
    return page[start_index:end] + suffix


if __name__ == '__main__':
    mcp.run(transport='stdio')
