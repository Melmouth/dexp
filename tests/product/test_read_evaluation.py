"""Read reuse cannot survive a guard, change authority or mask final revocation."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
import os
import sqlite3
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.exc import ResourceClosedError

from harness.persistence import PersistenceSettings, migration_context, target_for
from harness.persistence.security import state_scope
from harness.product.admin_service import AdminService
from harness.product.config import ProductConfig, Workspace
from harness.product.native_login_dispatch import native_login_lease
from harness.product.read_evaluation import current, fresh, unit
from harness.product.store import ProductError, ProductStore
from harness.product.task_leases import execution_lease


@pytest.fixture(params=['sqlite', 'postgres'])
def state(tmp_path, request):
    settings = None
    if request.param == 'postgres':
        if not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'):
            pytest.skip('Explicit disposable PostgreSQL required')
        settings = PersistenceSettings(mode='postgres', dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
            migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
            application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'],
            namespace='read-evaluation-' + uuid4().hex)
    with migration_context():
        store = ProductStore(tmp_path / 'product', persistence=settings)
    store.ensure_workspace('main', 'company', 'alice', sources=('business',))
    store.set_member('main', 'alice', 'bob', 'analyst', sources=('business',))
    yield store, settings
    store.close()
    if settings:
        import psycopg2
        from psycopg2 import sql
        with psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN']) as db:
            with db.cursor() as cursor:
                cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(
                    sql.Identifier(target_for(store.path).schema)))


def test_exact_scope_reuses_read_connection_and_closes_on_success_or_failure(state, monkeypatch):
    store, _ = state
    opened, closed = [], []
    original = store._read_transaction
    @contextmanager
    def observed():
        with original() as db:
            opened.append(db)
            try:yield db
            finally:closed.append(db)
    monkeypatch.setattr(store, '_read_transaction', observed)
    with unit() as frame:
        for _ in range(5):
            with store.read_db() as db:assert db is opened[0]
        assert len(opened) == 1 and not closed
    assert closed == opened and not frame.active and not frame.connections
    with store.read_db() as db:assert db is not opened[0]
    with pytest.raises(RuntimeError, match='guard failed'):
        with unit() as failed:
            with store.read_db():pass
            raise RuntimeError('guard failed')
    assert closed == opened and not failed.active and not failed.connections
    with pytest.raises((sqlite3.ProgrammingError, sqlite3.OperationalError, ResourceClosedError)):
        opened[0].execute('SELECT 1')


def test_actor_workspace_service_and_nested_units_have_distinct_transactions(state):
    store, _ = state
    session = store.create_session('alice', Workspace('main', managed=True, sources=('business',)),
                                   'codex', 'personal', 'Private fixture')
    with unit():
        identities = []
        for actor, workspace, service in [('alice', 'main', False), ('bob', 'main', False),
                                           ('alice', 'other', False), (None, None, True)]:
            with state_scope(actor, workspace, service=service), store.read_db() as db:
                assert all(db is not previous for previous in identities)
                identities.append(db)
                if store.is_postgres:
                    values = db.execute("SELECT current_setting('harness.actor_id',true) AS actor, "
                        "current_setting('harness.workspace_id',true) AS workspace, "
                        "current_setting('harness.service_scope',true) AS service").fetchone()
                    assert tuple(values) == (actor or '', workspace or '', str(service).lower())
                    visible = db.execute('SELECT id FROM sessions').fetchall()
                    assert bool(visible) == (service or (actor == 'alice' and workspace == 'main'))
        with state_scope('alice', 'main'):
            with store.read_db() as db:assert db is identities[0]
            with unit():
                with store.read_db() as nested:assert nested is not identities[0]
            with store.read_db() as db:assert db is identities[0]
            assert db.execute('SELECT id FROM sessions WHERE id=?', (session['id'],)).fetchone()


def test_reads_cannot_write_or_borrow_write_connections(state):
    store, _ = state
    with unit(), state_scope(service=True):
        with store.read_db() as reader:
            with pytest.raises((sqlite3.OperationalError, sqlite3.IntegrityError)):
                reader.execute("UPDATE collab_workspaces SET policy_version='forged'")
        with store.db() as writer:
            assert writer is not reader
            writer.execute("UPDATE collab_workspaces SET policy_version='new-policy' WHERE id='main'")
    with state_scope(service=True), store.read_db() as fresh:
        assert fresh.execute("SELECT policy_version FROM collab_workspaces WHERE id='main'").fetchone()[0] == 'new-policy'


def test_store_instances_never_borrow_each_others_connections(state):
    store, _ = state
    # Two server-side repositories may address the same authority; their
    # connection owners still differ, without initializing or rewriting state.
    other = object.__new__(ProductStore)
    other.__dict__ = store.__dict__.copy()
    with unit():
        with store.read_db() as first, other.read_db() as second:
            assert first is not second
        with store.read_db() as repeated:assert repeated is first


def test_fresh_reads_mask_every_inherited_unit_without_mutating_its_scope(state):
    store, _ = state
    with unit() as parent, store.read_db() as original:
        with fresh():
            assert current() is None
            with store.read_db() as first, store.read_db() as second:
                assert first is not original and second is not first
        assert current() is parent
        with store.read_db() as repeated:assert repeated is original


def test_copied_context_never_reuses_connection_on_another_thread_or_after_close(state):
    store, _ = state
    def read():
        with store.read_db() as db:
            db.execute('SELECT 1').fetchone()
            return db
    with unit():
        with store.read_db() as original:
            retained = copy_context()
            with ThreadPoolExecutor(max_workers=1) as pool:
                foreign = pool.submit(retained.run, read).result(timeout=10)
            assert foreign is not original
        assert retained.run(current) is not None
    assert retained.run(current) is None
    assert retained.run(read) is not original


def test_async_tasks_cannot_keep_a_synchronous_read_unit(state):
    store, _ = state
    async def inspect(original):
        assert current() is None
        with pytest.raises(RuntimeError, match='synchronous'):
            with unit():pass
        with store.read_db() as separate:assert separate is not original
    with unit(), store.read_db() as original:
        asyncio.run(inspect(original))


@pytest.mark.parametrize('kind', ['model', 'native-login'])
def test_lease_identity_is_part_of_scope_and_fresh_read_fences_expiration(state, kind):
    store, _ = state
    clock = [1000]
    store.clock = lambda: clock[0]
    if kind == 'model':
        session = store.create_session('alice', Workspace('main', managed=True, sources=('business',)),
                                       'codex', 'personal', 'Lease fixture')
        task, _ = store.create_task(session, 'Synthetic', 'lease', per_user=2, total=3,
            dispatch_context={'principal': {'user_id': 'alice', 'expires_at': 2000},
                              'connection_mode': 'native_subscription', 'native_host_id': 'host',
                              'account_scope': 'fixture-account'})
        claim = store.claim_dispatch('worker', 'host', ttl=5)
        scope = lambda owner, generation: execution_lease(store, task['id'], owner, generation)
        code = 'task_ownership_lost'
    else:
        store.enqueue_native_login('login', {'user_id': 'alice', 'workspace_id': 'main', 'provider': 'codex',
            'account_id': 'personal', 'native_host_id': 'host', 'account_scope': 'fixture-account',
            'operation': 'start'})
        claim = store.claim_native_login('worker', 'host', ttl=5)
        scope = lambda owner, generation: native_login_lease(store, 'login', owner, generation)
        code = 'native_login_ownership_lost'
    with unit(), state_scope(service=True):
        with store.read_db() as unleased:pass
        with scope('worker', claim['generation']), store.read_db() as owned:
            assert owned is not unleased
        for owner, generation in [('foreign', claim['generation']), ('worker', claim['generation'] + 1)]:
            with scope(owner, generation), pytest.raises(ProductError) as denied:
                with store.read_db():pass
            assert denied.value.code == code
        with scope('worker', claim['generation']), store.read_db() as again:
            assert again is owned
        if kind == 'model':
            with scope('worker', claim['generation']), state_scope('alice', 'main'), store.read_db() as actor:
                assert actor is not owned
                if store.is_postgres:
                    assert actor.execute('SELECT * FROM task_dispatch').fetchall() == []
    clock[0] += 6
    with scope('worker', claim['generation']), pytest.raises(ProductError) as expired:
        with store.read_db():pass
    assert expired.value.code == code


@pytest.mark.parametrize('nested', [False, True])
def test_revalidation_uses_new_transaction_after_concurrent_revocation(state, nested):
    store, settings = state
    workspace = Workspace('main', managed=True, sources=('business',))
    config = ProductConfig(state=store.path.parent, tenant_id='company', workspaces=(workspace,),
        persistence=settings, auth_state_key_env='HARNESS_TEST_UNUSED_KEY' if settings else None)
    service = AdminService(store, config, SimpleNamespace(is_operator=lambda user: False))
    store.admin = service
    other = AdminService(store, config, SimpleNamespace(is_operator=lambda user: False))
    @contextmanager
    def outer():
        if nested:
            with other.evaluation():
                other.require('alice', 'main', 'conversation.execute')
                yield
        else:yield
    published = []
    with outer(), pytest.raises(ProductError) as denied:
        with service.evaluation():
            service.require('bob', 'main', 'conversation.execute')
            def revoke():
                with state_scope(service=True), store.db() as db:
                    db.execute("UPDATE authz_assignments SET profile_ids='[\"viewer\"]',revision=revision+1 "
                               "WHERE workspace_id='main' AND user_id='bob'")
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(revoke).result(timeout=10)
            # The same operation still owns its initial observation. Its final
            # check must read after closing that snapshot, before publication.
            service.require('bob', 'main', 'conversation.execute')
        published.append('must not be visible')
    assert denied.value.code == 'authorization_changed' and not published
    with pytest.raises(ProductError) as fresh:
        service.require('bob', 'main', 'conversation.execute')
    assert fresh.value.code == 'permission_denied'
