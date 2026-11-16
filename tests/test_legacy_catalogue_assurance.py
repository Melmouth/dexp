"""Legacy freshness uses recorded server assurance in one exact call window."""
import json
import os
import time
from types import SimpleNamespace

import pytest

from harness.compat import catalogue_assurance
from harness.telemetry import demonstrability_score as scorer
from harness.core import Capability, Registry, Result, Runtime, Store

from test_historical_assessment_window import historical_ledger  # noqa: F401


def freshness(report):
    assert len(report.dimensions) == 5
    return next(dimension for dimension in report.dimensions if dimension.name == 'freshness')


def record(ledger, call, *, tool='describe_schema', session='run'):
    ledger.record_tool_call(tool, {'db': 'business', 'schema': 'main'}, 'ok',
        call_id=call, session_id=session, strict=True)


@pytest.fixture
def relevance(monkeypatch):
    from harness.data import catalog_freshness
    monkeypatch.setattr(catalog_freshness, 'catalog_context_required',
        lambda name: name in ('legacy.describe_schema', 'legacy.execute_sql'), raising=False)
    return catalog_freshness


def envelope(call='observed', *, state='verified', complete=True, cached=False, run='run'):
    return {'schema_version': 1, 'run_id': run, 'complete': complete, 'records': {call: {
        'call_id': call, 'capability': 'legacy.describe_schema', 'finished_at': 1000.0,
        'cached': cached, 'replayed': False, 'classification': {'state': state,
            'sources_used': ['business'], 'reason': 'frozen_observation',
            'oldest_checked_at': '1970-01-01T00:16:00+00:00', 'age_seconds': 40.0}}}}


def test_historical_global_cache_ages_cannot_establish_catalogue_assurance(historical_ledger):
    record(historical_ledger, 'observed')
    report = scorer.collect_from_ledger('run', column_index_age_hours=0, etl_snapshot_age_hours=0)
    dimension = freshness(report)
    assert dimension.measured is False and dimension.verdict == 'N/A'
    assert 'historique' in dimension.details[0]


def test_provider_receives_exact_captured_cursor_window_even_when_more_calls_arrive(historical_ledger, relevance):
    ledger = historical_ledger
    record(ledger, 'cursor')
    record(ledger, 'observed')
    record(ledger, 'foreign', session='another-run')
    captured = []
    def provider(rows):
        captured.extend(row['call_id'] for row in rows)
        record(ledger, 'arrived-later')
        return catalogue_assurance.classify_window(rows, envelope(), run_id='run')
    report = scorer.collect_from_ledger('run', since_call_id='cursor', catalog_freshness_provider=provider)
    assert captured == ['observed'] and report.calls_in_window == 1 and report.last_call_id == 'observed'
    dimension = freshness(report)
    assert dimension.measured is True and dimension.score == 100.0


@pytest.mark.parametrize('change', ['missing', 'partial', 'foreign', 'cached', 'wrong-capability'])
def test_partial_foreign_and_cached_receipts_never_refresh_a_window(historical_ledger, relevance, change):
    record(historical_ledger, 'observed')
    values = envelope()
    if change == 'missing': values['records'] = {}
    elif change == 'partial': values['complete'] = False
    elif change == 'foreign': values['run_id'] = 'another-run'
    elif change == 'cached': values['records']['observed']['cached'] = True
    else: values['records']['observed']['capability'] = 'legacy.execute_sql'
    report = scorer.collect_from_ledger('run', catalog_freshness_provider=lambda rows:
        catalogue_assurance.classify_window(rows, values, run_id='run'))
    assert freshness(report).measured is False


def test_stale_assurance_stays_stale_and_non_catalogue_calls_do_not_change_it(historical_ledger, relevance):
    record(historical_ledger, 'observed')
    record(historical_ledger, 'usage', tool='usage_report')
    record(historical_ledger, 'rules', tool='km_lookup')
    report = scorer.collect_from_ledger('run', catalog_freshness_provider=lambda rows:
        catalogue_assurance.classify_window(rows, envelope(state='stale'), run_id='run'))
    dimension = freshness(report)
    assert dimension.measured is True and dimension.verdict == 'CRITIQUE' and dimension.score == 0


def test_parent_journal_map_is_run_scoped_bounded_and_contains_no_result_body(relevance, monkeypatch):
    seen = []
    def classify(call):
        seen.append((call['id'], call['finished_at']))
        return {'state': 'verified', 'sources_used': ['business'], 'reason': 'fixture',
            'oldest_checked_at': None, 'age_seconds': 0, 'body': 'PRIVATE_RESULT_BODY'}
    monkeypatch.setattr(relevance, 'classify_catalog_call', classify, raising=False)
    registry = Registry()
    registry.register(Capability('legacy.describe_schema', 'Metadata', lambda args, ctx:
        Result(data={'body': 'PRIVATE_RESULT_BODY'}, methodology={'catalog_freshness': {'state': 'verified'}})))
    runtime = Runtime(registry)
    try:
        first = runtime.call('legacy.describe_schema', {})
        runtime.call('legacy.describe_schema', {})
        receipt = catalogue_assurance.runtime_receipts(runtime.store, first.run_id)
        assert receipt['complete'] and set(receipt['records']) == {first.call_id}
        assert seen == [(first.call_id, receipt['records'][first.call_id]['finished_at'])]
        assert 'PRIVATE_RESULT_BODY' not in json.dumps(receipt)
        monkeypatch.setattr(catalogue_assurance, 'MAX_WIRE_BYTES', 128)
        limited = catalogue_assurance.runtime_receipts(runtime.store, first.run_id)
        assert limited['complete'] is False and limited['records'] == {}
    finally:
        runtime.store.close()


@pytest.mark.parametrize('bound', ['MAX_ROW_BYTES', 'MAX_READ_BYTES'])
def test_large_utf8_arguments_are_bounded_before_classification(relevance, monkeypatch, bound):
    classified = []
    monkeypatch.setattr(relevance, 'classify_catalog_call', lambda call: classified.append(call) or
        {'state': 'verified'}, raising=False)
    registry = Registry()
    registry.register(Capability('legacy.describe_schema', 'Metadata', lambda args, ctx: Result(
        data={}, methodology={'catalog_freshness': {'state': 'verified'}})))
    runtime = Runtime(registry)
    try:
        call = runtime.call('legacy.describe_schema', {'sql': '界' * 1000})
        assert call.ok
        monkeypatch.setattr(catalogue_assurance, bound, 2000)
        receipt = catalogue_assurance.runtime_receipts(runtime.store, call.run_id)
        assert classified == [] and receipt['records'] == {}
        if bound == 'MAX_READ_BYTES':
            assert receipt['complete'] is False
    finally:
        runtime.store.close()


def test_assessment_injects_trusted_provider_inside_the_same_ledger_capture(historical_ledger, relevance, monkeypatch,tmp_path):
    from harness.compat.auxiliary import CanonicalAuxiliary
    from harness.access import SourceAccessPolicy
    from harness.telemetry.context import TelemetryContext,context_scope
    record(historical_ledger,'observed')
    monkeypatch.setattr(catalogue_assurance,'runtime_receipts',lambda *args:envelope())
    adapter=CanonicalAuxiliary(None,tmp_path/'public',tmp_path/'state',SourceAccessPolicy())
    with context_scope(TelemetryContext(tmp_path,tmp_path,session_id='run')):
        text,window=adapter._assessment({},SimpleNamespace(run_id='run',store=object()))
    assert window['last_call_id']=='observed'
    assert 'Garantie catalogue à la date des appels : 1/1' in text


def test_real_worker_uses_recorded_current_head_for_old_same_content_catalogue(tmp_path):
    from dataclasses import replace
    import time
    from harness.compat import LegacyBridge
    from harness.data.catalog_freshness import catalog_freshness
    from harness.product.config import CatalogRefreshPolicy
    from test_catalog_refresh_clocks import _artifact
    from test_catalog_freshness import refresh
    service, catalog, _ = _artifact(tmp_path)
    catalog.clock = time.time
    artifact = tmp_path / 'snapshot.json'
    value = json.loads(artifact.read_text())
    value['nodes'][0]['properties']['columns'] = [{'name': 'id', 'type': 'integer'}]
    artifact.write_text(json.dumps(value))
    policy = CatalogRefreshPolicy('space', 'archive', delivery_contract='current_delivery', delivery_location=artifact)
    assert refresh(catalog, policy).ok and refresh(catalog, policy, 'same-content').ok
    bridge = LegacyBridge(tmp_path / 'public', data_service=service, catalog_orchestrator=catalog)
    originals, registry = Registry(), Registry()
    bridge.register(originals)
    original = originals.get('legacy.describe_schema')
    def described(arguments, context):
        result = original.handler(arguments, context)
        result.methodology = {'catalog_freshness': catalog_freshness(service, sources=['archive'],
            policies=[policy], maintenance_enabled=True)}
        return result
    registry.register(replace(original, handler=described))
    registry.register(originals.get('legacy.demonstrability_score'))
    runtime = Runtime(registry, grants=('legacy',))
    try:
        metadata = runtime.call('legacy.describe_schema', {'schema': 'main', 'db': 'archive'})
        assert metadata.ok and metadata.data['tables'][0]['columns_observed_at'].startswith('2020-')
        report = runtime.call('legacy.demonstrability_score', {}, run_id=metadata.run_id)
        assert report.ok, report.to_dict()
        assert 'Garantie catalogue à la date des appels : 1/1' in report.data['text']
        assert 'La fraîcheur des données source n’est pas mesurée' in report.data['text']
        assert report.data['assessment_window']['last_call_id'] == metadata.call_id
        # Re-scoring the same historical window uses its frozen proof again.
        with service._connect() as database:
            database.execute("UPDATE catalog_runtime_state SET value='{}' WHERE key LIKE 'source-clock:%'")
        replay = runtime.call('legacy.demonstrability_score', {}, run_id=metadata.run_id)
        assert replay.ok and 'Garantie catalogue à la date des appels : 1/1' in replay.data['text']
    finally:
        runtime.store.close()


@pytest.mark.parametrize('backend', ['sqlite', 'postgres'])
def test_real_runtime_journal_classifies_only_its_frozen_metadata_proof(tmp_path, backend):
    from datetime import datetime, timezone
    from uuid import uuid4
    from harness.persistence import PersistenceSettings, migration_context
    if backend == 'postgres' and not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'):
        pytest.skip('Explicit disposable state PostgreSQL required')
    settings = PersistenceSettings() if backend == 'sqlite' else PersistenceSettings(mode='postgres',
        dsn_env='HARNESS_PERSISTENCE_TEST_DSN', migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
        application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'], namespace='legacy-assurance-' + uuid4().hex)
    now = time.time()
    stamp = lambda seconds: datetime.fromtimestamp(seconds, timezone.utc).isoformat()
    proof = {'schema_version': 1, 'state': 'verified', 'sources_used': ['business'],
        'evaluated_at': stamp(now - 1), 'maintenance_enabled': True,
        'sources': [{'source': 'business', 'state': 'verified', 'observations': [{
            'connector': 'business', 'state': 'verified', 'content_version': 'a' * 64,
            'snapshot_id': 'business-version', 'delivery_contract': 'current_delivery',
            'source_observed_at': '2020-01-01T00:00:00Z', 'authoritative_checked_at': stamp(now - 10),
            'delivery_expires_at': stamp(now + 290), 'max_age_seconds': 900}]}]}
    body = {'tables': [{'db': 'business', 'resource': 'data://business/main/orders', 'schema_status': 'current',
        'observations': [{'snapshot_id': 'business-version', 'status': 'active'}]}]}
    registry = Registry()
    registry.register(Capability('legacy.describe_schema', 'Metadata', lambda args, ctx:
        Result(data=body, methodology={'catalog_freshness': proof})))
    path = tmp_path / 'runtime.db'
    with migration_context():
        store = Store(path, persistence=settings)
    runtime = Runtime(registry, store)
    try:
        first = runtime.call('legacy.describe_schema', {'db': 'business', 'schema': 'main'})
        assert first.ok, first.to_dict()
        receipt = catalogue_assurance.runtime_receipts(store, first.run_id)
        assert receipt['complete'] and set(receipt['records']) == {first.call_id}
        assert receipt['records'][first.call_id]['classification']['state'] == 'verified'
    finally:
        store.close()
        if backend == 'postgres':
            import psycopg2
            from psycopg2 import sql
            with psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN']) as database, database.cursor() as cursor:
                cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(settings.database('runtime.db').schema)))
