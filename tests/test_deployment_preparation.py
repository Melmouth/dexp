"""Operator deployment preparation: fixtures and fake PostgreSQL only."""
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import stat

import pytest

from harness.config import Config
from harness.graph import GraphSnapshot, GraphStore


SPEC = importlib.util.spec_from_file_location('prepare_deployment',
    Path(__file__).resolve().parents[1] / 'tools' / 'prepare_dbt_deployment.py')
preparation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(preparation)


def artifacts():
    metadata = {'dbt_schema_version': 'https://schemas.getdbt.com/dbt/manifest/v12.json',
                'generated_at': '2026-11-03T00:00:00Z', 'project_name': 'example',
                'invocation_id': 'example-invocation', 'env': {'SECRET': 'PRIVATE_ENV'}}
    manifest = {'metadata': metadata, 'nodes': {'model.example.orders': {
        'unique_id': 'model.example.orders', 'resource_type': 'model', 'name': 'orders',
        'database': 'warehouse', 'schema': 'mart', 'alias': 'orders',
        'config': {'enabled': True, 'materialized': 'table', 'vars': {'token': 'PRIVATE_VAR'}},
        'compiled_code': 'select id from raw.orders',
        'depends_on': {'nodes': ['source.example.orders'], 'macros': ['PRIVATE_MACRO']},
        'original_file_path': '/private/models/orders.sql', 'meta': {'token': 'PRIVATE_META'}}},
        'sources': {'source.example.orders': {'unique_id': 'source.example.orders',
            'resource_type': 'source', 'name': 'orders', 'identifier': 'orders',
            'database': 'warehouse', 'schema': 'raw'}},
        'disabled': {'model.example.disabled': [{'compiled_code': 'PRIVATE_DISABLED'}]},
        'macros': {'PRIVATE_MACRO': 'PRIVATE_CONTENT'}}
    results = {'metadata': {**metadata, 'dbt_schema_version': 'https://schemas.getdbt.com/dbt/run-results/v6.json'},
               'args': {'vars': 'PRIVATE_ARGUMENTS'}, 'results': [{'unique_id': 'model.example.orders',
                   'status': 'success', 'execution_time': 0.1, 'message': 'PRIVATE_MESSAGE',
                   'adapter_response': {'token': 'PRIVATE_RESPONSE'}}]}
    return manifest, results


def artifact_files(tmp_path, *, database='warehouse'):
    manifest, results = artifacts()
    for collection in ('nodes', 'sources'):
        for node in manifest[collection].values():
            node['database'] = database
    manifest_path, results_path = tmp_path / 'manifest.json', tmp_path / 'run_results.json'
    manifest_path.write_text(json.dumps(manifest))
    results_path.write_text(json.dumps(results))
    return manifest_path, results_path


def fake_postgres(monkeypatch, *, violation=None, schemas=('raw', 'mart'), publications=('orders',)):
    psycopg2 = pytest.importorskip('psycopg2')
    from psycopg2 import sql
    def render(query):
        if isinstance(query, str):
            return query
        if isinstance(query, sql.SQL):
            return query.string
        if isinstance(query, sql.Identifier):
            return '.'.join('"' + name.replace('"', '""') + '"' for name in query.strings)
        if isinstance(query, sql.Composed):
            return ''.join(render(part) for part in query.seq)
        raise AssertionError('Unexpected SQL composition')
    class Cursor:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def execute(self, query, parameters=()):
            query = render(query)
            connection.queries.append((query, parameters))
            self.rows = []
            if 'SELECT current_database()' in query:
                self.rows = [('warehouse',)]
            elif query.startswith('SELECT nspname FROM pg_namespace WHERE nspname = ANY'):
                self.rows = [(schema,) for schema in schemas]
            elif 'SELECT a.relname' in query:
                self.rows = [(name,) for name in publications]
            elif 'has_table_privilege' in query and "'SELECT'" in query and violation == 'read':
                self.rows = [('private', 'confidential')]
            elif 'INSERT,UPDATE,DELETE' in query and violation == 'write':
                self.rows = [('mart', 'orders')]
            elif "'CREATE'" in query and violation == 'create':
                self.rows = [('public',)]
            elif 'p.prosecdef' in query and violation == 'function':
                self.rows = [('private', 'read_everything')]
        def fetchone(self):
            return self.rows[0]
        def fetchall(self):
            return self.rows
    class Connection:
        queries = None
        committed = False
        rolled_back = False
        connected = False
        def __init__(self):
            self.queries = []
        def __enter__(self):
            return self
        def __exit__(self, exc_type, *args):
            self.committed = exc_type is None
            self.rolled_back = exc_type is not None
        def cursor(self):
            return Cursor()
        def get_dsn_parameters(self):
            return {'host': 'resolved.example.test', 'port': '5433', 'dbname': 'warehouse',
                    'user': 'administrator', 'password': 'PRIVATE_ADMIN', 'options': '-c role=administrator',
                    'sslmode': 'verify-full', 'sslrootcert': '/certs/root.pem', 'service': 'admin_service'}
    connection = Connection()
    def connect(dsn):
        assert dsn == 'service=operator'
        connection.connected = True
        return connection
    monkeypatch.setattr(psycopg2, 'connect', connect)
    return connection


def test_sanitization_removes_invocation_environment_paths_and_unused_configuration():
    manifest, results = artifacts()
    original = deepcopy((manifest, results))
    clean, runs = preparation.sanitize_artifacts(manifest, results)
    payload = json.dumps([clean, runs])
    assert 'PRIVATE_' not in payload
    assert '/private/' not in payload
    assert clean['nodes']['model.example.orders']['compiled_code'] == 'select id from raw.orders'
    assert clean['disabled'] == {'model.example.disabled': []}
    assert (manifest, results) == original


def test_disabled_nodes_never_export_their_unused_code():
    manifest, results = artifacts()
    manifest['nodes']['model.example.orders']['config']['enabled'] = False
    manifest['nodes']['model.example.orders']['compiled_code'] = 'PRIVATE_DISABLED_SQL'
    clean, _ = preparation.sanitize_artifacts(manifest, results)
    assert clean['nodes']['model.example.orders'] == {
        'unique_id': 'model.example.orders', 'config': {'enabled': False}}


def test_publication_is_declared_stable_and_snapshot_identity_tracks_actual_content(tmp_path):
    args = ('warehouse', 'mart', 'reporting', ['orders', 'customers', 'orders'], 'operator:publication-1')
    first = GraphSnapshot.from_dict(preparation.publication_snapshot(*args, '2026-11-03T00:00:00Z'))
    replay = GraphSnapshot.from_dict(preparation.publication_snapshot(*args, '2026-11-03T00:00:00Z'))
    assert first.canonical_json() == replay.canonical_json()
    assert len(first.nodes) == 6
    assert len(first.edges) == 4
    assert {node.provenance.method for node in first.nodes} == {'declared'}
    assert all('columns' not in node.properties for node in first.nodes)
    changed = GraphSnapshot.from_dict(preparation.publication_snapshot(
        'warehouse', 'mart', 'reporting', ['orders'], 'operator:publication-1', '2026-11-03T00:01:00Z'))
    assert changed.snapshot_id != first.snapshot_id
    store = GraphStore(tmp_path / 'graph.sqlite3')
    store.ingest(first)
    assert store.ingest(replay)['replayed']
    assert store.ingest(changed)


def test_preparation_creates_clean_valid_workspaces_and_separates_private_credentials(tmp_path, monkeypatch):
    db = fake_postgres(monkeypatch)
    manifest_path, results_path = artifact_files(tmp_path)
    target = tmp_path / 'campaigns'
    result = preparation.prepare(target, 'service=operator', manifest_path, results_path,
                                 ['raw', 'mart'], campaigns=['codex', 'claude'],
                                 publication=('raw', 'mart', 'operator:explicit-publication'))
    assert db.committed and not db.rolled_back
    assert result['destination'] == str(target)
    credentials = []
    for name in ('codex', 'claude'):
        workspace = target / name
        config = Config.load(workspace / 'harness.toml')
        assert config.max_calls == 0
        assert 'max_calls' not in (workspace / 'harness.toml').read_text()
        assert set(config.sources) == {'raw', 'mart', 'dbt', 'publication'}
        assert config.sources['dbt']['include_sql'] is True
        assert config.sources['mart']['schema_sources'] == {'raw': 'raw', 'mart': 'mart'}
        assert not config.state.exists()
        assert not list(workspace.rglob('*.sqlite*'))
        assert not list(workspace.rglob('*.py'))
        workspace_text = ''.join(p.read_text() for p in workspace.rglob('*') if p.is_file())
        assert 'PRIVATE_' not in workspace_text
        assert 'HARNESS_MCP_TOKEN' not in workspace_text
        assert 'password=' not in workspace_text
        private = target / 'operator' / (name + '.env.json')
        assert stat.S_IMODE(private.stat().st_mode) == 0o600
        env = json.loads(private.read_text())
        from psycopg2.extensions import parse_dsn
        dsn = parse_dsn(env['HARNESS_READER_DSN'])
        assert dsn['host'] == 'resolved.example.test'  # Resolved service endpoint is preserved.
        assert dsn['user'] == result['reader_role']
        assert dsn['password'] != 'PRIVATE_ADMIN'
        assert 'service' not in dsn and 'options' not in dsn
        assert dsn['sslmode'] == 'verify-full'
        assert dsn['sslrootcert'] == '/certs/root.pem'
        credentials.append(env)
    assert credentials[0]['HARNESS_MCP_TOKEN'] != credentials[1]['HARNESS_MCP_TOKEN']
    audit = json.loads((target / 'operator' / 'deployment.json').read_text())
    assert audit['source_manifest_sha256'] == hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    assert stat.S_IMODE((target / 'operator').stat().st_mode) == 0o700
    queries = [query for query, _ in db.queries]
    assert any('NOBYPASSRLS' in query and 'NOINHERIT' in query for query in queries)
    assert sum('GRANT SELECT ON ALL TABLES' in query for query in queries) == 2
    audit_read = next(query for query in queries if 'has_table_privilege' in query and "'SELECT'" in query)
    assert "'p'" in audit_read  # Partitioned roots cannot escape the PUBLIC privilege audit.


@pytest.mark.parametrize('violation', ['read', 'write', 'create', 'function'])
def test_public_privilege_leaks_rollback_reader_before_writing_workspaces(tmp_path, monkeypatch, violation):
    db = fake_postgres(monkeypatch, violation=violation)
    manifest_path, results_path = artifact_files(tmp_path)
    target = tmp_path / 'campaigns'
    with pytest.raises(ValueError, match='PUBLIC grants'):
        preparation.prepare(target, 'service=operator', manifest_path, results_path, ['raw', 'mart'])
    assert db.rolled_back and not db.committed
    assert not target.exists()


@pytest.mark.parametrize('options', [
    {'schemas': ['dbt']}, {'schemas': ['publication']}, {'schemas': ['raw', 'raw']},
    {'campaigns': []}, {'campaigns': ['operator']}, {'campaigns': ['../escape']},
    {'publication': ('raw', 'raw', 'operator:test')},
])
def test_invalid_destinations_and_identity_collisions_fail_before_connection(tmp_path, monkeypatch, options):
    db = fake_postgres(monkeypatch)
    manifest_path, results_path = artifact_files(tmp_path)
    options = {'schemas': ['raw', 'mart'], **options}
    schemas = options.pop('schemas')
    with pytest.raises(ValueError):
        preparation.prepare(tmp_path / 'campaigns', 'service=operator', manifest_path, results_path,
                            schemas, **options)
    assert not db.connected


def test_existing_workspace_is_never_reset(tmp_path, monkeypatch):
    db = fake_postgres(monkeypatch)
    manifest_path, results_path = artifact_files(tmp_path)
    target = tmp_path / 'campaigns'
    target.mkdir()
    (target / 'knowledge.txt').write_text('preserve')
    with pytest.raises(ValueError, match='already exists'):
        preparation.prepare(target, 'service=operator', manifest_path, results_path, ['raw', 'mart'])
    assert (target / 'knowledge.txt').read_text() == 'preserve'
    assert not db.connected


def test_mismatched_artifact_database_rolls_back_before_private_credentials_are_written(tmp_path, monkeypatch):
    db = fake_postgres(monkeypatch)
    manifest_path, results_path = artifact_files(tmp_path, database='wrong_database')
    target = tmp_path / 'campaigns'
    with pytest.raises(ValueError, match='Missing dbt source mapping'):
        preparation.prepare(target, 'service=operator', manifest_path, results_path, ['raw', 'mart'])
    assert db.rolled_back
    assert not list(target.rglob('*.env.json'))
    assert not (target / 'operator' / 'deployment.json').exists()
