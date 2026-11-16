"""Connector composition remains explicit and does not contact sources at startup."""
import json
import sqlite3

import pytest

from harness.app import create_app
from harness.config import Config
from harness.diagnostics import diagnose


def configure(tmp_path, content):
    path = tmp_path / 'harness.toml'
    path.write_text(content)
    return path


def metadata_snapshot(connector='workflow'):
    from harness.graph import GraphSnapshot, Node, Provenance
    return GraphSnapshot(
        connector=connector, snapshot_id='fixture-1', observed_at='2026-11-03T10:00:00Z',
        nodes=(Node(id=f'data://{connector}/catalog/orders', kind='dataset',
                    name='orders', namespace='catalog', properties={
                        'columns': [{'name': 'id', 'type': 'integer'}]},
                    provenance=Provenance(ref='fixture:catalog')),),
        edges=(),
    )


def test_snapshot_configuration_resolves_from_workspace_without_discovering(tmp_path, monkeypatch):
    from harness.connectors import MetadataSnapshotConnector
    payload = metadata_snapshot().to_dict()
    (tmp_path / 'catalog.json').write_text(json.dumps(payload))
    path = configure(tmp_path, '[sources.workflow]\ndriver="snapshot"\nlocation="catalog.json"\n')
    config = Config.load(path)
    assert config.sources['workflow']['location'] == 'catalog.json'
    calls = []
    original = MetadataSnapshotConnector.discover
    def guarded(self):
        calls.append(self.name)
        return original(self)
    monkeypatch.setattr(MetadataSnapshotConnector, 'discover', guarded)
    runtime = create_app(config)
    try:
        report = diagnose(config, runtime)
        assert report['ok']
        assert report['sources'][0]['check'] == 'file_presence_only'
        assert report['sources'][0]['discovery_tested'] is False
        assert calls == []
        # Explicit ingestion requires an explicit mutation grant and key.
        result = runtime.call('data.refresh', {'source': 'workflow'}, idempotency_key='fixture')
        assert not result.ok and result.error.code == 'permission_denied'
        assert calls == []
    finally:
        runtime.store.close()


@pytest.mark.parametrize('settings', [
    'driver="not_registered"\nlocation="ignored"',
    'driver="os.system"\nlocation="ignored"',
    'driver="snapshot"',
    'driver="snapshot"\nlocation=8',
    'driver="snapshot"\nlocation="graph.json"\nschema="public"',
    'driver="snapshot"\nlocation="graph.json"\npassword="fixture-only"',
])
def test_unknown_or_malformed_connector_configuration_is_rejected(tmp_path, settings):
    with pytest.raises(ValueError):
        Config.load(configure(tmp_path, '[sources.workflow]\n' + settings))


def test_custom_registered_metadata_connector_works_without_sql_or_fixed_driver_list(tmp_path):
    from harness.connectors import default_registry
    registry = default_registry()
    events = []

    class CustomConnector:
        capabilities = frozenset({'discover'})

        def __init__(self, name):
            self.name = name

        def discover(self):
            events.append('discover')
            return metadata_snapshot(self.name)

        def query(self, *args, **kwargs):
            raise AssertionError('This connector cannot measure SQL')

        def profile(self, *args, **kwargs):
            raise AssertionError('This connector cannot profile datasets')

    def validate(name, settings):
        if set(settings) != {'driver', 'catalog_key'} or settings['catalog_key'] != 'orders':
            raise ValueError('A fixture catalog_key is required')
        events.append('validate')

    def factory(name, settings, workspace):
        assert workspace == tmp_path
        events.append('create')
        return CustomConnector(name)

    registry.register('fixture_metadata', factory, validate_settings=validate)
    path = configure(tmp_path, '[harness]\ngrants=["read","data.write"]\n'
                     '[harness.authorization]\ntechnical_capabilities=["data.refresh"]\n'
                     '[sources.workflow]\ndriver="fixture_metadata"\ncatalog_key="orders"\n')
    config = Config.load(path, connector_registry=registry)
    assert events == ['validate']  # Loading configuration does not invoke factory/discovery.
    runtime = create_app(config, connector_registry=registry)
    try:
        assert events.count('create') == 1 and 'discover' not in events
        before_doctor = list(events)
        report = diagnose(config, runtime)
        assert report['ok']
        assert report['sources'][0]['local_requirements_met'] is None
        assert report['sources'][0]['check'] == 'not_probed'
        assert events == before_doctor
        refresh = runtime.call('data.refresh', {'source': 'workflow'}, idempotency_key='custom-1')
        assert refresh.ok, refresh.to_dict()
        assert events.count('discover') == 1
        result = runtime.call('data.investigate', {'resource': 'data://workflow/catalog/orders'})
        assert result.ok, result.to_dict()
        assert result.data['profile']['status'] == 'unavailable'
        assert result.data['profile']['reason'] == 'unsupported'
        assert result.data['profile']['row_count'] is None
        assert result.data['profile']['metrics'] == []
        assert result.data['findings'] == []
        assert events.count('discover') == 1
    finally:
        runtime.store.close()
    # Extensions must be supplied at both boundaries; TOML never loads Python code.
    with pytest.raises(ValueError):
        Config.load(path)
    with pytest.raises(ValueError):
        create_app(config)


def test_sql_sources_and_legacy_dsn_mapping_survive_connector_composition(tmp_path, monkeypatch):
    from harness.compat import LegacyBridge
    from harness.data.sources import Source
    path = configure(tmp_path, '[sources.accounting]\ndriver="postgres"\n'
                     'location="COMPOSITION_FIXTURE_DSN"\nschema="reporting"\n')
    config = Config.load(path)
    mappings = []
    original = LegacyBridge.__init__

    def inspect(self, workspace, sources=None, **kwargs):
        mappings.append(sources)
        original(self, workspace, sources=sources, **kwargs)

    def no_connect(self):
        raise AssertionError('Application composition must not open a SQL source')

    monkeypatch.setattr(LegacyBridge, '__init__', inspect)
    monkeypatch.setattr(Source, 'connect', no_connect)
    runtime = create_app(config, legacy=True)
    try:
        assert mappings == [{'accounting': 'COMPOSITION_FIXTURE_DSN'}]
        assert runtime.registry.get('legacy.km_stats')
        monkeypatch.delenv('COMPOSITION_FIXTURE_DSN', raising=False)
        assert not diagnose(config, runtime, legacy=True)['ok']
        monkeypatch.setenv('COMPOSITION_FIXTURE_DSN', 'fixture-value-must-not-be-reported')
        report = diagnose(config, runtime, legacy=True)
        assert 'fixture-value-must-not-be-reported' not in json.dumps(report)
        assert report['sources'][0]['connection_tested'] is False
    finally:
        runtime.store.close()


def test_sqlite_relative_location_still_executes_only_on_explicit_refresh(tmp_path, monkeypatch):
    path = tmp_path / 'source.sqlite3'
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE items(id INTEGER)')
    config_path = configure(tmp_path, '[harness]\ngrants=["read","data.write"]\n'
                           '[harness.authorization]\ntechnical_capabilities=["data.refresh"]\n'
                           '[sources.local]\ndriver="sqlite"\nlocation="source.sqlite3"\n')
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    runtime = create_app(Config.load(config_path))
    try:
        result = runtime.call('data.refresh', {'source': 'local'}, idempotency_key='refresh-1')
        assert result.ok, result.to_dict()
        assert 'data://local/main/items' in result.data['resources']
    finally:
        runtime.store.close()


def test_snapshot_doctor_reports_missing_file_and_does_not_parse_existing_payload(tmp_path):
    path = configure(tmp_path, '[sources.workflow]\ndriver="snapshot"\nlocation="catalog.json"\n')
    config = Config.load(path)
    runtime = create_app(config)
    try:
        missing = diagnose(config, runtime)
        assert not missing['ok'] and missing['sources'][0]['configured'] is False
        (tmp_path / 'catalog.json').write_text('This is intentionally not JSON')
        existing = diagnose(config, runtime)
        assert existing['ok']  # Presence is the only stated check, never a valid-snapshot claim.
        assert existing['sources'][0]['check'] == 'file_presence_only'
        assert existing['sources'][0]['discovery_tested'] is False
    finally:
        runtime.store.close()
