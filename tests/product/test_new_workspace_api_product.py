"""A materialized IAM space reaches its own governed MCP over two API turns."""
from dataclasses import asdict, replace
import json
import socket
import sqlite3
import threading
import time

import httpx
import uvicorn

from backend_test import env, signing  # noqa: F401
from harness.product.admin_service import AdminService
from harness.product.api_connections import APIConnection
from harness.product.api_transport import APITransport
from harness.product.app import create_product_app
from harness.product.config import Workspace
from harness.product.providers import ProviderManager
from harness.product.store import ProductStore
from harness.product_admin import initialize_catalog


def test_new_workspace_api_catalog_session_mcp_and_second_exchange(tmp_path, env, monkeypatch):
    config, auth, token = env
    alice = auth.authenticate(token())
    source = tmp_path / 'synthetic-source.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE suppliers(id INTEGER PRIMARY KEY)')
    harness = tmp_path / 'harness.toml'
    harness.write_text('[harness]\nstate="runtime-state"\ncompatibility=true\n'
        'grants=["read","legacy","legacy.write","data.write"]\n'
        '[sources.fixture]\ndriver="sqlite"\nlocation=' + json.dumps(str(source)) + '\n')
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    origin = 'http://127.0.0.1:' + str(listener.getsockname()[1])
    workspace = Workspace('main', config_path=harness, managed=True, owner_users=(alice.user_id,),
        sources=('fixture',), capabilities=('read', 'legacy', 'legacy.write'),
        exposed_root=tmp_path / 'public', conversation_files_root=tmp_path / 'conversations')
    config = replace(config, workspaces=(workspace,), port=listener.getsockname()[1],
                     allowed_hosts=('127.0.0.1',), allowed_origins=(origin,))
    monkeypatch.setenv('HARNESS_NEW_SPACE_OFFLINE_KEY', 'local-fixture-only')
    connection = APIConnection(id='team-api', driver='openai_responses',
        endpoint='http://127.0.0.1:9/v1/responses', api_key_env='HARNESS_NEW_SPACE_OFFLINE_KEY',
        workspace_ids=('main',), user_ids=(alice.user_id,), tenant_id=config.tenant_id,
        models=('offline-model',), state='qualification_only', allow_insecure_loopback=True)
    def providers():
        return ProviderManager(api_connections=[connection], api_allowed_endpoints=[connection.endpoint])
    store = ProductStore(config.state)
    try:
        store.ensure_workspace('main', config.tenant_id, alice.user_id,
                               sources=('fixture',), connections=('team-api',))
        admin = AdminService(store, config, auth, providers())
        admin.mutate(alice, 'workspace', 'new-space', {'label': 'New API space',
            'template_workspace_id': 'main', 'sources': ['fixture'], 'connections': ['team-api'],
            'owner_user_id': alice.user_id, 'expected_revision': admin.state(alice)['revision'],
            'idempotency_key': 'create-new-api-space'})
    finally:
        store.close()
    # Source preparation is an explicit operator step on a synthetic local source.
    operator_config = tmp_path / 'product.json'
    operator_config.write_text(json.dumps(asdict(config), default=str))
    prepared = initialize_catalog(operator_config, 'new-space', confirm_source_access=True,
                                  idempotency_key='prepare-synthetic-new-space')
    assert prepared['initialized'] and prepared['models_called'] == 0
    requests = []
    def model(request):
        body = json.loads(request.content)
        requests.append(body)
        names = {tool['name'] for tool in body['tools']}
        assert {'harness_capabilities','harness_read_result','document_render'}<=names
        assert len(names)==len(body['tools'])==77
        assert not names & {'harness_execute', 'doc_confirm', 'doc_delete', 'km_delete'}
        number = len(requests)
        calls = number % 2 == 1
        if not calls:
            outputs = [item for item in body['input'] if item.get('type') == 'function_call_output']
            assert outputs
            observed = json.loads(outputs[-1]['output'])
            assert observed.get('isError', False) is False and observed['ok'] is True
            encoded = json.dumps(observed)
            assert 'doc_lookup' in encoded and 'doc_confirm' not in encoded
        output = ([{'id': 'fc-' + str(number), 'type': 'function_call', 'call_id': 'call-' + str(number),
                    'name': 'harness_capabilities', 'arguments': '{}'}] if calls else
                  [{'type': 'message', 'role': 'assistant',
                    'content': [{'type': 'output_text', 'text': 'Catalogue vérifié.'}]}])
        return httpx.Response(200, json={'id': 'response-' + str(number), 'model': 'offline-model',
            'status': 'completed', 'output': output, 'usage': {'input_tokens': 1, 'output_tokens': 1}})
    original = APITransport.__init__
    def offline_transport(self, profile, **kwargs):
        original(self, profile, http_transport=httpx.MockTransport(model))
    monkeypatch.setattr(APITransport, '__init__', offline_transport)
    manager = providers()
    app = create_product_app(config, authenticator=auth, provider_manager=manager)
    server = uvicorn.Server(uvicorn.Config(app, log_level='critical', access_log=False))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
    try:
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(.01)
        assert server.started
        with httpx.Client(base_url=origin, headers={'Authorization': 'Bearer ' + token()}, timeout=10) as client:
            catalog = client.get('/api/v1/model-catalog', params={'workspace_id': 'new-space'})
            assert catalog.status_code == 200, catalog.text
            assert [row['connection_id'] for row in catalog.json()['instances']] == ['team-api']
            created = client.post('/api/v1/sessions', json={'workspace_id': 'new-space', 'connection_id': 'team-api'})
            assert created.status_code == 201, created.text
            sid = created.json()['id']
            for index in range(2):
                started = client.post('/api/v1/sessions/' + sid + '/messages', json={
                    'text': 'Consulte le catalogue des outils autorisés.', 'idempotency_key': 'new-space-' + str(index)})
                assert started.status_code == 202, started.text
                task_id = started.json()['task_id']
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    with app.state.product_store.read_db() as db:
                        state = dict(db.execute('SELECT status,error_code FROM tasks WHERE id=?', (task_id,)).fetchone())
                    if state['status'] in ('completed', 'failed', 'interrupted'):
                        break
                    time.sleep(.02)
                assert state['status'] == 'completed', state
            assert len(requests) == 4
            assert connection.workspace_ids == ('main',)
    finally:
        server.should_exit = True
        thread.join(8)
        listener.close()
    assert not thread.is_alive()
