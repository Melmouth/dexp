"""Native auth jobs share account exclusion and reject stale owner writes."""
from types import SimpleNamespace

import pytest

from harness.product.store import ProductStore,ProductError
from harness.product.native_login_dispatch import native_login_lease


def context(reference='one'):
    return {'user_id':'alice','workspace_id':'main','provider':'codex','account_id':'personal',
            'native_host_id':'host-a','account_scope':'same-native-account','operation':'start','payload_ref':reference}


def account():
    return {'user_id':'alice','workspace_id':'main','provider':'codex','account_id':'personal',
            'label':'Compte','native_identity_sha256':None,'connection_status':'connected'}


def queued_model(store):
    workspace=SimpleNamespace(id='main',policy_version='1',profile='business')
    session=store.create_session('alice',workspace,'codex','personal','Question')
    return store.create_task(session,'Question','one',per_user=3,total=3,
        dispatch_context={'principal':{'user_id':'alice','expires_at':2000},'connection_mode':'native_subscription',
                          'native_host_id':'host-a','account_scope':'same-native-account'})[0]


def test_duplicate_submit_and_wrong_host_cannot_start_a_second_native_login(tmp_path):
    store=ProductStore(tmp_path,clock=lambda:1000)
    try:
        store.enqueue_native_login('one',context())
        assert store.enqueue_native_login('two',context('two'))['id']=='one'
        assert store.claim_native_login('foreign','host-b') is None
        job=store.claim_native_login('worker-a','host-a')
        assert job['id']=='one' and job['generation']==1
        assert store.claim_native_login('worker-b','host-a') is None
    finally:store.close()


def test_login_and_model_use_the_same_account_exclusion(tmp_path):
    store=ProductStore(tmp_path,clock=lambda:1000)
    try:
        task=queued_model(store)
        store.enqueue_native_login('one',context());job=store.claim_native_login('auth','host-a')
        assert store.claim_dispatch('model','host-a') is None
        assert store.finish_native_login(job['id'],'auth',job['generation'],'completed')
        assert store.claim_dispatch('model','host-a')['task']['id']==task['id']
    finally:store.close()


def test_expired_login_fences_upserts_and_quarantines_account_until_operator_cleanup(tmp_path):
    clock=[1000];store=ProductStore(tmp_path,clock=lambda:clock[0])
    try:
        store.upsert_provider_account(account())
        queued_model(store)
        store.enqueue_native_login('one',context());job=store.claim_native_login('auth','host-a',ttl=5)
        clock[0]+=6
        with native_login_lease(store,job['id'],'auth',job['generation']):
            with pytest.raises(ProductError):store.upsert_provider_account(account())
        assert store.claim_dispatch('model','host-a') is None
        assert store.native_login_dispatch('one','alice')['status']=='interrupted'
        assert store.load_provider_accounts()[0]['connection_status']=='needs_reauthentication'
        with pytest.raises(ProductError):store.clear_native_account_quarantine('same-native-account','operator')
        store.clear_native_account_quarantine('same-native-account','operator',confirm_host_cleanup=True)
        assert store.claim_dispatch('model','host-a') is not None
    finally:store.close()


def test_cancel_does_not_release_sdk_owner_before_confirmed_stop(tmp_path):
    store=ProductStore(tmp_path,clock=lambda:1000)
    try:
        queued_model(store)
        store.enqueue_native_login('one',context());job=store.claim_native_login('auth','host-a')
        assert store.cancel_native_login('one','alice')['cancel_requested']
        assert store.claim_dispatch('model','host-a') is None
        with native_login_lease(store,'one','auth',job['generation']):
            store.save_provider_login('one','alice','codex',{}, {'status':'cancelled'})
        store.finish_native_login('one','auth',job['generation'],'cancelled')
        assert store.claim_dispatch('model','host-a') is not None
    finally:store.close()


def test_unconfirmed_sdk_stop_quarantines_even_before_lease_expiry(tmp_path):
    store=ProductStore(tmp_path,clock=lambda:1000)
    try:
        queued_model(store)
        store.enqueue_native_login('one',context());job=store.claim_native_login('auth','host-a')
        store.finish_native_login('one','auth',job['generation'],'interrupted','native_login_cleanup_unconfirmed')
        assert store.claim_dispatch('model','host-a') is None
        store.enqueue_native_login('two',context('two'))
        assert store.claim_native_login('replacement','host-a') is None
    finally:store.close()


def test_native_flow_and_dispatch_commit_atomically_and_double_click_reuses_public_flow(tmp_path):
    store=ProductStore(tmp_path,clock=lambda:1000)
    try:
        scope=context();binding={key:scope[key] for key in ('user_id','workspace_id','provider','account_id','native_host_id')}
        with pytest.raises(ValueError):
            store.create_native_auth_flow('bad',binding,{'login_id':'bad','expires_at':1500,'invalid':float('nan')},context('bad'))
        with store.read_db() as db:
            assert db.execute('SELECT count(*) FROM native_login_dispatch').fetchone()[0]==0
            assert db.execute('SELECT count(*) FROM provider_logins').fetchone()[0]==0
        first=store.create_native_auth_flow('one',binding,{'login_id':'one','expires_at':1500},scope)
        second=store.create_native_auth_flow('two',binding,{'login_id':'two','expires_at':1500},context('two'))
        assert first['id']==second['id']=='one'
        assert second['context']['payload_ref']=='one'
        with store.read_db() as db:assert db.execute('SELECT count(*) FROM provider_logins').fetchone()[0]==1
    finally:store.close()
