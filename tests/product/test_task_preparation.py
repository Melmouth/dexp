"""Admission failures and children owned elsewhere cannot strand a task."""
import threading
import time

from fastapi.testclient import TestClient

from harness.product.app import create_product_app
from harness.product.store import ProductError
from backend_test import env as env, signing as signing, Providers, headers, session, wait_for


def test_early_task_preparation_failure_is_persisted_as_failed(env, monkeypatch):
    config, auth, token = env
    providers = Providers()
    app = create_product_app(config, authenticator=auth, provider_manager=providers)
    with TestClient(app, base_url='https://testserver') as client:
        sid = session(client, token()).json()['id']
        def unavailable(*args):
            raise ProductError('native_state_unavailable', 'État moteur indisponible.', 503)
        monkeypatch.setattr(app.state.product_store, 'native_session', unavailable)
        queued = client.post(f'/api/v1/sessions/{sid}/messages', headers=headers(token()),
                             json={'text': 'Question', 'idempotency_key': 'early-failure'})
        assert queued.status_code == 202
        events = wait_for(client, token(), sid, lambda rows: any(row['type'] == 'task.failed' for row in rows))
        failure = next(row for row in events if row['type'] == 'task.failed')
        assert failure['payload']['error_code'] == 'native_state_unavailable'
        assert providers.calls == 0


def test_parent_waits_for_durable_child_without_a_local_future(env):
    config, auth, token = env
    child_completed, finishers = [], []
    class Delegate(Providers):
        async def send(self, context, text, emit):
            store = app.state.product_store
            parent = store.task(context['task_id'], context['user_id'])
            child, _ = store.delegate(parent, config.workspaces[0], 'Lecture distante', 'child', per_user=4, total=4)
            def complete():
                store.task_state(child['id'], 'completed')
                child_completed.append(child['id'])
            timer = threading.Timer(.2, complete)
            finishers.append(timer)
            timer.start()
            return {'ok': True, 'text': 'Les résultats des opérations sont disponibles.'}
    app = create_product_app(config, authenticator=auth, provider_manager=Delegate())
    with TestClient(app, base_url='https://testserver') as client:
        sid = session(client, token()).json()['id']
        queued = client.post(f'/api/v1/sessions/{sid}/messages', headers=headers(token()),
                             json={'text': 'Lecture déléguée', 'idempotency_key': 'parent'})
        assert queued.status_code == 202
        time.sleep(.05)
        events = client.get(f'/api/v1/sessions/{sid}/events', headers=headers(token())).json()['events']
        assert not any(row['type'] == 'task.completed' for row in events)
        wait_for(client, token(), sid, lambda rows: any(row['type'] == 'task.completed' for row in rows))
        assert child_completed
    for timer in finishers:
        timer.join(1)
