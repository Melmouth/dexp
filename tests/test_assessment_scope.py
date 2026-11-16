"""Evaluation roles never hide real operations or damage legacy journal rows."""
import json
import sqlite3

import pytest

from harness.core import Capability, Registry, Runtime, Store
from harness.core.store import digest
from harness.core.store import StoreError
from harness.plugins.evidence import assess_snapshot, register


def test_simultaneous_legacy_audit_does_not_lower_business_traceability():
    registry = Registry()
    register(registry)
    registry.register(Capability('observe', 'fixture', lambda a, c: {'count': 2}))
    runtime = Runtime(registry)
    result = runtime.call('observe', {})
    runtime.store.claim_call(result.run_id, 'a' * 32, 'legacy.demonstrability_score', {}, None,
                             digest({}), execution_role='assessment')
    report = runtime.call('evidence.assess', {'run_id': result.run_id}, run_id=result.run_id)
    assert report.ok and report.data['assessment']['status'] == 'traceable'
    assert report.data['assessment']['counts']['pending'] == 0
    assert report.data['assessment']['traceability_score'] == 100
    pending = 'b' * 32
    runtime.store.claim_call(result.run_id, pending, 'observe', {}, None, digest({}))
    current = assess_snapshot(runtime.store.evidence_snapshot(result.run_id))
    assert current['status'] == 'incomplete' and current['counts']['pending'] == 1
    assert current['failures'][0]['call_id'] == pending


def test_assessment_diagnostics_do_not_consume_business_snapshot_limits():
    registry = Registry()
    registry.register(Capability('observe', 'fixture', lambda a, c: {'value': 1}))
    runtime = Runtime(registry)
    result = runtime.call('observe', {})
    for n in range(205):
        runtime.store.claim_call(result.run_id, f'{n:032x}', 'legacy.demonstrability_score', {}, None,
                                 digest({}), execution_role='assessment')
    snapshot = runtime.store.evidence_snapshot(result.run_id, max_calls=2)
    assert not snapshot['truncated'] and len(snapshot['calls']) == 1
    assert snapshot['assessment_diagnostics_truncated'] and len(snapshot['assessment_calls']) == 200
    assert assess_snapshot(snapshot)['status'] == 'traceable'


def test_additive_role_migration_preserves_old_calls_and_original_insert_shape(tmp_path):
    path = tmp_path / 'runtime.db'
    store = Store(path)
    run = store.create_run()
    store.claim_call(run, 'f' * 32, 'legacy.demonstrability_score', {}, None, digest({}))
    original = dict(store._connection.execute('SELECT * FROM calls').fetchone())
    store._connection.execute('DROP TABLE call_roles')
    store.close()
    store = Store(path)
    assert dict(store._connection.execute('SELECT * FROM calls').fetchone()) == original
    assert len(store._connection.execute('PRAGMA table_info(calls)').fetchall()) == 8
    assert store.evidence_snapshot(run)['calls'] == []
    # An old binary can still append its original eight-column call record.
    store._connection.execute('INSERT INTO calls VALUES (?,?,?,?,?,?,?,?)',
        ('e' * 32, run, 'observe', json.dumps({}), 'running', 1, None, None))
    appended = store.evidence_snapshot(run)['calls'][0]
    assert appended['id'] == 'e' * 32 and appended['sequence'] > 0
    store.close()
    store = Store(path)
    assert store.evidence_snapshot(run)['calls'][0]['sequence'] == appended['sequence']
    store._connection.execute('INSERT INTO calls VALUES (?,?,?,?,?,?,?,?)',
        ('d' * 32, run, 'observe', json.dumps({}), 'running', -1, None, None))
    assert [call['id'] for call in store.evidence_snapshot(run)['calls']] == ['e' * 32, 'd' * 32]
    store.close()


def test_legacy_role_table_migration_preserves_rowid_frontiers_and_explicit_roles(tmp_path):
    path = tmp_path / 'runtime.db'
    store = Store(path)
    run = store.create_run()
    for n, capability in enumerate(('observe', 'custom_audit', 'legacy.demonstrability_score'), 1):
        store.claim_call(run, f'{n:032x}', capability, {}, None, digest({}))
    db = store._connection
    db.execute('DROP TRIGGER calls_persist_order')
    db.execute('DROP TABLE call_roles')
    db.execute('CREATE TABLE call_roles(call_id TEXT PRIMARY KEY REFERENCES calls(id), execution_role TEXT NOT NULL)')
    db.execute('INSERT INTO call_roles VALUES (?,?)', (f'{1:032x}', 'operation'))
    db.execute('INSERT INTO call_roles VALUES (?,?)', (f'{2:032x}', 'assessment'))
    # Existing gaps and out-of-order timestamps must keep the old frontier.
    for n, rowid in ((3, 30), (2, 20), (1, 10)):
        db.execute('UPDATE calls SET rowid=?,started_at=? WHERE id=?', (rowid, -n, f'{n:032x}'))
    original = [tuple(row) for row in db.execute('SELECT * FROM calls ORDER BY id')]
    store.close()
    store = Store(path)
    assert [tuple(row) for row in store._connection.execute('SELECT * FROM calls ORDER BY id')] == original
    roles = [tuple(row) for row in store._connection.execute(
        'SELECT sequence,call_id,execution_role FROM call_roles ORDER BY sequence')]
    assert roles == [(10, f'{1:032x}', 'operation'), (20, f'{2:032x}', 'assessment'),
                     (30, f'{3:032x}', 'assessment')]
    snapshot = store.evidence_snapshot(run)
    assert snapshot['watermark']['call_sequence'] == 10
    assert snapshot['calls'][0]['id'] == f'{1:032x}'
    # A legacy INSERT is immediately tracked without changing its original shape.
    store._connection.execute('INSERT INTO calls VALUES (?,?,?,?,?,?,?,?)',
        ('e' * 32, run, 'observe', '{}', 'running', -100, None, None))
    assert store.evidence_snapshot(run)['watermark']['call_sequence'] > 30
    assert len(store._connection.execute('PRAGMA table_info(calls)').fetchall()) == 8
    store.close()


def test_call_sequence_survives_rowid_reordering_vacuum_and_deleted_high_watermark(tmp_path):
    store = Store(tmp_path / 'runtime.db')
    run = store.create_run()
    for identifier in ('a' * 32, 'b' * 32):
        store.claim_call(run, identifier, 'observe', {}, None, digest({}))
    before = store.evidence_snapshot(run)
    db = store._connection
    db.execute('UPDATE calls SET rowid=100,started_at=-100 WHERE id=?', ('a' * 32,))
    db.execute('VACUUM')
    after = store.evidence_snapshot(run)
    assert [(call['id'], call['sequence']) for call in after['calls']] == [
        (call['id'], call['sequence']) for call in before['calls']]
    assert after['watermark'] == before['watermark']
    # SQLite versions may retain or renumber rowids during VACUUM. The explicit
    # rowid move above exercises the loss of their previous ordering either way.
    highest = before['watermark']['call_sequence']
    # AUTOINCREMENT must retain its frontier even if an operator removes the
    # newest unfinished record before compacting the journal.
    db.execute('DELETE FROM call_roles WHERE call_id=?', ('b' * 32,))
    db.execute('DELETE FROM calls WHERE id=?', ('b' * 32,))
    db.execute('VACUUM')
    store.claim_call(run, 'c' * 32, 'observe', {}, None, digest({}))
    assert store.evidence_snapshot(run)['watermark']['call_sequence'] > highest
    store.close()


def test_missing_order_never_produces_a_false_snapshot_and_reopening_repairs_legacy_append(tmp_path):
    path = tmp_path / 'runtime.db'
    store = Store(path)
    run = store.create_run()
    store.claim_call(run, 'a' * 32, 'observe', {}, None, digest({}))
    previous = store.evidence_snapshot(run)['watermark']['call_sequence']
    # Simulate an old operator dropping the additive trigger before appending.
    store._connection.execute('DROP TRIGGER calls_persist_order')
    store._connection.execute('INSERT INTO calls VALUES (?,?,?,?,?,?,?,?)',
        ('b' * 32, run, 'observe', '{}', 'running', -100, None, None))
    with pytest.raises(StoreError) as rejected:
        store.evidence_snapshot(run)
    assert rejected.value.code == 'call_order_unavailable'
    store.close()
    store = Store(path)
    repaired = store.evidence_snapshot(run)
    assert [call['id'] for call in repaired['calls']] == ['a' * 32, 'b' * 32]
    assert repaired['watermark']['call_sequence'] > previous
    store.close()


def test_role_order_migration_is_atomic_when_a_legacy_role_is_corrupted(tmp_path):
    path = tmp_path / 'runtime.db'
    store = Store(path)
    run = store.create_run()
    store.claim_call(run, 'a' * 32, 'observe', {}, None, digest({}))
    db = store._connection
    db.execute('DROP TRIGGER calls_persist_order')
    db.execute('DROP TABLE call_roles')
    db.execute('CREATE TABLE call_roles(call_id TEXT PRIMARY KEY,execution_role TEXT NOT NULL)')
    db.execute('INSERT INTO call_roles VALUES (?,?)', ('a' * 32, 'invalid_role'))
    before = tuple(db.execute('SELECT * FROM calls').fetchone())
    store.close()
    with pytest.raises(sqlite3.IntegrityError):
        Store(path)
    with sqlite3.connect(path) as old:
        assert tuple(old.execute('SELECT * FROM calls').fetchone()) == before
        assert old.execute('SELECT * FROM call_roles').fetchall() == [('a' * 32, 'invalid_role')]
        assert old.execute("SELECT name FROM sqlite_master WHERE name='call_roles_ordered'").fetchone() is None


def test_idempotent_replay_does_not_allocate_a_second_call_sequence():
    registry = Registry()
    writes = []
    registry.register(Capability('write', 'fixture', lambda a, c: writes.append(1) or {'written': True},
                                 read_only=False, permission='write'))
    runtime = Runtime(registry, grants=('read', 'write'), authorization={'mode': 'trusted'})
    first = runtime.call('write', {}, idempotency_key='one-write')
    assert first.ok
    before = runtime.store.evidence_snapshot(first.run_id)
    replay = runtime.call('write', {}, run_id=first.run_id, idempotency_key='one-write')
    after = runtime.store.evidence_snapshot(first.run_id)
    assert replay.ok and replay.replayed and writes == [1]
    assert after['watermark']['call_sequence'] == before['watermark']['call_sequence']
    assert after['watermark']['event_sequence'] > before['watermark']['event_sequence']
    assert len(after['calls']) == 1


def test_watermark_follows_insertions_when_wall_clock_moves_backwards():
    store = Store()
    run = store.create_run()
    store.claim_call(run, 'a' * 32, 'observe', {}, None, digest({}))
    first = store.evidence_snapshot(run)['watermark']['call_sequence']
    store.claim_call(run, 'b' * 32, 'observe', {}, None, digest({}))
    store._connection.execute('UPDATE calls SET started_at=-100 WHERE id=?', ('b' * 32,))
    snapshot = store.evidence_snapshot(run)
    assert [c['id'] for c in snapshot['calls']] == ['a' * 32, 'b' * 32]
    assert snapshot['watermark']['call_sequence'] > first


def test_assessment_role_is_trusted_registration_not_model_input():
    with pytest.raises(ValueError):
        Capability('write', 'fixture', lambda a, c: {}, read_only=False, permission='write', execution_role='assessment')
    registry = Registry()
    registry.register(Capability('observe', 'fixture', lambda a, c: {},
        input_schema={'type': 'object', 'properties': {}, 'additionalProperties': False}))
    runtime = Runtime(registry)
    result = runtime.call('observe', {'execution_role': 'assessment'})
    assert not result.ok
    snapshot = runtime.store.evidence_snapshot(result.run_id)
    assert assess_snapshot(snapshot)['counts']['rejected'] == 1


def test_failed_audit_remains_in_diagnostics_without_becoming_business_success():
    registry = Registry()
    register(registry)
    registry.register(Capability('audit_failed', 'fixture', lambda a, c: 1 / 0, execution_role='assessment'))
    runtime = Runtime(registry)
    failed = runtime.call('audit_failed', {})
    snapshot = runtime.store.evidence_snapshot(failed.run_id)
    assert assess_snapshot(snapshot)['status'] == 'empty'
    assert len(snapshot['assessment_calls']) == 1
    assert snapshot['assessment_calls'][0]['status'] == 'failed'
    assert json.loads(snapshot['assessment_calls'][0]['result'])['ok'] is False


def test_rejected_audits_remain_diagnostic_without_consuming_operation_event_budget():
    registry = Registry()
    register(registry)
    registry.register(Capability('observe', 'fixture', lambda a, c: {'value': 1}))
    runtime = Runtime(registry)
    result = runtime.call('observe', {})
    for _ in range(5):
        rejected = runtime.call('evidence.assess', {}, run_id=result.run_id)
        assert not rejected.ok and rejected.error.code == 'invalid_arguments'
    snapshot = runtime.store.evidence_snapshot(result.run_id, max_events=1)
    assert not snapshot['truncated'] and not snapshot['events']
    assert len(snapshot['assessment_events']) == 5
    assert assess_snapshot(snapshot)['status'] == 'traceable'


def test_failed_assessment_in_separate_run_remains_linked_to_its_target():
    registry = Registry()
    register(registry)
    registry.register(Capability('observe', 'fixture', lambda a, c: {'value': 1}))
    runtime = Runtime(registry)
    target = runtime.call('observe', {})
    audit = runtime.create_run('separate audit')
    failed_id = 'f' * 32
    runtime.store.claim_call(audit, failed_id, 'evidence.assess', {'run_id': target.run_id}, None,
                             digest({}), execution_role='assessment')
    runtime.store.finish_call(failed_id, {'ok': False, 'error': {'code': 'execution_failed'}})
    snapshot = runtime.store.evidence_snapshot(target.run_id)
    assert snapshot['assessment_calls'][0]['id'] == failed_id
    assert assess_snapshot(snapshot)['status'] == 'traceable'
