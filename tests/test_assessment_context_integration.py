"""Real collectors, ledger integrity and engine compose without source IO."""
from decimal import Decimal
import time

import pytest

from harness.assessment import evaluate
from harness.assessment.collectors import collect_observations, fact_references, sql_observation
from harness.core import Capability, Failure, Registry, Result, Runtime
from harness.plugins.evidence import assess_snapshot


def query_runtime(*, partial=False, cache=False):
    registry = Registry()
    def query(args, context):
        receipt = sql_observation('customer', 'SELECT fixture', (), {
            'columns': ['violations', 'population', 'Montant €', 'same', 'same'],
            'rows': [[0, 20, Decimal('1234567890123456789.012300'), 1, 2]], 'total': 1, 'truncated': False})
        context.record_evidence(receipt, source='assessment.observation')
        if partial:
            context.record_evidence(sql_observation('customer', 'SELECT unavailable', (), None,
                query_index=1, error_code='query_execution_failed'), source='assessment.observation')
            return Result(ok=False, error=Failure('query_execution_failed', 'The second query failed'))
        return {'format': 'legacy_text', 'text': 'Opaque business reasoning is not interpreted.'}
    registry.register(Capability('fixture.query', 'fixture', query, cache_ttl=60 if cache else 0))
    return Runtime(registry, result_metadata=fact_references)


def view(runtime, run_id):
    result = runtime.store.evidence_snapshot(run_id)
    result.setdefault('watermark', {'call_sequence': len(result['calls']), 'event_sequence': 0})
    result.setdefault('captured_at', time.time())
    return result


@pytest.mark.parametrize('partial', [False, True])
def test_sql_receipts_support_bounded_assertions_even_when_an_independent_batch_query_fails(partial):
    runtime = query_runtime(partial=partial)
    call = runtime.call('fixture.query', {})
    snapshot = view(runtime, call.run_id)
    observation = collect_observations(snapshot)['observations'][0]
    assert observation['kind'] == 'sql'
    assert observation['facts']['queries.0.rows.0.columns.2'] == '1234567890123456789.012300'
    assert 'queries.0.rows.0.same' not in observation['facts']
    eid = observation['fact_evidence']['queries.0.rows.0.violations']
    claim = {'id': 'no-observed-violations', 'kind': 'no_violations', 'call_id': call.call_id,
        'evidence_id': eid, 'fact': 'queries.0.rows.0.violations',
        'population_fact': 'queries.0.rows.0.population'}
    report = evaluate(snapshot, assess_snapshot(snapshot), claims=[claim])
    assert report['status'] == 'ready'
    assert report['claims'][0]['status'] == 'supported'
    assert report['business_summary']['operation_failures_observed'] is partial
    assert report['business_summary']['business_correctness_certified'] is False


def test_cached_query_keeps_origin_fact_reference_but_cannot_claim_a_new_measurement():
    runtime = query_runtime(cache=True)
    original = runtime.call('fixture.query', {})
    cached = runtime.call('fixture.query', {})
    assert cached.cached is True and cached.run_id != original.run_id
    snapshot = view(runtime, cached.run_id)
    observation = collect_observations(snapshot)['observations'][0]
    fact = 'queries.0.rows.0.population'
    eid = observation['fact_evidence'][fact]
    assert eid in original.evidence_ids
    report = evaluate(snapshot, assess_snapshot(snapshot), claims=[{'id': 'count', 'kind': 'value',
        'call_id': cached.call_id, 'evidence_id': eid, 'fact': fact, 'operator': 'eq', 'expected': 20}])
    assert report['claims'][0]['status'] == 'partially_supported'
    assert any(item['reason'] == 'historical_evidence_reused' for item in report['checks'])


def test_decimal_strings_preserve_precision_and_refuse_implicit_numeric_comparison():
    runtime = query_runtime()
    call = runtime.call('fixture.query', {})
    snapshot = view(runtime, call.run_id)
    observation = collect_observations(snapshot)['observations'][0]
    fact = 'queries.0.rows.0.columns.2'
    claim = {'id': 'amount', 'kind': 'value', 'call_id': call.call_id,
        'evidence_id': observation['fact_evidence'][fact], 'fact': fact, 'operator': 'gt', 'expected': 100}
    report = evaluate(snapshot, assess_snapshot(snapshot), claims=[claim])
    assert report['claims'][0]['status'] == 'unsupported'
    assert report['claims'][0]['reason'] == 'claim_value_type_mismatch'


def test_collected_facts_do_not_need_an_assessment_call_to_be_referenced():
    runtime = query_runtime()
    call = runtime.call('fixture.query', {})
    # The runtime's manifest is an optional additive field; collectors recover
    # the same exact references independently from persisted evidence.
    manifest = call.data.get('assessment_facts', [])
    assert any(item['fact'] == 'queries.0.rows.0.population' for item in manifest)
    assert len(runtime.store.list_calls(call.run_id)) == 1
