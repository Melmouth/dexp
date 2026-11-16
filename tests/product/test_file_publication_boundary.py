"""Cached adapter verdicts revalidate file identities at the publication boundary."""
from copy import deepcopy
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import threading
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from backend_test import Providers, env, headers, session, signing, wait_for  # noqa: F401
from harness.product.app import create_product_app
from test_documents import documents  # noqa: F401
from test_file_subjects import files  # noqa: F401


@pytest.mark.parametrize('delivery', ['return', 'native_final'])
@pytest.mark.parametrize('change', ['after_review', 'during_recovery'])
def test_changed_output_invalidates_cached_candidate_without_replaying_measurement(env, files, delivery, change):
    result = run_boundary(env, files, kind='output', change=change, delivery=delivery)
    assert result['review_calls'] == 2
    assert result['finals'][0]['methodology_status'] == 'partial'
    assert '1 ligne' not in result['finals'][0]['text']
    assert not result['errors']


@pytest.mark.parametrize('kind', ['output', 'input'])
def test_stable_file_identity_reuses_cached_verdict_for_output_and_immutable_input(env, files, kind):
    result = run_boundary(env, files, kind=kind, change='none')
    assert result['review_calls'] == 1
    assert result['finals'][0]['methodology_status'] == 'complete'
    assert result['finals'][0]['text'] == 'Le fichier contient 1 ligne.'
    assert not result['errors']


def test_revoked_file_rights_after_adapter_review_prevent_publication(env, files):
    result = run_boundary(env, files, kind='output', change='revoke')
    assert result['review_calls'] == 1
    assert not result['finals']
    assert result['terminal'] == 'task.failed'
    assert result['durable']['status'] == 'failed' and result['durable']['error_code'] == 'permission_denied'


def test_output_published_after_last_read_is_rejected_inside_the_event_transaction(env, files, monkeypatch):
    from harness.product.store import ProductStore
    original = ProductStore.event
    raced = []
    def event(store, sid, event_type, payload, *args, **kwargs):
        if event_type == 'assistant.final' and not raced:
            with store.read_db() as db:
                actor = db.execute('SELECT user_id FROM sessions WHERE id=?', (sid,)).fetchone()['user_id']
            old = next(item for item in store.artifacts_for_session(sid, actor) if item['path'] == 'output/report.csv')
            raced.append(store.artifacts.publish(sid, actor, 'report.csv', b'id\n1\n2\n3\n',
                'publish-at-final-event', path='output/report.csv', previous_sha256=old['sha256']))
        return original(store, sid, event_type, payload, *args, **kwargs)
    monkeypatch.setattr(ProductStore, 'event', event)
    result = run_boundary(env, files, kind='output', change='none')
    assert raced[0]['path_version'] == 2 and not result['finals']
    assert result['durable']['status'] == 'failed' and result['durable']['error_code'] == 'file_scope_changed'


def test_commit_precondition_reuses_its_one_connection_for_iam_and_file_heads(env, files, monkeypatch):
    from harness.product.store import ProductStore
    active = threading.local()
    original_read, original_event = ProductStore.read_db, ProductStore.event
    checked = []
    @contextmanager
    def read(store):
        assert not getattr(active, 'inside', False), 'A commit guard must not borrow another connection'
        with original_read(store) as database:
            yield database
    def event(store, sid, event_type, payload, *args, **kwargs):
        precondition = kwargs.get('precondition')
        if event_type == 'assistant.final' and precondition is not None:
            def check(database):
                active.inside = True
                try:
                    precondition(database)
                    checked.append(True)
                finally:
                    active.inside = False
            check.shared_resources = precondition.shared_resources
            kwargs['precondition'] = check
        return original_event(store, sid, event_type, payload, *args, **kwargs)
    monkeypatch.setattr(ProductStore, 'read_db', read)
    monkeypatch.setattr(ProductStore, 'event', event)
    result = run_boundary(env, files, kind='output', change='none')
    assert checked == [True] and result['finals'][0]['methodology_status'] == 'complete'


def test_rejected_event_precondition_writes_no_event_usage_or_notification(files, monkeypatch):
    from harness.product import frontend_usage
    from harness.product.store import ProductError
    store, sid = files.store, files.session['id']
    notifications, usage = [], []
    unsubscribe = store.subscribe(notifications.append)
    before = store.events(sid)
    monkeypatch.setattr(frontend_usage, 'record_usage_event', lambda *args: usage.append(args))
    def refused(database):
        raise ProductError('file_scope_changed', 'Version changed.', 409)
    try:
        with pytest.raises(ProductError):
            store.event(sid, 'assistant.final', {'text': 'Do not publish'}, precondition=refused)
        assert store.events(sid) == before and notifications == [] and usage == []
        assert store._pending_notifications == {}
    finally:
        unsubscribe()


def test_sqlite_output_writer_waits_until_the_guarded_final_event_commits(files, monkeypatch):
    store, sid = files.store, files.session['id']
    artifacts = files.repository.artifacts
    first = artifacts.publish(sid, 'alice', 'linear.csv', b'id\n1\n', 'first', path='output/linear.csv')
    attempted, finished = threading.Event(), threading.Event()
    writer = threading.local()
    original = store._transaction
    @contextmanager
    def transaction(*args, **kwargs):
        if getattr(writer, 'active', False):
            attempted.set()
        with original(*args, **kwargs) as database:
            yield database
    monkeypatch.setattr(store, '_transaction', transaction)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = None
        def publish():
            writer.active = True
            result = artifacts.publish(sid, 'alice', 'linear.csv', b'id\n1\n2\n', 'second',
                path='output/linear.csv', previous_sha256=first['sha256'])
            finished.set()
            return result
        def precondition(database):
            nonlocal future
            future = pool.submit(publish)
            assert attempted.wait(2)
            assert not finished.wait(.05)
            head = database.execute("SELECT sha256 FROM private_artifacts WHERE session_id=? AND path=? "
                "AND status='ready' ORDER BY path_version DESC LIMIT 1", (sid, 'output/linear.csv')).fetchone()
            assert head['sha256'] == first['sha256']
        sequence = store.event(sid, 'assistant.final', {'text': 'One row at publication.'}, precondition=precondition)
        second = future.result(timeout=3)
    final = next(item for item in store.events(sid) if item['sequence'] == sequence)
    assert second['path_version'] == 2 and final['created_at'] <= second['created_at']


@pytest.mark.parametrize('changed', ['member', 'workspace'])
def test_transactional_final_guard_retains_both_collaboration_connection_ceilings(env, changed):
    from harness.product.file_subjects import FilePublicationPrecondition, scope_fingerprint
    from harness.product.store import ProductError
    config, auth, token = env
    workspace = replace(config.workspaces[0], managed=True, owner_users=('alice',))
    config = replace(config, workspaces=(workspace,))
    providers = Providers()
    providers.api_connections = {'enterprise': SimpleNamespace(id='enterprise', workspace_ids=('main',), tenant_id='')}
    app = create_product_app(config, authenticator=auth, provider_manager=providers)
    store, admin = app.state.product_store, app.state.admin
    actor = auth.authenticate(token())
    try:
        item = store.create_session(actor.user_id, workspace, 'codex', 'personal', 'Connection guard',
            selection={'connection_mode': 'enterprise_api', 'connection_id': 'enterprise'})
        binding = store.binding(item['binding_id'])
        binding.update(principal_issued_at=actor.issued_at, turn_expires_at=time.time()+60)
        assert store.can_use_connection(actor.user_id, 'main', 'enterprise')
        if changed == 'member':
            store.set_member('main', actor.user_id, actor.user_id, 'owner', sources=(), connections=(), expected_revision=1)
        else:
            store.reconcile_workspace_configuration('main', config.tenant_id, actor.user_id, sources=(),
                connections=(), policy_version='2', expected_revision=1)
        with pytest.raises(ProductError):
            store.can_use_connection(actor.user_id, 'main', 'enterprise')
        reviewed = {'requested': True, 'targets': [], 'unresolved': [], 'complete': False}
        guard = FilePublicationPrecondition(binding, reviewed, scope_fingerprint(reviewed),
            lambda database: reviewed, admin, store)
        with pytest.raises(ProductError):
            store.event(item['id'], 'assistant.final', {'text': 'Do not publish'}, precondition=guard)
        assert not [event for event in store.events(item['id']) if event['type'] == 'assistant.final']
    finally:
        store.close()


def run_boundary(env, files, *, kind, change, delivery='return'):
    config, auth, token = env
    observed = {'review_calls': 0}
    old_bytes, new_bytes = b'id\n1\n', b'id\n1\n2\n3\n'
    filename = 'report.csv' if kind == 'output' else 'immutable.csv'
    question = 'Combien de lignes dans ' + ('output/' if kind == 'output' else '') + filename + ' ?'
    principal = None

    class ReviewedProvider(Providers):
        async def send(self, context, text, emit):
            sid, actor = context['session_id'], context['user_id']
            if kind == 'output':
                path = 'output/' + filename
                original = app.state.artifacts.publish(sid, actor, filename, old_bytes, 'source-one', path=path)
            else:
                original = app.state.documents.upload(sid, actor, filename, old_bytes, 'immutable-source')
                path = original['path']
            (files.private / path).write_bytes(old_bytes)
            files.controller(text, attachments=[])
            receipt = files.inspect_path(path)
            frozen = deepcopy(files.runtime.store.get_call(receipt['call_id'])['result'])
            broker = app.state.turn_executor.dependencies.broker
            broker.methodology_snapshot = lambda binding: [receipt]
            review = context['review_final']

            async def counted(candidate):
                observed['review_calls'] += 1
                return await review(candidate)

            context['review_final'] = counted
            # The native/API adapters use the same callback, which records the
            # authoritative verdict on the context owned by TurnExecutor.
            verdict = await counted('Le fichier contient 1 ligne.')
            assert verdict['decision'] == 'complete'

            def publish_new_head():
                updated = app.state.artifacts.publish(sid, actor, filename, new_bytes, 'source-two',
                    path=path, previous_sha256=original['sha256'])
                assert updated['path_version'] == original['path_version'] + 1

            if change == 'after_review':
                publish_new_head()
            elif change == 'during_recovery':
                original_recover = broker.recover_task
                def recover(binding):
                    publish_new_head()
                    return original_recover(binding)
                broker.recover_task = recover
            elif change == 'revoke':
                admin = app.state.turn_executor.dependencies.admin
                effective = admin.effective(actor, context['workspace_id'])
                state = admin.state(principal)
                admin.mutate(principal, 'profile', 'without-file-read', {
                    'label': 'Without file read', 'permissions': sorted(effective['permissions'] - {'document.read'}),
                    'expected_revision': state['revision'], 'idempotency_key': 'reduce-file-profile'})
                state = admin.state(principal)
                admin.mutate(principal, 'assignment', actor, {
                    'workspace_id': context['workspace_id'], 'profile_ids': ['without-file-read'],
                    'sources': list(effective['sources']), 'connections': list(effective['connections']), 'active': True,
                    'expected_revision': state['revision'], 'idempotency_key': 'reduce-file-access'})
                assert 'document.read' not in admin.effective(actor, context['workspace_id'])['permissions']
            if delivery == 'native_final':
                await emit('assistant.final', {'text': 'Le fichier contient 1 ligne.', 'channel': 'final'})
            assert files.runtime.store.get_call(receipt['call_id'])['result'] == frozen
            return {'ok': True, 'text': 'Le fichier contient 1 ligne.'}

    app = create_product_app(config, authenticator=auth, provider_manager=ReviewedProvider())
    # Count both adapter review and any common boundary refresh.
    original_evaluate = app.state.turn_executor.dependencies.broker.methodology_snapshot
    with TestClient(app, base_url='https://testserver') as client:
        credential = token(groups=['analysts', 'operators']) if change == 'revoke' else token()
        principal = auth.authenticate(credential)
        sid = session(client, credential).json()['id']
        response = client.post(f'/api/v1/sessions/{sid}/messages', headers=headers(credential),
            json={'text': question, 'idempotency_key': 'file-boundary'})
        assert response.status_code == 202, response.text
        events = wait_for(client, credential, sid,
            lambda rows: any(row['type'] in ('task.completed', 'task.failed') for row in rows), attempts=500)
        observed['finals'] = [row['payload'] for row in events if row['type'] == 'assistant.final']
        observed['errors'] = [row['payload'] for row in events if row['type'] == 'error']
        observed['terminal'] = next(row['type'] for row in events if row['type'] in ('task.completed', 'task.failed'))
        # Boundary refresh invokes the original review closure directly. The
        # durable internal review events establish its actual invocation count.
        with app.state.product_store.read_db() as db:
            observed['review_calls'] = db.execute(
                "SELECT count(*) FROM events WHERE session_id=? AND type='internal.methodology.review'", (sid,)
            ).fetchone()[0]
            observed['durable'] = dict(db.execute(
                'SELECT status,error_code FROM tasks WHERE session_id=? AND text=?', (sid, question)).fetchone())
    with files.runtime.store._lock:
        measured = files.runtime.store._connection.execute(
            "SELECT count(*) FROM calls WHERE capability='legacy.file_inspect'").fetchone()[0]
    assert measured == 1
    app.state.turn_executor.dependencies.broker.methodology_snapshot = original_evaluate
    return observed
