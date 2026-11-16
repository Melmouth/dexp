"""Document creation policy through the real authenticated product and private MCP.

Only the model is replaced by a deterministic tool caller. SQLite, publication,
permissions, human decisions, downloads and the MCP action gate remain real.
"""
from __future__ import annotations

from dataclasses import asdict, replace
import csv
import io
import json
import hashlib
import os
import socket
import sqlite3
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import ElicitResult

from backend_test import env, signing, Providers, headers, session  # noqa: F401
from harness.product.app import create_product_app
from harness.product.config import Workspace
from harness.product.file_scope import conversation_directory
from harness.product_admin import initialize_catalog
from harness.persistence import PersistenceSettings
from harness.persistence.migrations import migrate_product


class ToolCaller(Providers):
    """A model-free provider that uses only the product's authenticated MCP."""

    def __init__(self):
        super().__init__()
        self.plan = None
        self.results = []
        self.errors = []
        self.elicitations = []
        self.binding = None

    def configure_runtime(self, **values):
        self.connection = values

    async def send(self, binding, text, emit):
        self.binding = binding
        self.connection['workspace_admission'](binding)
        credential = self.connection['mcp_identity'](binding)
        try:
            async with self.connect(binding, credential) as mcp:
                await self.plan(mcp, binding)
        except Exception as error:
            self.errors.append(repr(error))
            raise
        return {'ok': True, 'text': 'Les résultats des opérations sont disponibles.'}

    def connect(self, binding, credential=None):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def connection():
            selected = credential or self.connection['mcp_identity'](binding)

            async def elicit(_context, params):
                self.elicitations.append(params.model_dump())
                reply = await self.handler(binding, {'request_id': 'document-policy-' + str(len(self.elicitations)),
                                                     **params.model_dump()})
                return ElicitResult(**reply)

            async with httpx.AsyncClient(headers={'Authorization': 'Bearer ' + selected}, trust_env=False,
                                         follow_redirects=False, timeout=httpx.Timeout(30, read=90)) as http:
                async with streamable_http_client(self.connection['mcp_url'], http_client=http) as (read, write, _):
                    async with ClientSession(read, write, elicitation_callback=elicit) as mcp:
                        await mcp.initialize()
                        yield mcp

        return connection()

    async def call(self, mcp, name, arguments, key):
        reply = await mcp.call_tool(name, {**arguments, 'runtime_context': {'idempotency_key': key}})
        result = reply.structuredContent or json.loads(reply.content[0].text)
        self.results.append(result)
        return result


def csv_creation(path='output/result.csv', value='première version'):
    return {'path': path, 'create': True, 'ops_json': json.dumps([
        {'op': 'add_column', 'name': 'id'}, {'op': 'add_column', 'name': 'label'},
        {'op': 'add_row', 'values': {'id': 1, 'label': value}},
    ])}


@pytest.fixture(params=['sqlite', 'postgres'])
def document_product(env, tmp_path, request, monkeypatch):
    config, auth, token = env
    settings = None
    if request.param == 'postgres':
        references = ('HARNESS_PERSISTENCE_TEST_DSN', 'HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
                      'HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE')
        if not all(os.environ.get(name) for name in references):
            pytest.skip('An explicitly supplied disposable PostgreSQL authority is required')
        import psycopg2
        with psycopg2.connect(os.environ[references[0]]) as db, db.cursor() as cursor:
            cursor.execute('SELECT rolname,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user')
            assert cursor.fetchone() == (os.environ[references[2]], False, False)
        from cryptography.fernet import Fernet
        monkeypatch.setenv('HARNESS_DOCUMENT_POLICY_TEST_AUTH_KEY', Fernet.generate_key().decode())
        settings = PersistenceSettings(mode='postgres', dsn_env=references[0], migration_dsn_env=references[1],
            application_role=os.environ[references[2]], namespace='document-policy-test-' + uuid4().hex)
    source = tmp_path / 'business.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE orders(id INTEGER, label TEXT)')
        db.executemany('INSERT INTO orders VALUES (?,?)', [(1, 'Achats'), (2, 'Contrats')])
    harness = tmp_path / 'harness.toml'
    harness.write_text('[harness]\nstate="business-state"\ncompatibility=true\n'
                       'grants=["read","legacy","legacy.write","data.write"]\n'
                       '[sources.business]\ndriver="sqlite"\nlocation=' + json.dumps(str(source)) + '\n')
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen()
    origin = 'http://127.0.0.1:' + str(listener.getsockname()[1])
    workspace = Workspace('main', config_path=harness, groups=('analysts',),
                          capabilities=('read', 'legacy', 'legacy.write'), sources=('business',),
                          exposed_root=tmp_path / 'public', conversation_files_root=tmp_path / 'conversations')
    config = replace(config, port=listener.getsockname()[1], allowed_hosts=('127.0.0.1',), allowed_origins=(origin,),
                     workspaces=(workspace,), persistence=settings,
                     auth_state_key_env='HARNESS_DOCUMENT_POLICY_TEST_AUTH_KEY' if settings else None)
    if settings:
        migration = migrate_product(config)
        assert not migration['sources_contacted'] and not migration['models_contacted']
    # An explicit operator initialization touches only this test's synthetic SQLite source.
    operator_config = tmp_path / 'product.json'
    operator_config.write_text(json.dumps(asdict(config), default=str))
    initialized = initialize_catalog(operator_config, 'main', confirm_source_access=True,
                                     idempotency_key='synthetic-source-bootstrap')
    assert initialized['models_called'] == 0
    provider = ToolCaller()
    app = create_product_app(config, authenticator=auth, provider_manager=provider)
    server = uvicorn.Server(uvicorn.Config(app, log_level='critical', access_log=False, timeout_graceful_shutdown=2))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(.01)
    assert server.started
    try:
        with httpx.Client(base_url=origin, headers=headers(token()), timeout=10) as client:
            created = session(client, token())
            assert created.status_code == 201, created.text
            sid = created.json()['id']
            private = conversation_directory(workspace.conversation_files_root, workspace.id, sid)

            def execute(plan, *, consent=False, timeout_seconds=None):
                provider.plan = plan
                started = client.post(f'/api/v1/sessions/{sid}/messages', json={
                    'text': 'Produire le document demandé.', 'idempotency_key': 'document-turn'})
                assert started.status_code == 202, started.text
                decided = set()
                events, cursor = [], 0
                deadline = time.monotonic() + (timeout_seconds if timeout_seconds is not None else 60 if settings else 15)
                while time.monotonic() < deadline:
                    response = client.get(f'/api/v1/sessions/{sid}/events',params={'after':cursor})
                    assert response.status_code == 200, response.text
                    page=response.json();received=page['events']
                    assert all(event['sequence']>cursor for event in received),page
                    assert [event['sequence'] for event in received]==sorted({event['sequence'] for event in received}),page
                    assert page['cursor']==(received[-1]['sequence'] if received else cursor),page
                    cursor=page['cursor'];events.extend(received)
                    for event in received:
                        if event['type'] == 'consent.requested' and event['payload']['id'] not in decided:
                            assert consent, ('A document creation unexpectedly requested consent', events)
                            proposal = event['payload']
                            declined = client.post('/api/v1/decisions/' + proposal['id'], json={
                                'decision': 'decline', 'fingerprint': proposal['fingerprint']})
                            assert declined.status_code == 200, declined.text
                            decided.add(proposal['id'])
                    terminal = next((event for event in events if event['type'] in ('task.completed', 'task.failed')), None)
                    if terminal is not None:
                        assert terminal['type'] == 'task.completed', (events, provider.errors)
                        assert not provider.errors
                        if not consent:
                            assert not provider.elicitations
                            assert not any(event['type'] == 'consent.requested' for event in events)
                        return events
                    time.sleep(.1)
                raise AssertionError(('Document tool execution did not finish', provider.errors, provider.results, events[-8:]))

            yield SimpleNamespace(client=client, provider=provider, app=app, sid=sid, private=private,
                                  workspace=workspace, token=token, execute=execute)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        assert not thread.is_alive()
        if settings:
            # Delete only authorities carrying this fixture's unique namespace;
            # unrelated schemas, even concurrent qualification fixtures, survive.
            from psycopg2 import sql
            hashes = {hashlib.sha256(settings.scoped(scope).namespace.encode()).hexdigest()
                      for scope in (config.tenant_id, config.tenant_id + '/' + workspace.id)}
            with psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN']) as db, db.cursor() as cursor:
                cursor.execute("SELECT table_schema FROM information_schema.tables WHERE table_name='harness_schema_contracts'")
                for (schema,) in cursor.fetchall():
                    cursor.execute(sql.SQL('SELECT namespace_hash FROM {}.harness_schema_contracts WHERE id=1').format(
                        sql.Identifier(schema)))
                    identity = cursor.fetchone()
                    if identity is not None and identity[0] in hashes:
                        cursor.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))


def outputs(product):
    response = product.client.get(f'/api/v1/sessions/{product.sid}/artifacts')
    assert response.status_code == 200, response.text
    return response.json()['artifacts']


def download(product, artifact):
    response = product.client.get(artifact['url'])
    assert response.status_code == 200, response.text
    assert response.headers['x-content-type-options'] == 'nosniff'
    return response.content


@pytest.mark.parametrize('extension', ['csv', 'xlsx'])
def test_new_spreadsheet_is_automatic_private_downloadable_and_idempotent(document_product, extension):
    product = document_product

    async def plan(mcp, _binding):
        arguments = csv_creation('output/result.' + extension)
        first = await product.provider.call(mcp, 'file_write', arguments, 'create')
        assert first['ok'], first
        repeated = await product.provider.call(mcp, 'file_write', arguments, 'create')
        assert repeated['ok'] and repeated['replayed'], repeated

    events = product.execute(plan)
    artifacts = outputs(product)
    assert len(artifacts) == 1 and artifacts[0]['path_version'] == 1
    content = download(product, artifacts[0])
    if extension == 'csv':
        assert list(csv.DictReader(io.StringIO(content.decode('utf-8-sig'))))[0]['label'] == 'première version'
    else:
        import openpyxl
        workbook = openpyxl.load_workbook(io.BytesIO(content), read_only=True)
        try:
            assert list(workbook.active.values) == [('id', 'label'), (1, 'première version')]
        finally:
            workbook.close()
    assert len([event for event in events if event['type'] == 'artifact.ready']) == 1
    forbidden = product.client.get(artifacts[0]['url'], headers=headers(product.token('bob')))
    assert forbidden.status_code in (403, 404)


@pytest.mark.parametrize('max_rows', [None, 500001])
def test_sqlite_query_export_creates_automatic_artifact_without_mutating_source(document_product, max_rows):
    product = document_product

    async def plan(mcp, _binding):
        arguments = {
            'sql': 'SELECT id,label FROM main.orders ORDER BY id', 'db': 'business',
            'path': 'output/orders.csv', 'format': 'csv'}
        if max_rows is not None:
            arguments['max_rows'] = max_rows
        result = await product.provider.call(mcp, 'export_query_to_file', arguments, 'export')
        assert result['ok'], result
        mutation = await product.provider.call(mcp, 'export_query_to_file',
            {**arguments, 'sql': 'DELETE FROM main.orders', 'path': 'output/forbidden-mutation.csv'}, 'source-mutation')
        assert mutation.get('ok') is False, mutation
        if max_rows is not None:
            refused = await product.provider.call(mcp, 'export_query_to_file',
                {**arguments, 'path': 'output/too-many.csv', 'max_rows': 5000001}, 'over-limit')
            assert not refused['ok'] and refused['error']['code'] == 'export_row_limit', refused

    product.execute(plan)
    artifacts = outputs(product)
    assert len(artifacts) == 1
    assert not (product.private / 'output/forbidden-mutation.csv').exists()
    assert not (product.private / 'output/too-many.csv').exists()
    assert list(csv.DictReader(io.StringIO(download(product, artifacts[0]).decode('utf-8-sig')))) == [
        {'id': '1', 'label': 'Achats'}, {'id': '2', 'label': 'Contrats'}]
    source = product.workspace.config_path.parent / 'business.sqlite3'
    with sqlite3.connect(source) as db:
        assert db.execute('SELECT * FROM orders ORDER BY id').fetchall() == [(1, 'Achats'), (2, 'Contrats')]


def test_existing_published_output_gets_new_immutable_version_and_replays_once(document_product):
    product = document_product

    async def plan(mcp, _binding):
        first = await product.provider.call(mcp, 'file_write', csv_creation(), 'version-one')
        assert first['ok'], first
        arguments = {'path': 'output/result.csv', 'ops_json': json.dumps([
            {'op': 'set_cell', 'row': 0, 'column': 'label', 'value': 'nouvelle version'}])}
        second = await product.provider.call(mcp, 'file_write', arguments, 'version-two')
        assert second['ok'], second
        repeated = await product.provider.call(mcp, 'file_write', arguments, 'version-two')
        assert repeated['ok'] and repeated['replayed'], repeated
        old = await product.provider.call(mcp, 'file_write', csv_creation(), 'version-one')
        assert old['ok'] and old['replayed'], old

    events = product.execute(plan)
    artifacts = sorted(outputs(product), key=lambda item: item['path_version'])
    assert [artifact['path_version'] for artifact in artifacts] == [1, 2]
    assert b'premi' in download(product, artifacts[0])
    assert b'nouvelle version' in download(product, artifacts[1])
    assert artifacts[0]['id'] != artifacts[1]['id']
    assert len([event for event in events if event['type'] == 'artifact.ready']) == 2


def test_join_reads_two_immutable_outputs_and_publishes_automatic_new_document(document_product):
    product = document_product

    async def plan(mcp, _binding):
        for name, value in [('left', 'gauche'), ('right', 'droite')]:
            created = await product.provider.call(mcp, 'file_write', csv_creation('output/' + name + '.csv', value), name)
            assert created['ok'], created
        joined = await product.provider.call(mcp, 'file_join', {
            'path': 'output/left.csv', 'right': 'output/right.csv', 'output': 'output/joined.csv',
            'left_key': 'id', 'right_key': 'id', 'how': 'inner'}, 'join')
        assert joined['ok'], joined

    product.execute(plan)
    artifacts = outputs(product)
    assert len(artifacts) == 3
    joined = next(item for item in artifacts if item['name'] == 'joined.csv')
    row = list(csv.DictReader(io.StringIO(download(product, joined).decode('utf-8-sig'))))[0]
    assert 'gauche' in row.values() and 'droite' in row.values()
    assert all(item['path_version'] == 1 for item in artifacts)


def test_missing_document_write_permission_cannot_be_replaced_by_automatic_consent(document_product):
    product = document_product
    admin_headers = headers(product.token('operator', groups=['operators']))
    state = product.client.get('/api/v1/admin/state', headers=admin_headers)
    assert state.status_code == 200, state.text
    profiles = state.json()['profiles']
    profile = next(item for item in profiles if item['id'] == 'user')
    changed = product.client.put('/api/v1/admin/profiles/no-document-write', headers=admin_headers, json={
        'label': 'Analyste sans écriture documentaire',
        'permissions': [item for item in profile['permissions'] if item != 'document.write'],
        'expected_revision': state.json()['revision'], 'idempotency_key': 'remove-document-write'})
    assert changed.status_code == 200, changed.text
    actor = product.client.get('/api/v1/me').json()['user_id']
    assigned = product.client.put('/api/v1/admin/users/' + actor + '/assignments', headers=admin_headers, json={
        'workspace_id': 'main', 'profile_ids': ['no-document-write'], 'sources': ['business'], 'connections': [],
        'active': True, 'expected_revision': changed.json()['revision'], 'idempotency_key': 'apply-restricted-profile'})
    assert assigned.status_code == 200, assigned.text

    async def plan(mcp, _binding):
        result = await product.provider.call(mcp, 'file_write', csv_creation(), 'forbidden')
        assert result.get('ok') is False, result
        assert result['error']['code'] in ('permission_denied', 'document_permission_denied'), result

    product.execute(plan)
    assert outputs(product) == []
    assert not (product.private / 'output/result.csv').exists()


def test_uploaded_input_cannot_be_modified_by_document_creation_policy(document_product):
    product = document_product
    original = b'id,label\n1,original utilisateur\n'
    uploaded = product.client.post(f'/api/v1/sessions/{product.sid}/documents', params={'filename': 'original.csv'},
                                   headers={'Idempotency-Key': 'upload'}, content=original)
    assert uploaded.status_code == 201, uploaded.text
    document = uploaded.json()['document']

    async def plan(mcp, _binding):
        arguments = {'path': document['path'], 'overwrite': True, 'ops_json': json.dumps([
            {'op': 'set_cell', 'row': 0, 'column': 'label', 'value': 'altéré'}])}
        result = await product.provider.call(mcp, 'file_write', arguments, 'input-write')
        assert result.get('ok') is False, result

    product.execute(plan)
    assert product.client.get(document['url']).content == original
    assert (product.private / document['path']).read_bytes() == original
    assert outputs(product) == []


def test_unpublished_existing_file_keeps_human_consent_and_cannot_be_overwritten_on_decline(document_product):
    product = document_product
    target = product.private / 'output/result.csv'
    original = b'id,label\n1,fichier utilisateur non publie\n'
    target.write_bytes(original)

    async def plan(mcp, _binding):
        result = await product.provider.call(mcp, 'file_write', {
            'path': 'output/result.csv', 'overwrite': True, 'ops_json': json.dumps([
                {'op': 'set_cell', 'row': 0, 'column': 'label', 'value': 'altéré'}])}, 'unpublished-overwrite')
        assert result.get('ok') is False and result['error']['code'] == 'authorization_denied', result

    events = product.execute(plan, consent=True)
    assert len(product.provider.elicitations) == 1
    assert any(event['type'] == 'consent.requested' for event in events)
    assert target.read_bytes() == original
    assert outputs(product) == []


def test_subagent_stays_read_only_when_main_agent_may_create_documents(document_product):
    product = document_product
    import asyncio
    finished = asyncio.Event()
    delegated = {}

    async def plan(mcp, binding):
        if binding.get('role') == 'subagent':
            try:
                result = await product.provider.call(mcp, 'file_write', csv_creation(), 'child-write')
                assert result.get('ok') is False or result.get('isError') is True, result
                delegated['result'] = result
                delegated['binding'] = binding
            finally:
                finished.set()
            return
        response = await asyncio.to_thread(product.client.post,
            f"/api/v1/tasks/{binding['task_id']}/delegate",
            json={'text': 'Lire uniquement', 'idempotency_key': 'read-only-child'})
        assert response.status_code == 202, response.text
        delegated['task'] = response.json()
        await asyncio.wait_for(finished.wait(), 45)
        assert 'result' in delegated
        store = product.app.state.product_store
        for _ in range(100):
            child = await asyncio.to_thread(store.task, delegated['task']['task_id'], binding['user_id'])
            if child['status'] in ('completed','failed','interrupted'):
                assert child['status'] == 'completed', child
                return
            await asyncio.sleep(.05)
        raise AssertionError('The admitted read-only worker did not finish')

    product.execute(plan)
    assert delegated['binding']['role'] == 'subagent'
    if product.app.state.product_store.is_postgres:
        assert delegated['binding']['lease_owner'] and delegated['binding']['lease_generation'] >= 1
    assert outputs(product) == []
    assert not (product.private / 'output/result.csv').exists()


def test_storage_verification_failure_publishes_no_success_no_file_and_no_immutable_orphan(document_product, monkeypatch):
    product = document_product
    backend = product.app.state.artifacts.backend
    before = {path for path in backend.root.rglob('*') if path.is_file()}

    def unavailable(*_args, **_kwargs):
        raise OSError('fixture: immutable storage read unavailable')

    monkeypatch.setattr(backend, 'get', unavailable)

    async def plan(mcp, _binding):
        result = await product.provider.call(mcp, 'file_write', csv_creation(), 'failed-publication')
        assert result.get('ok') is False, result

    events = product.execute(plan)
    assert outputs(product) == []
    assert not (product.private / 'output/result.csv').exists()
    assert {path for path in backend.root.rglob('*') if path.is_file()} == before
    assert not any(event['type'] == 'artifact.ready' for event in events)
