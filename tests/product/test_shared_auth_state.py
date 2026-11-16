"""Shared login state is encrypted, expiring and consumed exactly once."""
import hashlib
from concurrent.futures import ThreadPoolExecutor

from cryptography.fernet import Fernet
import pytest

from harness.product.auth import Principal
from harness.product.auth_state import EncryptedStateMap, StateConflict
from harness.product.login import LoginState
from harness.product.store import ProductStore
from backend_test import env, signing  # noqa: F401


@pytest.fixture
def state(tmp_path,monkeypatch):
    monkeypatch.setenv('TEST_AUTH_STATE_KEY',Fernet.generate_key().decode())
    clock=lambda:1000
    store=ProductStore(tmp_path,clock=clock)
    try:
        yield store
    finally:
        store.close()


def test_roundtrip_uses_durable_encryption_and_not_bearer_digest(state):
    first=EncryptedStateMap(state,'cookie','TEST_AUTH_STATE_KEY')
    second=EncryptedStateMap(state,'cookie','TEST_AUTH_STATE_KEY')
    first['browser-secret']=('access-token-private',1200)
    assert second['browser-secret']==('access-token-private',1200)
    with state.read_db() as db:
        row=db.execute('SELECT * FROM private_auth_state').fetchone()
        assert row['key_hash']==hashlib.sha256(b'browser-secret').hexdigest()
        assert 'access-token-private' not in row['content']
        assert 'browser-secret' not in row['content']
    assert second.get('#'+row['key_hash']) is None
    assert second.get(row['key_hash']) is None


def test_pending_oidc_state_is_atomic_one_time_between_replicas(state):
    first=EncryptedStateMap(state,'oidc','TEST_AUTH_STATE_KEY')
    second=EncryptedStateMap(state,'oidc','TEST_AUTH_STATE_KEY')
    first['state']=LoginState('verifier','nonce',1200,None)
    with ThreadPoolExecutor(2) as workers:
        values=list(workers.map(lambda mapping:mapping.pop('state',None),(first,second)))
    assert sum(value is not None for value in values)==1
    assert next(value for value in values if value).nonce=='nonce'


def test_desktop_flow_updates_are_cas_and_principal_is_typed(state):
    first=EncryptedStateMap(state,'desktop','TEST_AUTH_STATE_KEY')
    second=EncryptedStateMap(state,'desktop','TEST_AUTH_STATE_KEY')
    first['flow']={'expires_at':1200,'confirmed':False,'principal':Principal('a','a','i','Alice',('team',),900,1200)}
    old=first['flow'];new=second['flow']
    old['confirmed']=True
    with pytest.raises(StateConflict):
        new['confirmed']=False
    restored=second['flow']
    assert restored['confirmed'] is True
    assert isinstance(restored['principal'],Principal)
    assert restored['principal'].groups==('team',)


def test_expiration_and_wrong_encryption_key_never_fallback(state,monkeypatch):
    mapping=EncryptedStateMap(state,'cookie','TEST_AUTH_STATE_KEY')
    mapping['expired']=('private',999)
    assert mapping.get('expired') is None
    mapping.prune()
    assert len(mapping)==0
    mapping['active']=('private',1200)
    monkeypatch.setenv('OTHER_TEST_AUTH_KEY',Fernet.generate_key().decode())
    wrong=EncryptedStateMap(state,'cookie','OTHER_TEST_AUTH_KEY')
    with pytest.raises(ValueError,match='decrypt'):
        wrong['active']


def test_desktop_confirmation_succeeds_if_another_api_consumes_the_confirmed_flow(state,env):
    import time
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from harness.product.login import COOKIE, LoginManager
    config,auth,token=env
    other=EncryptedStateMap(state,'desktop','TEST_AUTH_STATE_KEY')
    consumed=[]
    class Interleaving(EncryptedStateMap):
        def _put(self,key,value,**kwargs):
            revision=super()._put(key,value,**kwargs)
            if value.get('confirmed'):
                consumed.append(other.pop(key))
            return revision
    manager=LoginManager(config,auth)
    manager.desktop=Interleaving(state,'desktop','TEST_AUTH_STATE_KEY')
    manager.pending=EncryptedStateMap(state,'oidc','TEST_AUTH_STATE_KEY')
    manager.cookies=EncryptedStateMap(state,'cookie','TEST_AUTH_STATE_KEY')
    credential=token()
    manager.cookies['browser']=(credential,time.time()+200)
    manager.desktop['flow']={'expires_at':time.time()+200,'confirmed':False,'confirm':'confirmation',
                             'principal':auth.authenticate(credential)}
    app=FastAPI();app.include_router(manager.router)
    with TestClient(app,base_url='https://testserver') as client:
        client.cookies.set(COOKIE,'browser')
        result=client.post('/auth/desktop/confirm',data={'flow_id':'flow','confirmation':'confirmation'})
    assert result.status_code==200,result.text
    assert len(consumed)==1 and consumed[0]['confirmed'] and consumed[0]['confirm'] is None
    assert not other
