"""Actor propagation and lock inventories are independent of SQL dialects."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from harness.persistence.security import current_state_scope, state_scope
from harness.product.store import ProductStore
from harness.product.transactions import (
    ACTOR_OPERATIONS, SERVICE_OPERATIONS, current_operation, operation, store_scope,
)


def test_every_product_service_entry_has_an_explicit_authority_classification():
    public = {name for name in dir(ProductStore) if not name.startswith('_')
              and callable(getattr(ProductStore, name))}
    utilities = {'close', 'db', 'read_db', 'subscribe'}
    assert public == set(ACTOR_OPERATIONS) | SERVICE_OPERATIONS | utilities
    assert not set(ACTOR_OPERATIONS) & SERVICE_OPERATIONS


def test_actor_scope_and_resources_do_not_escape_success_failure_or_nested_helper():
    @operation()
    def internal(session_id):
        assert current_state_scope().actor_id == 'alice'
        assert not current_state_scope().service
        assert ('conversation', session_id) in current_operation().resources

    @operation(actor='user_id')
    def acting(session_id, user_id, fail=False):
        internal(session_id)
        if fail:
            raise RuntimeError('fixture failure')
        return current_state_scope()

    original = current_state_scope()
    assert acting('conversation-a', 'alice').actor_id == 'alice'
    with pytest.raises(RuntimeError):
        acting('conversation-a', 'alice', fail=True)
    assert current_state_scope() == original
    assert current_operation().resources == ()


def test_authenticated_contributor_is_not_replaced_by_conversation_owner():
    @operation(actor='session_actor')
    def revise(session, actor_user_id=None):
        return current_state_scope()

    result = revise({'id': 'shared', 'user_id': 'alice'}, actor_user_id='bob')
    assert result.actor_id == 'bob' and not result.service


def test_actor_identity_is_isolated_between_concurrent_threads():
    @operation(actor='principal')
    def read(principal):
        return current_state_scope().actor_id, current_state_scope().service

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(read, [SimpleNamespace(user_id='actor-' + str(n)) for n in range(40)]))
    assert results == [('actor-' + str(n), False) for n in range(40)]
    assert current_state_scope().actor_id is None


def test_only_the_trusted_store_boundary_can_supply_service_scope():
    assert not current_state_scope().service
    with store_scope():
        assert current_state_scope().service
    assert not current_state_scope().service
    with state_scope('alice', 'workspace-a'):
        with store_scope():
            assert current_state_scope().actor_id == 'alice'
            assert not current_state_scope().service


def test_actor_and_workspace_scope_values_are_bounded_and_reset():
    for value in ('', 'bad\nidentity', 'a' * 513):
        with pytest.raises(ValueError):
            with state_scope(value):
                pass
    assert current_state_scope().actor_id is None


def test_nested_actor_cannot_change_identity_or_drop_workspace_authority():
    from harness.product.store import ProductError

    @operation(actor='user_id')
    def probe(user_id, workspace_id=None):
        return current_state_scope()

    with state_scope('bob', 'workspace-a'):
        result = probe('bob')
        assert result.actor_id == 'bob' and result.workspace_id == 'workspace-a'
        with pytest.raises(ProductError, match='identité'):
            probe('alice')
        with pytest.raises(ProductError, match='espace'):
            probe('bob', 'workspace-b')
        with pytest.raises(ProductError, match='absente'):
            probe(None)
    assert current_state_scope().actor_id is None


def test_failed_initialization_releases_owner_lock_while_traceback_is_retained(tmp_path, monkeypatch):
    initialize = ProductStore._initialize_state
    def unavailable(store):
        raise ValueError('Explicit state migration required')
    monkeypatch.setattr(ProductStore, '_initialize_state', unavailable)
    with pytest.raises(ValueError, match='migration required') as retained:
        ProductStore(tmp_path/'state')
    assert retained.value.__traceback__ is not None
    monkeypatch.setattr(ProductStore, '_initialize_state', initialize)
    recovered = ProductStore(tmp_path/'state')
    recovered.close()


def test_delegation_locks_parent_conversation_and_capacity_together():
    @operation(actor='parent_actor')
    def delegate(parent):
        return current_operation().resources
    result = delegate({'session_id':'conversation-parent', 'user_id':'alice'})
    assert ('conversation', 'conversation-parent') in result
    assert ('admission', 'capacity') in result


def test_failed_connection_setup_returns_checkout_without_publishing_event(tmp_path, monkeypatch):
    import sqlite3
    import harness.product.store as module
    store = ProductStore(tmp_path/'state')
    notified = []
    store.subscribe(notified.append)
    original = module.connect
    opened = []
    def failing(*args, **kwargs):
        connection = original(*args, **kwargs)
        execute = connection.execute
        def unavailable(statement, *values, **options):
            if statement == 'PRAGMA foreign_keys=ON':
                raise sqlite3.OperationalError('synthetic connection setup failure')
            return execute(statement, *values, **options)
        connection.execute = unavailable
        opened.append(connection)
        return connection
    try:
        with monkeypatch.context() as patch:
            patch.setattr(module, 'connect', failing)
            with pytest.raises(sqlite3.OperationalError, match='connection setup'):
                store.event('unknown-session', 'synthetic', {})
        assert opened and opened[0].core.closed and not notified
        with store.read_db() as connection:
            assert connection.execute('SELECT count(*) FROM events').fetchone()[0] == 0
    finally:
        store.close()
