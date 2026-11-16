"""One historical name retains optional connector profiles without source SQL guessing."""
from dataclasses import replace
import sqlite3

import pytest

from harness.app import create_app
from harness.compat.measurements import CanonicalMeasurements
from harness.config import Config
from harness.data import DataService, Source
from harness.data.orchestration import initialize_catalog
from harness.graph import GraphSnapshot, Node, Provenance


def test_sqlite_profile_survives_business_facade_with_real_measurements_and_permissions(tmp_path):
    path = tmp_path / 'business.sqlite'
    with sqlite3.connect(path) as db:
        db.executescript('CREATE TABLE suppliers(id INTEGER, name TEXT); '
                         "INSERT INTO suppliers VALUES(1,'A'),(2,NULL),(3,'C');")
    config = Config(tmp_path, tmp_path / 'state', compatibility=True,
                    sources={'business': {'driver': 'sqlite', 'location': str(path)}},
                    authorization={'technical_capabilities': ['catalog.refresh']},
                    grants=('read', 'data.write', 'legacy'))
    runtime = create_app(config)
    initialize_catalog(runtime)
    args = {'schema': 'main', 'table': 'suppliers', 'db': 'business'}
    result = runtime.call('legacy.profile_table', args)
    assert result.ok, result.to_dict()
    assert result.data['format'] == 'connector_profile'
    assert result.data['row_count'] == 3
    assert result.data['non_null'] == {'id': 3, 'name': 2}
    assert result.data['scope'].startswith('Exact row count and completeness only')
    assert result.evidence_ids
    assert len(runtime.store.list_calls(result.run_id)) == 1
    # Both execution ledgers identify the historical tool, without manufacturing
    # a claim that all of its PostgreSQL-specific dimensions were computed.
    with sqlite3.connect(config.state / 'legacy/evidence.sqlite3') as db:
        assert db.execute("SELECT count(*) FROM tool_call WHERE tool='profile_table'").fetchone()[0] == 1
    denied = create_app(replace(config, grants=('read',)))
    assert denied.call('legacy.profile_table', args).error.code == 'permission_denied'


class ProfileConnector:
    capabilities = frozenset({'discover', 'profile'})

    def __init__(self, name, *, invalid=False):
        self.name, self.calls, self.invalid = name, [], invalid

    def discover(self):
        resource = f'data://{self.name}/shared/supplier'
        return GraphSnapshot(self.name, 'initial', '2026-01-01T00:00:00+00:00',
                             (Node(resource, 'dataset', 'supplier', 'shared',
                                   {'columns': [{'name': 'id', 'type': 'integer'}]}, Provenance('fixture', 'observed')),), ())

    def profile(self, resource):
        self.calls.append(resource)
        return {'resource': resource, 'row_count': -1 if self.invalid else 4,
                'columns': [{'name': 'id'}], 'non_null': {'id': 4},
                'observed_at': '2026-01-01T00:00:00+00:00'}


def service_for(tmp_path, *connectors):
    service = DataService(tmp_path / 'catalog', connectors=connectors)
    for connector in connectors:
        service.ingest(connector.discover().to_dict())
    return service


def test_queryless_profile_connector_uses_declared_profile_without_guessing_sql(tmp_path):
    connector = ProfileConnector('custom')
    adapter = CanonicalMeasurements(service_for(tmp_path, connector))
    args = {'schema': 'shared', 'table': 'supplier', 'db': 'custom'}
    assert adapter.handles('profile_table', args)
    result = adapter.call('profile_table', args)
    assert result.ok and result.data['row_count'] == 4
    assert connector.calls == ['data://custom/shared/supplier']
    assert 'sql' not in result.data


def test_default_profile_refuses_ambiguous_sources_without_measuring_either(tmp_path):
    left, right = ProfileConnector('left'), ProfileConnector('right')
    adapter = CanonicalMeasurements(service_for(tmp_path, left, right))
    args = {'schema': 'shared', 'table': 'supplier'}
    result = adapter.call('profile_table', args)
    assert not result.ok and result.error.code == 'ambiguous_database'
    assert left.calls == right.calls == []
    assert adapter.call('profile_table', {**args, 'db': 'right'}).ok
    assert left.calls == [] and len(right.calls) == 1


def test_malformed_profile_is_an_error_and_does_not_invent_missing_dimensions(tmp_path):
    connector = ProfileConnector('custom', invalid=True)
    result = CanonicalMeasurements(service_for(tmp_path, connector)).call(
        'profile_table', {'schema': 'shared', 'table': 'supplier', 'db': 'custom'})
    assert not result.ok and result.error.code == 'profile_failed'


def test_postgresql_analytical_tools_use_the_canonical_connector_route_without_connecting(tmp_path):
    service = DataService(tmp_path, [Source('warehouse', 'postgres', 'UNRESOLVED_TEST_DSN', 'silver')])
    adapter = CanonicalMeasurements(service)
    assert adapter.handles('profile_table', {'schema': 'silver', 'table': 'supplier', 'db': 'warehouse'})
    assert adapter.handles('profile_column', {'db': 'warehouse'})


@pytest.mark.parametrize('args', [{}, {'schema': 'shared', 'table': 123},
                                 {'schema': 'shared', 'table': 'supplier', 'extra': True}])
def test_profile_rejects_invalid_original_contract_before_connector(tmp_path, args):
    connector = ProfileConnector('custom')
    adapter = CanonicalMeasurements(service_for(tmp_path, connector))
    assert adapter.call('profile_table', args).error.code == 'invalid_arguments'
    assert connector.calls == []
