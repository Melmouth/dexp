"""Opt-in real PostgreSQL regressions for actor, sharing and frozen provenance."""
from __future__ import annotations

import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from uuid import uuid4

import pytest

from harness.persistence import PersistenceSettings, connect, migration_context
from harness.persistence.security import state_scope
from harness.product.config import Workspace
from harness.product.store import ProductError, ProductStore
from harness.product.task_leases import execution_lease


pytestmark=pytest.mark.skipif(not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'),
    reason='Explicit isolated PostgreSQL product security recipe is required')


@pytest.fixture
def state(tmp_path):
    settings=PersistenceSettings(mode='postgres',dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
        migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
        application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'],
        namespace='product-rls-regression-'+uuid4().hex)
    with migration_context():
        value=ProductStore(tmp_path,persistence=settings)
    value.ensure_workspace('main','fixture-enterprise','alice',sources=('public','protected'),connections=('api',))
    value.set_member('main','alice','bob','analyst',sources=('public','protected'),connections=('api',))
    yield value,settings
    value.close()


def conversation(store):
    return store.create_session('alice',Workspace('main',managed=True,sources=('public','protected')),
                                'codex','alice-account','Fixture')


def test_nonowner_readmits_only_own_native_binding_without_taking_conversation_ownership(state):
    store,settings=state;session=conversation(store)
    store.share_session(session['id'],'alice','bob','contributor')
    revised=store.revise(store.session(session['id'],'bob'),Workspace('main',managed=True),
                         'bob-account',actor_user_id='bob')
    assert revised['user_id']=='alice' and store.binding(revised['binding_id'])['user_id']=='bob'
    task,_=store.create_task(revised,'Fixture question','fixture-message',actor_user_id='bob',per_user=2,total=4)
    with state_scope('bob','main'):
        store.update_native_session(revised['binding_id'],task['id'],'bob-private-sdk-thread',0)
        assert store.native_session(revised['binding_id'])['native_session_id']=='bob-private-sdk-thread'
    with state_scope('alice','main'):
        assert store.native_session(revised['binding_id'])['native_session_id'] is None
    with state_scope('mallory','main'),connect(settings.database('product.sqlite3')) as db:
        assert db.execute('SELECT * FROM sessions').fetchall()==[]


def test_partial_source_actor_can_create_a_new_conversation_without_reading_old_history(state):
    store,settings=state;private=conversation(store)
    store.set_member('main','alice','bob','analyst',sources=('public',),connections=('api',),expected_revision=1)
    public=store.create_session('bob',Workspace('main',managed=True,sources=('public',)),
                               'codex','bob-account','Public fixture')
    with state_scope('bob','main'),connect(settings.database('product.sqlite3')) as db:
        scope=db.execute('SELECT sources_json FROM collab_session_scopes WHERE session_id=?',(public['id'],)).fetchone()
        assert json.loads(scope[0])==['public']
        assert db.execute('SELECT * FROM events WHERE session_id=?',(private['id'],)).fetchall()==[]


def test_reader_self_leave_after_source_withdrawal_is_atomic_and_replays_without_an_extra_event(state):
    store,settings=state;session=conversation(store)
    store.share_session(session['id'],'alice','bob','reader')
    store.set_member('main','alice','bob','analyst',sources=('public',),connections=('api',),expected_revision=1)
    with pytest.raises(ProductError):
        store.session(session['id'],'bob')
    left=store.leave_session(session['id'],'bob',expected_revision=1)
    assert left['status']=='revoked' and left['revision']==2
    assert store.leave_session(session['id'],'bob',expected_revision=2)==left
    with state_scope('alice','main'),connect(settings.database('product.sqlite3')) as db:
        rows=db.execute("SELECT payload FROM events WHERE session_id=? AND type='session.sharing.updated'",
                        (session['id'],)).fetchall()
        assert [json.loads(row[0])['revision'] for row in rows]==[1,2]
    with state_scope('bob','main'),connect(settings.database('product.sqlite3')) as db:
        assert db.execute('SELECT * FROM events WHERE session_id=?',(session['id'],)).fetchall()==[]
        with pytest.raises((sqlite3.IntegrityError,sqlite3.OperationalError)):
            db.execute('INSERT INTO events(session_id,task_id,type,payload,created_at) VALUES(?,?,?,?,?)',
                       (session['id'],None,'agent.message','{"text":"forged"}',1000))
        db.rollback()


def test_contributor_cannot_transfer_owner_or_workspace_anchors_with_raw_sql(state):
    store,settings=state;session=conversation(store)
    store.share_session(session['id'],'alice','bob','contributor')
    for statement in ("UPDATE sessions SET user_id='bob' WHERE id=?",
                      "UPDATE sessions SET workspace_id='another-workspace' WHERE id=?",
                      'UPDATE sessions SET created_at=created_at+1 WHERE id=?'):
        with state_scope('bob','main'),connect(settings.database('product.sqlite3')) as db:
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(statement,(session['id'],))
            db.rollback()
    assert store.session(session['id'],'alice')['user_id']=='alice'


def test_historical_source_provenance_cannot_be_shrunk_or_removed_before_revocation(state):
    store,settings=state;session=conversation(store)
    for statement,args in (("UPDATE collab_session_scopes SET sources_json='[]' WHERE session_id=?",(session['id'],)),
                           ('DELETE FROM collab_session_scopes',())):
        with state_scope('alice','main'),connect(settings.database('product.sqlite3')) as db:
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(statement,args)
            db.rollback()
    store.set_member('main','alice','alice','owner',sources=('public',),connections=('api',),expected_revision=1)
    with state_scope('alice','main'),connect(settings.database('product.sqlite3')) as db:
        assert db.execute('SELECT * FROM events WHERE session_id=?',(session['id'],)).fetchall()==[]


def test_missing_historical_scope_cannot_be_backfilled_as_an_empty_scope_by_partial_owner(state):
    store,settings=state;session=conversation(store)
    # Only the operator can create this legacy/import fixture.
    with migration_context(),connect(settings.database('product.sqlite3')) as db:
        db.execute('DELETE FROM collab_session_scopes WHERE session_id=?',(session['id'],));db.commit()
    store.set_member('main','alice','alice','owner',sources=('public',),connections=('api',),expected_revision=1)
    with state_scope('alice','main'),connect(settings.database('product.sqlite3')) as db:
        assert db.execute('SELECT * FROM sessions WHERE id=?',(session['id'],)).fetchall()==[]
        with pytest.raises((sqlite3.IntegrityError,sqlite3.OperationalError)):
            db.execute('INSERT INTO collab_session_scopes VALUES(?,?,?,?,?)',(session['id'],'main','[]',2,1000))
        db.rollback()


def test_delegate_inherits_frozen_parent_scope_while_its_empty_bootstrap_scope_can_be_narrowed(state):
    store,settings=state
    store.set_member('main','alice','bob','analyst',sources=('public',),connections=('api',),expected_revision=1)
    parent=store.create_session('bob',Workspace('main',managed=True,sources=('public',)),
                               'codex','bob-account','Public parent')
    task,_=store.create_task(parent,'Parent question','parent-message',actor_user_id='bob',per_user=4,total=8)
    store.set_member('main','alice','bob','analyst',sources=('public','protected'),connections=('api',),expected_revision=2)
    child,_=store.delegate(task,Workspace('main',managed=True),'Read only public scope','child-read',per_user=4,total=8)
    with state_scope('bob','main'),connect(settings.database('product.sqlite3')) as db:
        scope=db.execute('SELECT sources_json FROM collab_session_scopes WHERE session_id=?',(child['session_id'],)).fetchone()
        assert json.loads(scope[0])==['public']
    store.set_member('main','alice','bob','analyst',sources=('public',),connections=('api',),expected_revision=3)
    assert store.session(child['session_id'],'bob')['id']==child['session_id']


def test_actor_enqueues_own_task_without_reading_or_modifying_private_dispatch_state(state):
    store,settings=state;session=conversation(store)
    context={'principal':{'user_id':'alice','expires_at':store.clock()+600},
             'connection_mode':'native_subscription','native_host_id':'fixture-host','account_scope':'fixture-account'}
    task,created=store.create_task(session,'Private dispatch fixture','dispatch-one',per_user=3,total=3,
                                   dispatch_context=context)
    assert created
    with state_scope('alice','main'),connect(settings.database('product.sqlite3')) as db:
        assert db.execute('SELECT * FROM task_dispatch').fetchall()==[]
        assert db.execute("UPDATE task_dispatch SET status='running'").rowcount==0
        db.rollback()
    with state_scope(service=True),store.read_db() as db:
        record=db.execute('SELECT * FROM task_dispatch WHERE task_id=?',(task['id'],)).fetchone()
        assert record['status']=='queued' and record['checkpoint'] is None and record['owner'] is None
        assert json.loads(record['context'])==context
    replay,created=store.create_task(session,'Private dispatch fixture','dispatch-one',per_user=3,total=3,
                                     dispatch_context=context)
    assert not created and replay['id']==task['id']


def test_native_login_status_and_cancel_keep_coordinator_leases_and_other_owners_private(state):
    store,settings=state;clock=[1000];store.clock=lambda:clock[0]
    scope={'user_id':'alice','workspace_id':'main','provider':'codex','account_id':'personal',
           'native_host_id':'fixture-host','account_scope':'fixture-native-account','operation':'start'}
    store.enqueue_native_login('fixture-login',scope)
    job=store.claim_native_login('fixture-auth-owner','fixture-host',ttl=5)
    assert store.native_login_dispatch(job['id'],'alice')['status']=='running'
    with state_scope('bob','main'),connect(settings.database('product.sqlite3')) as db:
        assert db.execute('SELECT * FROM native_login_dispatch').fetchall()==[]
        assert db.execute('UPDATE native_login_dispatch SET cancel_requested=1').rowcount==0
        db.rollback()
    with state_scope('alice','another-workspace'),connect(settings.database('product.sqlite3')) as db:
        assert db.execute('SELECT * FROM native_login_dispatch').fetchall()==[]
    for column,value in (('context','{}'),('account_scope','foreign-account'),('generation',99),
                          ('owner','forged-owner'),('expires_at',9999),('user_id','bob')):
        with state_scope('alice','main'),connect(settings.database('product.sqlite3')) as db:
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(f'UPDATE native_login_dispatch SET cancel_requested=1,{column}=? WHERE id=?',
                           (value,job['id']))
            db.rollback()
    assert store.cancel_native_login(job['id'],'alice')['status']=='running'
    with state_scope(service=True),store.read_db() as db:
        lease=db.execute('SELECT * FROM native_account_leases WHERE scope=?',(scope['account_scope'],)).fetchone()
        assert lease['owner']=='fixture-auth-owner' and lease['generation']==job['generation']
    clock[0]+=6
    assert store.native_login_dispatch(job['id'],'alice')['status']=='interrupted'
    # Polling only projects the expiry. The coordinator must clean up and
    # quarantine before it can reuse this exact account for another job.
    with state_scope(service=True),store.read_db() as db:
        assert db.execute('SELECT status FROM native_login_dispatch WHERE id=?',(job['id'],)).fetchone()[0]=='running'
        assert db.execute('SELECT * FROM native_account_quarantine').fetchall()==[]
    assert store.claim_native_login('replacement','fixture-host') is None
    store.enqueue_native_login('fixture-login-next',scope)
    assert store.claim_native_login('replacement','fixture-host') is None
    with state_scope(service=True),store.read_db() as db:
        previous=db.execute('SELECT status FROM native_login_dispatch WHERE id=?',(job['id'],)).fetchone()[0]
        assert previous=='interrupted'
        assert db.execute('SELECT * FROM native_account_quarantine WHERE scope=?',(scope['account_scope'],)).fetchone()
        assert db.execute('SELECT * FROM native_account_leases WHERE scope=?',(scope['account_scope'],)).fetchone() is None


def test_native_cancel_racing_a_coordinator_claim_keeps_the_claimed_process_fenced(state,monkeypatch):
    store,_=state;store.clock=lambda:1000
    scope={'user_id':'alice','workspace_id':'main','provider':'codex','account_id':'personal',
           'native_host_id':'fixture-host','account_scope':'fixture-native-account','operation':'start'}
    store.enqueue_native_login('fixture-race',scope)
    original=store.db;claimed=[]

    class Cursor:
        def __init__(self,cursor):self.cursor=cursor
        def fetchone(self):
            row=self.cursor.fetchone()
            if not claimed:
                with ThreadPoolExecutor(max_workers=1) as executor:
                    claimed.append(executor.submit(store.claim_native_login,'coordinator','fixture-host').result(timeout=10))
            return row

    class Connection:
        def __init__(self,db):self.db=db
        def __getattr__(self,key):return getattr(self.db,key)
        def execute(self,sql,parameters=()):
            result=self.db.execute(sql,parameters)
            if sql=='SELECT * FROM native_login_dispatch WHERE id=? AND user_id=?':return Cursor(result)
            return result

    @contextmanager
    def racing_db():
        with original() as db:yield Connection(db)

    monkeypatch.setattr(store,'db',racing_db)
    result=store.cancel_native_login('fixture-race','alice')
    assert claimed[0]['status']=='running' and result['status']=='running' and result['cancel_requested']
    with state_scope(service=True),store.read_db() as db:
        row=db.execute('SELECT * FROM native_login_dispatch WHERE id=?',('fixture-race',)).fetchone()
        lease=db.execute('SELECT * FROM native_account_leases WHERE scope=?',(scope['account_scope'],)).fetchone()
        assert row['owner']==lease['owner']=='coordinator' and row['cancel_requested']==1
        assert row['generation']==lease['generation']==claimed[0]['generation']


def test_actor_worker_lease_reauthorizes_without_exposing_private_dispatch_and_rejects_stale_rights(state):
    store,settings=state;clock=[1000];store.clock=lambda:clock[0]
    session=conversation(store)
    context={'principal':{'user_id':'alice','expires_at':2000},
             'connection_mode':'native_subscription','native_host_id':'fixture-host','account_scope':'fixture-account'}
    task,_=store.create_task(session,'Worker fixture','fixture-lease-message',per_user=3,total=3,
                             dispatch_context=context)
    claimed=store.claim_dispatch('fixture-worker','fixture-host',ttl=5)
    generation=claimed['generation']
    with execution_lease(store,task['id'],'fixture-worker',generation):
        assert store.authorize_session(session['id'],'alice',write=True)['access']=='owner'
        with state_scope('alice','main'),store.read_db() as db:
            assert db.execute('SELECT * FROM task_dispatch').fetchall()==[]
    for owner,token,actor in (('wrong-worker',generation,'alice'),
                              ('fixture-worker',generation+1,'alice'),
                              ('fixture-worker',generation,'bob')):
        with execution_lease(store,task['id'],owner,token),pytest.raises(ProductError) as error:
            store.authorize_session(session['id'],actor,write=True)
        assert error.value.code=='task_ownership_lost'
    with state_scope(service=True),store.db() as db:
        db.execute('UPDATE task_dispatch SET cancel_requested=1 WHERE task_id=?',(task['id'],))
    with execution_lease(store,task['id'],'fixture-worker',generation),pytest.raises(ProductError) as error:
        store.authorize_session(session['id'],'alice',write=True)
    assert error.value.code=='task_ownership_lost'
    with state_scope(service=True),store.db() as db:
        db.execute('UPDATE task_dispatch SET cancel_requested=0 WHERE task_id=?',(task['id'],))
    clock[0]+=6
    with execution_lease(store,task['id'],'fixture-worker',generation),pytest.raises(ProductError) as error:
        store.authorize_session(session['id'],'alice',write=True)
    assert error.value.code=='task_ownership_lost'
    clock[0]=1000
    store.set_member('main','alice','alice','owner',sources=('public',),connections=('api',),expected_revision=1)
    with execution_lease(store,task['id'],'fixture-worker',generation),pytest.raises(ProductError) as error:
        store.authorize_session(session['id'],'alice',write=True)
    assert error.value.code=='task_ownership_lost'


def test_foreign_dispatch_principal_rolls_back_task_message_and_queue_together(state):
    store,settings=state;session=conversation(store)
    with pytest.raises(sqlite3.OperationalError):
        store.create_task(session,'Must not commit','foreign-dispatch',per_user=3,total=3,
            dispatch_context={'principal':{'user_id':'bob','expires_at':store.clock()+600},
                              'connection_mode':'native_subscription','native_host_id':'fixture-host'})
    with state_scope(service=True),store.read_db() as db:
        assert db.execute('SELECT count(*) FROM tasks').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM task_dispatch').fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM events WHERE type='user.message'").fetchone()[0]==0
