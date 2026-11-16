import asyncio
import json
import os
import sys

import pytest

pytest.importorskip('mcp')
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def test_mcp_stdio_uses_the_same_runtime_permissions_and_evidence(tmp_path):
    (tmp_path / 'sample.txt').write_text('portable harness\n')

    async def scenario():
        params = StdioServerParameters(command=sys.executable,
            args=['-m', 'harness', '--workspace', str(tmp_path), 'mcp'], env=dict(os.environ))
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                initialized = await session.initialize()
                assert initialized.serverInfo.name == 'Data Explorer'
                listed = await session.list_tools()
                names = {tool.name for tool in listed.tools}
                assert {'harness_capabilities', 'repository_read', 'data_search'} <= names
                assert 'harness_execute' not in names
                assert not {'data_connectors', 'data_refresh', 'data_ingest'} & names
                result = await session.call_tool('repository_read', {'path': 'sample.txt'})
                payload = result.structuredContent or json.loads(result.content[0].text)
                assert payload['ok'] and payload['evidence_ids']
                denied = await session.call_tool('harness_execute', {'name': 'data.annotate',
                    'arguments': {'resource': 'data://example/main/table', 'text': 'test', 'provenance': 'test'},
                    'idempotency_key': 'test'})
                payload = denied.structuredContent or json.loads(denied.content[0].text)
                assert not payload['ok']
                assert payload['error']['code'] == 'permission_denied'
    asyncio.run(scenario())
