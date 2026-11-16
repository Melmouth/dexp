"""Real MCP catalogue pages remain bounded, complete and repairable."""
import json

import pytest

pytest.importorskip('mcp')
from starlette.testclient import TestClient

from harness.core import Capability, Registry, Runtime
from harness.transports.mcp import make_server
from mcp_protocol import initialize, rpc_result


TOKEN = 'catalog-page-local-test-bearer-token-123456789'
HEADERS = {'Accept': 'application/json, text/event-stream', 'Authorization': 'Bearer ' + TOKEN}


def page(result):
    data = result['data']
    if isinstance(data['items'], dict):
        delivery = result['delivery']
        assert delivery['complete'] and delivery['encoding'] == 'json-row-tables-v1'
        assert '/data/items' in delivery['table_paths']
        table = data['items']
        data = {**data, 'items': [{**table.get('constants', {}),
            **dict(zip(table['columns'], row, strict=True))} for row in table['rows']]}
    return data


@pytest.fixture
def catalogue():
    registry = Registry()
    for index in range(16):
        registry.register(Capability(f'example.tool_{index:02}', 'Read local fixture',
            lambda args, ctx: args, input_schema={'type': 'object',
                'properties': {'query': {'type': 'string'}}, 'additionalProperties': False}))
    runtime = Runtime(registry)
    server = make_server(runtime, transport='streamable-http', token=TOKEN)
    with TestClient(server.streamable_http_app(), base_url='http://127.0.0.1:8000') as client:
        initialize(client, HEADERS)
        def call(arguments):
            response = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                'params': {'name': 'harness_capabilities', 'arguments': arguments}}, headers=HEADERS)
            assert response.status_code == 200
            wire = rpc_result(response)
            result = wire.get('structuredContent') or json.loads(wire['content'][0]['text'])
            assert wire['isError'] is not result['ok']
            return result
        yield runtime, call
    runtime.store.close()


def test_six_selected_contracts_fit_one_default_page_after_two_invalid_limits(catalogue):
    runtime, call = catalogue
    names = [f'example_tool_{index:02}' for index in range(6)]
    for invalid in (10, 50):
        result = call({'names': names, 'details': True, 'limit': invalid})
        assert not result['ok'] and result['error']['code'] == 'invalid_arguments'
        assert result['error']['details']['issues'] == [
            {'path': '$.limit', 'code': 'number_bounds', 'minimum': 1, 'maximum': 8}]
    result = call({'names': names, 'details': True})
    assert result['ok']
    data = page(result)
    assert data['selected_total'] == len(data['items']) == 6
    assert data['next_offset'] is None
    assert {item['mcp_tool_name'] for item in data['items']} == set(names)
    assert all(item['input_schema']['properties']['query']['type'] == 'string' for item in data['items'])
    assert runtime.store._connection.execute('SELECT count(*) FROM calls').fetchone()[0] == 1


def test_sixteen_named_contracts_are_complete_after_two_version_pinned_pages(catalogue):
    runtime, call = catalogue
    index = call({})['data']
    assert index['total'] == len(index['items']) == 18
    assert index['next_offset'] is None
    names = [f'example_tool_{number:02}' for number in reversed(range(16))]
    first_result = call({'names': names, 'details': True, 'version': index['catalog_version']})
    first = page(first_result)
    assert first['selected_total'] == 16 and len(first['items']) == 8
    assert first['next_offset'] == 8
    second_result = call({'names': names, 'details': True, 'offset': first['next_offset'],
        'version': first['catalog_version']})
    second = page(second_result)
    assert second['selected_total'] == 16 and len(second['items']) == 8
    assert second['next_offset'] is None and second['catalog_version'] == first['catalog_version']
    combined = first['items'] + second['items']
    assert len({item['name'] for item in combined}) == 16
    assert [item['mcp_tool_name'] for item in combined] == sorted(names)
    for delivered, expanded in ((first_result, first), (second_result, second)):
        assert runtime.store.get_call(delivered['call_id'])['result']['data'] == expanded


def test_catalogue_changes_require_a_new_version_before_continuing_pages(catalogue):
    runtime, call = catalogue
    names = [f'example_tool_{number:02}' for number in range(16)]
    first = call({'names': names, 'details': True})['data']
    runtime.registry.register(Capability('example.new', 'New contract', lambda args, ctx: {}))
    stale = call({'names': names, 'details': True, 'offset': first['next_offset'],
        'version': first['catalog_version']})
    assert not stale['ok'] and stale['error']['code'] == 'catalog_version_changed'
    current = call({})['data']
    assert current['catalog_version'] != first['catalog_version']
    assert current['total'] == len(current['items']) == 19


@pytest.mark.parametrize('limit', [0, 9, 50, '8', True])
def test_catalogue_page_bounds_and_types_remain_strict(catalogue, limit):
    runtime, call = catalogue
    result = call({'limit': limit})
    assert not result['ok'] and result['error']['code'] == 'invalid_arguments'
    assert runtime.store._connection.execute('SELECT count(*) FROM calls').fetchone()[0] == 0
