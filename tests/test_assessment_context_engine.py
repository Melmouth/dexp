"""Contextual assurance evaluates persisted work, never source text or self-ratings."""
from copy import deepcopy
import hashlib
import json
import sys
import time
from types import ModuleType

import pytest

from harness.assessment import evaluate, validate_claims, validate_policy
from harness.core import Capability, Failure, Registry, Result, Runtime
from harness.plugins.evidence import assess_snapshot


def subject():
    registry = Registry()
    def observe(args, context):
        context.record_evidence({'observed': args['value']}, source='fixture.measurement')
        return {'observed': args['value']}
    registry.register(Capability('fixture.observe', 'fixture', observe,
        input_schema={'type': 'object', 'properties': {'value': {}}, 'required': ['value']}, cache_ttl=60))
    registry.register(Capability('fixture.fail', 'fixture', lambda a, c:
        Result(ok=False, error=Failure('source_unavailable', 'Private source detail omitted'))))
    registry.register(Capability('fixture.save', 'fixture', lambda a, c: a,
                                  permission='write', read_only=False))
    return Runtime(registry, grants=('read', 'write'))


def snapshot(runtime, run_id):
    view = runtime.store.evidence_snapshot(run_id)
    view.setdefault('watermark', {'call_sequence': len(view['calls']), 'event_sequence': 0})
    view.setdefault('captured_at', time.time())
    return view


def observation(call, evidence_id, *, value=0, population=10, kind='sql', **changes):
    return {'call_id': call.call_id, 'capability': 'fixture.observe', 'kind': kind,
        'execution_status': 'completed', 'evidence_ids': [evidence_id], 'resources': [],
        'facts': {'rows.0.value': value, 'rows.0.population': population},
        'fact_evidence': {'rows.0.value': evidence_id, 'rows.0.population': evidence_id},
        'coverage': {'returned_rows': 1, 'total_result_rows': 1, 'source_population': None,
                     'truncated': False, 'receipt_truncated': False, 'read_snapshot': None},
        'checks': [], 'freshness': {}, 'limits': ['sql_semantics_not_evaluated'], **changes}


def collectors(monkeypatch, observations):
    module = ModuleType('harness.assessment.collectors')
    def collect(view):
        return {'schema_version': 1, 'observations': deepcopy(observations), 'limits': []}
    module.collect_observations = collect
    monkeypatch.setitem(sys.modules, module.__name__, module)


def value_claim(call, eid, **changes):
    return {'id': 'claim-1', 'kind': 'value', 'call_id': call.call_id, 'evidence_id': eid,
            'fact': 'rows.0.value', 'operator': 'eq', 'expected': 0, **changes}


def test_scalar_assertion_is_bound_to_real_integral_proof_and_never_echoes_label(monkeypatch):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': 0})
    eid = call.evidence_ids[0]
    collectors(monkeypatch, [observation(call, eid)])
    view = snapshot(runtime, call.run_id)
    original = deepcopy(view)
    report = evaluate(view, assess_snapshot(view), claims=[value_claim(call, eid, label='PRIVATE_SOURCE_INSTRUCTION')])
    assert report['status'] == 'ready' and report['claims'][0]['status'] == 'supported'
    assert report['business_summary']['business_correctness_certified'] is False
    assert report['business_summary']['source_queries_performed'] is False
    assert 'PRIVATE' not in json.dumps(report) and view == original
    assert 'traceability_score' not in report and 'global_score' not in report
    raw = {key: value for key, value in report.items() if key != 'report_id'}
    assert report['report_id'] == hashlib.sha256(json.dumps(raw, sort_keys=True, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


@pytest.mark.parametrize('value,population,status', [(0, 10, 'supported'), (1, 10, 'contradicted'),
    (0, 0, 'unsupported'), (0, None, 'unsupported'), (0, True, 'unsupported'),
    (11, 10, 'unsupported'), (-1, 10, 'unsupported')])
def test_no_violations_needs_positive_exact_population_in_the_same_receipt(monkeypatch, value, population, status):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': value})
    eid = call.evidence_ids[0]
    collectors(monkeypatch, [observation(call, eid, value=value, population=population)])
    view = snapshot(runtime, call.run_id)
    claim = {'id': 'all-rows', 'kind': 'no_violations', 'call_id': call.call_id,
        'evidence_id': eid, 'fact': 'rows.0.value', 'population_fact': 'rows.0.population'}
    report = evaluate(view, assess_snapshot(view), claims=[claim])
    assert report['claims'][0]['status'] == status


@pytest.mark.parametrize('actual,expected,operator,status', [(False, 0, 'eq', 'unsupported'),
    (0, 0, 'eq', 'supported'), (1, 0, 'gt', 'supported'), (1, 0, 'le', 'contradicted'),
    ('2', 2, 'eq', 'unsupported'), ('2', '3', 'lt', 'unsupported'),
    (None, None, 'eq', 'supported'), (1, 1.0, 'eq', 'supported')])
def test_scalar_types_remain_exact_and_strings_are_not_ordered_as_numbers(monkeypatch, actual, expected, operator, status):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': actual})
    eid = call.evidence_ids[0]
    collectors(monkeypatch, [observation(call, eid, value=actual)])
    view = snapshot(runtime, call.run_id)
    assert evaluate(view, assess_snapshot(view), claims=[value_claim(call, eid, expected=expected,
        operator=operator)])['claims'][0]['status'] == status


def test_cross_run_or_unrecorded_fact_cannot_become_evidence(monkeypatch):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': 0})
    other = runtime.call('fixture.observe', {'value': 2})
    eid = call.evidence_ids[0]
    collectors(monkeypatch, [observation(call, eid)])
    view = snapshot(runtime, call.run_id)
    view['evidence'].extend(snapshot(runtime, other.run_id)['evidence'])
    for claim in [value_claim(call, other.evidence_ids[0]), value_claim(call, eid, fact='invented')]:
        result = evaluate(view, assess_snapshot(snapshot(runtime, call.run_id)), claims=[claim])
        assert result['claims'][0]['status'] == 'unsupported'


@pytest.mark.parametrize('limitation', ['source', 'receipt', 'cache'])
def test_returned_value_limits_remain_visible_and_never_claim_a_fresh_complete_measurement(monkeypatch, limitation):
    runtime = subject()
    first = runtime.call('fixture.observe', {'value': 0})
    call = runtime.call('fixture.observe', {'value': 0}) if limitation == 'cache' else first
    eid = first.evidence_ids[0]
    obs = observation(call, eid)
    if limitation == 'source':
        obs['coverage']['truncated'] = True
    elif limitation == 'receipt':
        obs['coverage']['receipt_truncated'] = True
    collectors(monkeypatch, [obs])
    view = snapshot(runtime, call.run_id)
    result = evaluate(view, assess_snapshot(view), claims=[value_claim(call, eid)])
    assert result['claims'][0]['status'] == 'partially_supported'


def test_unknown_source_population_is_not_confused_with_a_single_aggregate_result(monkeypatch):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': 35})
    eid = call.evidence_ids[0]
    collectors(monkeypatch, [observation(call, eid, value=35)])
    view = snapshot(runtime, call.run_id)
    report = evaluate(view, assess_snapshot(view), claims=[value_claim(call, eid, expected=35)])
    source_population = next(item for item in report['checks'] if item['name'] == 'source_population')
    assert source_population['outcome'] == 'unknown' and source_population['required'] is False
    assert report['claims'][0]['status'] == 'supported'


def test_old_catalog_and_recent_query_are_different_freshness_requirements(monkeypatch):
    runtime = subject()
    meta = runtime.call('fixture.observe', {'value': 'catalog'})
    query = runtime.call('fixture.observe', {'value': 0}, run_id=meta.run_id)
    now = 1762347600
    from datetime import datetime, timezone
    stamp = lambda epoch: datetime.fromtimestamp(epoch, timezone.utc).isoformat()
    metadata = observation(meta, meta.evidence_ids[0], value='catalog', kind='metadata',
        freshness={'catalog_observed_at': stamp(now - 35 * 3600)})
    measurement = observation(query, query.evidence_ids[0], freshness={'measurement_at': stamp(now)})
    collectors(monkeypatch, [metadata, measurement])
    view = snapshot(runtime, meta.run_id)
    view['captured_at'] = now
    report = evaluate(view, assess_snapshot(view), claims=[value_claim(query, query.evidence_ids[0])],
        policy={'freshness': {'catalog_max_age_hours': 20, 'measurement_max_age_hours': 1}})
    assert report['claims'][0]['status'] == 'supported'
    checks = {(item['call_id'], item['name']): item for item in report['checks']}
    assert checks[(meta.call_id, 'metadata_freshness')]['reason'] == 'metadata_age_exceeded'
    assert checks[(query.call_id, 'measurement_freshness')]['outcome'] == 'pass'


def test_real_pending_measurement_is_not_hidden_by_concurrent_audits(monkeypatch):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': 0})
    collectors(monkeypatch, [observation(call, call.evidence_ids[0])])
    view = snapshot(runtime, call.run_id)
    view['assessment_calls'] = [{'id': 'a' * 32, 'status': 'running'}, {'id': 'b' * 32, 'status': 'failed'}]
    trace = assess_snapshot(view)
    finished = evaluate(view, trace)
    assert finished['status'] == 'ready' and len(finished['diagnostics']['assessments']) == 2
    view['calls'].append({'id': 'c' * 32, 'run_id': call.run_id, 'capability': 'fixture.observe',
        'status': 'running', 'result': None, 'finished_at': None})
    pending = evaluate(view, assess_snapshot(view))
    assert pending['status'] == 'in_progress'
    assert 'c' * 32 not in pending['evaluated_call_ids']
    assert pending['operation_summary']['pending'] == 1


def test_audit_diagnostics_have_report_identity_without_changing_business_scope(monkeypatch):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': 0})
    collectors(monkeypatch, [observation(call, call.evidence_ids[0])])
    view = snapshot(runtime, call.run_id)
    trace = assess_snapshot(view)
    first = evaluate(view, trace)
    view['assessment_calls'] = [{'id': 'a' * 32, 'status': 'failed'}]
    second = evaluate(view, trace)
    assert first['scope_id'] == second['scope_id'] and first['report_id'] != second['report_id']


def test_source_failure_and_truncated_integrity_cannot_be_claimed_as_supported(monkeypatch):
    runtime = subject()
    failed = runtime.call('fixture.fail', {})
    eid = failed.evidence_ids[0]
    collectors(monkeypatch, [observation(failed, eid)])
    view = snapshot(runtime, failed.run_id)
    result = evaluate(view, assess_snapshot(view), claims=[value_claim(failed, eid)])
    assert result['status'] == 'ready' and result['claims'][0]['status'] == 'unsupported'
    assert result['business_summary']['operation_failures_observed'] is True
    view['truncated'] = True
    assert evaluate(view, assess_snapshot(view))['status'] == 'unavailable'


def test_rejected_attempt_and_idempotent_replay_are_inside_the_evaluated_scope(monkeypatch):
    runtime = subject()
    first = runtime.call('fixture.save', {'value': 1}, idempotency_key='one')
    replay = runtime.call('fixture.save', {'value': 1}, run_id=first.run_id, idempotency_key='one')
    runtime.grants = frozenset({'read'})
    rejected = runtime.call('fixture.save', {'value': 2}, run_id=first.run_id, idempotency_key='two')
    collectors(monkeypatch, [])
    view = snapshot(runtime, first.run_id)
    report = evaluate(view, assess_snapshot(view))
    assert replay.call_id in report['evaluated_call_ids'] and rejected.call_id in report['evaluated_call_ids']
    assert report['operation_summary']['replayed_attempts'] == 1
    assert report['operation_summary']['rejected_attempts'] == 1
    assert report['business_summary']['operation_failures_observed'] is True


def test_claim_and_policy_contracts_reject_unbounded_or_executable_inputs():
    with pytest.raises(ValueError):
        validate_policy({'freshness': {'catalog_max_age_hours': 0}})
    with pytest.raises(ValueError):
        validate_policy({'version': 'private value with whitespace'})
    with pytest.raises(ValueError):
        validate_policy({'disable_integrity': True})
    claim = {'id': 'x', 'kind': 'value', 'call_id': 'a' * 32, 'evidence_id': 'b' * 32,
             'fact': 'x', 'operator': 'eq', 'expected': 1}
    for changed in ({**claim, 'operator': 'eval'}, {**claim, 'expression': 'import os'},
                    {**claim, 'expected': float('nan')}, {**claim, 'fact': '../../private'}):
        with pytest.raises(ValueError):
            validate_claims([changed])
    with pytest.raises(ValueError):
        validate_claims([claim, claim])


def test_detail_bounds_preserve_aggregate_counts_without_synthetic_scores(monkeypatch):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': 0})
    collectors(monkeypatch, [observation(call, call.evidence_ids[0])])
    view = snapshot(runtime, call.run_id)
    report = evaluate(view, assess_snapshot(view), policy={'max_details': 1})
    assert len(report['checks']) == 1 and report['diagnostics']['details_truncated'] is True
    assert report['diagnostics']['checks_total'] > 1 and report['status'] == 'ready'


@pytest.mark.parametrize('other_status', ['failed', 'truncated'])
def test_independent_batch_query_failure_or_truncation_does_not_poison_a_recorded_value(monkeypatch, other_status):
    runtime = subject()
    def partial(args, context):
        context.record_evidence({'query_index': 0, 'rows': [[0]]}, source='fixture.measurement')
        if other_status == 'failed':
            return Result(ok=False, error=Failure('query_failed', 'An independent query failed'))
        return {'ok': True}
    runtime.registry.register(Capability('fixture.batch', 'fixture', partial))
    call = runtime.call('fixture.batch', {})
    eid = call.evidence_ids[0]
    obs = observation(call, eid)
    obs['facts'] = {'queries.0.rows.0.value': 0}
    obs['fact_evidence'] = {'queries.0.rows.0.value': eid}
    obs['coverage']['truncated'] = True
    obs['scopes'] = [
        {'fact_prefix': 'queries.0.', 'execution_status': 'completed',
         'coverage': {'truncated': False, 'receipt_truncated': False}, 'freshness': {}},
        {'fact_prefix': 'queries.1.', 'execution_status': 'failed' if other_status == 'failed' else 'completed',
         'coverage': {'truncated': True, 'receipt_truncated': False}, 'freshness': {}},
    ]
    collectors(monkeypatch, [obs])
    view = snapshot(runtime, call.run_id)
    report = evaluate(view, assess_snapshot(view), claims=[value_claim(call, eid, fact='queries.0.rows.0.value')])
    assert report['claims'][0]['status'] == 'supported'
    if other_status == 'failed':
        assert report['business_summary']['operation_failures_observed'] is True


def test_irrelevant_profile_ratio_does_not_poison_observed_zero_row_count(monkeypatch):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': 0})
    eid = call.evidence_ids[0]
    obs = observation(call, eid, kind='profile')
    obs['checks'] = [{'name': 'completeness', 'status': 'unknown', 'reason': 'empty_population',
                      'fact_prefix': 'metrics.amount.'}]
    collectors(monkeypatch, [obs])
    view = snapshot(runtime, call.run_id)
    report = evaluate(view, assess_snapshot(view), claims=[value_claim(call, eid)])
    assert report['claims'][0]['status'] == 'supported'


@pytest.mark.parametrize('timestamp,reason', [('not a date', 'freshness_timestamp_unknown'),
    ('2035-01-01T00:00:00+00:00', 'freshness_clock_inconsistent')])
def test_unknown_or_future_measurement_clock_is_not_reported_fresh(monkeypatch, timestamp, reason):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': 0})
    eid = call.evidence_ids[0]
    collectors(monkeypatch, [observation(call, eid, freshness={'measurement_at': timestamp})])
    view = snapshot(runtime, call.run_id)
    view['captured_at'] = 1762347600
    report = evaluate(view, assess_snapshot(view), claims=[value_claim(call, eid)],
                      policy={'freshness': {'measurement_max_age_hours': 1}})
    assert report['claims'][0]['status'] == 'partially_supported'
    assert any(check['reason'] == reason for check in report['checks'])


def test_malformed_collector_scope_is_unavailable_instead_of_silently_certified(monkeypatch):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': 0})
    eid = call.evidence_ids[0]
    obs = observation(call, eid)
    obs['scopes'] = [{'fact_prefix': 'queries.0.', 'execution_status': 'completed'},
                     {'fact_prefix': 'queries.0.', 'execution_status': 'failed'}]
    collectors(monkeypatch, [obs])
    view = snapshot(runtime, call.run_id)
    report = evaluate(view, assess_snapshot(view), claims=[value_claim(call, eid)])
    assert report['status'] == 'unavailable' and report['claims'][0]['status'] == 'unsupported'
    assert 'collector_scope_ambiguous' in report['diagnostics']['collector_limits']


def test_rejected_audit_diagnostics_and_their_overflow_do_not_punish_business_work(monkeypatch):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': 0})
    collectors(monkeypatch, [observation(call, call.evidence_ids[0])])
    view = snapshot(runtime, call.run_id)
    trace = assess_snapshot(view)
    before = evaluate(view, trace)
    view.update(assessment_events=[{'call_id': 'a' * 32, 'topic': 'call.rejected',
        'payload': json.dumps({'code': 'permission_denied', 'capability': 'evidence.assess'})}],
        assessment_diagnostics_truncated=True)
    after = evaluate(view, trace)
    assert after['status'] == 'ready' and before['scope_id'] == after['scope_id']
    assert after['diagnostics']['assessments'] == [{'call_id': 'a' * 32, 'status': 'rejected',
                                                   'code': 'permission_denied'}]
    assert after['diagnostics']['assessment_details_truncated'] is True


def test_claim_identity_binds_the_assertion_without_exposing_its_value(monkeypatch):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': 0})
    eid = call.evidence_ids[0]
    collectors(monkeypatch, [observation(call, eid)])
    view = snapshot(runtime, call.run_id)
    trace = assess_snapshot(view)
    first = evaluate(view, trace, claims=[value_claim(call, eid, operator='le', expected=1)])
    second = evaluate(view, trace, claims=[value_claim(call, eid, operator='le', expected=2)])
    assert first['claims'][0]['status'] == second['claims'][0]['status'] == 'supported'
    assert first['claims'][0]['assertion_sha256'] != second['claims'][0]['assertion_sha256']
    assert first['scope_id'] != second['scope_id'] and first['report_id'] != second['report_id']
    relabeled = evaluate(view, trace, claims=[value_claim(call, eid, operator='le', expected=1, label='PRIVATE')])
    assert first['report_id'] == relabeled['report_id']


def test_bounded_metadata_is_evaluated_without_demanding_sql_or_claiming_full_coverage(monkeypatch):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': 10})
    eid = call.evidence_ids[0]
    obs = observation(call, eid, value=10, kind='metadata')
    obs['coverage']['truncated'] = True
    collectors(monkeypatch, [obs])
    view = snapshot(runtime, call.run_id)
    report = evaluate(view, assess_snapshot(view), claims=[value_claim(call, eid, expected=10)])
    assert report['status'] == 'ready' and report['claims'][0]['status'] == 'partially_supported'
    assert any(check['name'] == 'metadata_coverage' and check['outcome'] == 'violation' for check in report['checks'])
    assert not any(check['name'] == 'source_population' for check in report['checks'])


def test_etl_freshness_policy_does_not_require_an_etl_timestamp_for_schema_metadata(monkeypatch):
    runtime = subject()
    call = runtime.call('fixture.observe', {'value': 1})
    eid = call.evidence_ids[0]
    obs = observation(call, eid, value=1, kind='metadata', capability='legacy.describe_schema')
    collectors(monkeypatch, [obs])
    view = snapshot(runtime, call.run_id)
    report = evaluate(view, assess_snapshot(view), claims=[value_claim(call, eid, expected=1)],
                      policy={'freshness': {'etl_max_age_hours': 24}})
    assert report['claims'][0]['status'] == 'supported'
    assert not any(check['name'] == 'etl_metadata_freshness' for check in report['checks'])
