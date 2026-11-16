"""Private MCP preparation must not block, duplicate or revive closed identities."""
import asyncio
from contextlib import asynccontextmanager
from threading import Event
from types import SimpleNamespace

import pytest

from harness.product.runtime_bridge import MCPBroker
from harness.product.store import ProductError


BINDING={'user_id':'fixture-user','workspace_id':'main','binding_id':'fixture-binding','task_id':'fixture-task'}


def test_concurrent_identity_preparation_runs_once_and_activates_on_owning_loop(monkeypatch):
    async def run():
        loop=asyncio.get_running_loop()
        broker=MCPBroker(None,SimpleNamespace(admit=lambda binding:None),None)
        entered,release=Event(),Event()
        preparations=[];activations=[]
        @asynccontextmanager
        async def manager():
            activations.append(asyncio.get_running_loop())
            yield
        server=SimpleNamespace(session_manager=SimpleNamespace(run=manager))
        def prepare(binding,key):
            preparations.append(key);entered.set()
            assert release.wait(5)
            return server,object(),dict(binding),key,'private-fixture-token'
        monkeypatch.setattr(broker,'_prepare_identity',prepare)
        first=asyncio.create_task(broker.identity_async(BINDING))
        second=asyncio.create_task(broker.identity_async(BINDING))
        try:
            assert await asyncio.to_thread(entered.wait,2)
            assert not first.done() and not second.done()
            release.set()
            assert await first == await second
            await broker.identities['private-fixture-token']['ready'].wait()
            assert len(preparations)==1 and activations==[loop]
        finally:
            release.set()
            await asyncio.gather(first,second,return_exceptions=True)
            await broker.close()
    asyncio.run(run())


def test_shutdown_during_identity_admission_cannot_publish_a_late_token(monkeypatch):
    async def run():
        entered,release=Event(),Event()
        def admit(binding):
            entered.set();assert release.wait(5)
        broker=MCPBroker(None,SimpleNamespace(admit=admit),None)
        preparing=asyncio.create_task(broker.identity_async(BINDING))
        try:
            assert await asyncio.to_thread(entered.wait,2)
            await broker.close()
            release.set()
            with pytest.raises(ProductError) as failure:
                await preparing
            assert failure.value.code=='server_stopping'
            assert not broker.identities and not broker.tasks
        finally:
            release.set()
            await asyncio.gather(preparing,return_exceptions=True)
    asyncio.run(run())


def test_revocation_while_mcp_authorization_waits_cannot_reenter_closed_binding(monkeypatch):
    async def run():
        broker=MCPBroker(None,None,None)
        entered,release=Event(),Event()
        async def stopped():
            pass
        task=asyncio.create_task(stopped());await task
        key=broker._key(BINDING)
        record={'binding':BINDING,'key':key,'stop':asyncio.Event(),'requests':set(),'task':task}
        broker.identities['private-fixture-token']=record
        broker.bindings[key]='private-fixture-token'
        def authorize(binding):
            entered.set();assert release.wait(5)
            return {},None,None
        monkeypatch.setattr(broker,'_authorize_request',authorize)
        frames=[]
        async def send(frame):frames.append(frame)
        async def receive():return {'type':'http.disconnect'}
        request=asyncio.create_task(broker({'type':'http','client':('127.0.0.1',1),
            'headers':[(b'authorization',b'Bearer private-fixture-token')]},receive,send))
        try:
            assert await asyncio.to_thread(entered.wait,2)
            await broker.close_task(BINDING['task_id'])
            release.set();await request
            assert frames[0]['status']==403
            assert not broker.identities
        finally:
            release.set()
            await asyncio.gather(request,return_exceptions=True)
            await broker.close()
    asyncio.run(run())
