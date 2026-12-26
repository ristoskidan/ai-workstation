from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
import re
import os

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class WebTools:
    """Independent MCP connection; no client-application config is read."""
    def __init__(self, config: dict):
        self.config = config
        self.stack = AsyncExitStack()
        self.schemas = []
        self.mapping = {}

    async def start(self):
        parameters = StdioServerParameters(command=self.config['command'], args=self.config['args'])
        # Tool results are shown by the runner. Third-party HTTP/debug logs
        # would otherwise flood the user's terminal with duplicate output.
        errors = open(os.devnull, 'w')
        self.stack.callback(errors.close)
        reader, writer = await self.stack.enter_async_context(stdio_client(parameters, errlog=errors))
        self.session = await self.stack.enter_async_context(ClientSession(reader, writer, read_timeout_seconds=None))
        await self.session.initialize()
        tools = await self.session.list_tools()
        for tool in tools.tools:
            name = 'web_' + re.sub('[^a-zA-Z0-9_-]', '_', tool.name)
            if name in self.mapping:
                raise ValueError('Podvojeno ime spletnega orodja.')
            self.mapping[name] = tool.name
            self.schemas.append({'type': 'function', 'function': {
                'name': name, 'description': tool.description or tool.name,
                'parameters': tool.inputSchema}})
        if not self.schemas:
            raise ValueError('Spletni MCP ne ponuja orodij.')
        return self

    async def call(self, name: str, arguments: dict) -> dict:
        result = await self.session.call_tool(self.mapping[name], arguments)
        content = [block.model_dump(mode='json') for block in result.content if block.type == 'text']
        # Some MCP servers return transport/page errors as plain text while
        # leaving isError=false. Promote their explicit `Error:` response so
        # the agent loop and event log do not report a failed fetch as success.
        error_text = next((block.get('text', '').strip() for block in content
                           if block.get('text', '').lstrip().startswith('Error:')), None)
        is_error = bool(result.isError) or error_text is not None
        response = {'is_error': is_error, 'content': content, 'truncated': False}
        if is_error:
            response.update({'status': 'error', 'error_code': 'mcp_tool_error'})
            if error_text:
                response['error'] = error_text
        return response

    async def close(self):
        await self.stack.aclose()
