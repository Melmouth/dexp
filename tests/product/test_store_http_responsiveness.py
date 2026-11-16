"""A blocked state operation must not freeze other HTTP requests or SSE."""
import asyncio
from threading import Event

import httpx

from backend_test import env as env, signing as signing, Providers, headers
from harness.product.app import create_product_app


def test_a_waiting_repository_read_does_not_block_liveness(env, monkeypatch):
    config, auth, token = env
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())
    entered, release = Event(), Event()
    original = app.state.product_store.sessions

    def waiting(*args, **kwargs):
        entered.set()
        assert release.wait(5), 'A repository read blocked the application event loop'
        return original(*args, **kwargs)

    monkeypatch.setattr(app.state.product_store, 'sessions', waiting)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver') as client:
                reading = asyncio.create_task(client.get('/api/v1/sessions', headers=headers(token())))
                try:
                    assert await asyncio.to_thread(entered.wait, 2)
                    health = await asyncio.wait_for(client.get('/health/live'), timeout=1)
                    assert health.status_code == 200 and not reading.done()
                finally:
                    release.set()
                assert (await reading).status_code == 200
    asyncio.run(run())


def test_a_waiting_model_event_write_does_not_block_liveness(env, monkeypatch):
    config, auth, token = env
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())
    entered, release = Event(), Event()
    original = app.state.product_store.event

    def waiting(session_id, event_type, *args, **kwargs):
        if event_type == 'assistant.delta':
            entered.set()
            assert release.wait(5), 'A model event write blocked the application event loop'
        return original(session_id, event_type, *args, **kwargs)

    monkeypatch.setattr(app.state.product_store, 'event', waiting)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver') as client:
                identity = headers(token())
                session = await client.post('/api/v1/sessions', headers=identity, json={
                    'workspace_id': 'main', 'provider': 'codex', 'account_id': 'personal', 'title': 'Fixture'})
                assert session.status_code == 201
                reply = await client.post('/api/v1/sessions/' + session.json()['id'] + '/messages',
                                          headers=identity, json={'text': 'Read fixture', 'idempotency_key': 'once'})
                try:
                    assert reply.status_code == 202
                    assert await asyncio.to_thread(entered.wait, 2)
                    health = await asyncio.wait_for(client.get('/health/live'), timeout=1)
                    assert health.status_code == 200
                finally:
                    release.set()
    asyncio.run(run())
