"""Product source permissions survive trusted worker threads without sharing grants."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from types import SimpleNamespace

import pytest

from harness.access import SourceAccessDenied, SourceAccessPolicy
from harness.compat.query_broker import QueryDispatcher
from harness.product.store import ProductStore
from harness.product.config import Workspace


@pytest.fixture
def authorities(tmp_path):
    clock = [1000.0]
    store = ProductStore(tmp_path, clock=lambda: clock[0])
    store.ensure_workspace('main', 'client-a', 'alice', sources=('public', 'protected'))
    store.set_member('main', 'alice', 'bob', 'analyst', sources=('public', 'protected'))
    gate = SourceAccessPolicy({'protected': 'public'})
    gate.require_actor_scope()
    def actor(user='alice', *, sources=('public', 'protected'), expires_at=1300):
        return gate.actor_scope(store=store, workspace_id='main', user_id=user,
                                 sources=sources, expires_at=expires_at)
    yield store, gate, actor, clock
    store.close()


def test_product_refuses_missing_context_even_for_unprotected_sources(authorities):
    _, gate, _, _ = authorities
    assert gate.allowed('public') is False
    with pytest.raises(SourceAccessDenied, match='context is required'):
        gate.require('public')
    with pytest.raises(SourceAccessDenied, match='context is required'):
        gate.activate('HERE BE DRAGONS')


def test_one_actor_activation_cannot_open_another_actor(authorities):
    store, gate, actor, _ = authorities
    with actor():
        with pytest.raises(SourceAccessDenied):
            gate.require('protected')
        assert gate.activate('HERE BE DRAGONS')['active'] is True
        gate.require('protected')
    assert store.source_activation('main', 'alice', 'protected')['active'] is True
    with actor('bob'):
        assert gate.status()['active'] is False
        assert gate.allowed('protected') is False
        gate.deactivate()
    with actor():
        assert gate.allowed('protected') is True
    assert gate._active is False  # Standalone/runtime-wide gate was never opened.


def test_source_subset_limits_status_and_rejects_other_unprotected_source(authorities):
    _, gate, actor, _ = authorities
    with actor(sources=('public',)):
        assert gate.status()['protected_sources'] == []
        assert gate.status()['active'] is False
        assert gate.active is False
        assert gate.activate('HERE BE DRAGONS')['active'] is False
        assert gate.deactivate()['active'] is False
        assert gate.allowed('public') is True
        assert gate.allowed('protected') is False
        with pytest.raises(SourceAccessDenied):
            gate.require('not-configured')


@pytest.mark.parametrize('managed', [False, True])
def test_no_protected_sources_is_inactive_without_writing_activation(tmp_path, monkeypatch, managed):
    store = ProductStore(tmp_path, clock=lambda: 1000)
    if managed:
        store.ensure_workspace('main', 'client-a', 'alice', sources=('public',))
    gate = SourceAccessPolicy()
    gate.require_actor_scope()
    monkeypatch.setattr(gate, '_actor_set_activations',
                        lambda *a, **kw: pytest.fail('No protected grant should be written'))
    try:
        with gate.actor_scope(store=store, workspace_id='main', user_id='alice',
                              sources=('public',), expires_at=1300):
            assert gate.active is False
            assert gate.status()['active'] is False
            assert gate.status()['protected_sources'] == []
            assert gate.activate('HERE BE DRAGONS')['active'] is False
            assert gate.deactivate()['active'] is False
            assert gate.allowed('public') is True
            with pytest.raises(SourceAccessDenied, match='exact confirmation'):
                gate.activate('yes')
        assert gate._active is False
        assert gate._actor_activations == {}
    finally:
        store.close()


def test_empty_actor_scope_cannot_activate_or_deactivate_another_actor_grant(authorities):
    store, gate, actor, _ = authorities
    with actor():
        gate.activate('HERE BE DRAGONS')
    alice_grant = store.source_activation('main', 'alice', 'protected')
    with actor('bob', sources=('public',)):
        assert gate.activate('HERE BE DRAGONS')['active'] is False
        assert gate.deactivate()['active'] is False
        assert gate.allowed('protected') is False
    assert store.source_activation('main', 'alice', 'protected') == alice_grant
    assert store.source_activation('main', 'bob', 'protected')['active'] is False
    assert gate._active is False


def test_revoked_protected_source_does_not_become_an_empty_active_scope(authorities):
    store, gate, actor, _ = authorities
    with actor('bob'):
        gate.activate('HERE BE DRAGONS')
        store.set_member('main', 'alice', 'bob', 'analyst', sources=('public',), expected_revision=1)
        assert gate.status()['protected_sources'] == []
        assert gate.active is False
        assert gate.activate('HERE BE DRAGONS')['active'] is False
        assert gate.deactivate()['active'] is False
        assert gate.allowed('protected') is False
        assert gate.allowed('public') is True
    assert gate._active is False


def test_expiry_and_revocation_during_io_discard_result(authorities):
    store, gate, actor, clock = authorities
    with actor(expires_at=1010):
        gate.activate('HERE BE DRAGONS')
        assert store.source_activation('main', 'alice', 'protected')['expires_at'] == 1010
        with pytest.raises(SourceAccessDenied, match='expired'):
            with gate.operation(('protected',)):
                clock[0] = 1010
    clock[0] = 1000
    with actor('bob'):
        with pytest.raises(SourceAccessDenied, match='authorized scope'):
            with gate.operation(('public',)):
                store.set_member('main', 'alice', 'bob', 'analyst', sources=('protected',), expected_revision=1)


def test_membership_revision_invalidates_existing_activation(authorities):
    store, gate, actor, _ = authorities
    with actor('bob'):
        gate.activate('HERE BE DRAGONS')
        store.set_member('main', 'alice', 'bob', 'analyst', sources=('public', 'protected'), expected_revision=1)
        assert gate.allowed('protected') is False


def test_copy_context_and_parallel_actors_preserve_identity(authorities):
    _, gate, actor, _ = authorities
    with actor():
        gate.activate('HERE BE DRAGONS')
        context = copy_context()
    def alice():
        return context.run(lambda: gate.allowed('protected'))
    def bob():
        with actor('bob'):
            return gate.allowed('protected')
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert pool.submit(alice).result() is True
        assert pool.submit(bob).result() is False
    assert gate.allowed('protected') is False


def test_sql_dispatcher_captures_trusted_parent_actor_and_checks_current_grant(authorities):
    store, gate, actor, _ = authorities
    class Connector:
        name = 'protected'
        capabilities = ('query',)
        source = SimpleNamespace(driver='sqlite')
        def query_rows(self, *args, **kwargs):
            return {'columns': ['one'], 'rows': [[1]], 'truncated': False, 'total': 1}
    connector = Connector()
    class Registry:
        def __iter__(self):
            return iter((connector,))
        def get(self, source):
            assert source == connector.name
            return connector
    service = SimpleNamespace(connector_registry=Registry(), access_policy=gate)
    with actor():
        gate.activate('HERE BE DRAGONS')
        dispatcher = QueryDispatcher(service)
    request = {'source': 'protected', 'sql': 'SELECT 1', 'parameters': [], 'max_rows': 1, 'include_total': True}
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(dispatcher.execute, request).result()['rows'] == [[1]]
        # Revoking in the store closes already-running dispatcher identities;
        # captured context is an identity, never a snapshot of authorization.
        store.set_member('main', 'alice', 'alice', 'owner', sources=('public',), expected_revision=1)
        with pytest.raises(SourceAccessDenied):
            pool.submit(dispatcher.execute, request).result()


def test_unmanaged_product_activation_remains_actor_local_without_persistent_memberships(tmp_path):
    store = ProductStore(tmp_path, clock=lambda: 1000)
    gate = SourceAccessPolicy({'protected': 'public'})
    gate.require_actor_scope()
    try:
        for user, active in [('alice', True), ('bob', False), ('alice', True)]:
            with gate.actor_scope(store=store, workspace_id='legacy', user_id=user,
                                   sources=('public', 'protected'), expires_at=1100):
                if user == 'alice' and not gate.allowed('protected'):
                    gate.activate('HERE BE DRAGONS')
                assert gate.allowed('protected') is active
    finally:
        store.close()


def test_protected_activation_is_conversation_bound_even_for_same_actor(authorities):
    store, gate, _, _ = authorities
    first = store.create_session('alice', Workspace('main'), 'codex', 'personal', 'Une')
    second = store.create_session('alice', Workspace('main'), 'codex', 'personal', 'Deux')
    def context(session):
        return gate.actor_scope(store=store, workspace_id='main', user_id='alice',
                                 sources=('public', 'protected'), expires_at=1300, session_id=session['id'])
    with context(first):
        assert gate.activate('HERE BE DRAGONS')['active'] is True
    with context(second):
        assert gate.allowed('protected') is False
        gate.activate('HERE BE DRAGONS')
        gate.deactivate()
    with context(first):
        assert gate.allowed('protected') is True


def test_share_revocation_during_unprotected_query_discards_result(authorities):
    store, gate, _, _ = authorities
    session = store.create_session('alice', Workspace('main'), 'codex', 'personal', 'Une')
    store.share_session(session['id'], 'alice', 'bob', 'contributor')
    store.revise(session, Workspace('main'), 'personal', actor_user_id='bob')
    with gate.actor_scope(store=store, workspace_id='main', user_id='bob', sources=('public',),
                           expires_at=1300, session_id=session['id']):
        with pytest.raises(SourceAccessDenied):
            with gate.operation(('public',)):
                store.share_session(session['id'], 'alice', 'bob', 'reader', expected_revision=1)
