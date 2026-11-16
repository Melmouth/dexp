"""Authentication expiry, task authority and the real product stream cursor."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import sqlite3
import threading
import time
from types import SimpleNamespace

from fastapi import Request
from fastapi.testclient import TestClient
import httpx
import pytest

from backend_test import Providers, env, headers, session, signing, wait_for
from test_demo import client as demo_client, origin, setup as demo_config
from harness.product.app import create_product_app
from harness.product.config import Workspace
from harness.product.demo import DEMO_COOKIE, create_demo_app
from harness.product.turn_authority import require_turn_identity


def stream_endpoint(app):
    return next(route.endpoint for route in app.routes
                if getattr(route, 'path', '') == '/api/v1/sessions/{session_id}/stream')


def stream_request(sid, headers):
    async def receive():
        return {'type': 'http.request', 'body': b'', 'more_body': False}
    return Request({'type': 'http', 'method': 'GET',
        'path': f'/api/v1/sessions/{sid}/stream',
        'headers': [(key.lower().encode(), value.encode()) for key, value in headers.items()]}, receive)


@pytest.mark.parametrize('condition', ['credential_expired', 'revoked', 'turn_deadline'])
def test_admitted_turn_uses_own_deadline_but_fails_on_revocation(env, condition, tmp_path):
    config, auth, issue = env
    if condition == 'credential_expired':
        source = tmp_path / 'data.sqlite'
        with sqlite3.connect(source) as database:
            database.executescript('CREATE TABLE measurements(id INTEGER); INSERT INTO measurements VALUES(42);')
        manifest = tmp_path / 'harness.toml'
        manifest.write_text('[harness]\nstate="runtime"\ncompatibility=true\ngrants=["read","legacy"]\n'
                            '[sources.business]\ndriver="sqlite"\nlocation="data.sqlite"\n')
        config = replace(config, allowed_hosts=('testserver', '127.0.0.1'), workspaces=(Workspace('main',
            config_path=manifest, groups=('analysts',), capabilities=('read', 'legacy'), sources=('business',)),))
    clock = [time.time()]
    old = issue(exp=int(clock[0]) + 30)
    actor = auth.authenticate(old)
    waiting, proceed = threading.Event(), threading.Event()

    class GatedProvider(Providers):
        async def send(self, binding, text, emit):
            self.calls += 1
            self.binding = binding
            await emit('assistant.delta', {'text': 'Premier résultat.'})
            waiting.set()
            assert await asyncio.to_thread(proceed.wait, 5)
            require_turn_identity(store, binding)
            if condition == 'credential_expired':
                await self.measure(binding)
            self.effects += 1
            await emit('assistant.delta', {'text': ' Suite vérifiée.'})
            return {'ok': True, 'text': 'Premier résultat. Suite vérifiée.'}

        async def measure(self, binding):
            credential = await app.state.mcp_broker.identity_async(binding)
            transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 40000))
            async with httpx.AsyncClient(transport=transport, base_url='http://127.0.0.1:8787',
                    headers={**headers(credential), 'Accept': 'application/json, text/event-stream'}) as client:
                opened = await client.post('/internal/mcp', json={
                    'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                    'params': {'protocolVersion': '2025-11-25', 'capabilities': {},
                               'clientInfo': {'name': 'expiry-fixture', 'version': '1'}},
                })
                assert opened.status_code == 200
                client.headers.update({'Mcp-Session-Id': opened.headers['mcp-session-id'],
                                       'Mcp-Protocol-Version': '2025-11-25'})
                initialized = await client.post('/internal/mcp', json={
                    'jsonrpc': '2.0', 'method': 'notifications/initialized',
                })
                assert initialized.status_code == 202
                measured = await client.post('/internal/mcp', json={
                    'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                    'params': {'name': 'execute_sql', 'arguments': {
                        'db': 'business', 'sql': 'SELECT id FROM measurements',
                    }},
                })
                assert measured.status_code == 200
                frames = [json.loads(line[6:]) for line in measured.text.splitlines() if line.startswith('data: ')]
                result = frames[-1]['result']['structuredContent']
                assert result['ok'] and result['data']['blocks'][0]['rows']==[[42]]

    providers = GatedProvider()
    app = create_product_app(config, authenticator=auth, provider_manager=providers)
    store = app.state.product_store
    store.clock = lambda: clock[0]
    with TestClient(app, base_url='https://testserver') as client:
        assert client.post('/auth/demo/renew', headers={'Origin': 'https://testserver'}).status_code == 404
        sid = session(client, old).json()['id']
        route = f'/api/v1/sessions/{sid}/messages'
        body = {'text': 'Bonjour', 'idempotency_key': 'one'}
        submitted = client.post(route, headers=headers(old), json=body)
        assert submitted.status_code == 202
        tid = submitted.json()['task_id']
        try:
            assert waiting.wait(5)
            after = store.events(sid)[-1]['sequence']
            if condition == 'revoked':
                store.revoke(actor.user_id)
            else:
                clock[0] = (providers.binding['turn_expires_at'] if condition == 'turn_deadline'
                            else actor.expires_at)
            assert client.get(f'/api/v1/sessions/{sid}/events', headers=headers(old)).status_code == 401
        finally:
            proceed.set()

        if condition == 'credential_expired':
            fresh = issue()
            wait_for(client, fresh, sid, lambda events: any(event['type'] == 'task.completed' for event in events))

            async def resume():
                request = stream_request(sid, {**headers(fresh), 'Last-Event-ID': str(after)})
                response = await stream_endpoint(app)(request, sid, 0, auth.authenticate(fresh))
                stream = response.body_iterator
                try:
                    for _ in range(20):
                        chunk = await asyncio.wait_for(anext(stream), timeout=2)
                        assert int(chunk.splitlines()[0].removeprefix('id: ')) > after
                        if 'Suite vérifiée.' in chunk:
                            break
                    else:
                        raise AssertionError('The resumed cursor did not reach the verified answer')
                finally:
                    await stream.aclose()

            asyncio.run(resume())
            replay = client.post(route, headers=headers(fresh), json=body).json()
            assert replay['replayed'] and replay['task_id'] == tid
            assert providers.effects == 1
        else:
            deadline = time.monotonic() + 3
            while store.task(tid, actor.user_id)['status'] != 'failed' and time.monotonic() < deadline:
                time.sleep(.01)
            task = store.task(tid, actor.user_id)
            assert task['status'] == 'failed'
            assert task['error_code'] == ('identity_revoked' if condition == 'revoked' else 'deadline_exceeded')
            assert providers.effects == 0
            assert not any('Suite vérifiée.' in json.dumps(event, ensure_ascii=False)
                           for event in store.events(sid, after))
        assert providers.calls == 1


def test_demo_cookie_renewal_preserves_persona_and_existing_stream(demo_config, monkeypatch):
    from harness.product import demo

    config, raw = demo_config
    config.write_text(json.dumps({**raw, 'max_token_age_seconds': 60}))
    now = [int(time.time())]
    monkeypatch.setattr(demo, 'time', SimpleNamespace(time=lambda: now[0]))
    app = create_demo_app(config, provider_manager=Providers())
    store = app.state.product_store
    store.clock = lambda: now[0]
    renew = '/auth/demo/renew'
    with demo_client(app) as client:
        assert client.post(renew, headers=origin()).status_code == 401
        assert client.post('/auth/demo/login', json={}, headers=origin()).status_code == 200
        switched = client.post('/api/v1/demo/identity', json={'id': 'user'}, headers=origin())
        assert switched.status_code == 200
        actor = client.get('/api/v1/me').json()
        assert actor['display_name'] == 'Utilisateur'
        sid = client.post('/api/v1/sessions', headers=origin(), json={
            'workspace_id': 'business', 'provider': 'codex', 'account_id': 'personal',
        }).json()['id']
        opaque = client.cookies.get(DEMO_COOKIE)
        request = stream_request(sid, {'Cookie': DEMO_COOKIE + '=' + opaque})
        identity = app.state.login.authenticator.authenticate(app.state.login.cookie_token(request))

        async def scenario():
            response = await stream_endpoint(app)(request, sid, 0, identity)
            stream = response.body_iterator
            try:
                assert 'session.created' in await anext(stream)
                now[0] += 40
                assert client.post(renew).status_code == 403
                with ThreadPoolExecutor(2) as tabs:
                    renewals = [tabs.submit(client.post, renew, headers=origin()) for _ in range(2)]
                    for pending in renewals:
                        refreshed = pending.result(timeout=5)
                        assert refreshed.status_code == 200
                        assert refreshed.json() == {'user_id': actor['user_id'], 'expires_at': now[0] + 60}
                assert client.cookies.get(DEMO_COOKIE) == opaque
                now[0] += 21
                assert now[0] > actor['expires_at']
                store.event(sid, 'assistant.delta', {'text': 'Le flux continue.'})
                assert 'Le flux continue.' in await asyncio.wait_for(anext(stream), timeout=2)
                store.revoke(actor['user_id'])
                assert client.post(renew, headers=origin()).json()['detail']['code'] == 'identity_revoked'
                control = await asyncio.wait_for(anext(stream), timeout=2)
                assert 'authentication.expired' in control and 'identity_revoked' in control
            finally:
                await stream.aclose()

        asyncio.run(scenario())
        assert client.post('/auth/logout', headers=origin()).status_code == 200
        assert client.post(renew, headers={**origin(), 'Cookie': DEMO_COOKIE + '=' + opaque}).status_code == 401
        assert client.post('/auth/demo/login', json={}, headers=origin()).status_code == 200
        now[0] += 61
        assert client.post(renew, headers=origin()).status_code == 401
