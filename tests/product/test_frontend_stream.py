"""Real HTTP measurements for notification-driven SSE, without a native model."""
import asyncio
from dataclasses import replace
import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from backend_test import Providers, env, signing, headers, session
from harness.product.app import create_product_app
from harness.product.config import Workspace
from harness.product.event_notifications import EventNotifications, wait_for_event
from harness.product.server import ProductServer
from harness.product.store import ProductStore


def test_notification_is_after_commit_threadsafe_and_rollback_never_wakes(tmp_path):
    store = ProductStore(tmp_path / 'state')
    value = store.create_session('alice', Workspace('main'), 'codex', 'personal', 'Fixture')
    sid = value['id']
    calls = []
    def observed(event):
        # Read from another connection: notification implies durable visibility.
        calls.append(store.events(sid, event['sequence'] - 1)[0]['sequence'])
    unsubscribe = store.subscribe(observed)
    notifications = EventNotifications(store)
    async def check():
        subscription = notifications.subscribe(sid)
        try:
            with pytest.raises(ValueError):
                with store.db() as db:
                    store._event(db, sid, 'activity', {'label': 'rolled back'})
                    raise ValueError('rollback')
            await asyncio.sleep(.01)
            assert not subscription.event.is_set() and calls == []
            subscription.event.clear()
            assert store.events(sid, store.events(sid)[-1]['sequence']) == []
            # The write occurs between empty read and wait, on another thread.
            await asyncio.to_thread(store.event, sid, 'activity', {'label': 'committed'})
            await asyncio.wait_for(wait_for_event(subscription, asyncio.Event(), timeout=1), timeout=1)
            assert subscription.event.is_set() and len(calls) == 1
        finally:
            notifications.unsubscribe(sid, subscription)
    try:
        asyncio.run(check())
    finally:
        unsubscribe()
        notifications.close()
        store.close()


@pytest.fixture
def network_server(env):
    config, auth, token = env
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen()
    port = listener.getsockname()[1]
    config = replace(config, port=port, allowed_hosts=('127.0.0.1',), allowed_origins=())
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())
    server = ProductServer(uvicorn.Config(app, log_level='error', access_log=False, timeout_graceful_shutdown=.5))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started and time.monotonic() < deadline:
        time.sleep(.01)
    assert server.started
    try:
        yield app, server, thread, f'http://127.0.0.1:{port}', token
    finally:
        server.should_exit = True
        thread.join(4)
        listener.close()
        assert not thread.is_alive()


def test_real_sse_drains_backlog_without_batch_sleep_and_streams_50hz_below_polling_floor(network_server):
    app, server, thread, base, token = network_server
    credential = token()
    with httpx.Client(base_url=base, headers=headers(credential)) as client:
        sid = session(client, credential).json()['id']
    store = app.state.product_store
    initial = store.events(sid)[-1]['sequence']
    expected = []
    for number in range(605):
        expected.append(store.event(sid, 'activity', {'number': number, 'phase': 'backlog'}))
    connected, backlog_done, live_done = threading.Event(), threading.Event(), threading.Event()
    received, latencies, failures = [], [], []
    started = time.monotonic()
    def reader():
        try:
            with httpx.Client(base_url=base, headers=headers(credential), timeout=5) as client:
                with client.stream('GET', f'/api/v1/sessions/{sid}/stream',
                                   headers={'Last-Event-ID': str(initial)}) as response:
                    assert response.status_code == 200
                    assert response.headers['x-accel-buffering'] == 'no'
                    connected.set()
                    for line in response.iter_lines():
                        if not line.startswith('data: '):
                            continue
                        event = json.loads(line[6:])
                        if event['type'] != 'activity':
                            continue
                        assert event['presentation_version'] == 2
                        received.append(event['sequence'])
                        if event['payload']['phase'] == 'backlog' and len(received) == 605:
                            backlog_done.set()
                        if event['payload']['phase'] == 'live':
                            latencies.append(time.monotonic() - event['payload']['emitted_monotonic'])
                            if len(latencies) == 30:
                                live_done.set()
        except Exception as error:
            failures.append(error)
    worker = threading.Thread(target=reader, daemon=True)
    worker.start()
    assert connected.wait(3)
    assert backlog_done.wait(2)
    assert time.monotonic() - started < 2
    for number in range(30):
        expected.append(store.event(sid, 'activity', {'number': number, 'phase': 'live',
                                                    'emitted_monotonic': time.monotonic()}))
        time.sleep(.02)
    assert live_done.wait(3)
    assert received == expected
    p95 = sorted(latencies)[int(len(latencies) * .95) - 1]
    assert p95 < .20, f'SSE p95 {p95:.3f}s exceeds notification target'
    print(f'isolated HTTP SSE n={len(latencies)} p95={p95*1000:.1f}ms max={max(latencies)*1000:.1f}ms')
    stopped = time.monotonic()
    server.should_exit = True
    thread.join(4)
    worker.join(2)
    assert not thread.is_alive() and not worker.is_alive()
    assert time.monotonic() - stopped < 4 and failures == []


def test_sse_cursor_is_session_scoped_numeric_and_expired_retention_is_explicit(network_server):
    app, _, _, base, token = network_server
    credential = token()
    with httpx.Client(base_url=base, headers=headers(credential)) as client:
        sid = session(client, credential).json()['id']
        other = session(client, credential).json()['id']
        foreign = app.state.product_store.events(other)[-1]['sequence']
        path = f'/api/v1/sessions/{sid}/stream'
        for invalid in ('NaN', '-1', '1.0', '9' * 100, '１２'):
            # Non-ASCII headers cannot be emitted by HTTPX; query has same bound.
            if not invalid.isascii():
                continue
            response = client.get(path, headers={'Last-Event-ID': invalid})
            assert response.status_code == 400
        assert client.get(path, headers={'Last-Event-ID': str(foreign)}).status_code == 400
        floor = app.state.product_store.events(sid)[0]['sequence']
        app.state.product_store.event(sid, 'activity', {'label': 'Retained'})
        with app.state.product_store.db() as db:
            db.execute('DELETE FROM events WHERE session_id=? AND sequence=?', (sid, floor))
        assert client.get(path, headers={'Last-Event-ID': str(floor)}).status_code == 410
