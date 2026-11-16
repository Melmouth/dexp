from dataclasses import replace
import json
import sqlite3

import pytest

from harness.app import create_app
from harness.config import Config
from harness.core import Capability, Failure, Registry, Result, Runtime
from harness.data import DataService, Source
from harness.data.orchestration import CatalogOrchestrator, initialize_catalog


def prepared(tmp_path):
    sources = []
    for name in ('one', 'two'):
        path = tmp_path / (name + '.db')
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE suppliers(id INTEGER PRIMARY KEY, name TEXT)')
        sources.append(Source(name, 'sqlite', str(path)))
    service = DataService(tmp_path / 'catalog', sources)
    orchestrator = CatalogOrchestrator(service, {'sources': [s.name for s in sources]})
    registry = Registry()
    service.register(registry)
    orchestrator.register(registry)
    return service, orchestrator, Runtime(registry, grants=('read', 'data.write'))


def test_refresh_is_one_authorized_idempotent_atomic_operation_and_preserves_knowledge(tmp_path):
    service, catalog, runtime = prepared(tmp_path)
    assert catalog.status()['status'] == 'uninitialized'
    assert runtime.call('catalog.refresh', {}).error.code == 'idempotency_required'
    first = runtime.call('catalog.refresh', {}, idempotency_key='initial')
    assert first.ok and first.data['catalog']['status'] == 'ready'
    assert first.data['catalog']['resources_by_kind']['dataset'] == 2
    assert 'connector' not in json.dumps(first.data)
    note = service.annotate('data://one/main/suppliers', 'Known limitation', provenance='human review')
    second = runtime.call('catalog.refresh', {}, idempotency_key='another-observation')
    assert second.ok and second.data['catalog']['knowledge']['annotations'] == 1
    assert service.investigate('data://one/main/suppliers', measure='never')['annotations'][0]['id'] == note['id']
    before = len(service.snapshots()['snapshots'])
    assert runtime.call('catalog.refresh', {}, idempotency_key='another-observation').replayed
    assert len(service.snapshots()['snapshots']) == before


def test_failed_discovery_publishes_nothing_and_does_not_disclose_exception_text(tmp_path, monkeypatch):
    service, catalog, runtime = prepared(tmp_path)
    def fail():
        raise RuntimeError('private credential-shaped diagnostics')
    monkeypatch.setattr(service.connector_registry.get('two'), 'discover', fail)
    failed = runtime.call('catalog.refresh', {}, idempotency_key='failed-discovery')
    assert not failed.ok and failed.error.code == 'catalog_discovery_failed'
    assert not failed.data['published'] and catalog.status()['status'] == 'uninitialized'
    assert not service.search()['matches']
    assert 'private credential' not in json.dumps(failed.to_dict())


def test_projection_failure_rolls_back_all_producers_and_derived_search(tmp_path, monkeypatch):
    service, catalog, runtime = prepared(tmp_path)
    original = service._project_graph
    def project(db, snapshot, receipt):
        original(db, snapshot, receipt)
        if snapshot.connector == 'two':
            raise ValueError('forced second projection failure')
    monkeypatch.setattr(service, '_project_graph', project)
    failed = runtime.call('catalog.refresh', {}, idempotency_key='failed-publication')
    assert not failed.ok and failed.error.code == 'catalog_publication_failed'
    assert catalog.status()['status'] == 'uninitialized'
    with service._connect() as db:
        assert db.execute('SELECT count(*) FROM resources').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0] == 0
    assert service.search('supplier')['matches'] == []


def test_startup_checks_complete_configuration_and_does_not_replay_stale_initialization(tmp_path, monkeypatch):
    service, catalog, runtime = prepared(tmp_path)
    service.refresh('one')
    assert catalog.status()['status'] == 'partial'
    assert initialize_catalog(runtime).ok
    assert catalog.status()['initialized']
    for source in service.connector_registry:
        monkeypatch.setattr(source, 'discover', lambda: pytest.fail('An initialized catalog needs no startup scan'))
    assert initialize_catalog(runtime).ok
    changed = CatalogOrchestrator(service, {'different': 'configuration'})
    assert changed.status()['status'] == 'partial'


def test_startup_missing_permission_fails_visibly_before_serving(tmp_path):
    service, catalog, runtime = prepared(tmp_path)
    runtime.grants = frozenset({'read'})
    with pytest.raises(RuntimeError, match='permission_denied'):
        initialize_catalog(runtime)
    assert catalog.status()['status'] == 'uninitialized'


def test_composition_never_contacts_sources_even_when_startup_is_configured(tmp_path, monkeypatch):
    (tmp_path / 'harness.toml').write_text('''[harness]
bootstrap_catalog=true
[sources.db]
driver="postgres"
location="NOT_SET"
''')
    config = Config.load(tmp_path / 'harness.toml')
    monkeypatch.setattr(Source, 'connect', lambda *args: pytest.fail('Composition must not connect'))
    runtime = create_app(config)
    assert runtime.call('catalog.status', {}).data['status'] == 'uninitialized'


@pytest.mark.parametrize('previous_publication', [False, True])
def test_incomplete_discovery_is_an_error_and_preserves_the_entire_previous_publication(
        tmp_path, monkeypatch, previous_publication):
    service, catalog, runtime = prepared(tmp_path)
    if previous_publication:
        assert runtime.call('catalog.refresh', {}, idempotency_key='baseline').ok
        service.annotate('data://one/main/suppliers', 'Retained knowledge', provenance='human review')
    before_status = catalog.status()
    with service._connect() as db:
        before = '\n'.join(db.iterdump())
    # The first producer changes its schema. A later producer returns a valid
    # partial snapshot; neither change may enter the last coherent publication.
    with sqlite3.connect(service.sources['one'].location) as db:
        db.execute('ALTER TABLE suppliers ADD COLUMN should_not_publish TEXT')
    producer = service.connector_registry.get('two')
    discover = producer.discover
    monkeypatch.setattr(producer, 'discover', lambda: replace(discover(), complete=False))
    failed = runtime.call('catalog.refresh', {}, idempotency_key='incomplete')
    assert not failed.ok and failed.error.code == 'catalog_discovery_incomplete'
    assert failed.data['published'] is False and failed.data['catalog'] == before_status
    with service._connect() as db:
        assert '\n'.join(db.iterdump()) == before
    assert catalog.status() == before_status
    assert service.search('should_not_publish')['matches'] == []


def test_startup_rejects_a_partial_snapshot_instead_of_serving_an_uninitialized_catalog(tmp_path, monkeypatch):
    service, catalog, runtime = prepared(tmp_path)
    producer = service.connector_registry.get('two')
    discover = producer.discover
    monkeypatch.setattr(producer, 'discover', lambda: replace(discover(), complete=False))
    with pytest.raises(RuntimeError, match='catalog_discovery_incomplete'):
        initialize_catalog(runtime)
    assert catalog.status()['initialized'] is False
    assert service.search()['matches'] == []
    with service._connect() as db:
        assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0] == 0


@pytest.mark.parametrize('reported', [
    {'status': 'uninitialized', 'initialized': False},
    {'status': 'partial', 'initialized': False},
    {'status': 'ready', 'initialized': False},
])
def test_startup_rechecks_state_even_when_refresh_reports_success(reported):
    registry = Registry()
    calls = []
    registry.register(Capability('catalog.status', 'status', lambda args, context: reported))
    def refresh(args, context):
        calls.append(context.run_id)
        return {'published': True, 'catalog': {'status': 'ready', 'initialized': True}}
    registry.register(Capability('catalog.refresh', 'refresh', refresh, read_only=False, permission='data.write'))
    runtime = Runtime(registry, grants=('read', 'data.write'))
    with pytest.raises(RuntimeError, match='catalog_not_ready'):
        initialize_catalog(runtime)
    assert len(calls) == 1
    assert runtime.store.get_run(calls[0])['status'] == 'completed'


def test_startup_reports_failed_post_refresh_status_and_closes_the_run():
    registry = Registry()
    observed_calls = []
    def status(args, context):
        observed_calls.append(context.run_id)
        if len(observed_calls) == 1:
            return {'status': 'uninitialized', 'initialized': False}
        return Result(ok=False, error=Failure('status_unavailable', 'Status unavailable'))
    registry.register(Capability('catalog.status', 'status', status))
    registry.register(Capability('catalog.refresh', 'refresh', lambda args, context: {'published': True},
                                 read_only=False, permission='data.write'))
    runtime = Runtime(registry, grants=('read', 'data.write'))
    with pytest.raises(RuntimeError, match='status_unavailable'):
        initialize_catalog(runtime)
    assert len(observed_calls) == 2 and len(set(observed_calls)) == 1
    assert runtime.store.get_run(observed_calls[0])['status'] == 'completed'


def test_an_unconfigured_catalog_remains_an_explicit_supported_startup(tmp_path):
    service = DataService(tmp_path / 'catalog')
    catalog = CatalogOrchestrator(service, {})
    registry = Registry()
    catalog.register(registry)
    runtime = Runtime(registry, grants=('read',))
    result = initialize_catalog(runtime)
    assert result.ok and result.data['status'] == 'unconfigured'
    assert result.data['initialized'] is False


def test_publication_readiness_guard_rolls_back_even_valid_complete_observations(tmp_path, monkeypatch):
    service, catalog, runtime = prepared(tmp_path)
    original_status = catalog.status
    def incomplete_state(connection=None):
        result = original_status(connection)
        if connection is not None:
            return {**result, 'status': 'partial', 'initialized': False}
        return result
    monkeypatch.setattr(catalog, 'status', incomplete_state)
    failed = runtime.call('catalog.refresh', {}, idempotency_key='incomplete-publication')
    assert not failed.ok and failed.error.code == 'catalog_publication_failed'
    assert failed.data['published'] is False
    with service._connect() as db:
        assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM catalog_runtime_state').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM resources').fetchone()[0] == 0
    assert service.search('supplier')['matches'] == []
