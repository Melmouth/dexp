"""Ownership races, durable consent boundaries and stale-worker fencing."""
from dataclasses import asdict
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

from harness.product.auth import Principal
from harness.product.store import ProductError, ProductStore
from harness.product.task_leases import execution_lease


class Clock:
    value = 1000
    def __call__(self):
        return self.value


def queued(store, *, key='one', mode='enterprise_api', host='host-a', account_scope=None):
    workspace = SimpleNamespace(id='main',policy_version='1',profile='business')
    session = store.create_session('alice',workspace,'litellm' if mode == 'enterprise_api' else 'codex',
                                   '' if mode == 'enterprise_api' else 'personal','Question')
    principal = Principal('alice','alice','issuer','Alice',(),900,2000)
    task,_ = store.create_task(session,'Question',key,per_user=20,total=20,
        dispatch_context={'principal':asdict(principal),'connection_mode':mode,
                          'native_host_id':host,'account_scope':account_scope})
    return session,task


def test_submission_and_dispatch_are_one_transaction_and_only_one_claims(tmp_path):
    clock=Clock();store=ProductStore(tmp_path,clock=clock)
    try:
        session,task=queued(store)
        first=store.claim_dispatch('worker-a','host-a')
        assert first['task']['id']==task['id']
        assert first['generation']==1
        assert store.claim_dispatch('worker-b','host-b') is None
        with store.read_db() as db:
            assert db.execute('SELECT count(*) FROM task_dispatch').fetchone()[0]==1
            assert db.execute("SELECT count(*) FROM events WHERE type='user.message'").fetchone()[0]==1
    finally:
        store.close()


def test_rejected_dispatch_context_rolls_back_message_and_title(tmp_path):
    clock=Clock();store=ProductStore(tmp_path,clock=clock)
    try:
        workspace=SimpleNamespace(id='main',policy_version='1',profile='business')
        session=store.create_session('alice',workspace,'codex','personal','Nouvelle conversation')
        with pytest.raises(ProductError,match='Identité'):
            store.create_task(session,'Cannot commit','one',per_user=2,total=2,
                              dispatch_context={'principal':{},'connection_mode':'enterprise_api'})
        assert store.session(session['id'],'alice')['title']=='Nouvelle conversation'
        with store.read_db() as db:
            assert db.execute('SELECT count(*) FROM tasks').fetchone()[0]==0
            assert db.execute("SELECT count(*) FROM events WHERE type='user.message'").fetchone()[0]==0
    finally:
        store.close()


def test_expired_native_is_not_replayed_and_cannot_publish(tmp_path):
    clock=Clock();store=ProductStore(tmp_path,clock=clock)
    try:
        _,task=queued(store,mode='native_subscription',account_scope='personal')
        assert store.claim_dispatch('worker-b','other-host') is None
        claimed=store.claim_dispatch('worker-a','host-a',ttl=5)
        store.task_state(task['id'],'running')
        clock.value+=6
        assert store.claim_dispatch('worker-b','host-a') is None
        assert store.task(task['id'],'alice')['status']=='interrupted'
        with execution_lease(store,task['id'],'worker-a',claimed['generation']):
            with pytest.raises(ProductError) as error:
                store.event(task['session_id'],'assistant.delta',{'text':'stale'},task['id'])
        assert error.value.code=='task_ownership_lost'
    finally:
        store.close()


def test_safe_api_checkpoint_is_reassigned_and_stale_completion_cannot_release_new_owner(tmp_path):
    clock=Clock();store=ProductStore(tmp_path,clock=clock)
    try:
        _,task=queued(store)
        first=store.claim_dispatch('worker-a','host-a',ttl=5)
        store.task_state(task['id'],'running')
        store.dispatch_checkpoint(task['id'],'worker-a',1,{'version':1,'resume_safe':True,'stage':'tools'})
        clock.value+=6
        second=store.claim_dispatch('worker-b','host-b',ttl=5)
        assert second['task']['id']==task['id'] and second['generation']==2
        store.finish_dispatch(task['id'],'worker-a',first['generation'])
        assert store.assert_dispatch(task['id'],'worker-b',2)['owner']=='worker-b'
        with pytest.raises(ProductError):
            store.dispatch_checkpoint(task['id'],'worker-a',1,{'resume_safe':True})
        assert store.load_dispatch_checkpoint(task['id'])['stage']=='tools'
    finally:
        store.close()


def test_same_native_account_is_not_used_concurrently_in_two_conversations(tmp_path):
    clock=Clock();store=ProductStore(tmp_path,clock=clock)
    try:
        _,first=queued(store,mode='native_subscription',account_scope='private-account')
        clock.value+=1
        _,second=queued(store,mode='native_subscription',account_scope='private-account')
        claimed=store.claim_dispatch('worker-a','host-a')
        assert claimed['task']['id']==first['id']
        assert store.claim_dispatch('worker-b','host-a') is None
        store.task_state(first['id'],'completed')
        store.finish_dispatch(first['id'],'worker-a',claimed['generation'])
        assert store.claim_dispatch('worker-b','host-a')['task']['id']==second['id']
    finally:
        store.close()


def test_cancellation_immediately_revokes_execution_and_expired_identity_never_starts(tmp_path):
    clock=Clock();store=ProductStore(tmp_path,clock=clock)
    try:
        _,task=queued(store)
        store.claim_dispatch('worker-a','host-a')
        store.cancel_dispatch(task['id'])
        with pytest.raises(ProductError):
            store.assert_dispatch(task['id'],'worker-a',1)
        queued(store,key='two')
        clock.value=2001
        assert store.claim_dispatch('worker-b','host-a') is None
    finally:
        store.close()


@pytest.mark.skipif(not all(os.environ.get(key) for key in (
    'HARNESS_PERSISTENCE_TEST_DSN', 'HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
    'HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE')),
    reason='Explicit isolated PostgreSQL application and migration roles are required')
def test_postgres_actor_lease_validation_preserves_private_dispatch_and_exact_scope(tmp_path):
    import psycopg2
    from psycopg2 import sql
    from harness.persistence import PersistenceSettings, migration_context
    from harness.persistence.security import state_scope

    settings = PersistenceSettings(mode='postgres', dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
        migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
        application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'],
        namespace='actor-lease-proof-' + uuid4().hex)
    schema = settings.database('product.sqlite3').schema
    clock, stores = Clock(), []
    try:
        with migration_context():
            initial = ProductStore(tmp_path, persistence=settings, clock=clock)
        initial.close()
        store = ProductStore(tmp_path, persistence=settings, clock=clock)
        stores.append(store)
        _, task = queued(store)
        claim = store.claim_dispatch('worker-a', 'host-a', ttl=30)
        store.task_state(task['id'], 'running')
        store.dispatch_checkpoint(task['id'], 'worker-a', claim['generation'], {'private': 'not-readable-by-actor'})
        _, other = queued(store, key='other')
        other_claim = store.claim_dispatch('worker-b', 'host-a', ttl=30)
        store.task_state(other['id'], 'running')
        peer = ProductStore(tmp_path, persistence=settings, clock=clock)
        stores.append(peer)

        with state_scope(actor_id='alice', workspace_id='main'):
            with store.read_db() as db:
                assert db.execute('SELECT * FROM task_dispatch WHERE task_id=?', (task['id'],)).fetchone() is None
            with pytest.raises(ProductError) as missing_scope:
                store.validate_dispatch(task['id'], 'worker-a', claim['generation'])
            assert missing_scope.value.code == 'task_ownership_lost'
            with execution_lease(store, task['id'], 'worker-a', claim['generation']):
                assert store.validate_dispatch(task['id'], 'worker-a', claim['generation']) is None
                for requested in (
                    (task['id'], 'wrong-owner', claim['generation']),
                    (task['id'], 'worker-a', claim['generation'] + 1),
                    (other['id'], 'worker-b', other_claim['generation']),
                    (task['id'], 'worker-a', True),
                ):
                    with pytest.raises(ProductError) as denied:
                        store.validate_dispatch(*requested)
                    assert denied.value.code == 'task_ownership_lost'
                with pytest.raises(ProductError):
                    peer.validate_dispatch(task['id'], 'worker-a', claim['generation'])
                with store.read_db() as db:
                    assert db.execute('SELECT * FROM task_dispatch WHERE task_id=?', (task['id'],)).fetchone() is None
            with execution_lease(store, other['id'], 'worker-b', other_claim['generation']):
                with pytest.raises(ProductError):
                    store.validate_dispatch(task['id'], 'worker-a', claim['generation'])
        for actor, workspace in (('bob', 'main'), ('alice', 'other-workspace')):
            with state_scope(actor_id=actor, workspace_id=workspace), execution_lease(
                    store, task['id'], 'worker-a', claim['generation']):
                with pytest.raises(ProductError):
                    store.validate_dispatch(task['id'], 'worker-a', claim['generation'])
        clock.value += 31
        with state_scope(actor_id='alice', workspace_id='main'), execution_lease(
                store, task['id'], 'worker-a', claim['generation']):
            with pytest.raises(ProductError) as expired:
                store.validate_dispatch(task['id'], 'worker-a', claim['generation'])
            assert expired.value.code == 'task_ownership_lost'
    finally:
        for store in stores:
            store.close()
        with psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN']) as operator, operator.cursor() as cursor:
            cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))


def test_busy_native_account_queue_cannot_starve_an_available_api_job(tmp_path):
    clock=Clock();store=ProductStore(tmp_path,clock=clock)
    try:
        _,task=queued(store,mode='native_subscription',account_scope='busy')
        first=store.claim_dispatch('worker-a','host-a')
        assert first['task']['id']==task['id']
        for index in range(35):
            # Capacity is an explicit scheduling setting, not a model call cap.
            workspace=SimpleNamespace(id='main',policy_version='1',profile='business')
            session=store.create_session('alice',workspace,'codex','personal','Q')
            principal=Principal('alice','alice','issuer','Alice',(),900,2000)
            store.create_task(session,'Q',str(index),per_user=100,total=100,
                dispatch_context={'principal':asdict(principal),'connection_mode':'native_subscription',
                                  'native_host_id':'host-a','account_scope':'busy'})
        workspace=SimpleNamespace(id='main',policy_version='1',profile='business')
        session=store.create_session('alice',workspace,'litellm','','API')
        api,_=store.create_task(session,'Q','api',per_user=100,total=100,
            dispatch_context={'principal':asdict(principal),'connection_mode':'enterprise_api','native_host_id':'host-a'})
        assert store.claim_dispatch('worker-b','host-a')['task']['id']==api['id']
    finally:store.close()
