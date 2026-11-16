"""Personal KM survives deleted conversations without relaxing current authority."""
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from harness.knowledge import KnowledgeError, KnowledgeService
from harness.persistence.security import state_scope
from harness.product.knowledge_routes import mount_knowledge_routes
from harness.product.store import ProductError
from harness.product.verification import ProductVerifications, original_verification_binding

from test_knowledge_authority import proposal, system  # noqa: F401


def delete_origin(store, binding):
    store.task_state(binding['task_id'], 'completed')
    return store.delete_session(binding['session_id'], 'alice')


def verification_service(authority, store):
    return ProductVerifications(authority.config, store, authority, lambda *_: {
        'provider': 'codex', 'account_id': 'personal', 'selection': None,
        'admission_fingerprint': None, 'dispatch_context': None})


def test_deleted_origin_keeps_personal_inbox_and_human_decisions(system):
    authority, store, _, binding = system
    item = proposal(authority, binding)
    delete_origin(store, binding)
    context = authority.context('alice', 'space')
    authority.flush(context)
    inbox = authority.inbox('alice', 'space')
    assert inbox['pending_count'] == 1
    assert [row['id'] for row in inbox['items']] == [item['id']]
    assert inbox['items'][0]['source_session_available'] is False
    assert authority.inbox('bob', 'space')['pending_count'] == 0
    assert len(inbox['notifications']) == 1
    assert inbox['notifications'][0]['workspace_id'] == 'space'
    assert inbox['notifications'][0]['object_id'] == item['id']
    with pytest.raises(ProductError):
        store.session(binding['session_id'], 'alice')
    accepted = authority.service('space').decide(item['id'], decision='accept',
        expected_revision=item['state_revision'], version_id=item['version_id'],
        idempotency_key='accept-after-delete', context=context)
    certified = authority.service('space').certify(item['id'],
        expected_revision=accepted['state_revision'], version_id=accepted['version_id'],
        idempotency_key='certify-after-delete', context=authority.context('steward', 'space'))
    assert certified['requester_id'] == item['requester_id'] == 'alice'
    assert certified['version_id'] == item['version_id']
    assert certified['status'] == 'certified'
    authority.flush(context)
    assert authority.inbox('alice', 'space')['pending_count'] == 0
    with state_scope(service=True), store.read_db() as db:
        assert db.execute("SELECT count(*) FROM frontend_commands WHERE operation='knowledge.inbox.projected'").fetchone()[0] == 1


def test_deleted_origin_projection_recovers_ack_crash_without_duplicates(system, monkeypatch):
    authority, store, _, binding = system
    item = proposal(authority, binding)
    delete_origin(store, binding)
    acknowledge = KnowledgeService.acknowledge_outbox

    def interrupted(self, event_id, *, context=None):
        with state_scope(service=True), store.read_db() as db:
            if db.execute("SELECT 1 FROM frontend_commands WHERE operation='knowledge.inbox.projected'").fetchone():
                raise ConnectionError('interrupted after personal projection')
        return acknowledge(self, event_id, context=context)

    monkeypatch.setattr(KnowledgeService, 'acknowledge_outbox', interrupted)
    with pytest.raises(ConnectionError):
        authority.flush(authority.context('alice', 'space'))
    monkeypatch.setattr(KnowledgeService, 'acknowledge_outbox', acknowledge)
    authority.flush(authority.context('alice', 'space'))
    first = authority.inbox('alice', 'space')
    second = authority.inbox('alice', 'space')
    assert first['notifications'] == second['notifications']
    assert first['pending_count'] == second['pending_count'] == 1
    with state_scope(service=True), store.read_db() as db:
        receipts = list(db.execute("SELECT response FROM frontend_commands WHERE operation='knowledge.inbox.projected'"))
        assert len(receipts) == 1
        assert json.loads(receipts[0]['response'])['object_id'] == item['id']
        assert db.execute("SELECT count(*) FROM events WHERE type='knowledge.changed'").fetchone()[0] == 0


def test_reconciliation_restores_old_acknowledged_proposal_and_uses_current_acl(system):
    authority, store, data, binding = system
    item = proposal(authority, binding)
    context = authority.context('alice', 'space')
    with state_scope(service=True), data._connect() as db:
        db.execute("UPDATE knowledge_outbox SET delivered_at='2026-01-01T00:00:00+00:00'")
    delete_origin(store, binding)
    assert authority.inbox('alice', 'space')['pending_count'] == 1
    store.set_member('space', 'alice', 'other-owner', 'owner', sources=['business'])
    with store.read_db() as db:
        revision = db.execute("SELECT revision FROM collab_memberships WHERE workspace_id='space' AND user_id='alice'").fetchone()[0]
    store.set_member('space', 'alice', 'alice', 'owner', sources=[], expected_revision=revision)
    assert authority.inbox('alice', 'space') == {
        'workspace_id': 'space', 'pending_count': 0, 'items': [], 'notifications': []}
    with pytest.raises(KnowledgeError) as denied:
        authority.service('space').get(item['id'], context=authority.context('alice', 'space'))
    assert denied.value.code == 'knowledge_not_found'
    with pytest.raises(ProductError) as expired:
        authority.inbox(SimpleNamespace(user_id='alice', expires_at=store.clock()-1), 'space')
    assert expired.value.code == 'identity_expired'
    # A stale context is revalidated and cannot restore the withdrawn grant.
    assert authority.service('space').list(view='proposals', context=context)['total'] == 0


def test_deleted_review_replay_is_typed_and_new_key_relaunches_from_item(system):
    authority, store, _, binding = system
    item = proposal(authority, binding)
    delete_origin(store, binding)
    service = verification_service(authority, store)
    user = SimpleNamespace(user_id='alice')
    command = {'version_id': item['version_id'], 'expected_revision': item['state_revision'],
        'idempotency_key': 'review'}
    first = service.create('space', item['id'], user, command)
    store.task_state(first['task']['id'], 'completed')
    store.delete_session(first['session_id'], 'alice')
    context = authority.context(user, 'space')
    current = authority.service('space').get(item['id'], context=context)
    decorated = authority.decorate(current, context)
    assert decorated['verification']['status'] == 'unavailable'
    assert decorated['verification']['available'] is False
    assert decorated['verification']['relaunch_required'] is True
    assert decorated['capabilities']['can_verify'] is True
    with pytest.raises(ProductError) as unavailable:
        service.create('space', item['id'], user, command)
    assert unavailable.value.code == 'knowledge_verification_unavailable'
    second = service.create('space', item['id'], user, dict(command, idempotency_key='relaunch'))
    assert second['session_id'] != first['session_id']
    assert second['session']['user_id'] == 'alice'
    assert second['task']['user_id'] == 'alice'
    with state_scope(service=True), store.read_db() as db:
        assert db.execute('SELECT status FROM sessions WHERE id=?', (first['session_id'],)).fetchone()[0] == 'deleted'
        assert db.execute('SELECT status FROM sessions WHERE id=?', (binding['session_id'],)).fetchone()[0] == 'deleted'
    current = authority.service('space').get(item['id'], context=authority.context(user, 'space'))
    assert current['requester_id'] == 'alice' and current['version_id'] == item['version_id']


def test_original_binding_metadata_survives_delete_and_is_owner_workspace_bounded(system):
    authority, store, _, binding = system
    item = proposal(authority, binding)
    delete_origin(store, binding)
    assert original_verification_binding(store, 'alice', 'space', item) == {
        'provider': 'codex', 'account_id': 'personal'}
    assert original_verification_binding(store, 'bob', 'space', item) is None
    assert original_verification_binding(store, 'alice', 'other-space', item) is None
    with pytest.raises(ProductError):
        store.task(item['task_id'], 'alice')


def test_personal_inbox_route_precedes_item_route_and_needs_no_conversation(system):
    authority, store, _, binding = system
    item = proposal(authority, binding)
    delete_origin(store, binding)
    app = FastAPI()
    mount_knowledge_routes(app, authority, lambda: SimpleNamespace(user_id='alice'), lambda *_: {})
    with TestClient(app) as client:
        response = client.get('/api/v1/workspaces/space/knowledge/inbox')
        assert response.status_code == 200
        assert response.json()['pending_count'] == 1
        detail = client.get('/api/v1/workspaces/space/knowledge/' + item['id'])
        assert detail.status_code == 200 and detail.json()['item']['source_session_available'] is False
