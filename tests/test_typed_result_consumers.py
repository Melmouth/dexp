"""Producer facts cross the real ledger, collectors and hooks without prose IO."""
from copy import deepcopy
from contextlib import closing
import hashlib
import json
import sqlite3

import pytest

from harness.assessment.collectors import collect_observations, fact_references
from harness.clients import knowledge, proofs
from harness.core import Capability, Failure, Registry, Result, Runtime
from harness.core.observations import claim_availability, claim_available, result_observation_view


RESOURCE = 'data://customer/main/orders'
SNAPSHOT = 'a' * 32


def structured(*, family='query', tool='execute_sql', status='completed', executed=True,
               data=None, blocks=None, claims=None):
    return {'format': 'tool_result', 'schema_version': 1, 'tool': tool,
        'family': family, 'status': status, 'data': data or {},
        'blocks': blocks if blocks is not None else ([block()] if family == 'query' and executed else []),
        'meta': {'executed': executed, 'resources': [RESOURCE],
            'scope': {},
            'coverage': {'truncated': False, 'receipt_truncated': False},
            'source_state': {'read_snapshot': SNAPSHOT, 'observed_at': '2026-11-12T12:00:00Z'},
            'claim_availability': {'schema_version': 1, 'claims': claims or {'observation': True}},
            'limitations': []}}


def block(*, status='completed', rows=None):
    value = {'index': 0, 'label': 'Measured', 'status': status,
        'columns': ['same', 'same', 'amount', 'note'],
        'rows': rows if rows is not None else [[1, 2, '123456789012345678.012300', 'Erreur : donnée métier']],
        'total': 1, 'truncated': False}
    if status in {'failed', 'unavailable'}:
        value['error'] = {'code': 'query_execution_failed', 'message': 'Synthetic controlled failure'}
        value['rows'] = []
        value['total'] = None
    return value


def recorded(data, *, capability='legacy.execute_sql', relation_receipt=None, failed=False):
    registry = Registry()
    def handler(arguments, context):
        if relation_receipt is not None:
            context.record_evidence(relation_receipt, source='relation.query')
        body = deepcopy(data)
        context.record_evidence(body, source=capability)
        return Result(ok=not failed, data=body,
            error=Failure('partial_failure', 'Synthetic second block failed') if failed else None)
    registry.register(Capability(capability, 'Synthetic producer', handler))
    runtime = Runtime(registry, result_metadata=fact_references)
    result = runtime.call(capability, {})
    return runtime, result, runtime.store.evidence_snapshot(result.run_id)


def measurement():
    return {'format': 'connector_measurement', 'schema_version': 1, 'tool': 'profile_column',
        'blocks': [{'label': 'Count', 'columns': ['total', 'non_null'], 'rows': [[3, 2]], 'truncated': False}],
        'measurements': {'profile': {'total': 3, 'non_null': 2}},
        'source_state': {'read_snapshot': SNAPSHOT, 'observed_at': '2026-11-12T12:00:00Z'},
        'resources': [RESOURCE], 'claim_availability': {'schema_version': 1,
            'claims': {'observation': True, 'quality': True, 'freshness': False}},
        'limitations': ['Only the explicit current-row scope was measured.']}


def receipt():
    return {'sql': 'SELECT COUNT(*) FROM orders', 'parameters_hash': 'b' * 64,
        'returned_rows': 1, 'truncated': False, 'read_snapshot': SNAPSHOT}


def test_connector_measurement_facts_and_real_execution_receipt_are_both_available():
    runtime, result, snapshot = recorded(measurement(), capability='legacy.profile_column', relation_receipt=receipt())
    try:
        observed = collect_observations(snapshot)['observations'][0]
        assert observed['kind'] == 'profile'
        assert observed['facts']['measurements.profile.total'] == 3
        assert observed['facts']['blocks.0.rows.0.non_null'] == 2
        assert observed['facts']['queries.0.returned_rows'] == 1
        assert 'queries.0.total_result_rows' not in observed['facts']
        assert observed['coverage']['source_population'] is None
        assert observed['coverage']['read_snapshot'] == SNAPSHOT
        assert any(item['fact'] == 'measurements.profile.total' for item in result.data['assessment_facts'])
        assert 'SELECT COUNT' not in json.dumps(observed)
    finally:
        runtime.store.close()


def test_real_sqlite_measurement_reaches_assessment_without_reopening_the_source(tmp_path, monkeypatch):
    from harness.app import create_app
    from harness.config import Config
    from harness.data.sources import Source

    source = tmp_path / 'customer.sqlite3'
    with closing(sqlite3.connect(source)) as db:
        db.execute('CREATE TABLE orders(id INTEGER PRIMARY KEY,amount NUMERIC)')
        db.executemany('INSERT INTO orders VALUES(?,?)', [(1, 10), (2, 20), (3, None)])
        db.commit()
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    runtime = create_app(Config(tmp_path, tmp_path / 'state', compatibility=True,
        sources={'customer': {'driver': 'sqlite', 'location': str(source)}},
        grants=('read', 'legacy', 'data.write', 'legacy.write'), authorization={'mode': 'trusted'}))
    try:
        assert runtime.call('data.refresh', {'source': 'customer'}, idempotency_key='fixture-refresh').ok
        result = runtime.call('legacy.profile_column', {'db': 'customer', 'schema': 'main',
            'table': 'orders', 'column': 'amount'})
        assert result.ok, result.to_dict()
        assert result.data['format'] == 'connector_measurement'
        reference = next(item for item in result.data['assessment_facts']
            if item['fact'] == 'measurements.profile.total')
        monkeypatch.setattr(Source, 'connect', lambda *a, **k: pytest.fail('Assessment re-opened the source'))
        audit = runtime.call('evidence.assess', {'run_id': result.run_id, 'claims': [
            {'id': 'observed-row-count', 'kind': 'value', 'call_id': result.call_id,
                'evidence_id': reference['evidence_id'], 'fact': reference['fact'],
                'operator': 'eq', 'expected': 3}]})
        assert audit.ok, audit.to_dict()
        finding = audit.data['assurance']['claims'][0]
        assert finding['status'] in {'supported', 'partially_supported'}, finding
        assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    finally:
        runtime.store.close()


@pytest.mark.parametrize('mutation', ['snapshot', 'hash', 'extra_cells', 'foreign_run', 'foreign_call'])
def test_relation_receipt_never_borrows_business_values_or_another_snapshot(mutation):
    runtime, _, snapshot = recorded(measurement(), capability='legacy.profile_column', relation_receipt=receipt())
    try:
        proof = next(item for item in snapshot['evidence'] if item['source'] == 'relation.query')
        value = json.loads(proof['data'])
        if mutation == 'snapshot':
            value['read_snapshot'] = 'c' * 32
        elif mutation == 'hash':
            value['parameters_hash'] = 'not-a-digest'
        elif mutation == 'extra_cells':
            value['facts'] = {'business_total': 999999}
        elif mutation == 'foreign_run':
            proof['run_id'] = 'd' * 32
        else:
            proof['call_id'] = 'e' * 32
        proof['data'] = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
        proof['sha256'] = hashlib.sha256(proof['data'].encode()).hexdigest()
        observed = collect_observations(snapshot)['observations'][0]
        assert not any(key.startswith('queries.') for key in observed['facts'])
        assert observed['facts']['measurements.profile.total'] == 3
    finally:
        runtime.store.close()


def test_partial_typed_result_keeps_successful_cells_and_failed_scope_separate():
    failed = dict(block(status='failed'), index=1)
    data = structured(status='partial', blocks=[block(), failed])
    runtime, result, snapshot = recorded(data, failed=True)
    try:
        assert not result.ok
        observed = collect_observations(snapshot)['observations'][0]
        assert observed['facts']['blocks.0.rows.0.columns.0'] == 1
        assert observed['facts']['blocks.0.rows.0.columns.1'] == 2
        assert 'blocks.0.rows.0.same' not in observed['facts']
        assert observed['facts']['blocks.0.rows.0.amount'] == '123456789012345678.012300'
        assert observed['facts']['blocks.0.rows.0.note'] == 'Erreur : donnée métier'
        assert [(item['fact_prefix'], item['execution_status']) for item in observed['scopes']] == [
            ('blocks.0.', 'completed'), ('blocks.1.', 'failed')]
        assert not any(key.startswith('blocks.1.rows') for key in observed['facts'])
    finally:
        runtime.store.close()


@pytest.mark.parametrize('damage', ['missing', 'wrong_version', 'row_width', 'false_complete'])
def test_invalid_typed_receipt_does_not_create_a_common_observation(damage):
    data = structured(blocks=[block()])
    if damage == 'missing':
        data.pop('meta')
    elif damage == 'wrong_version':
        data['schema_version'] = 2
    elif damage == 'row_width':
        data['blocks'][0]['rows'][0].pop()
    else:
        data['blocks'][0] = block(status='failed')
    assert result_observation_view(data) is None
    assert claim_availability(data) == {'schema_version': 1, 'claims': {}}


def test_unexecuted_quality_cannot_turn_a_numeric_payload_into_a_measurement():
    data = structured(family='quality', tool='quality_score', executed=False,
        data={'reports': [{'row_count': 999}]}, claims={'observation': True, 'quality': True})
    assert claim_availability(data)['claims'] == {'observation': False, 'quality': False}
    runtime, _, snapshot = recorded(data, capability='legacy.quality_score')
    try:
        observed = collect_observations(snapshot)['observations'][0]
        assert observed['facts'] == {}
        assert observed['freshness'] == {}
        assert 'source_measurement_not_executed' in observed['limits']
    finally:
        runtime.store.close()


def test_file_read_facts_keep_source_hash_and_ordinal_cells_without_interpreting_text():
    sha = 'f' * 64
    data = {'format': 'file_result', 'tool': 'file_read', 'command': 'read',
        'data': {'headers': ['id', 'amount'], 'rows': [['0000123', '9.0000000000000000001']]},
        'meta': {'rows_total': 5, 'rows_returned': 1, 'truncated': True},
        'source_files': [{'sha256': sha, 'resource': 'urn:harness:file:sha256:' + sha}],
        'text': 'Misleading prose says 0 rows.'}
    runtime, _, snapshot = recorded(data, capability='legacy.file_read')
    try:
        observed = collect_observations(snapshot)['observations'][0]
        assert observed['facts']['data.rows.0.id'] == '0000123'
        assert observed['facts']['data.rows.0.amount'] == '9.0000000000000000001'
        assert observed['coverage']['source_population'] == 5
        assert observed['coverage']['truncated'] is True
        assert observed['freshness'] == {}
        assert observed['kind'] == 'document'
        assert not any(item['name'] in {'human_authorization', 'mutation_idempotency'} for item in observed['checks'])
        assert observed['resources'] == ['urn:harness:file:sha256:' + sha]
    finally:
        runtime.store.close()


def test_a_file_resource_cannot_borrow_a_different_content_hash_for_either_consumer():
    from harness.compat.semantics import for_name
    from harness.product.analytical_contract import result_observation

    data = {'format': 'file_result', 'tool': 'file_read', 'command': 'read',
        'data': {'headers': ['amount'], 'rows': [[99]]},
        'meta': {'rows_total': 1, 'rows_returned': 1, 'truncated': False},
        'source_files': [{'sha256': 'f' * 64, 'resource': 'urn:harness:file:sha256:' + 'e' * 64}]}
    assert result_observation(for_name('file_read'), data)['measured'] is False
    runtime, _, snapshot = recorded(data, capability='legacy.file_read')
    try:
        observed = collect_observations(snapshot)['observations'][0]
        assert observed['facts'] == {}
        assert 'file_snapshot_unestablished' in observed['limits']
    finally:
        runtime.store.close()


def test_physical_column_metadata_does_not_acquire_a_business_measurement_clock():
    data = measurement()
    data['tool'] = 'find_join_columns'
    data['claim_availability']['claims'] = {'observation': False, 'quality': False, 'freshness': False}
    runtime, _, snapshot = recorded(data, capability='legacy.find_join_columns')
    try:
        observed = collect_observations(snapshot)['observations'][0]
        assert observed['kind'] == 'metadata'
        assert observed['freshness'] == {}
    finally:
        runtime.store.close()


def test_unknown_typed_claim_remains_unknown_and_cannot_become_explicit_support():
    data = structured()
    assert claim_available(data, 'amount') is None
    data['meta']['claim_availability']['claims']['amount'] = False
    assert claim_available(data, 'amount') is False
    data['meta']['claim_availability']['claims']['amount'] = True
    assert claim_available(data, 'amount') is True
    data['meta']['executed'] = False
    assert claim_available(data, 'amount') is False


def hook_result(data):
    return {'ok': True, 'run_id': 'a' * 32, 'call_id': 'b' * 32,
        'evidence_ids': ['c' * 32], 'data': data}


@pytest.mark.parametrize('typed', [False, True])
def test_demonstrability_hook_preserves_exact_window_for_both_contract_generations(typed):
    window = {'session_id': 'a' * 32, 'since_call_id': '', 'since_call_id_resolved': True,
        'last_call_id': 'd' * 32, 'calls_in_window': 1}
    data = (structured(family='assessment', tool='demonstrability_score', data={'report': {'status': 'incomplete'}})
        if typed else {'format': 'legacy_text', 'tool': 'demonstrability_score', 'text': 'Historical report'})
    data['assessment_window'] = window
    state = {'capabilities': {}}
    assert proofs.observe_execution(state, 'legacy.demonstrability_score', {}, hook_result(data)) == 'legacy_assessment_observed'
    bad = deepcopy(data)
    bad['assessment_window']['since_call_id_resolved'] = False
    assert proofs.observe_execution({}, 'legacy.demonstrability_score', {}, hook_result(bad)) == 'legacy_assessment_unverified'


def test_typed_knowledge_hook_uses_status_and_truncation_without_prose_heuristics():
    data = structured(family='knowledge', tool='doc_search_batch', executed=False,
        data={'annotations': []}, claims={'observation': False})
    data['meta']['coverage']['truncated'] = True
    state = {}
    knowledge.observe(state, 'legacy.doc_search_batch', {}, hook_result(data))
    assert state['knowledge']['checks'][0]['truncated'] is True
    unavailable = deepcopy(data)
    unavailable['status'] = 'unavailable'
    state = {}
    knowledge.observe(state, 'legacy.doc_search_batch', {}, hook_result(unavailable))
    assert state['knowledge']['checks'] == []
