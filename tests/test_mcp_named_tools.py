"""Named MCP contracts exercise the protocol and the authoritative runtime."""
import asyncio
from copy import deepcopy
import json
import threading

import pytest

pytest.importorskip('mcp')
from starlette.testclient import TestClient

from harness.app import create_app
from harness.config import Config
from harness.core import Capability, Registry, Runtime
from harness.transports.mcp import make_server
from harness.transports.schema_compaction import model_input_schema
from harness.transports.tool_names import (PUBLIC_EXCLUDED, PUBLIC_REPLACEMENTS, named_input_schema,
                                           public_capabilities, split_arguments, tool_name)
from mcp_protocol import initialize, rpc_result
from schema_contract_helpers import expand_schema

TOKEN = 'named-tools-local-test-bearer-token-123456789'
HEADERS = {'Accept': 'application/json, text/event-stream', 'Authorization': 'Bearer ' + TOKEN}


def request(client, method, params=None):
    initialize(client, HEADERS)
    response = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1,
                                       'method': method, 'params': params or {}}, headers=HEADERS)
    assert response.status_code == 200, response.text
    return rpc_result(response)


def call(client, name, arguments):
    return request(client, 'tools/call', {'name': name, 'arguments': arguments})


def decoded(result):
    value = result.get('structuredContent') or json.loads(result['content'][0]['text'])
    if isinstance(value, dict) and type(value.get('ok')) is bool:
        assert result.get('isError') is not value['ok']
    return value


def server_client(runtime):
    # These tests inspect complete contracts; token-budget delivery has its own
    # tests and must not hide catalogue rows behind a progressive result here.
    if not callable(getattr(runtime, 'model_delivery', None)):
        runtime.model_delivery = lambda name, arguments, result: result
    server = make_server(runtime, transport='streamable-http', token=TOKEN)
    return TestClient(server.streamable_http_app(), base_url='http://127.0.0.1:8000')


def test_all_historical_tool_constraints_and_on_demand_complete_contracts_are_preserved(tmp_path):
    runtime = create_app(Config.load(workspace=tmp_path), legacy=True)
    original = deepcopy(runtime.registry.describe())
    exposed = {item['name'] for item in public_capabilities(original)}
    with server_client(runtime) as client:
        tools = {tool['name']: tool for tool in request(client, 'tools/list')['tools']}
        # Declarations defer descriptive annotations to named discovery. Every
        # argument constraint remains identical, and complete original schemas
        # must still be available through the real MCP, not just the registry.
        names = sorted(tool_name(name) for name in exposed)
        detailed = {}
        for offset in range(0, len(names), 8):
            result = decoded(call(client, 'harness_capabilities', {
                'names': names[offset:offset + 8], 'details': True}))
            assert result['ok'], result
            assert result['data']['next_offset'] is None
            detailed.update({item['mcp_tool_name']: item for item in result['data']['items']})
        for capability in original:
            if capability['name'] not in exposed:
                assert tool_name(capability['name']) not in tools
                continue
            name = tool_name(capability['name'])
            tool = tools[name]
            schema = expand_schema(tool['inputSchema'])
            business = capability['input_schema']
            complete = expand_schema(detailed[name]['input_schema'])
            for argument, specification in business.get('properties', {}).items():
                assert schema['properties'][argument] == model_input_schema(specification)
                assert complete['properties'][argument] == specification
            assert schema.get('required') == business.get('required')
            assert tool['_meta']['harness/capability'] == capability['name']
            assert tool['annotations']['readOnlyHint'] == capability['read_only']
            if capability['name'].startswith('legacy.'):
                assert name == capability['name'][7:]
        assert sum(item['name'].startswith('legacy.') for item in original) == 72
        assert {'search_columns', 'doc_search', 'validate_join', 'profile_table', 'execute_sql'} <= tools.keys()
        assert {'repository_read', 'evidence_assess', 'catalog_status'} <= tools.keys()
        assert len(tools) == 79
        assert not any(name.startswith('data_') for name in tools)
        assert 'refresh_catalog' not in tools and 'etl_refresh_snapshot' in tools
    assert [item for item in runtime.registry.describe() if not item['name'].startswith('harness.')] == original


def test_direct_named_call_validates_without_coercion_and_has_durable_evidence():
    registry = Registry()
    seen = []
    registry.register(Capability('legacy.search_columns', 'Find columns',
        lambda args, context: seen.append(args) or {'found': args['query']},
        input_schema={'type': 'object', 'properties': {'query': {'type': 'string'},
                                                     'limit': {'type': 'integer', 'default': 10}},
                      'required': ['query'], 'additionalProperties': False}))
    runtime = Runtime(registry)
    with server_client(runtime) as client:
        result = decoded(call(client, 'search_columns', {'query': 'supplier', 'limit': 3}))
        assert result['ok'] and result['run_id'] and result['evidence_ids']
        assert seen == [{'query': 'supplier', 'limit': 3}]
        refused = decoded(call(client, 'search_columns', {'query': 'supplier', 'limit': '3'}))
        assert not refused['ok'] and refused['error']['code'] == 'invalid_arguments'
        unknown = decoded(call(client, 'search_columns', {'query': 'supplier', 'other': 1}))
        assert not unknown['ok'] and unknown['error']['code'] == 'invalid_arguments'
        assert len(seen) == 1


def test_direct_mutation_requires_permission_and_stable_key_and_replays_once():
    registry, seen = Registry(), []
    registry.register(Capability('legacy.doc_add', 'Add knowledge',
        lambda args, context: seen.append(args) or {'saved': True},
        input_schema={'type': 'object', 'properties': {'text': {'type': 'string'}},
                      'required': ['text'], 'additionalProperties': False},
        permission='knowledge.write', read_only=False))
    blocked = Runtime(registry)
    with server_client(blocked) as client:
        result = decoded(call(client, 'doc_add', {'text': 'A note', 'runtime_context': {'idempotency_key': 'note-1'}}))
        assert not result['ok'] and result['error']['code'] == 'permission_denied'
    allowed = Runtime(registry, grants=('read', 'knowledge.write'))
    with server_client(allowed) as client:
        missing = decoded(call(client, 'doc_add', {'text': 'A note'}))
        assert not missing['ok'] and missing['error']['code'] == 'idempotency_required'
        arguments = {'text': 'A note', 'runtime_context': {'idempotency_key': 'note-1'}}
        first = decoded(call(client, 'doc_add', arguments))
        arguments['runtime_context']['run_id'] = first['run_id']
        replay = decoded(call(client, 'doc_add', arguments))
        assert first['ok'] and replay['ok'] and replay['replayed']
        assert replay['evidence_ids'] == first['evidence_ids']
        assert seen == [{'text': 'A note'}]


def test_business_run_id_is_distinct_from_the_execution_run(tmp_path):
    runtime = create_app(Config.load(workspace=tmp_path))
    target, audit = runtime.create_run(), runtime.create_run()
    runtime.complete(target)
    with server_client(runtime) as client:
        result = decoded(call(client, 'evidence_assess', {
            'run_id': target, 'runtime_context': {'run_id': audit}}))
        assert result['ok'] and result['run_id'] == audit
        assert result['data']['run_id'] == target and result['data']['audit_run_id'] == audit


@pytest.mark.parametrize('metadata', [None, [], {'run_id': 123}, {'idempotency_key': ''},
                                      {'unexpected': 'secret-value'}])
def test_invalid_transport_metadata_never_executes_or_echoes_values(metadata):
    registry, seen = Registry(), []
    registry.register(Capability('sample.read', 'Read', lambda args, context: seen.append(args)))
    runtime = Runtime(registry)
    with server_client(runtime) as client:
        result = call(client, 'sample_read', {'runtime_context': metadata})
        assert result['isError'] is True and not seen
        assert 'secret-value' not in json.dumps(result)
        assert runtime.store._connection.execute('SELECT count(*) FROM runs').fetchone()[0] == 0


def test_connector_administration_is_hidden_and_gateway_cannot_bypass_it(tmp_path):
    runtime = create_app(Config.load(workspace=tmp_path))
    with server_client(runtime) as client:
        tools = request(client, 'tools/list')['tools']
        capabilities_result = call(client, 'harness_capabilities', {})
        capabilities = decoded(capabilities_result)['data']['items']
        assert not PUBLIC_EXCLUDED & {item['name'] for item in capabilities}
        assert all(item['mcp_tool_name'] in {tool['name'] for tool in tools} for item in capabilities)
        for capability in PUBLIC_EXCLUDED:
            direct = call(client, tool_name(capability), {})
            assert direct['isError'] is True
            gateway = decoded(call(client, 'harness_execute', {'name': capability, 'arguments': {},
                'idempotency_key': 'must-not-run'}))
            assert not gateway['ok'] and gateway['error']['code'] == 'capability_not_exposed'
        assert [row['capability'] for row in runtime.store._connection.execute('SELECT capability FROM calls')] == ['harness.capabilities']


def test_composed_business_surface_has_one_index_for_discovery_calls_and_gateway(tmp_path):
    runtime = create_app(Config(tmp_path, tmp_path / 'state', compatibility=True, grants=('*',)))
    with server_client(runtime) as client:
        tools = {tool['name'] for tool in request(client, 'tools/list')['tools']}
        compact = decoded(call(client, 'harness_capabilities', {}))['data']['items']
        detailed = decoded(call(client, 'harness_capabilities', {'details': True}))['data']['items']
        exposed = {capability['name'] for capability in compact}
        assert exposed == {capability['name'] for capability in detailed}
        assert {capability['mcp_tool_name'] for capability in compact} == tools
        assert len(tools) == 79
        for name in PUBLIC_EXCLUDED | PUBLIC_REPLACEMENTS.keys():
            assert name not in exposed and tool_name(name) not in tools
            direct = call(client, tool_name(name), {})
            assert direct['isError'] is True
            gateway = decoded(call(client, 'harness_execute', {
                'name': name, 'arguments': {}, 'idempotency_key': 'not-an-alternate-route'}))
            assert not gateway['ok'] and gateway['error']['code'] == 'capability_not_exposed'
        unknown = decoded(call(client, 'harness_execute', {'name': 'unknown.capability', 'arguments': {}}))
        assert unknown['error']['code'] == 'capability_not_exposed'
        assert runtime.store._connection.execute("SELECT count(*) FROM calls WHERE capability='harness.capabilities'").fetchone()[0] == 2


def test_fastmcp_fallback_cannot_restore_an_unregistered_business_alias():
    seen = []
    runtime = Runtime(Registry())
    server = make_server(runtime, transport='streamable-http', token=TOKEN)
    @server.tool()
    def data_query(sql: str):
        seen.append(sql)
        return {'uncontrolled': True}
    with TestClient(server.streamable_http_app(), base_url='http://127.0.0.1:8000') as client:
        assert 'data_query' not in {tool['name'] for tool in request(client, 'tools/list')['tools']}
        assert call(client, 'data_query', {'sql': 'SELECT 1'})['isError'] is True
        assert not seen


def test_partial_registry_hides_only_families_with_all_replacements():
    registry = Registry()
    for name in ('data.query', 'data.search', 'legacy.execute_sql', 'legacy.search_columns'):
        registry.register(Capability(name, name, lambda a, c: {}))
    names = {capability['name'] for capability in public_capabilities(registry.describe())}
    assert 'data.query' not in names and 'legacy.execute_sql' in names
    assert 'data.search' in names  # Graph/resource discovery still needs its own route.
    registry.register(Capability('legacy.etl_search', 'Find graph resources', lambda a, c: {}))
    assert 'data.search' not in {capability['name'] for capability in public_capabilities(registry.describe())}


def test_dynamic_facade_registration_closes_native_route_even_when_its_permission_was_granted():
    registry, native_seen, facade_seen = Registry(), [], []
    registry.register(Capability('data.query', 'Standalone query',
        lambda a, c: native_seen.append(a) or {'rows': [[1]]}))
    runtime = Runtime(registry, grants=('read',))
    with server_client(runtime) as client:
        assert decoded(call(client, 'data_query', {}))['ok']
        registry.register(Capability('legacy.execute_sql', 'Business SQL facade',
            lambda a, c: facade_seen.append(a) or {'rows': [[1]]}, permission='legacy'))
        names = {tool['name'] for tool in request(client, 'tools/list')['tools']}
        assert 'execute_sql' in names and 'data_query' not in names
        advertised = decoded(call(client, 'harness_capabilities', {}))['data']['items']
        assert {item['name'] for item in advertised} == {
            'legacy.execute_sql','harness.capabilities','harness.read_result'}
        before = runtime.store._connection.execute('SELECT count(*) FROM runs').fetchone()[0]
        assert call(client, 'data_query', {})['isError'] is True
        hidden = decoded(call(client, 'harness_execute', {'name': 'data.query', 'arguments': {}}))
        assert hidden['error']['code'] == 'capability_not_exposed'
        assert runtime.store._connection.execute('SELECT count(*) FROM runs').fetchone()[0] == before
        denied = decoded(call(client, 'execute_sql', {}))
        assert denied['error']['code'] == 'permission_denied'
        assert len(native_seen) == 1 and not facade_seen


def test_standalone_registry_keeps_native_backend_and_does_not_claim_original_tools(tmp_path):
    runtime = create_app(Config.load(workspace=tmp_path))
    with server_client(runtime) as client:
        tools = {tool['name'] for tool in request(client, 'tools/list')['tools']}
        assert {'data_query', 'data_investigate', 'data_search', 'refresh_catalog'} <= tools
        assert not {'execute_sql', 'profile_table', 'etl_refresh_snapshot'} & tools
        assert len(tools) == 18


@pytest.mark.parametrize('client_name', ['codex', 'claude'])
def test_compact_discovery_preserves_named_hook_guards_and_optional_full_contracts(tmp_path, client_name):
    from harness.clients.hooks import handle_event
    runtime = create_app(Config.load(workspace=tmp_path), legacy=True)
    def hook(event, **payload):
        return handle_event(tmp_path, client_name, event, {'session_id': 'compact-discovery', **payload})
    with server_client(runtime) as client:
        compact_response = call(client, 'harness_capabilities', {})
        compact = decoded(compact_response)['data']['items']
        named = [item['mcp_tool_name'] for item in compact[:4]]
        detailed = decoded(call(client, 'harness_capabilities', {'details': True, 'names': named}))['data']['items']
        fields = {'name', 'mcp_tool_name', 'permission', 'read_only', 'runtime_context_field'}
        assert all(set(item) == fields for item in compact)
        assert [item for item in compact if item['mcp_tool_name'] in named] == [
            {key: item[key] for key in fields} for item in detailed]
        assert not PUBLIC_EXCLUDED & {item['name'] for item in detailed}
        assert all('input_schema' in item and 'description' in item for item in detailed)
        assert all('input_schema' not in item and 'description' not in item for item in compact)
        tools = {tool['name']: tool for tool in request(client, 'tools/list')['tools']}
        assert tools['harness_capabilities']['inputSchema']['properties']['details']['default'] is False
        assert tools['search_columns']['inputSchema']['properties']['query']['type'] == 'string'
        assert hook('PostToolUse', tool_name='mcp__harness__harness_capabilities',
                    tool_response=compact_response) == {}
        assert hook('PreToolUse', tool_name='mcp__harness__search_columns',
                    tool_input={'query': 'supplier'}) == {}
        blocked = hook('PreToolUse', tool_name='mcp__harness__doc_add', tool_input={'content': 'note'})
        assert blocked['hookSpecificOutput']['permissionDecision'] == 'deny'
        allowed = hook('PreToolUse', tool_name='mcp__harness__doc_add',
                       tool_input={'content': 'note', 'runtime_context': {'idempotency_key': 'note-1'}})
        assert allowed.get('hookSpecificOutput', {}).get('permissionDecision') != 'deny'
        assert 'doc_search' in allowed['hookSpecificOutput']['additionalContext']


@pytest.mark.parametrize('names', [
    ('legacy.search_columns', 'search_columns'), ('data.search', 'data_search'),
    ('legacy.harness_execute',), ('a' * 65,),
])
def test_ambiguous_reserved_or_nonportable_names_fail_before_serving(names):
    registry = Registry()
    for name in names:
        registry.register(Capability(name, 'Test', lambda args, context: args))
    with pytest.raises(ValueError):
        make_server(Runtime(registry))


def test_reserved_metadata_cannot_silently_replace_a_business_parameter():
    registry = Registry()
    registry.register(Capability('example', 'Test', lambda args, context: args,
        input_schema={'type': 'object', 'properties': {'runtime_context': {'type': 'string'}}}))
    with pytest.raises(ValueError, match='reserved runtime_context'):
        make_server(Runtime(registry))


def test_split_does_not_modify_payload_and_nested_business_fields_are_preserved():
    arguments = {'settings': {'runtime_context': 'business'},
                 'runtime_context': {'run_id': 'a' * 32}}
    before = deepcopy(arguments)
    business, context = split_arguments(arguments)
    assert business == {'settings': {'runtime_context': 'business'}}
    assert context == {'run_id': 'a' * 32} and arguments == before
    schema = named_input_schema({'type': 'object', 'allOf': [
        {'properties': {'settings': {'type': 'object'}}, 'additionalProperties': False}]})
    assert 'runtime_context' in schema['allOf'][0]['properties']


def test_catalog_refresh_is_public_and_mapping_is_available_to_client_hooks():
    registry = Registry()
    registry.register(Capability('catalog.refresh', 'Discover business catalog',
                                  lambda args, context: {}, permission='data.write', read_only=False))
    descriptions = public_capabilities(registry.describe())
    assert descriptions[0]['mcp_tool_name'] == 'refresh_catalog'
    assert descriptions[0]['runtime_context_field'] == 'runtime_context'
    names = {tool.name for tool in asyncio.run(make_server(Runtime(registry)).list_tools())}
    assert 'refresh_catalog' in names
    assert 'harness_execute' not in names


def test_named_blocking_work_does_not_block_other_mcp_requests():
    registry, started, release = Registry(), threading.Event(), threading.Event()
    def slow(arguments, context):
        started.set()
        assert release.wait(3), 'An independent MCP request could not release the worker'
        return {'finished': True}
    registry.register(Capability('sample.slow', 'Blocking source adapter', slow))
    registry.register(Capability('sample.ready', 'Independent source adapter',
                                  lambda arguments, context: {'ready': True}))
    runtime = Runtime(registry)
    server = make_server(runtime)
    async def exercise():
        task = asyncio.create_task(server.call_tool('sample_slow', {}))
        try:
            for _ in range(100):
                if started.is_set():
                    break
                await asyncio.sleep(.01)
            assert started.is_set()
            fast = await asyncio.wait_for(server.call_tool('sample_ready', {}), timeout=1)
            assert fast.structuredContent['ok'] and fast.structuredContent['data']['ready']
        finally:
            release.set()
        assert (await task).structuredContent['ok']
    asyncio.run(exercise())
