"""Recorded backend observations are reusable without requery or semantic guesses."""
from decimal import Decimal
import hashlib
import json
import sqlite3

import pytest

from harness.app import create_app
from harness.assessment.collectors import collect_observations, sql_observation
from harness.config import Config
from harness.core.store import encode


def app(tmp_path):
    database = tmp_path / 'customer.sqlite3'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE amounts(id INTEGER PRIMARY KEY, value INTEGER)')
        db.executemany('INSERT INTO amounts VALUES (?,?)', [(1, 10), (2, 20), (3, None)])
    runtime = create_app(Config(tmp_path, tmp_path / 'state', compatibility=True,
        sources={'customer': {'driver': 'sqlite', 'location': str(database)}},
        grants=('read', 'legacy', 'data.write', 'legacy.write'), authorization={'mode': 'trusted'}))
    return runtime


def claim(result, fact, expected, *, kind='value', population=None):
    ref = next(item for item in result.data['assessment_facts'] if item['fact'] == fact)
    result = {'id': 'tested', 'kind': kind, 'call_id': result.call_id,
              'evidence_id': ref['evidence_id'], 'fact': fact}
    if kind == 'value':
        result.update(operator='eq', expected=expected)
    else:
        result['population_fact'] = population
    return result


def test_real_query_manifest_and_exact_result_cardinality_are_not_source_population(tmp_path, monkeypatch):
    runtime = app(tmp_path)
    result = runtime.call('legacy.execute_sql', {'db': 'customer', 'sql': 'SELECT SUM(value) AS total FROM amounts'})
    assert result.ok, result.to_dict()
    selected = claim(result, 'queries.0.rows.0.total', 30)
    snapshot = runtime.store.evidence_snapshot(result.run_id)
    observation = collect_observations(snapshot)['observations'][0]
    assert observation['coverage']['total_result_rows'] == 1
    assert observation['coverage']['source_population'] is None
    assert observation['facts']['queries.0.rows.0.total'] == 30
    assert observation['fact_evidence']['queries.0.rows.0.total'] == selected['evidence_id']
    assert all(set(item) == {'evidence_id', 'fact', 'type'} for item in result.data['assessment_facts'])
    # Evaluation is a journal read even when any future source access fails.
    from harness.data.sources import Source
    monkeypatch.setattr(Source, 'connect', lambda *a, **k: pytest.fail('Assessment reconnected to source'))
    evaluated = runtime.call('evidence.assess', {'run_id': result.run_id, 'claims': [selected]})
    assert evaluated.ok and evaluated.data['assurance']['claims'][0]['status'] == 'supported'


def test_real_batch_failure_preserves_the_successful_query_scope(tmp_path):
    runtime = app(tmp_path)
    result = runtime.call('legacy.execute_sql_batch', {'db': 'customer', 'queries': [
        {'sql': 'SELECT COUNT(*) AS population, 0 AS violations FROM amounts'},
        {'sql': 'SELECT missing_column FROM amounts'}]})
    assert not result.ok
    observation = collect_observations(runtime.store.evidence_snapshot(result.run_id))['observations'][0]
    assert sorted(scope['execution_status'] for scope in observation['scopes']) == ['completed', 'failed']
    selected = next(item['fact'] for item in result.data['assessment_facts'] if item['fact'].endswith('.violations'))
    criterion = claim(result, selected, None, kind='no_violations', population=selected.removesuffix('violations') + 'population')
    evaluated = runtime.call('evidence.assess', {'run_id': result.run_id, 'claims': [criterion]})
    assert evaluated.ok, evaluated.to_dict()
    assert evaluated.data['assurance']['claims'][0]['status'] == 'supported'
    assert evaluated.data['assurance']['business_summary']['operation_failures_observed'] is True


def test_native_profile_preserves_quality_violation_without_poisoning_row_count(tmp_path):
    runtime = app(tmp_path)
    refresh = runtime.call('data.refresh', {'source': 'customer'}, idempotency_key='fixture-refresh')
    assert refresh.ok
    threshold = runtime.call('data.threshold', {'resource': 'data://customer/main/amounts',
        'column': 'value', 'min_completeness': 90}, idempotency_key='fixture-threshold')
    assert threshold.ok, threshold.to_dict()
    profile = runtime.call('legacy.profile_table', {'db': 'customer', 'schema': 'main', 'table': 'amounts'})
    assert profile.ok
    observations = collect_observations(runtime.store.evidence_snapshot(profile.run_id))['observations']
    measured = observations[0]
    assert measured['coverage']['source_population'] == 3
    assert any(c['status'] == 'violation' and c['fact_prefix'] == 'metrics.value.' for c in measured['checks'])
    report = runtime.call('evidence.assess', {'run_id': profile.run_id,
        'claims': [claim(profile, 'row_count', 3)]})
    assert report.ok and report.data['assurance']['claims'][0]['status'] == 'supported'


def fixture_snapshot(data, capability='data.query'):
    call, run, eid = 'a' * 32, 'b' * 32, 'c' * 32
    raw = encode(data)
    result = {'ok': True, 'data': data, 'error': None, 'evidence_ids': [eid], 'cached': False, 'replayed': False}
    return {'calls': [{'id': call, 'run_id': run, 'capability': capability, 'status': 'completed',
        'arguments': '{}', 'result': result}], 'evidence': [{'id': eid, 'call_id': call, 'run_id': run,
        'source': capability, 'data': raw, 'sha256': hashlib.sha256(raw.encode()).hexdigest()}]}


@pytest.mark.parametrize('case', ['columns', 'rows', 'facts', 'long_string', 'nonfinite'])
def test_native_result_omissions_are_sticky_and_cannot_claim_full_receipt_coverage(case):
    data = {'columns': ['value'], 'rows': [[1]], 'truncated': False}
    if case == 'columns':
        data.update(columns=['v' + str(i) for i in range(400)], rows=[list(range(400))])
    elif case == 'rows':
        data['rows'] = [[i] for i in range(1001)]
    elif case == 'facts':
        data.update(columns=['x', 'y'], rows=[[i, i] for i in range(1000)])
    elif case == 'long_string':
        data['rows'] = [['x' * 8193]]
    else:
        # Unknown non-scalar is deliberately not converted into a fake null.
        data['rows'] = [[{'unexpected': 'object'}]]
    observed = collect_observations(fixture_snapshot(data))['observations'][0]
    assert observed['coverage']['receipt_truncated'] is True
    assert observed['coverage']['truncated'] is False


def test_sql_receipt_bounds_preserve_exact_decimals_and_ambiguous_columns_by_ordinal():
    observation = sql_observation('customer', 'SELECT sample', ['PRIVATE_PARAMETER'], {
        'columns': ['repeated', 'repeated', 'total'], 'rows': [[1, 2, Decimal('123456789012345678.123456789')]],
        'total': 1, 'truncated': False})
    assert observation['facts']['rows.0.columns.0'] == 1
    assert observation['facts']['rows.0.columns.1'] == 2
    assert 'rows.0.repeated' not in observation['facts']
    assert observation['facts']['rows.0.total'] == '123456789012345678.123456789'
    assert 'PRIVATE_PARAMETER' not in json.dumps(observation) and 'SELECT sample' not in json.dumps(observation)
    bounded = sql_observation('customer', 'SELECT sample', (), {'columns': ['x'],
        'rows': [['z' * 9000]], 'total': 1, 'truncated': False})
    assert bounded['coverage']['receipt_truncated'] and not bounded['coverage']['truncated']


def test_unregistered_or_corrupted_proof_and_caller_claims_never_become_facts():
    snapshot = fixture_snapshot({'format': 'legacy_text', 'text': 'row_count=42', 'assessment_facts': [
        {'fact': 'row_count', 'value': 42}]}, capability='legacy.profile_table')
    observed = collect_observations(snapshot)['observations'][0]
    assert observed['facts'] == {}
    snapshot = fixture_snapshot({'row_count': 7, 'non_null': {}, 'metrics': [], 'format': 'connector_profile'})
    snapshot['evidence'][0]['sha256'] = '0' * 64
    assert collect_observations(snapshot)['observations'][0]['facts'] == {}
    snapshot['evidence'][0]['sha256'] = hashlib.sha256(snapshot['evidence'][0]['data'].encode()).hexdigest()
    snapshot['evidence'][0]['run_id'] = 'e' * 32
    assert collect_observations(snapshot)['observations'][0]['facts'] == {}


def test_metadata_age_uses_oldest_actual_catalog_observation_and_no_measurement_date():
    snapshot = fixture_snapshot({'format': 'canonical_metadata', 'truncated': False, 'tables': [
        {'columns_observed_at': '2026-11-05T10:00:00+02:00'},
        {'columns_observed_at': '2026-11-05T07:00:00Z'}]}, capability='legacy.describe_schema')
    observed = collect_observations(snapshot)['observations'][0]
    assert observed['freshness'] == {'catalog_observed_at': '2026-11-05T07:00:00Z'}


def test_relation_measurements_depth_limit_and_snapshot_are_conserved():
    nested = 1
    for _ in range(20):
        nested = {'value': nested}
    observed = collect_observations(fixture_snapshot({'format': 'versioned_relation',
        'read_snapshot': 'same-read-snapshot', 'validations': [{'status': 'invalid',
            'measurements': {'source_matches': {'multi_match_rows': 2}, 'deep': nested}}]},
        capability='legacy.relation_validate'))['observations'][0]
    assert observed['facts']['validation.0.measurements.source_matches.multi_match_rows'] == 2
    assert observed['coverage']['read_snapshot'] == 'same-read-snapshot'
    assert observed['coverage']['receipt_truncated'] is True
    assert observed['checks'][0]['status'] == 'violation'


@pytest.mark.parametrize('consent', [False, True])
def test_mutation_receipt_does_not_conflate_trusted_mode_with_human_consent(consent):
    snapshot = fixture_snapshot({'created': True}, capability='data.annotate')
    proof = {'schema_version': 1, 'mode': 'trusted', 'consent_bound': consent, 'idempotency_reserved': True}
    raw = encode(proof)
    first = snapshot['evidence'][0]
    eid = 'd' * 32
    snapshot['evidence'].append({**first, 'id': eid, 'source': 'action.authorization',
        'data': raw, 'sha256': hashlib.sha256(raw.encode()).hexdigest()})
    snapshot['calls'][0]['result']['evidence_ids'].append(eid)
    observed = collect_observations(snapshot)['observations'][0]
    checks = {item['name']: item for item in observed['checks']}
    assert checks['human_authorization']['status'] == ('pass' if consent else 'unknown')
    assert checks['mutation_idempotency']['status'] == 'pass'


def test_missing_profile_threshold_is_an_optional_unknown_not_a_quality_success():
    data = {'format': 'connector_profile', 'row_count': 0, 'metrics': [
        {'column': 'value', 'non_null': 0, 'nulls': 0, 'completeness_pct': None,
         'min_completeness': None, 'verdict': 'unknown'}]}
    observed = collect_observations(fixture_snapshot(data, 'data.profile'))['observations'][0]
    assert observed['checks'] == [{'name': 'completeness_value', 'status': 'unknown',
        'reason': 'quality_threshold_not_configured', 'required': False, 'fact_prefix': 'metrics.value.'}]
