"""Offline source access across native, compatibility, startup, caches and replay."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import sqlite3
import threading

import pytest

from harness.access import SourceAccessDenied, SourceAccessPolicy, validate_protected_sources
from harness.app import create_app
from harness.config import Config
from harness.core import Registry, Runtime
from harness.data.orchestration import initialize_catalog
from harness.data.sources import Source


def config(tmp_path, *, compatibility=False):
    for alias in ('business', 'acceptance'):
        with sqlite3.connect(tmp_path / (alias + '.sqlite')) as db:
            db.execute('CREATE TABLE supplier(id INTEGER)')
            db.execute('INSERT INTO supplier VALUES(1)')
    return Config(tmp_path, tmp_path / 'state', sources={
        alias: {'driver': 'sqlite', 'location': str(tmp_path / (alias + '.sqlite'))}
        for alias in ('business', 'acceptance')}, protected_sources={'acceptance': 'business'},
        compatibility=compatibility,
        # This fixture isolates source-access gates; required action consent is tested independently.
        authorization={'mode': 'trusted'},
        grants=('read', 'data.write', 'access.write', 'legacy', 'legacy.write', 'legacy.approve'))


def test_native_bootstrap_skips_locked_sources_and_does_not_claim_full_readiness(tmp_path, monkeypatch):
    conf = config(tmp_path)
    opened = []
    original = Source._open_connection
    def connection(source):
        opened.append(source.name)
        return original(source)
    monkeypatch.setattr(Source, '_open_connection', connection)
    runtime = create_app(conf)
    initialize_catalog(runtime)
    assert opened and set(opened) == {'business'}
    status = runtime.call('catalog.status', {}).data
    assert status['status'] == 'restricted' and not status['initialized']
    assert status['accessible_initialized'] and status['locked_sources'] == ['acceptance']
    refused = runtime.call('data.query', {'source': 'acceptance', 'sql': 'SELECT * FROM supplier'})
    assert not refused.ok and refused.error.code == 'access_denied'
    assert set(opened) == {'business'}
    assert runtime.call('data.query', {'source': 'business', 'sql': 'SELECT * FROM supplier'}).ok
    assert runtime.call('access.activate', {'confirm': 'HERE BE DRAGONS'}, idempotency_key='open').ok
    assert runtime.call('catalog.refresh', {}, idempotency_key='discover-open').ok
    assert runtime.call('catalog.status', {}).data['initialized']
    resource = 'data://acceptance/main/supplier'
    for name, arguments in [('profile', {'resource': resource}),
                            ('investigate', {'resource': resource, 'measure': 'required'})]:
        assert runtime.call('data.' + name, arguments).ok
    assert runtime.call('access.deactivate', {}, idempotency_key='close').ok
    count = len(opened)
    for name, arguments in [('query', {'source': 'acceptance', 'sql': 'SELECT 1'}),
                            ('profile', {'resource': resource}),
                            ('investigate', {'resource': resource, 'measure': 'never'}),
                            ('refresh', {'source': 'acceptance'})]:
        result = runtime.call('data.' + name, arguments, idempotency_key='denied-' + name)
        assert not result.ok and result.error.code == 'access_denied'
    assert len(opened) == count


def test_native_permission_key_confirmation_and_replay_never_reopen_gate(tmp_path):
    conf = config(tmp_path)
    runtime = create_app(conf)
    assert runtime.call('access.activate', {'confirm': 'HERE BE DRAGONS'}).error.code == 'idempotency_required'
    assert not runtime.call('access.activate', {'confirm': 'yes'}, idempotency_key='bad').ok
    assert not runtime.call('access.status', {}).data['active']
    assert runtime.call('access.activate', {'confirm': 'HERE BE DRAGONS'}, idempotency_key='original').ok
    runtime.store.close()
    recreated = create_app(conf)
    replay = recreated.call('access.activate', {'confirm': 'HERE BE DRAGONS'}, idempotency_key='original')
    assert replay.replayed and any('inactive' in value for value in replay.warnings)
    assert not recreated.call('access.status', {}).data['active']
    readonly = create_app(replace(conf, grants=('read',)))
    assert readonly.call('access.activate', {'confirm': 'HERE BE DRAGONS'}, idempotency_key='not-authorized').error.code == 'permission_denied'


def test_standalone_gate_without_protected_sources_keeps_explicit_local_state():
    gate = SourceAccessPolicy()
    assert gate.status()['active'] is False
    assert gate.allowed('business') is True
    assert gate.activate('HERE BE DRAGONS')['active'] is True
    assert gate.active is True
    assert gate.deactivate()['active'] is False


@pytest.mark.parametrize('protected', [False, True])
def test_empty_product_actor_access_status_native_and_compat_need_no_worker(tmp_path, monkeypatch, protected):
    from harness.compat import LegacyBridge
    from harness.product.store import ProductStore

    product = ProductStore(tmp_path / 'product', clock=lambda: 1000)
    product.ensure_workspace('main', 'client-a', 'alice', sources=('business', 'acceptance'))
    gate = SourceAccessPolicy({'acceptance': 'business'} if protected else {})
    gate.require_actor_scope()
    registry = Registry()
    gate.register(registry)
    bridge = LegacyBridge(tmp_path / 'workspace', access_policy=gate)
    monkeypatch.setattr(bridge, '_invoke', lambda *a, **kw: pytest.fail('Empty protected scope started a worker'))
    bridge.register(registry)
    runtime = Runtime(registry, grants=('read', 'access.write', 'legacy', 'legacy.write'))
    try:
        with gate.actor_scope(store=product, workspace_id='main', user_id='alice',
                              sources=('business',), expires_at=1300):
            for prefix in ('access.', 'legacy.preprod_'):
                activated = runtime.call(prefix + 'activate', {'confirm': 'HERE BE DRAGONS'},
                                         idempotency_key=prefix + 'open')
                assert activated.ok
                closed = runtime.call(prefix + 'deactivate', {}, idempotency_key=prefix + 'close')
                assert closed.ok
                status = runtime.call(prefix + 'status', {})
                assert status.ok
                for result in (activated, closed, status):
                    data = result.data['data'] if prefix.startswith('legacy.') else result.data
                    assert data['active'] is False
                    assert data['protected_sources'] == []
                    if prefix.startswith('legacy.'):
                        assert data['status'] == 'not_configured'
                        assert result.data['meta']['executed'] is False
                replay = runtime.call(prefix + 'activate', {'confirm': 'HERE BE DRAGONS'},
                                      idempotency_key=prefix + 'open')
                assert replay.ok and replay.replayed
                assert any('inactive' in warning for warning in replay.warnings)
                bad = runtime.call(prefix + 'activate', {'confirm': 'yes'},
                                   idempotency_key=prefix + 'bad')
                assert not bad.ok
                missing_key = runtime.call(prefix + 'activate', {'confirm': 'HERE BE DRAGONS'})
                assert missing_key.error.code == 'idempotency_required'
            assert gate.allowed('business') is True
            if protected:
                assert gate.allowed('acceptance') is False
            runtime.grants = frozenset(('read', 'legacy'))
            for capability in ('access.activate', 'legacy.preprod_activate'):
                denied = runtime.call(capability, {'confirm': 'HERE BE DRAGONS'},
                                      idempotency_key=capability + 'denied')
                assert denied.error.code == 'permission_denied'
        assert gate._active is False
    finally:
        runtime.store.close()
        product.close()


def test_runtime_guard_precedes_even_an_explicit_measurement_cache(tmp_path):
    from harness.data import DataService
    from harness.core import Capability
    gate = SourceAccessPolicy({'acceptance': 'business'})
    calls = []
    registry = Registry()
    registry.register(Capability('measure', 'measure', lambda a, c: calls.append(1) or {'measured': True},
        cache_ttl=300, execution_guard=lambda a: gate.operation(('acceptance',))))
    runtime = Runtime(registry)
    gate.activate('HERE BE DRAGONS')
    assert runtime.call('measure', {}).ok
    assert runtime.call('measure', {}).cached
    gate.deactivate()
    denied = runtime.call('measure', {})
    assert not denied.ok and not denied.cached and len(calls) == 1
    # Lower-level source access refuses before path/credentials/driver I/O.
    service = DataService(tmp_path, [Source('acceptance', 'postgres', 'NONEXISTENT_GATE_TEST_DSN')], access_policy=gate)
    with pytest.raises(SourceAccessDenied):
        service.sources['acceptance'].query('SELECT 1')


def test_public_operations_remain_parallel_and_closing_waits_for_protected_reader():
    gate = SourceAccessPolicy({'acceptance': 'business'})
    gate.activate('HERE BE DRAGONS')
    entered, release, closing = threading.Event(), threading.Event(), threading.Event()
    def protected_read():
        with gate.operation(('acceptance',)):
            entered.set()
            assert release.wait(3)
    def close():
        closing.set()
        gate.deactivate()
    with ThreadPoolExecutor(max_workers=3) as pool:
        reader = pool.submit(protected_read)
        assert entered.wait(1)
        closer = pool.submit(close)
        assert closing.wait(1)
        # An unrelated source must complete while the protected call is blocked.
        def public_read():
            with gate.operation(('business',)):
                return True
        assert pool.submit(public_read).result(timeout=1)
        assert not closer.done()
        release.set()
        reader.result(timeout=1)
        closer.result(timeout=1)
    assert not gate.active


def test_protected_parallel_threads_do_not_deadlock():
    gate = SourceAccessPolicy({'acceptance': 'business'})
    gate.activate('HERE BE DRAGONS')
    def child():
        with gate.operation(('acceptance',)):
            return True
    with gate.operation(('acceptance',)):
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(child).result(timeout=1)


@pytest.mark.parametrize('mapping', [{'unknown': 'business'}, {'acceptance': 'unknown'},
    {'acceptance': 'acceptance'}, {'acceptance': 'business', 'business': 'acceptance'}, []])
def test_invalid_protection_configuration_is_rejected(mapping):
    with pytest.raises(ValueError):
        validate_protected_sources(mapping, {'business': {}, 'acceptance': {}})


def test_protected_alias_cannot_share_an_unprotected_sql_connection():
    with pytest.raises(ValueError, match='share'):
        validate_protected_sources({'acceptance': 'business'}, {
            alias: {'driver': 'postgres', 'location': 'SAME_DSN'} for alias in ('business', 'acceptance')})


def test_compat_uses_one_gate_native_reads_and_activation_replay(tmp_path):
    conf = config(tmp_path, compatibility=True)
    runtime = create_app(conf)
    assert runtime.call('legacy.preprod_activate', {'confirm': 'HERE BE DRAGONS'}, idempotency_key='open').ok
    assert runtime.call('data.query', {'source': 'acceptance', 'sql': 'SELECT 1'}).ok
    assert runtime.call('legacy.preprod_deactivate', {}, idempotency_key='close').ok
    assert not runtime.call('data.query', {'source': 'acceptance', 'sql': 'SELECT 1'}).ok
    replay = runtime.call('legacy.preprod_activate', {'confirm': 'HERE BE DRAGONS'}, idempotency_key='open')
    assert replay.replayed and any('inactive' in warning for warning in replay.warnings)
    assert 'INACTIVE' in runtime.call('legacy.preprod_status', {}).data['text']
    runtime.store.close()
    recreated = create_app(conf)
    replay = recreated.call('legacy.preprod_activate', {'confirm': 'HERE BE DRAGONS'}, idempotency_key='open')
    assert replay.replayed and any('inactive' in warning for warning in replay.warnings)
    assert not recreated.call('data.query', {'source': 'acceptance', 'sql': 'SELECT 1'}).ok


def pg_bridge(tmp_path):
    from harness.compat import LegacyBridge
    from harness.data import DataService
    gate = SourceAccessPolicy({'acceptance': 'business'})
    service = DataService(tmp_path / 'catalog', [Source('business', 'postgres', 'BUSINESS_GATE_TEST_DSN', 'gold'),
        Source('acceptance', 'postgres', 'ACCEPTANCE_GATE_TEST_DSN', 'recette')], access_policy=gate)
    bridge = LegacyBridge(tmp_path, {key: source.location for key, source in service.sources.items()},
                          data_service=service, access_policy=gate)
    return bridge, gate


@pytest.mark.parametrize('name,arguments', [
    ('execute_sql', {'sql': 'SELECT 1', 'db': 'acceptance'}),
    ('execute_sql_batch', {'db': 'business', 'queries': [{'sql': 'SELECT 1'}, {'sql': 'SELECT 2', 'db': 'acceptance'}]}),
    ('audit_table', {'schema': 'recette', 'table': 'supplier'}),
    ('profile_table', {'schema': 'recette', 'table': 'supplier'}),
    ('check_scd2_consistency', {'schema': 'recette', 'table': 'supplier', 'code_column': 'id'}),
])
def test_compat_denies_resolved_alias_and_mixed_batches_before_worker(tmp_path, monkeypatch, name, arguments):
    bridge, gate = pg_bridge(tmp_path)
    monkeypatch.setattr(bridge, '_invoke', lambda *a, **kw: pytest.fail('worker started before access denial'))
    result = bridge.call(name, arguments)
    assert not result.ok and result.error.code == 'access_denied'


def test_protected_knowledge_writes_never_retarget_production(tmp_path):
    conf = config(tmp_path, compatibility=True)
    runtime = create_app(conf)
    runtime.call('legacy.preprod_activate', {'confirm': 'HERE BE DRAGONS'}, idempotency_key='open')
    assert runtime.call('catalog.refresh', {}, idempotency_key='discover').ok
    resource = 'data://acceptance/main/supplier'
    native = runtime.call('data.annotate', {'resource': resource, 'text': 'test', 'provenance': 'test'}, idempotency_key='native-note')
    legacy = runtime.call('legacy.doc_add', {'db': 'acceptance', 'scope': 'table', 'schema_name': 'main',
        'table_name': 'supplier', 'category': 'warning', 'content': 'test'}, idempotency_key='legacy-note')
    assert not native.ok and not legacy.ok
    with sqlite3.connect(conf.state / 'data/catalog.sqlite3') as db:
        assert db.execute('SELECT count(*) FROM annotations').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM data_annotations').fetchone()[0] == 0


@pytest.mark.parametrize('variant', ['dot', 'relative', 'symlink', 'hardlink'])
def test_sqlite_alias_identity_is_checked_after_resolution(tmp_path, variant):
    import os
    original = tmp_path / 'source.sqlite'
    original.touch()
    alternate = tmp_path / 'alternate.sqlite'
    if variant == 'symlink':
        alternate.symlink_to(original)
    elif variant == 'hardlink':
        os.link(original, alternate)
    elif variant == 'dot':
        alternate = str(tmp_path) + '/./source.sqlite'
    else:
        alternate = 'source.sqlite'
    sources = {'business': {'driver': 'sqlite', 'location': str(original)},
               'acceptance': {'driver': 'sqlite', 'location': str(alternate)}}
    with pytest.raises(ValueError, match='share'):
        validate_protected_sources({'acceptance': 'business'}, sources, tmp_path)


def test_no_protection_is_inferred_from_a_historical_source_name(tmp_path):
    source = tmp_path / 'source.sqlite'
    source.touch()
    conf = Config(tmp_path, tmp_path / 'state', compatibility=True, grants=('read', 'legacy'),
                  sources={'dwh_preprod': {'driver': 'sqlite', 'location': str(source)}})
    runtime = create_app(conf)
    assert runtime.call('data.query', {'source': 'dwh_preprod', 'sql': 'SELECT 1'}).ok
    status = runtime.call('legacy.preprod_status', {}).data['text']
    assert 'aucune source protégée configurée' in status
    assert 'production uniquement' not in status


def test_compat_inflight_worker_holds_gate_until_completion_without_blocking_public(tmp_path, monkeypatch):
    from harness.core import Result
    bridge, gate = pg_bridge(tmp_path)
    gate.activate('HERE BE DRAGONS')
    entered, release, closing = threading.Event(), threading.Event(), threading.Event()
    def invoke(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return Result(data={'format': 'tool_result', 'schema_version': 1,
            'tool': 'execute_sql', 'family': 'query', 'status': 'completed',
            'data': {}, 'blocks': [{'index': 0, 'label': 'fixture', 'status': 'completed',
                'columns': ['value'], 'rows': [[1]], 'total': 1, 'truncated': False}],
            'meta': {'executed': True, 'coverage': {}, 'scope': {}, 'limitations': [],
                     'claim_availability': {'schema_version': 1, 'claims': {'observation': True}}},
            'text': 'measured'})
    monkeypatch.setattr(bridge.queries, 'call', invoke)
    def close():
        closing.set()
        return gate.deactivate()
    with ThreadPoolExecutor(max_workers=3) as pool:
        reader = pool.submit(bridge.call, 'execute_sql', {'db': 'acceptance', 'sql': 'SELECT 1'})
        assert entered.wait(1)
        closer = pool.submit(close)
        assert closing.wait(1)
        assert not closer.done()
        def public():
            with gate.operation(('business',)):
                return True
        assert pool.submit(public).result(timeout=1)
        release.set()
        assert reader.result(timeout=1).ok
        assert not closer.result(timeout=1)['active']


def test_protected_monitoring_is_checked_before_worker_or_cache(tmp_path, monkeypatch):
    bridge, _ = pg_bridge(tmp_path)
    bridge.quality_monitoring = {'business': {'source': 'acceptance'}}
    monkeypatch.setattr(bridge, '_invoke', lambda *a, **kw: pytest.fail('monitoring worker reached'))
    denied = bridge.call('quality_overview', {'db': 'business'})
    assert not denied.ok and denied.error.code == 'access_denied'


def test_activation_during_metadata_refresh_cannot_add_an_unleased_protected_source(tmp_path):
    """An admitted public refresh must not grow its access scope while it runs."""
    from harness.data import DataService
    from harness.data.orchestration import CatalogOrchestrator
    from harness.graph import GraphSnapshot

    entered_public = threading.Event()
    release_public = threading.Event()
    observed = []

    class MetadataConnector:
        capabilities = frozenset({'discover'})

        def __init__(self, name):
            self.name = name

        def discover(self):
            observed.append(self.name)
            if self.name == 'business':
                entered_public.set()
                if not release_public.wait(3):
                    raise AssertionError('Test did not release the public observation')
            return GraphSnapshot(self.name, 'fixture', '2026-11-03T10:00:00Z', (), ())

    access = SourceAccessPolicy({'acceptance': 'business'})
    service = DataService(tmp_path / 'catalog', access_policy=access,
                          connectors=[MetadataConnector('business'), MetadataConnector('acceptance')])
    catalog = CatalogOrchestrator(service, {})
    registry = Registry()
    catalog.register(registry)
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite3', grants=('read', 'data.write'))
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(runtime.call, 'catalog.refresh', {}, idempotency_key='initial')
            assert entered_public.wait(2)
            access.activate('HERE BE DRAGONS')
            release_public.set()
            first = pending.result(timeout=3)
        assert observed == ['business']
        # A changed scope cannot produce a false "fully initialized" receipt.
        assert not first.ok and first.error.code == 'catalog_publication_failed'
        with service._connect() as db:
            assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0] == 0
        assert not catalog.status()['initialized']
        retried = runtime.call('catalog.refresh', {}, idempotency_key='explicit-new-refresh')
        assert retried.ok
        assert observed == ['business', 'business', 'acceptance']
        assert catalog.status()['initialized']
    finally:
        release_public.set()
        runtime.store.close()
