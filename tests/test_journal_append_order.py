"""A wall-clock correction must not reorder an append-only execution journal."""
import hashlib
import json
import sqlite3

import pytest

from harness.core import Capability, Registry, Runtime, Store
from harness.core.store import StoreError


@pytest.mark.parametrize('times', [(300., 100., 100.), (100., 100., 100.)])
def test_calls_and_evidence_keep_append_order_across_clock_changes_and_reopen(tmp_path, monkeypatch, times):
    import harness.core.store as module
    clock = [times[0]]
    monkeypatch.setattr(module.time, 'time', lambda: clock[0])
    registry = Registry()
    registry.register(Capability('inspect', 'Inspect', lambda a, c: {'found': True}))
    path = tmp_path / 'runtime.db'
    with_store = Store(path)
    try:
        runtime = Runtime(registry, with_store)
        run_id = runtime.create_run()
        results = []
        for value in times[:2]:
            clock[0] = value
            results.append(runtime.call('inspect', {}, run_id=run_id))
        old_calls = with_store.list_calls(run_id)
        old_evidence = with_store.list_evidence(run_id)
    finally:
        with_store.close()
    store = Store(path)
    try:
        store._connection.execute('VACUUM')
        assert store.list_calls(run_id) == old_calls
        assert store.list_evidence(run_id) == old_evidence
        clock[0] = times[2]
        results.append(Runtime(registry, store).call('inspect', {}, run_id=run_id))
        assert all(result.ok for result in results)
        assert [row['id'] for row in store.list_calls(run_id)] == [r.call_id for r in results]
        assert store.list_calls(run_id)[:-1] == old_calls
        assert store.list_evidence(run_id)[:-1] == old_evidence
        expected = [r.evidence_ids[0] for r in results]
        assert [row['id'] for row in store.list_evidence(run_id)] == expected
        snapshot = store.evidence_snapshot(run_id)
        assert [row['id'] for row in snapshot['evidence']] == expected
        assert [row['created_at'] for row in snapshot['evidence']] == list(times)
    finally:
        store.close()


def test_legacy_evidence_migration_and_unchanged_eight_column_writer(tmp_path):
    path = tmp_path / 'runtime.db'
    store = Store(path)
    run_id = store.create_run()
    first = store.record_evidence(run_id, None, {'initial': True})
    store.close()
    with sqlite3.connect(path) as db:
        db.execute('DROP TRIGGER evidence_persist_order')
        db.execute('DROP TABLE evidence_order')
        original = db.execute('SELECT * FROM evidence').fetchall()
    store = Store(path)
    try:
        with sqlite3.connect(path) as db:
            assert db.execute('SELECT * FROM evidence').fetchall() == original
            data = json.dumps({'legacy': True})
            db.execute('INSERT INTO evidence VALUES (?,?,?,?,?,?,?,?)',
                       ('legacy-proof', run_id, None, '', '[]', data,
                        hashlib.sha256(data.encode()).hexdigest(), 1.))
        assert [e['id'] for e in store.list_evidence(run_id)] == [first, 'legacy-proof']
        assert [e['id'] for e in store.evidence_snapshot(run_id)['evidence']] == [first, 'legacy-proof']
    finally:
        store.close()


def test_missing_order_metadata_is_explicit_and_repaired_only_on_reopen(tmp_path):
    path = tmp_path / 'runtime.db'
    store = Store(path)
    run_id = store.create_run()
    evidence_id = store.record_evidence(run_id, None, {'preserved': True})
    store._connection.execute('DELETE FROM evidence_order WHERE evidence_id=?', (evidence_id,))
    try:
        for read in (store.list_evidence, store.evidence_snapshot):
            with pytest.raises(StoreError) as error:
                read(run_id)
            assert error.value.code == 'evidence_order_unavailable'
    finally:
        store.close()
    store = Store(path)
    try:
        assert [e['id'] for e in store.list_evidence(run_id)] == [evidence_id]
        assert store.get_evidence(evidence_id)['data'] == {'preserved': True}
    finally:
        store.close()
