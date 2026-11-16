"""Actual concurrent HTTP; synthetic account stores never contact a provider."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from threading import Event
import time
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
import pytest

from harness.product.provider_routes import account_router


@dataclass(frozen=True)
class Identity:
    user_id:str='alice'
    issued_at:float=0
    expires_at:float=0


class Store:
    def __init__(self,native):
        self.is_postgres=native
        self.created=0;self.cancelled=0;self.saved=0
        self.binding={'workspace_id':'main','policy_version':'1','profile':'business'}

    def provider_login(self,login_id,*args):
        return {'binding':self.binding,'expires_at':time.time()+300,
                'public_state':{'login_id':login_id,'status':'pending','expires_at':time.time()+300}}

    def native_login_dispatch(self,*args):return {'status':'queued','cancel_requested':False}

    def create_native_auth_flow(self,job_id,binding,initial,context):
        self.created+=1
        return {'id':job_id}

    def cancel_native_login(self,*args):self.cancelled+=1

    def save_provider_login(self,*args):self.saved+=1


class Providers:
    accounts=()

    def __init__(self):self.async_calls=0

    def status(self,*args):return {'providers':{'codex':{'accounts':[{'account_id':'personal'}]}}}

    def public_connections(self,*args):return {'connections':[]}

    async def start_login(self,*args):
        assert asyncio.get_running_loop()
        self.async_calls+=1
        return {'login_id':'fixture-login','status':'pending'}

    async def login_status(self,*args):
        assert asyncio.get_running_loop()
        self.async_calls+=1
        return {'status':'pending'}

    async def cancel_login(self,*args):
        assert asyncio.get_running_loop()
        self.async_calls+=1
        return True

    async def logout(self,*args):
        assert asyncio.get_running_loop()
        self.async_calls+=1
        return {'status':'disconnected'}


@pytest.mark.parametrize('mode,operation,blocked',[
    ('local','connections','workspace'),('local','connections','public_connections'),
    ('local','start','status'),('local','start','save_provider_login'),
    ('local','poll','provider_login'),('local','poll','save_provider_login'),
    ('local','cancel','save_provider_login'),('local','logout','status'),
    ('distributed','start','create_native_auth_flow'),('distributed','poll','native_login_dispatch'),
    ('distributed','cancel','cancel_native_login'),('distributed','logout','create_native_auth_flow'),
])
def test_account_state_wait_never_blocks_other_http_requests(mode,operation,blocked,monkeypatch):
    store=Store(mode=='distributed');providers=Providers()
    entered,release=Event(),Event()
    workspace=SimpleNamespace(id='main',profile='business',policy_version='1',managed=False)

    def workspace_for(*args):return workspace

    def waiting(method):
        def call(*args,**kwargs):
            entered.set()
            assert release.wait(3),'A provider state operation blocked the event loop'
            return method(*args,**kwargs)
        return call

    if blocked=='workspace':workspace_for=waiting(workspace_for)
    else:
        owner=store if hasattr(store,blocked) else providers
        monkeypatch.setattr(owner,blocked,waiting(getattr(owner,blocked)))
    now=time.time();identity=Identity(issued_at=now,expires_at=now+300)
    app=FastAPI()
    app.include_router(account_router(SimpleNamespace(native_host_id='fixture-host',max_token_age_seconds=3600),
        store,providers,lambda:identity,workspace_for))

    @app.get('/health/live')
    async def live():return {'status':'live'}

    routes={'connections':('GET','/api/v1/connections?workspace_id=main',None),
            'start':('POST','/api/v1/providers/codex/login',{'workspace_id':'main'}),
            'poll':('GET','/api/v1/providers/codex/login/fixture-login',None),
            'cancel':('POST','/api/v1/providers/codex/login/fixture-login/cancel',None),
            'logout':('POST','/api/v1/providers/codex/logout',{'workspace_id':'main','account_id':'personal'})}

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as client:
            method,path,body=routes[operation]
            request=asyncio.create_task(client.request(method,path,json=body))
            try:
                assert await asyncio.to_thread(entered.wait,2)
                health=await asyncio.wait_for(client.get('/health/live'),timeout=1)
                assert health.status_code==200 and not request.done()
            finally:release.set()
            result=await request
            assert result.status_code in {200,202},result.text
    asyncio.run(run())
    if mode=='distributed':
        assert providers.async_calls==0
        assert store.created==(1 if operation in {'start','logout'} else 0)
        assert store.cancelled==(1 if operation=='cancel' else 0)
    elif operation in {'start','poll','cancel','logout'}:
        assert providers.async_calls==1
