"""Slow identity storage and key lookup leave the ASGI event loop responsive."""
import asyncio
from dataclasses import replace
import threading
import time

from cryptography.fernet import Fernet
from fastapi import FastAPI
import httpx
import jwt
import pytest

from harness.product.auth_state import EncryptedStateMap
from harness.product.login import COOKIE, LoginManager, LoginState, challenge
from harness.product.store import ProductStore
from backend_test import ISSUER, env, signing  # noqa: F401


def configured(config):
    return replace(config,authorization_endpoint=ISSUER+'/authorize',token_endpoint=ISSUER+'/token',
                   client_id='harness-client',redirect_uri='https://testserver/auth/callback')


def application(manager):
    app=FastAPI()
    app.include_router(manager.router)

    @app.get('/probe')
    async def probe():
        return {'responsive':True}

    return app


async def responsive_while_blocked(client, request, entered, release):
    # The external watchdog also bounds this test against the old implementation:
    # a blocked loop cannot execute an asyncio timeout until the port returns.
    watchdog=threading.Timer(2,release.set)
    watchdog.start()
    task=asyncio.create_task(request())
    try:
        assert await asyncio.to_thread(entered.wait,1), 'The blocking port was not reached'
        assert not release.is_set(), 'Identity I/O blocked the event loop until the watchdog released it'
        result=await asyncio.wait_for(client.get('/probe'),timeout=.5)
        assert result.json()=={'responsive':True}
        assert not release.is_set(), 'The independent request waited for identity I/O'
        release.set()
        return await task
    finally:
        release.set()
        watchdog.cancel()
        await asyncio.gather(task,return_exceptions=True)


@pytest.mark.parametrize('route', ['login','desktop_start','desktop_exchange','callback','logout','desktop_confirm'])
def test_blocked_shared_authentication_storage_does_not_block_other_requests(env,tmp_path,monkeypatch,route):
    config,auth,token=env
    monkeypatch.setenv('TEST_LOGIN_LOOP_KEY',Fernet.generate_key().decode())
    entered,release=threading.Event(),threading.Event()
    enabled=[False]
    method={'logout':'pop','desktop_confirm':'get'}.get(route,'prune')
    kind={'logout':'cookie','desktop_confirm':'desktop'}.get(route,'oidc')

    class BlockingState(EncryptedStateMap):
        def block(self,operation):
            if enabled[0] and self.kind==kind and method==operation:
                entered.set()
                assert release.wait(3), 'Test watchdog did not release the state port'

        def prune(self):
            self.block('prune')
            return super().prune()

        def get(self,*args):
            self.block('get')
            return super().get(*args)

        def pop(self,*args):
            self.block('pop')
            return super().pop(*args)

    store=ProductStore(tmp_path/'auth-state')
    try:
        manager=LoginManager(configured(config),auth)
        manager.pending=BlockingState(store,'oidc','TEST_LOGIN_LOOP_KEY')
        manager.cookies=BlockingState(store,'cookie','TEST_LOGIN_LOOP_KEY')
        manager.desktop=BlockingState(store,'desktop','TEST_LOGIN_LOOP_KEY')
        manager.cookies['browser']=(token(),time.time()+200)
        manager.desktop['f'*48]={'expires_at':time.time()+200,'confirmed':False,'challenge':challenge('v'*64)}
        enabled[0]=True

        async def scenario():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application(manager)),
                                         base_url='https://testserver') as client:
                client.cookies.set(COOKIE,'browser')
                requests={
                    'login':lambda:client.get('/auth/login'),
                    'desktop_start':lambda:client.post('/auth/desktop/start',json={'challenge':challenge('v'*64)}),
                    'desktop_exchange':lambda:client.post('/auth/desktop/exchange',json={'flow_id':'f'*48,'verifier':'v'*64}),
                    'callback':lambda:client.get('/auth/callback',params={'state':'missing','code':'invalid'}),
                    'logout':lambda:client.post('/auth/logout'),
                    'desktop_confirm':lambda:client.post('/auth/desktop/confirm',data={'flow_id':'missing','confirmation':'invalid'}),
                }
                response=await responsive_while_blocked(client,requests[route],entered,release)
                assert response.status_code=={'login':302,'desktop_start':200,'desktop_exchange':202,
                                              'callback':400,'logout':200,'desktop_confirm':400}[route]
        asyncio.run(scenario())
    finally:
        release.set()
        store.close()


def test_callback_signing_key_lookup_runs_off_loop_and_still_verifies_real_signatures(env,signing):
    config,auth,token=env
    entered,release=threading.Event(),threading.Event()
    original=auth.keys

    class SlowKeys:
        def get_signing_key_from_jwt(self,value):
            entered.set()
            assert release.wait(3)
            return original.get_signing_key_from_jwt(value)

    now=int(time.time())
    identity=jwt.encode({'iss':ISSUER,'aud':'harness-client','sub':'alice','iat':now,'exp':now+240,
                         'nonce':'expected-nonce'},signing,algorithm='RS256')
    credential=token()
    def exchange(_request):
        return httpx.Response(200,json={'access_token':credential,'id_token':identity})
    def client_factory(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(exchange),**kwargs)
    auth.keys=SlowKeys()
    manager=LoginManager(configured(config),auth,client_factory=client_factory)
    manager.pending['s'*48]=LoginState('verifier','expected-nonce',time.time()+200)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application(manager)),
                                     base_url='https://testserver') as client:
            client.cookies.set('__Host-harness-login','s'*48)
            response=await responsive_while_blocked(client,
                lambda:client.get('/auth/callback',params={'state':'s'*48,'code':'mock-code'}),entered,release)
            assert response.status_code==303
            assert response.headers['location']=='/console/'
            assert COOKIE in response.headers['set-cookie']
            assert 's'*48 not in manager.pending
    try:
        asyncio.run(scenario())
    finally:
        release.set()
        auth.keys=original
