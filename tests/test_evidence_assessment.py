"""Traceability is assessed against stored evidence, never a model's self-rating."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import threading

import pytest

from harness.app import create_app
from harness.config import Config
from harness.core import Capability, Failure, Registry, Result, Runtime, Store
from harness.core.store import digest, encode
from harness.plugins.evidence import assess_snapshot, register


def runtime(store=':memory:', *, grants=('read', 'write')):
    registry = Registry()
    register(registry)
    def observe(arguments, context):
        context.record_evidence({'value': arguments['value']}, source='fixture-observation')
        return {'value': arguments['value']}
    registry.register(Capability('measure', 'A controlled fixture', observe,
        input_schema={'type': 'object', 'properties': {'value': {'type': ['number', 'boolean', 'string']}},
                      'required': ['value'], 'additionalProperties': False}, cache_ttl=60))
    registry.register(Capability('fail', 'A controlled failure',
        lambda a, c: Result(ok=False, error=Failure('fixture_failed', 'Fixture failure'))))
    registry.register(Capability('save', 'A controlled write', lambda a, c: {'stored': a},
                                  permission='write', read_only=False))
    return Runtime(registry, store, grants=grants, max_calls=1000)


def assessment(subject, run_id, *, audit_run_id=None):
    result = subject.call('evidence.assess', {'run_id': run_id}, run_id=audit_run_id or run_id)
    assert result.ok and result.evidence_ids, result.to_dict()
    return result.data['assessment']


def update_result(subject, call_id, change):
    raw = subject.store._connection.execute('SELECT result FROM calls WHERE id=?', (call_id,)).fetchone()[0]
    result = json.loads(raw)
    change(result)
    subject.store._connection.execute('UPDATE calls SET result=? WHERE id=?', (encode(result), call_id))


def test_app_exposes_read_only_assessment_without_source_io(tmp_path):
    app = create_app(Config.load(workspace=tmp_path))
    capability = app.registry.get('evidence.assess')
    assert capability.read_only and capability.permission == 'read' and capability.cache_ttl == 0
    run_id = app.create_run()
    first = assessment(app, run_id)
    second = assessment(app, run_id)
    assert first == second
    assert first['status'] == 'empty' and first['traceability_score'] is None
    assert first['counts']['calls'] == first['counts']['evidence'] == 0


def test_real_results_and_custom_evidence_have_traceability_not_semantic_score():
    subject = runtime()
    result = subject.call('measure', {'value': 42})
    report = assessment(subject, result.run_id)
    assert report['traceability_score'] == 100
    assert report['status'] == 'traceable' and report['integrity_valid']
    assert report['counts']['evidence'] == report['counts']['valid_evidence'] == 2
    assert report['evaluated_call_ids'] == [result.call_id]
    assert any('not semantic truth' in limit for limit in report['limits'])


def test_journaled_failure_can_be_traceable_without_becoming_success():
    subject = runtime()
    failed = subject.call('fail', {})
    report = assessment(subject, failed.run_id)
    assert report['traceability_score'] == 100
    assert report['status'] == 'traceable_with_failures'
    assert report['counts']['completed'] == 0 and report['counts']['failed'] == 1
    assert report['failures'] == [{'call_id': failed.call_id, 'capability': 'fail',
                                   'code': 'fixture_failed', 'status': 'failed'}]


def test_permission_rejection_remains_visible_without_fabricating_an_execution():
    subject = runtime(grants=('read',))
    rejected = subject.call('save', {}, idempotency_key='denied')
    report = assessment(subject, rejected.run_id)
    assert report['counts']['calls'] == 0 and report['counts']['rejected'] == 1
    assert report['traceability_score'] is None and report['status'] == 'traceable_with_failures'
    assert report['failures'][0]['code'] == 'permission_denied'
    assert rejected.call_id in report['evaluated_call_ids']


def test_in_progress_call_lowers_coverage_and_is_not_evaluated_terminal():
    subject = runtime()
    observed = subject.call('measure', {'value': 1})
    pending = 'f' * 32
    subject.store.claim_call(observed.run_id, pending, 'measure', {'value': 2}, None, digest({'x': 2}))
    report = assessment(subject, observed.run_id)
    assert report['status'] == 'incomplete' and report['traceability_score'] == 50
    assert report['counts']['pending'] == 1
    assert pending not in report['evaluated_call_ids']
    assert report['failures'][0]['code'] == 'execution_incomplete'


def test_failed_mutation_retains_unknown_outcome():
    subject = runtime()
    subject.registry.register(Capability('uncertain', 'Uncertain write',
        lambda a, c: Result(ok=False, error=Failure('write_failed', 'Uncertain')), permission='write', read_only=False))
    failed = subject.call('uncertain', {}, idempotency_key='write-once')
    report = assessment(subject, failed.run_id)
    assert report['status'] == 'incomplete' and report['counts']['uncertain_mutations'] == 1
    assert report['failures'][0]['code'] == 'write_failed'


@pytest.mark.parametrize('damage', ['hash', 'raw_bytes', 'missing', 'unlinked'])
def test_corrupted_missing_or_unlinked_evidence_cannot_pass(damage):
    subject = runtime()
    result = subject.call('measure', {'value': 'private-observation-do-not-echo'})
    identifier = result.evidence_ids[-1]
    db = subject.store._connection
    if damage == 'hash':
        db.execute('UPDATE evidence SET sha256=? WHERE id=?', ('0' * 64, identifier))
    elif damage == 'raw_bytes':
        # Semantically identical JSON still changed the bytes protected by sha256.
        db.execute("UPDATE evidence SET data=' '||data WHERE id=?", (identifier,))
    elif damage == 'missing':
        db.execute('DELETE FROM evidence WHERE id=?', (identifier,))
    else:
        update_result(subject, result.call_id, lambda value: value['evidence_ids'].remove(identifier))
    report = assessment(subject, result.run_id)
    assert not report['integrity_valid'] and report['integrity_issues']
    assert report['status'] in ('untraceable', 'incomplete')
    assert 'private-observation-do-not-echo' not in json.dumps(report)


def test_terminal_evidence_must_match_exact_nested_json_result_types():
    subject = runtime()
    result = subject.call('measure', {'value': True})
    update_result(subject, result.call_id, lambda value: value.update(data={'value': 1}))
    report = assessment(subject, result.run_id)
    assert report['traceability_score'] == 0 and not report['integrity_valid']
    assert any(issue['code'] == 'runtime_result_evidence_missing_or_mismatched'
               for issue in report['integrity_issues'])


@pytest.mark.parametrize('damage', ['unfinished_terminal', 'duplicate_result_key', 'rejected_execution'])
def test_inconsistent_ledger_is_not_declared_integral(damage):
    subject = runtime()
    result = subject.call('measure', {'value': 1})
    db = subject.store._connection
    if damage == 'unfinished_terminal':
        db.execute('UPDATE calls SET finished_at=NULL WHERE id=?', (result.call_id,))
    elif damage == 'duplicate_result_key':
        raw = db.execute('SELECT result FROM calls WHERE id=?', (result.call_id,)).fetchone()[0]
        db.execute('UPDATE calls SET result=? WHERE id=?', ('{"ok":false,' + raw[1:], result.call_id))
    else:
        subject.store.event('call.rejected', {'capability': 'measure', 'code': 'permission_denied'},
                            result.run_id, result.call_id)
    report = assessment(subject, result.run_id)
    assert not report['integrity_valid'] and report['integrity_issues']


def test_foreign_proof_is_not_valid_when_call_is_not_cached():
    subject = runtime()
    first = subject.call('measure', {'value': 1})
    second = subject.call('measure', {'value': 2}, run_id=first.run_id)
    update_result(subject, second.call_id, lambda value: value['evidence_ids'].append(first.evidence_ids[0]))
    report = assessment(subject, first.run_id)
    assert report['traceability_score'] == 50 and not report['integrity_valid']
    assert any(issue['code'] == 'evidence_cross_call_invalid' for issue in report['integrity_issues'])


def test_cached_results_validate_historical_cross_run_evidence_without_new_measurement():
    subject = runtime()
    original = subject.call('measure', {'value': 1})
    cached = subject.call('measure', {'value': 1})
    assert cached.cached and original.run_id != cached.run_id
    report = assessment(subject, cached.run_id)
    assert report['integrity_valid'] and report['traceability_score'] == 100
    assert report['counts']['calls'] == report['counts']['cached'] == 1
    assert any('historical' in limit for limit in report['limits'])
    subject.store._connection.execute('UPDATE evidence SET sha256=? WHERE id=?',
                                      ('0' * 64, original.evidence_ids[-1]))
    corrupted = assessment(subject, cached.run_id)
    assert not corrupted['integrity_valid'] and corrupted['traceability_score'] == 0


def test_idempotent_replay_is_verified_as_historical_without_an_extra_call():
    subject = runtime()
    original = subject.call('save', {'value': 1}, idempotency_key='once')
    replay_run = subject.create_run()
    replay = subject.call('save', {'value': 1}, run_id=replay_run, idempotency_key='once')
    assert replay.replayed
    report = assessment(subject, replay_run)
    assert report['counts']['calls'] == 0 and report['counts']['replayed'] == 1
    assert report['status'] == 'traceable' and report['traceability_score'] is None
    assert report['replays'][0]['original_call_id'] == original.call_id
    assert report['replays'][0]['original_evidence_verified'] is True
    assert report['replays'][0]['new_execution'] is False


def test_corrupted_replay_cannot_present_a_previous_failure_as_success():
    subject = runtime()
    failed = subject.call('fail', {})
    target = subject.create_run()
    subject.store.event('call.replayed', {'capability': 'fail', 'original_call_id': failed.call_id},
                        target, 'a' * 32)
    report = assessment(subject, target)
    assert not report['integrity_valid']
    assert report['replays'][0]['original_evidence_verified'] is False
    assert report['failures'][0]['code'] == 'replay_original_unverifiable'


def test_assessment_self_calls_and_self_rejections_do_not_inflate_or_poison_report():
    subject = runtime()
    result = subject.call('measure', {'value': 1})
    first = assessment(subject, result.run_id)
    subject.call('evidence.assess', {}, run_id=result.run_id)
    second = assessment(subject, result.run_id)
    assert first == second


def test_completed_run_can_be_assessed_from_separate_audit_run():
    subject = runtime()
    result = subject.call('measure', {'value': 1})
    subject.complete(result.run_id)
    audit = subject.call('evidence.assess', {'run_id': result.run_id})
    assert audit.ok
    assert audit.data['run_id'] == result.run_id and audit.run_id != result.run_id
    assert audit.data['audit_run_id'] == audit.run_id and audit.data['audit_call_id'] == audit.call_id
    assert audit.data['run_status'] == 'completed'


def test_unknown_run_is_a_structured_failure():
    subject = runtime()
    result = subject.call('evidence.assess', {'run_id': 'e' * 32})
    assert not result.ok and result.error.code == 'unknown_run'


@pytest.mark.parametrize('bounds', [{'max_calls': 1}, {'max_bytes': 1}, {'max_evidence': 1}])
def test_bounded_snapshot_never_assigns_global_100_percent_to_partial_coverage(bounds):
    subject = runtime()
    first = subject.call('measure', {'value': 1})
    subject.call('measure', {'value': 2}, run_id=first.run_id)
    report = assess_snapshot(subject.store.evidence_snapshot(first.run_id, **bounds))
    assert report['truncated'] and report['status'] == 'incomplete'
    assert report['traceability_score'] is None and not report['integrity_valid']


def test_snapshot_is_consistent_when_another_connection_commits_mid_read(tmp_path):
    first_store, second_store = Store(tmp_path / 'runtime.db'), Store(tmp_path / 'runtime.db')
    subject, other = runtime(first_store), runtime(second_store)
    result = subject.call('measure', {'value': 1})
    started, committed = threading.Event(), threading.Event()
    def trace(statement):
        if statement.startswith('SELECT c.id') and not started.is_set():
            started.set()
            assert committed.wait(5)
    first_store._connection.set_trace_callback(trace)
    def write():
        assert started.wait(5)
        try:
            return other.call('measure', {'value': 2}, run_id=result.run_id)
        finally:
            committed.set()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(write)
            snapshot = first_store.evidence_snapshot(result.run_id)
            assert future.result().ok
        first_store._connection.set_trace_callback(None)
        assert len(snapshot['calls']) == 1 and len(snapshot['evidence']) == 2
        assert len(first_store.list_calls(result.run_id)) == 2
        assert assess_snapshot(snapshot)['integrity_valid']
    finally:
        first_store.close()
        second_store.close()
