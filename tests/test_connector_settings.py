"""Adapter-owned relocation preserves endpoints without constructing sources."""
from pathlib import Path

import pytest

from harness.connectors import ConnectorRegistry, default_registry
from harness.connectors.contracts import resolve_local_settings
from harness.connectors.sql import SqlConnector
from harness.data.sources import Source


@pytest.mark.parametrize('settings,fields', [
    ({'driver': 'sqlite', 'location': 'records.db'}, ('location',)),
    ({'driver': 'snapshot', 'location': 'graph.json'}, ('location',)),
    ({'driver': 'dbt', 'location': 'manifest.json', 'run_results': 'results.json',
      'mappings': [{'database': 'records', 'schema': 'main', 'source': 'data'}]}, ('location', 'run_results')),
    ({'driver': 'nifi', 'location': 'flow.json'}, ('location',)),
    ({'driver': 'nifi', 'location': 'https://etl.example.invalid/nifi-api',
      'token_env': 'FLOW_READER_TOKEN', 'ca_file': 'ca.pem', 'client_certificate': 'client.pem',
      'client_key': 'key.pem'}, ('ca_file', 'client_certificate', 'client_key')),
])
def test_builtin_relocation_is_pure_and_keeps_the_same_local_coordinates(tmp_path, monkeypatch, settings, fields):
    registry = default_registry()
    original = dict(settings)
    with monkeypatch.context() as blocked:
        blocked.setattr(Path, 'open', lambda *a, **k: pytest.fail('Relocation opened a source'))
        blocked.setattr(registry, 'create', lambda *a: pytest.fail('Relocation constructed a connector'))
        resolved = registry.resolve_settings('source', settings, tmp_path)
    assert settings == original
    for field in fields:
        assert resolved[field] == str((tmp_path / settings[field]).resolve())
    if 'location' not in fields:
        assert resolved['location'] == settings['location']
    before = registry.create('source', settings, tmp_path)
    after = registry.create('source', resolved, tmp_path / 'managed-config')
    if settings['driver'] == 'nifi':
        assert before.path == after.path
        for field in fields:
            assert after.settings[field] == str((tmp_path / settings[field]).resolve())


def test_custom_resolver_preserves_driver_and_does_not_mutate_operator_input(tmp_path):
    registry = ConnectorRegistry()
    registry.register('custom', lambda *a: pytest.fail('Factory must not run'),
        resolve_settings=lambda value, root: resolve_local_settings(value, root, ('export',)))
    settings = {'driver': 'custom', 'export': 'graph.json'}
    assert registry.resolve_settings('source', settings, tmp_path)['export'] == str(tmp_path / 'graph.json')
    assert settings['export'] == 'graph.json'
    registry.register('invalid', lambda *a: None, resolve_settings=lambda value, root: {'driver': 'custom'})
    with pytest.raises(ValueError, match='preserve'):
        registry.resolve_settings('source', {'driver': 'invalid'}, tmp_path)


@pytest.mark.parametrize('value', [None, 'true', 1, [], {}])
def test_sql_view_definition_setting_requires_an_explicit_boolean(tmp_path, monkeypatch, value):
    monkeypatch.setattr(Source, 'connect', lambda *a: pytest.fail('Settings validation contacted a source'))
    with pytest.raises(ValueError, match='include_view_sql must be a boolean'):
        default_registry().create('source', {'driver': 'postgres', 'location': 'DSN_REF',
                                            'include_view_sql': value}, tmp_path)
    with pytest.raises(ValueError, match='include_view_sql must be a boolean'):
        SqlConnector(Source('source', 'postgres', 'DSN_REF'), include_view_sql=value)


def test_deployed_view_sql_is_opt_in_and_postgresql_only(tmp_path):
    registry = default_registry()
    assert registry.create('source', {'driver': 'postgres', 'location': 'DSN_REF'}, tmp_path).include_view_sql is False
    assert registry.create('source', {'driver': 'postgres', 'location': 'DSN_REF',
                                     'include_view_sql': True}, tmp_path).include_view_sql is True
    with pytest.raises(ValueError, match='only supported for PostgreSQL'):
        registry.create('source', {'driver': 'sqlite', 'location': 'records.db',
                                   'include_view_sql': True}, tmp_path)
    with pytest.raises(ValueError, match='only supported for PostgreSQL'):
        SqlConnector(Source('source', 'sqlite', 'records.db'), include_view_sql=True)
