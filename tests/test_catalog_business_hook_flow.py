"""Real MCP discovery, exported hooks and a local business source compose correctly."""
import asyncio
import json
import sqlite3

import pytest

pytest.importorskip('mcp')
from mcp.shared.memory import create_connected_server_and_client_session

from harness.app import create_app
from harness.clients.hooks import handle_event
from harness.config import Config
from harness.data.orchestration import initialize_catalog
from harness.transports.mcp import make_server


@pytest.mark.parametrize('client_name', ['codex', 'claude'])
@pytest.mark.parametrize('discovery_mode', ['selected_contracts', 'index_pages', 'complete_index'])
def test_actual_catalogue_hook_and_business_reads_without_mocked_contracts(
        tmp_path, client_name, discovery_mode):
    source = tmp_path / 'business.sqlite3'
    with sqlite3.connect(source) as database:
        database.execute('CREATE TABLE buyers(buyer_id INTEGER, buyer_name TEXT)')
        database.execute("INSERT INTO buyers VALUES (42, 'Buyer example')")
    runtime = create_app(Config(tmp_path, tmp_path / 'state',
        authorization={'mode': 'trusted'},
        grants=('read', 'data.write', 'legacy'), compatibility=True,
        sources={'business': {'driver': 'sqlite', 'location': str(source)}}))
    initialize_catalog(runtime)
    runtime.grants = frozenset({'read', 'legacy'})
    server = make_server(runtime)

    def hook(event, name, arguments, **extra):
        return handle_event(tmp_path, client_name, event, {
            'session_id': 'business-flow', 'tool_name': 'mcp__harness__' + name,
            'tool_input': arguments, **extra})

    async def scenario():
        async with create_connected_server_and_client_session(server) as session:
            async def call(name, arguments):
                decision = hook('PreToolUse', name, arguments)
                assert decision.get('hookSpecificOutput', {}).get('permissionDecision') != 'deny', decision
                receipt = await session.call_tool(name, arguments)
                # Real native MCP envelope, including both text and structured representations.
                wire = receipt.model_dump(mode='json')
                value = receipt.structuredContent or json.loads(receipt.content[0].text)
                hook('PostToolUse', name, arguments, tool_response=wire)
                assert value['ok'], value.get('error')
                return value

            if discovery_mode == 'selected_contracts':
                # The precise real incident: contracts first, without downloading the full index.
                catalogue = await call('harness_capabilities', {
                    'names': ['search_columns', 'execute_sql'], 'details': True})
                if catalogue.get('delivery', {}).get('complete') is False:
                    offset = 0
                    while offset is not None:
                        page = await call('harness_read_result', {
                            'result_id': catalogue['call_id'], 'path': '/data/items',
                            'view_sha256': catalogue['delivery']['view_sha256'],
                            'offset': offset, 'limit': 8,
                            'fields': ['name', 'mcp_tool_name', 'permission',
                                       'read_only', 'runtime_context_field']})
                        assert not page['data'].get('content_deferred')
                        offset = page['data']['next_offset']
            elif discovery_mode == 'index_pages':
                offset = 0
                version = None
                while offset is not None:
                    arguments = {'offset': offset, 'limit': 8}
                    if version is not None:
                        arguments['version'] = version
                    value = await call('harness_capabilities', arguments)
                    version = value['data']['catalog_version']
                    offset = value['data']['next_offset']
            else:
                await call('harness_capabilities', {})
            found = await call('search_columns', {'query': 'buyer', 'db': 'business'})
            assert 'buyer_id' in found['data']['text']
            measured = await call('execute_sql', {
                'db': 'business', 'sql': 'SELECT buyer_id FROM buyers'})
            assert measured['data']['blocks'][0]['rows'] == [[42]]
            assert measured['evidence_ids'] and measured['run_id']
            # Server source permissions remain authoritative after a client admits a contract.
            runtime.grants = frozenset({'runtime.inspect'})
            denied = await session.call_tool('execute_sql', {
                'db': 'business', 'sql': 'SELECT buyer_name FROM buyers'})
            refused = denied.structuredContent or json.loads(denied.content[0].text)
            assert not refused['ok'] and refused['error']['code'] == 'permission_denied'
    try:
        asyncio.run(scenario())
    finally:
        runtime.store.close()
