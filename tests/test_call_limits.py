from concurrent.futures import ThreadPoolExecutor
import sqlite3
import time

import pytest

from harness.core import Capability, Registry, Runtime, Store
from harness.core.store import StoreError


@pytest.fixture
def registry():
    registry = Registry()
    registry.register(Capability('inspect', 'Read metadata', lambda arguments, context: {'found': True}))
    return registry


def test_default_investigation_can_continue_beyond_previous_limits(tmp_path, registry):
    store = Store(tmp_path / 'runtime.db')
    try:
        runtime = Runtime(registry, store)
        run_id = runtime.create_run('Investigate multiple related tables')
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(lambda _: runtime.call('inspect', {}, run_id=run_id), range(225)))
        assert all(result.ok for result in results)
        assert {result.run_id for result in results} == {run_id}
        assert store.get_run(run_id)['max_calls'] == 0
        assert store.get_run(run_id)['calls'] == 225
        assert len(store.list_calls(run_id)) == 225
        assert all(result.evidence_ids for result in results)
        assert not any(event['topic'] == 'call.rejected' for event in store.events(run_id))
        assert store.get_run(store.create_run())['max_calls'] == 0
    finally:
        store.close()


def test_existing_capped_run_resumes_without_resetting_its_journal(tmp_path, registry):
    path = tmp_path / 'runtime.db'
    store = Store(path)
    try:
        runtime = Runtime(registry, store, max_calls=200)
        run_id = runtime.create_run('Existing investigation')
        for _ in range(200):
            assert runtime.call('inspect', {}, run_id=run_id).ok
        assert runtime.call('inspect', {}, run_id=run_id).error.code == 'budget_exceeded'
        old_run = store.get_run(run_id)
        old_calls = store.list_calls(run_id)
        old_evidence = store.list_evidence(run_id)
        old_events = store.events(run_id)
    finally:
        store.close()

    # A new runtime must respect the persisted cap until an operator changes it.
    store = Store(path)
    try:
        runtime = Runtime(registry, store)
        assert store.get_run(run_id) == old_run
        store.set_run_call_limit(run_id, 0)
        adjusted = store.get_run(run_id)
        assert adjusted['max_calls'] == 0
        assert {key: value for key, value in adjusted.items() if key not in ('max_calls', 'updated_at')} == {
            key: value for key, value in old_run.items() if key not in ('max_calls', 'updated_at')}
        assert store.list_calls(run_id) == old_calls
        assert store.list_evidence(run_id) == old_evidence
        events = store.events(run_id)
        assert events[:-1] == old_events
        assert events[-1]['topic'] == 'run.call_limit_changed'
        assert events[-1]['payload'] == {'old_max_calls': 200, 'max_calls': 0, 'calls': 200}
        store.set_run_call_limit(run_id, 0)
        assert store.events(run_id) == events
        assert store.get_run(run_id) == adjusted
        result = runtime.call('inspect', {}, run_id=run_id)
        assert result.ok and result.run_id == run_id
        assert store.get_run(run_id)['calls'] == 201
        assert store.list_calls(run_id)[:-1] == old_calls
        assert store.list_evidence(run_id)[:len(old_evidence)] == old_evidence
        assert any(event['payload'].get('code') == 'budget_exceeded' for event in store.events(run_id))
    finally:
        store.close()


def test_explicit_limit_remains_atomic_between_connections(tmp_path, registry):
    path = tmp_path / 'runtime.db'
    stores = [Store(path), Store(path)]
    try:
        runtimes = [Runtime(registry, store, max_calls=3) for store in stores]
        run_id = runtimes[0].create_run()
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(
                lambda index: runtimes[index % 2].call('inspect', {}, run_id=run_id), range(12)))
        assert sum(result.ok for result in results) == 3
        assert all(result.ok or result.error.code == 'budget_exceeded' for result in results)
        assert stores[0].get_run(run_id)['calls'] == 3
        assert len(stores[0].list_calls(run_id)) == 3
        uncapped = runtimes[0].create_run(max_calls=0)
        assert all(runtimes[0].call('inspect', {}, run_id=uncapped).ok for _ in range(4))
    finally:
        for store in stores:
            store.close()


def test_replay_is_not_charged_again_at_explicit_limit(registry):
    writes = []
    registry.register(Capability('save', 'Save', lambda arguments, context: writes.append(1) or {'saved': True},
                                 permission='write', read_only=False))
    store = Store()
    try:
        runtime = Runtime(registry, store, grants=('write',), max_calls=1)
        run_id = runtime.create_run()
        first = runtime.call('save', {}, run_id=run_id, idempotency_key='once')
        replay = runtime.call('save', {}, run_id=run_id, idempotency_key='once')
        assert first.ok and replay.ok and replay.replayed
        assert replay.evidence_ids == first.evidence_ids
        assert len(writes) == store.get_run(run_id)['calls'] == 1
        store.set_run_call_limit(run_id, 0)
        assert runtime.call('save', {}, run_id=run_id, idempotency_key='once').replayed
        assert len(writes) == store.get_run(run_id)['calls'] == 1
    finally:
        store.close()


@pytest.mark.parametrize('value', [True, False, -1, 1.5, '5', None])
def test_invalid_call_limit_cannot_change_state(registry, value):
    store = Store()
    try:
        run_id = store.create_run(max_calls=1)
        original = store.get_run(run_id)
        original_events = store.events(run_id)
        with pytest.raises(ValueError, match='nonnegative integer'):
            Runtime(registry, store, max_calls=value)
        with pytest.raises(ValueError, match='nonnegative integer'):
            store.create_run(max_calls=value)
        with pytest.raises(ValueError, match='nonnegative integer'):
            store.set_run_call_limit(run_id, value)
        assert store.get_run(run_id) == original
        assert store.events(run_id) == original_events
    finally:
        store.close()


@pytest.mark.parametrize('status', ['completed', 'cancelled', 'failed'])
def test_changing_call_limit_cannot_reopen_terminal_run(status):
    store = Store()
    try:
        run_id = store.create_run(max_calls=1)
        store.set_run_status(run_id, status)
        original = store.get_run(run_id)
        original_events = store.events(run_id)
        with pytest.raises(StoreError) as error:
            store.set_run_call_limit(run_id, 0)
        assert error.value.code == 'run_closed'
        assert store.get_run(run_id) == original
        assert store.events(run_id) == original_events
        with pytest.raises(StoreError) as error:
            store.set_run_call_limit('unknown', 0)
        assert error.value.code == 'unknown_run'
    finally:
        store.close()


def test_removing_call_limit_does_not_remove_deadline(registry):
    store = Store()
    try:
        deadline = time.time() - 1
        run_id = store.create_run(max_calls=1, deadline_at=deadline)
        store.set_run_call_limit(run_id, 0)
        assert store.get_run(run_id)['deadline_at'] == deadline
        result = Runtime(registry, store).call('inspect', {}, run_id=run_id)
        assert result.error.code == 'deadline_exceeded'
        assert store.get_run(run_id)['calls'] == 0
    finally:
        store.close()


def test_call_limit_adjustment_rolls_back_if_audit_write_fails(tmp_path):
    path = tmp_path / 'runtime.db'
    store = Store(path)
    try:
        run_id = store.create_run(max_calls=1)
        original = store.get_run(run_id)
        with sqlite3.connect(path) as db:
            db.execute("""CREATE TRIGGER fail_limit_audit BEFORE INSERT ON events
                          WHEN NEW.topic = 'run.call_limit_changed'
                          BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END""")
        with pytest.raises(sqlite3.IntegrityError, match='audit unavailable'):
            store.set_run_call_limit(run_id, 0)
        assert store.get_run(run_id) == original
        assert not store.latest_event('run.call_limit_changed', run_id)
    finally:
        store.close()
