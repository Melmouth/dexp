"""Real manager I/O keeps HTTP responsive and respects pending slot capacity."""
import asyncio
from dataclasses import asdict, replace
from threading import Event

import httpx
import pytest

from backend_test import env as env, signing as signing, headers
from harness.product.api_connections import APIConnection
from harness.product.app import create_product_app
from harness.product.frontend_catalog import validate_session_selection
from harness.product.native_policy import ProviderAdmissionError
from harness.product.providers import ProviderManager


def manager_for(monkeypatch, user_id='alice', **options):
    monkeypatch.setenv('HARNESS_FIXTURE_MANAGER_KEY', 'synthetic-provider-key')
    connection = APIConnection(id='fixture-api', driver='openai_responses',
        endpoint='http://127.0.0.1:9123/v1/responses', api_key_env='HARNESS_FIXTURE_MANAGER_KEY',
        workspace_ids=('main',), user_ids=(user_id,), models=('fixture-model',),
        state='qualification_only', allow_insecure_loopback=True)
    return ProviderManager(api_connections=[connection], api_allowed_endpoints=[connection.endpoint], **options), connection


@pytest.mark.parametrize('port', ['registry', 'workspace', 'profile'])
def test_real_provider_manager_waiting_admission_keeps_http_liveness(env, monkeypatch, port):
    config, auth, token = env
    runtime_config = config.state.parent / 'harness.toml'
    runtime_config.write_text('[harness]\nstate="business-state"\ncompatibility=true\n'
                              'grants=["read","knowledge.write"]\n')
    config = replace(config, workspaces=(replace(config.workspaces[0], config_path=runtime_config),))
    manager, connection = manager_for(monkeypatch, auth.authenticate(token()).user_id)
    app = create_product_app(config, authenticator=auth, provider_manager=manager)
    store = app.state.product_store
    store.bootstrap_provider_connections([asdict(connection)])
    store.bootstrap_provider_accounts([])
    manager.account_registry = store
    entered, release = Event(), Event()

    async def synthetic_send(driver, binding, text, emit):
        await emit('assistant.final', {'text': 'Synthetic fixture result.', 'message_id': 'fixture-final', 'channel': 'final'})
        return {'ok': True}

    monkeypatch.setattr('harness.product.api_engine.APIEngine.send', synthetic_send)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver') as client:
                identity = headers(token())
                session = await client.post('/api/v1/sessions', headers=identity, json={
                    'workspace_id': 'main', 'connection_id': connection.id, 'model_id': 'fixture-model'})
                assert session.status_code == 201, session.text
                if port == 'registry':
                    original = store.load_provider_connections
                    target, name = store, 'load_provider_connections'
                elif port == 'workspace':
                    original = manager.workspace_admission
                    target, name = manager, 'workspace_admission'
                else:
                    original = manager._verify_profile
                    target, name = manager, '_verify_profile'

                def waiting(*args, **kwargs):
                    entered.set()
                    assert release.wait(15), 'Provider admission blocked the event loop'
                    return original(*args, **kwargs)

                monkeypatch.setattr(target, name, waiting)
                sending = asyncio.create_task(client.post('/api/v1/sessions/' + session.json()['id'] + '/messages',
                    headers=identity, json={'text': 'Synthetic request', 'idempotency_key': 'once'}))
                try:
                    # Cold isolated state admission is setup, not the HTTP
                    # liveness guarantee. Keep the latter independently at one
                    # second while this provider port is actually blocked.
                    assert await asyncio.to_thread(entered.wait, 10)
                    health = await asyncio.wait_for(client.get('/health/live'), timeout=1)
                    assert health.status_code == 200
                finally:
                    release.set()
                response = await sending
                assert response.status_code == 202
                for _ in range(200):
                    task = await asyncio.to_thread(store.task, response.json()['task_id'], auth.authenticate(token()).user_id)
                    if task['status'] not in ('queued', 'running', 'waiting', 'finalizing'):
                        break
                    await asyncio.sleep(.01)
                assert task['status'] == 'completed', task
    asyncio.run(run())


@pytest.mark.parametrize('cancel_preparation', [False, True])
def test_pending_preparation_reserves_capacity_and_releases_on_cancel(monkeypatch, cancel_preparation):
    from types import SimpleNamespace
    manager, _ = manager_for(monkeypatch, maximum_workers=1, mcp_url='http://127.0.0.1:9999/mcp',
        mcp_identity=lambda binding: 'synthetic-mcp-identity')
    selection = validate_session_selection(manager, SimpleNamespace(id='main'), SimpleNamespace(user_id='alice'),
                                           connection_id='fixture-api')
    binding = {'user_id': 'alice', 'workspace_id': 'main', 'provider': 'openai_responses', 'account_id': '',
               'connection_id': 'fixture-api', 'execution_path': 'remote', 'selection': selection}
    entered, release = Event(), Event()
    finished = asyncio.Event()
    started = []

    def admission(binding):
        entered.set()
        assert release.wait(5)

    manager.workspace_admission = admission

    async def synthetic_send(driver, binding, text, emit):
        started.append(binding['task_id'])
        await finished.wait()
        return {'ok': True}

    monkeypatch.setattr('harness.product.api_engine.APIEngine.send', synthetic_send)

    async def emit(*args):
        pass

    async def run():
        first = asyncio.create_task(manager.send({**binding, 'task_id': 'first'}, 'fixture', emit))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            assert manager._turn_reservations == {'first'}
            if cancel_preparation:
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first
                assert not manager._turn_reservations and not started
                release.set()
                finished.set()
                assert (await manager.send({**binding, 'task_id': 'second'}, 'fixture', emit))['ok']
                assert started == ['second']
            else:
                second = asyncio.create_task(manager.send({**binding, 'task_id': 'second'}, 'fixture', emit))
                release.set()
                with pytest.raises(ProviderAdmissionError) as error:
                    await second
                assert error.value.code == 'worker_capacity_reached'
                assert len(manager._running) <= 1 and started == ['first']
                finished.set()
                assert (await first)['ok']
            assert not manager._turn_reservations and not manager._running
        finally:
            release.set()
            finished.set()
            await asyncio.gather(first, return_exceptions=True)
            await manager.close()
    asyncio.run(run())
