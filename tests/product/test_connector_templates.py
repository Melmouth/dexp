"""Deployable templates use existing local sources and the real operator runtime."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from harness.config import Config
from harness.connectors import ConnectorRegistry
from harness.graph import GraphSnapshot, Node, Provenance
from harness.product.config import ProductConfig, Workspace
from harness.product.connector_templates import prepare_workspace
from harness.product.runtime_bridge import RuntimeBridge
from harness.product_admin import initialize_catalog
from harness.product_cli import main


def source_files(tmp_path, *, producer='data', dataset_source='data'):
    database = tmp_path / 'existing.sqlite3'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE records(id INTEGER PRIMARY KEY, value INTEGER)')
        db.execute('INSERT INTO records VALUES(1, 42)')
    snapshot = tmp_path / 'existing.json'
    snapshot.write_text(GraphSnapshot(producer, 'v1', datetime.now(timezone.utc).isoformat(), (
        Node(f'data://{dataset_source}/main/records', 'dataset', 'records', 'main',
             {'columns': [{'name': 'id', 'type': 'integer'}, {'name': 'value', 'type': 'integer'}]},
             Provenance('fixture:canonical-export', 'declared')),
    ), ()).canonical_json())
    return database, snapshot


@pytest.mark.parametrize('template', ['sqlite', 'snapshot', 'sqlite-snapshot'])
def test_templates_initialize_and_measure_only_their_declared_capabilities(tmp_path, template):
    database, snapshot = source_files(tmp_path, producer='flow' if template == 'sqlite-snapshot' else 'data')
    original = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (database, snapshot)}
    output = tmp_path / 'workspace'
    result = prepare_workspace(template=template, output=output,
        source=snapshot if template == 'snapshot' else database,
        metadata_source=snapshot if template == 'sqlite-snapshot' else None)
    base = Config.load(output / 'harness.toml')
    assert base.compatibility and not base.bootstrap_catalog and base.authorization.mode == 'required'
    assert not base.state.exists() and not result['sources_collected'] and result['models_called'] == 0
    fragment = json.loads((output / 'workspace.json').read_text())
    server = tmp_path / 'server.json'
    server.write_text(json.dumps({'state': str(tmp_path / 'product-state'),
        'issuer': 'https://identity.example.invalid', 'audience': 'fixture',
        'jwks_url': 'https://identity.example.invalid/jwks', 'workspaces': [fragment]}))
    report = initialize_catalog(server, 'business', confirm_source_access=True)
    assert report['initialized'] and report['models_called'] == 0 and not report['source_services_started']
    config = ProductConfig.load(server)
    bridge = RuntimeBridge(config)
    try:
        runtime = bridge.runtime(config.workspace('business'))
        assert runtime.call('data.search', {'query': 'records'}).ok
        query = runtime.call('data.query', {'source': 'data', 'sql': 'SELECT value FROM records'})
        if template == 'snapshot':
            assert not query.ok and query.error.code == 'invalid_data_request'
        else:
            assert query.ok and query.data['rows'] == [[42]]
    finally:
        bridge.close()
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in original} == original


def test_prepare_cli_never_constructs_a_source_or_reads_token_values(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ConnectorRegistry, 'create', lambda *a: pytest.fail('Preparation constructed a source'))
    monkeypatch.setenv('FLOW_READER_TOKEN', 'private-value-must-not-be-copied')
    output = tmp_path / 'live'
    assert main(['prepare-workspace', '--template', 'nifi-live', '--source', 'https://etl.example.invalid/nifi-api',
        '--source-name', 'flow', '--output', str(output), '--token-env', 'FLOW_READER_TOKEN',
        '--sql-dialect', 'sqlite', '--root-group', 'root', '--source-namespace', 'client/reader/scope']) == 0
    assert 'private-value-must-not-be-copied' not in capsys.readouterr().out
    assert all('private-value-must-not-be-copied' not in path.read_text()
               for path in output.iterdir() if path.is_file())
    assert Config.load(output / 'harness.toml').sources['flow']['location'].startswith('https://')
    with pytest.raises(ValueError, match='new directory'):
        prepare_workspace(template='sqlite', source=tmp_path / 'missing', output=output)
    with pytest.raises(FileNotFoundError):
        prepare_workspace(template='sqlite', source=tmp_path / 'missing', output=tmp_path / 'new')
    assert not (tmp_path / 'missing').exists() and not (tmp_path / 'new').exists()


def test_nifi_export_uses_existing_file_without_reading_its_content(tmp_path, monkeypatch):
    source = tmp_path / 'flow.json'
    source.write_text('Source bytes are not read by configuration preparation.')
    from harness.connectors.nifi import NiFiConnector
    monkeypatch.setattr(NiFiConnector, 'discover', lambda *a: pytest.fail('Preparation collected metadata'))
    result = prepare_workspace(template='nifi-export', source=source, output=tmp_path / 'workspace',
        source_namespace='client/export/scope', sql_dialect='sqlite')
    assert result['prepared'] and not result['sources_collected']
    assert source.read_text() == 'Source bytes are not read by configuration preparation.'
