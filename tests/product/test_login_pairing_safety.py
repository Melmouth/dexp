"""Adversarial browser/desktop pairing races, using only local fixture identities."""
import re
import time

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from harness.product.identity import IdentityAuthenticator
from harness.product.local_login import LocalLoginManager
from harness.product.login import challenge
from harness.product.store import ProductError
from test_local_identity import identity, PASSWORD  # noqa: F401 -- pytest fixture


@pytest.mark.parametrize('field',['authorization_endpoint','token_endpoint','redirect_uri'])
def test_oidc_browser_endpoints_reject_embedded_password_with_empty_username(tmp_path,field):
    from dataclasses import replace
    from fastapi import HTTPException
    from harness.product.config import ProductConfig
    from harness.product.login import LoginManager
    config=ProductConfig(state=tmp_path,authorization_endpoint='https://id.example/authorize',
        token_endpoint='https://id.example/token',client_id='product',redirect_uri='https://product.example/auth/callback')
    config=replace(config,**{field:'https://:inline-fixture-secret@id.example/path'})
    with pytest.raises(HTTPException) as error:
        LoginManager(config,None)._safe_config()
    assert error.value.status_code==503
    assert 'inline-fixture-secret' not in str(error.value.detail)


def browser(identity):
    service,_,_=identity
    manager=LocalLoginManager(service.config,IdentityAuthenticator(service.config,service))
    app=FastAPI();app.include_router(manager.router)
    @app.exception_handler(ProductError)
    async def error(request,exc):
        return JSONResponse({'detail':{'code':exc.code}},status_code=exc.status)
    return manager,TestClient(app,base_url='https://localhost',follow_redirects=False)


def begin(client):
    verifier='a'*64
    result=client.post('/auth/desktop/start',json={'challenge':challenge(verifier)})
    assert result.status_code==200
    return result.json()['flow_id'],verifier


def confirmation(page):
    return re.search('name="confirmation" value="([^"]+)"',page.text).group(1)


def test_desktop_reauthentication_requires_confirmation_of_new_identity(identity):
    service,_,admin=identity
    service.create_local('second',PASSWORD,'Second identity',actor=admin,force_change=False)
    manager,client=browser(identity)
    with client:
        flow,verifier=begin(client)
        first=client.post('/auth/local/login',json={'username':'admin','password':PASSWORD,'desktop_flow':flow})
        assert client.post('/auth/desktop/confirm',data={'flow_id':flow,'confirmation':confirmation(first)}).status_code==200
        second=client.post('/auth/local/login',json={'username':'second','password':PASSWORD,'desktop_flow':flow})
        assert client.post('/auth/desktop/exchange',json={'flow_id':flow,'verifier':verifier}).status_code==202
        assert client.post('/auth/desktop/confirm',data={'flow_id':flow,'confirmation':confirmation(second)}).status_code==200
        assert client.post('/auth/desktop/exchange',json={'flow_id':flow,'verifier':verifier}).status_code==200
        token=client.cookies.get(manager.cookie_name)
        assert service.authenticate_local(token).subject=='second'


@pytest.mark.parametrize('changed',[
    {'confirmed':False}, {'expires_at':0}, {'challenge':'changed-challenge'},
])
def test_desktop_exchange_validates_the_consumed_record_not_an_older_read(identity,monkeypatch,changed):
    manager,client=browser(identity)
    with client:
        flow,verifier=begin(client)
        page=client.post('/auth/local/login',json={'username':'admin','password':PASSWORD,'desktop_flow':flow})
        assert client.post('/auth/desktop/confirm',data={'flow_id':flow,'confirmation':confirmation(page)}).status_code==200
        class ConcurrentChange(dict):
            def pop(self,key,*default):
                value=dict(super().pop(key,*default))
                value.update(changed)
                return value
        manager.desktop=ConcurrentChange(manager.desktop)
        monkeypatch.setattr(manager,'_prune',lambda:None)
        reply=client.post('/auth/desktop/exchange',json={'flow_id':flow,'verifier':verifier})
        assert reply.status_code in (400,409)
        assert 'set-cookie' not in reply.headers
        assert flow not in manager.desktop


def test_local_browser_form_can_retry_wrong_password_without_restart(identity):
    manager,client=browser(identity)
    with client:
        flow,_=begin(client)
        initial=client.get('/auth/login',params={'desktop_flow':flow})
        state=re.search('name="state" value="([^"]+)"',initial.text).group(1)
        rejected_password='Wrong browser password!'
        rejected=client.post('/auth/local/form',data={'state':state,'username':'admin','password':rejected_password})
        assert rejected.headers.get('content-type','').startswith('text/html')
        assert rejected_password not in rejected.text
        retry_state=re.search('name="state" value="([^"]+)"',rejected.text).group(1)
        assert manager.pending[retry_state].expires>time.time()
        accepted=client.post('/auth/local/form',data={'state':retry_state,'username':'admin','password':PASSWORD})
        assert accepted.status_code==200 and 'name="confirmation"' in accepted.text
        assert flow in manager.desktop


@pytest.mark.parametrize('blocked_check',[1,2])
def test_native_login_identity_reads_do_not_block_the_async_worker(tmp_path,blocked_check):
    import asyncio
    import threading
    from types import SimpleNamespace
    from harness.product.native_auth_jobs import NativeAuthCoordinator
    from harness.product.store import ProductStore

    entered,release=threading.Event(),threading.Event()
    calls=[0]
    def admission(binding):
        calls[0]+=1
        if calls[0]==blocked_check:
            entered.set()
            assert release.wait(3)
    class Provider:
        async def start_login(self,binding):return {'login_id':'fixture-sdk','status':'pending'}
        async def login_status(self,binding,login_id):return {'status':'connected'}
        async def cancel_login(self,binding,login_id):return True
    store=ProductStore(tmp_path/'state')
    context={'user_id':'alice','workspace_id':'main','provider':'codex','account_id':'personal',
        'native_host_id':'fixture-host','account_scope':'fixture-account','operation':'start','payload_ref':'one'}
    binding={key:context[key] for key in ('user_id','workspace_id','provider','account_id','native_host_id')}
    try:
        store.create_native_auth_flow('one',binding,{'login_id':'one','status':'pending','expires_at':time.time()+60},context)
        claim=store.claim_native_login('worker','fixture-host',ttl=30)
        coordinator=NativeAuthCoordinator(SimpleNamespace(worker_lease_seconds=30,native_host_id='fixture-host'),
            store,Provider(),admission=admission)
        async def scenario():
            watchdog=threading.Timer(2,release.set);watchdog.start()
            job=asyncio.create_task(coordinator.execute(claim))
            try:
                assert await asyncio.to_thread(entered.wait,1)
                assert not release.is_set(),'Identity read blocked the event loop until watchdog release'
                assert await asyncio.wait_for(asyncio.sleep(0,result='responsive'),.5)=='responsive'
                assert not release.is_set()
                release.set()
                await asyncio.wait_for(job,3)
            finally:
                release.set();watchdog.cancel()
                await asyncio.gather(job,return_exceptions=True)
        asyncio.run(scenario())
        assert store.native_login_dispatch('one','alice')['status']=='completed'
    finally:
        release.set();store.close()
