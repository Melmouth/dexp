"""Local HTTP transport: actual protocol, authentication and runtime boundaries."""
import json
import pytest

pytest.importorskip('mcp')
from starlette.testclient import TestClient

from harness.app import create_app
from harness.config import Config
from harness.transports.mcp import make_server
from mcp_protocol import initialize, rpc_result


def test_http_auth_host_origin_permissions_and_evidence(tmp_path):
    runtime = create_app(Config.load(workspace=tmp_path))
    (tmp_path / 'public.txt').write_text('portable')
    secret = 'a-secure-test-only-bearer-token-123456789'
    server = make_server(runtime, transport='streamable-http', token=secret)
    headers = {'Accept': 'application/json, text/event-stream'}
    call = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
        'name': 'harness_execute', 'arguments': {'name': 'repository.read',
                                               'arguments': {'path': 'public.txt'}}}}
    with TestClient(server.streamable_http_app(), base_url='http://127.0.0.1:8000') as client:
        assert client.post('/mcp', json=call, headers=headers).status_code == 401
        headers['Authorization'] = 'Bearer wrong'
        assert client.post('/mcp', json=call, headers=headers).status_code == 401
        headers['Authorization'] = f'Bearer {secret}'
        assert client.post('/mcp', json=call, headers={**headers, 'Host': 'attacker.test'}).status_code == 421
        assert client.post('/mcp', json=call, headers={**headers, 'Origin': 'https://attacker.test'}).status_code == 403
        initialize(client, headers)
        response = client.post('/mcp', json=call, headers=headers)
        assert response.status_code == 200
        payload = json.loads(rpc_result(response)['content'][0]['text'])
        assert payload['ok'] and payload['evidence_ids']
        assert secret not in response.text
        call['params']['arguments'] = {'name': 'data.annotate', 'arguments': {
            'resource': 'data://sample/main/t', 'text': 'test', 'provenance': 'test'},
            'idempotency_key': 'one'}
        denied = json.loads(rpc_result(client.post('/mcp', json=call, headers=headers))['content'][0]['text'])
        assert not denied['ok'] and denied['error']['code'] == 'permission_denied'


@pytest.mark.parametrize('options', [
    {'token': None}, {'token': 'short'}, {'token': 'x' * 32 + '\n'},
    {'token': 'x' * 32 + '\x00'}, {'token': 'x' * 32 + '\x7f'},
    {'token': 'é' * 32}, {'token': 'x' * 32, 'host': '0.0.0.0'},
    {'token': 'x' * 32, 'host': 'example.com'}, {'token': 'x' * 32, 'port': 0},
])
def test_http_refuses_unsafe_configuration(tmp_path, options):
    with pytest.raises(ValueError):
        make_server(create_app(Config.load(workspace=tmp_path)), transport='streamable-http', **options)
