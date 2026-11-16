"""Adversarial historical review uses private fixtures and no model/source call."""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from harness.knowledge import KnowledgeError, KnowledgeService, knowledge_scope
from harness.persistence.security import state_scope
from harness.product.industrial_permissions import PERMISSIONS
from harness.product.store import ProductError
from harness.product.verification import ProductVerifications

from test_historical_reassessment import historical
from test_knowledge_authority import system  # noqa: F401


def command(item):
    return {'version_id': item['version_id'], 'expected_revision': item['state_revision'],
            'idempotency_key': 'adversarial-reassessment'}


def test_historical_permission_revoked_during_admission_cannot_create_a_task(system):
    authority, store, data, _, item = historical(system)
    with store.db() as db:
        before_sessions = db.execute('SELECT count(*) FROM sessions').fetchone()[0]
    def admit(*_):
        with state_scope(service=True), store.db() as db:
            db.execute("UPDATE authz_profiles SET permissions=?,revision=revision+1 WHERE id='review-fixture'",
                       (json.dumps(sorted(set(PERMISSIONS) - {'knowledge.review'})),))
            db.execute('UPDATE authz_meta SET revision=revision+1 WHERE id=1')
        return {'provider': 'codex', 'account_id': 'personal', 'selection': None,
                'admission_fingerprint': None, 'dispatch_context': None}
    service = ProductVerifications(authority.config, store, authority, admit)
    with pytest.raises(ProductError) as denied:
        service.create('space', item['id'], SimpleNamespace(user_id='alice'), command(item))
    assert denied.value.code == 'authorization_changed'
    with store.db() as db:
        assert db.execute('SELECT count(*) FROM sessions').fetchone()[0] == before_sessions
        assert db.execute('SELECT count(*) FROM knowledge_verifications').fetchone()[0] == 0
    with knowledge_scope(authority.context('alice', 'space')), data._connect() as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 1


def test_historical_model_candidate_cannot_widen_the_trusted_original_sources(system):
    authority, store, data, ordinary_binding, item = historical(system)
    service = ProductVerifications(authority.config, store, authority, lambda *_: {
        'provider': 'codex', 'account_id': 'personal', 'selection': None,
        'admission_fingerprint': None, 'dispatch_context': None})
    opened = service.create('space', item['id'], SimpleNamespace(user_id='alice'), command(item))
    model = authority.context('alice', 'space', opened['session_id'], opened['task']['id'], 'model')
    # Even a trusted context granted another source cannot widen this parent's
    # scope. The local service has no resolver and therefore reads no source.
    wider = replace(model, sources=model.sources | {'additional-source'})
    domain = KnowledgeService(data._connect)
    with pytest.raises(KnowledgeError) as denied:
        domain.propose(kind='annotation', content='Attempted scope growth', category='warning',
            scope={'resource': 'data://additional-source/main/private'}, provenance={'evidence': 'fixture'},
            idempotency_key='do-not-widen', context=wider)
    assert denied.value.code == 'knowledge_source_denied'
    wrong_task = store.binding(opened['session']['binding_id']) | {'task_id': ordinary_binding['task_id']}
    with pytest.raises(ProductError) as mismatched:
        authority.intercept(wrong_task, 'data.annotate', {'resource': 'data://business/main/orders',
            'kind': 'warning', 'text': 'Forged task parent', 'provenance': {'evidence': 'fixture'}}, 'wrong-task')
    assert mismatched.value.code == 'knowledge_task_denied'
    with knowledge_scope(authority.context('alice', 'space')), data._connect() as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 1
    unchanged = authority.service('space').get(item['id'], context=authority.context('alice', 'space'))
    assert unchanged['version_id'] == item['version_id'] and unchanged['requester_id'] == item['requester_id']
    assert not any(unchanged['capabilities'][key] for key in ('can_accept', 'can_certify', 'can_exploit'))
