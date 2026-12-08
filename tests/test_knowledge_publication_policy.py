"""Publication audiences are explicit, atomic and independent of personal acceptance."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from threading import Barrier
from uuid import uuid4

import pytest

from harness.data import DataService
from harness.knowledge import KnowledgeError, install_schema
from harness.knowledge.service import digest
from harness.persistence import PersistenceSettings, migration_context, register_tree, target_for
from test_knowledge_governance import actor, accept, proposed, STEWARD


@pytest.fixture(params=['sqlite', 'postgres'])
def empty_knowledge(tmp_path, request):
    settings = None
    if request.param == 'postgres':
        if not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'):
            pytest.skip('Explicit disposable state PostgreSQL required')
        settings = PersistenceSettings(mode='postgres', dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
            migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
            application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'],
            namespace='diffusion-' + uuid4().hex)
        register_tree(tmp_path, settings)
    with migration_context():
        data = DataService(tmp_path / 'data')
    with migration_context(), data._connect() as db:
        install_schema(db)
    service = data.knowledge
    service.resource_resolver = None
    yield service
    if settings:
        import psycopg2
        from psycopg2 import sql
        schema = target_for(data.path).schema
        with psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN']) as db:
            with db.cursor() as cursor:
                cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))


def steward():
    return actor('steward', STEWARD)


def certify(service, item, *, key='certify', **arguments):
    return service.certify(item['id'], version_id=item['version_id'],
        expected_revision=item['state_revision'], idempotency_key=key, context=steward(), **arguments)


def snapshot(service):
    with service._db(steward()) as db:
        return {table: sorted(json.dumps(dict(row), sort_keys=True) for row in db.execute('SELECT * FROM '+table))
            for table in ('knowledge_objects', 'knowledge_version_states', 'knowledge_policies',
                          'knowledge_events', 'knowledge_outbox', 'knowledge_receipts')}


def test_fresh_install_keeps_proposals_private_and_requires_audience(empty_knowledge):
    service = empty_knowledge
    assert service.workspace_policy(context=steward()) == {
        'revision': 0, 'policy': {'consult': [], 'exploit': []}}
    item = proposed(service)
    assert service.list(context=actor('bob'))['total'] == 0
    item = accept(service, item)
    assert service.get(item['id'], purpose='exploit', context=actor())['status'] == 'personal'
    before = snapshot(service)
    with pytest.raises(KnowledgeError) as caught:
        certify(service, item)
    assert caught.value.code == 'knowledge_audience_required' and caught.value.status == 409
    assert snapshot(service) == before
    assert service.get(item['id'], context=actor())['certification_status'] == 'pending'
    assert service.list(context=actor('bob'))['total'] == 0


def test_atomic_read_only_certification_and_exact_policy_replay(empty_knowledge):
    service = empty_knowledge
    item = accept(service, proposed(service))
    policy = {'consult': ['bob', 'viewer'], 'exploit': []}
    result = certify(service, item, policy=policy)
    assert result['state_revision'] == item['state_revision'] + 1
    assert result['policy_revision'] == item['policy_revision'] + 1
    assert result['status'] == 'certified'
    assert service.get(item['id'], context=actor('bob'))['status'] == 'certified'
    viewer = actor('viewer', permissions={'knowledge.consult'})
    assert service.get(item['id'], context=viewer)['capabilities']['can_exploit'] is False
    with pytest.raises(KnowledgeError):
        service.get(item['id'], purpose='exploit', context=actor('bob'))
    before = snapshot(service)
    replay = certify(service, item, policy=policy)
    assert replay['replayed'] and replay['version_id'] == result['version_id']
    assert snapshot(service) == before
    with pytest.raises(KnowledgeError) as changed:
        certify(service, item, policy={'consult': ['*'], 'exploit': ['*']})
    assert changed.value.code == 'idempotency_conflict'
    with service._db(steward()) as db:
        events = [dict(row) for row in db.execute('SELECT * FROM knowledge_events WHERE state_revision=?',
                                                 (result['state_revision'],))]
    assert {event['operation'] for event in events} == {'policy_changed', 'certified'}
    assert all(json.loads(event['payload_json'])['policy_revision'] == result['policy_revision'] for event in events)


def test_certification_never_borrows_policy_permission(empty_knowledge):
    service = empty_knowledge
    service.set_workspace_policy(policy={'consult': ['*'], 'exploit': []}, expected_revision=0,
        idempotency_key='initial', context=steward())
    item = accept(service, proposed(service))
    certifier = replace(steward(), permissions=STEWARD - {'knowledge.policy.manage'})
    with pytest.raises(KnowledgeError) as caught:
        service.certify(item['id'], expected_revision=item['state_revision'], version_id=item['version_id'],
            idempotency_key='policy-denied', context=certifier, policy={'consult': ['*'], 'exploit': []})
    assert caught.value.code == 'knowledge_permission_denied'
    result = service.certify(item['id'], expected_revision=item['state_revision'], version_id=item['version_id'],
        idempotency_key='certify-existing-policy', context=certifier)
    assert result['status'] == 'certified' and result['policy_revision'] == item['policy_revision']
    with pytest.raises(KnowledgeError) as model:
        service.certify(item['id'], expected_revision=item['state_revision'], version_id=item['version_id'],
            idempotency_key='model-certify', context=replace(steward(), caller='model'))
    assert model.value.code == 'knowledge_permission_denied'


def test_changing_workspace_defaults_does_not_publish_existing_objects(empty_knowledge):
    service = empty_knowledge
    item = accept(service, proposed(service))
    service.set_workspace_policy(policy={'consult': ['*'], 'exploit': ['*']}, expected_revision=0,
        idempotency_key='later-default', context=steward())
    with pytest.raises(KnowledgeError) as caught:
        certify(service, item)
    assert caught.value.code == 'knowledge_audience_required'
    assert service.get(item['id'], context=actor())['policy'] == {'consult': [], 'exploit': []}
    assert service.list(context=actor('bob'))['total'] == 0


def test_old_certification_receipt_shape_is_retained(empty_knowledge):
    service = empty_knowledge
    service.set_workspace_policy(policy={'consult': ['*'], 'exploit': ['*']}, expected_revision=0,
        idempotency_key='initial', context=steward())
    item = accept(service, proposed(service))
    certify(service, item)
    with service._db(steward()) as db:
        row = db.execute("SELECT fingerprint FROM knowledge_receipts WHERE idempotency_key='certify'").fetchone()
    assert row['fingerprint'] == digest({'operation': 'certify', 'payload': [
        item['id'], 'certify', item['state_revision'], item['version_id'], '']})
    assert certify(service, item)['replayed'] is True


@pytest.mark.parametrize('decision', ['reject', 'withdraw'])
def test_policy_cannot_hide_inside_reject_or_withdraw(empty_knowledge, decision):
    service = empty_knowledge
    item = accept(service, proposed(service))
    before = snapshot(service)
    with pytest.raises(KnowledgeError) as caught:
        certify(service, item, decision=decision, reason='Human decision.', policy={'consult': ['*'], 'exploit': []})
    assert caught.value.code == 'knowledge_invalid_policy'
    assert snapshot(service) == before


def test_failure_after_policy_insert_rolls_back_publication_and_receipts(empty_knowledge, monkeypatch):
    service = empty_knowledge
    item = accept(service, proposed(service))
    before = snapshot(service)
    original = service._event
    def fail_publication(db, ctx, row, operation, version_id, **kwargs):
        if operation == 'certified':
            raise RuntimeError('Injected publication failure')
        return original(db, ctx, row, operation, version_id, **kwargs)
    monkeypatch.setattr(service, '_event', fail_publication)
    with pytest.raises(RuntimeError, match='Injected publication'):
        certify(service, item, policy={'consult': ['*'], 'exploit': ['*']})
    assert snapshot(service) == before
    monkeypatch.setattr(service, '_event', original)
    assert certify(service, item, policy={'consult': ['*'], 'exploit': ['*']})['status'] == 'certified'


def test_concurrent_certifications_do_not_overwrite_each_other(empty_knowledge):
    service = empty_knowledge
    item = accept(service, proposed(service))
    barrier = Barrier(2)
    def publish(name):
        barrier.wait(timeout=5)
        try:
            return certify(service, item, key=name, policy={'consult': [name], 'exploit': []})
        except KnowledgeError as error:
            return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish, ('bob', 'charlie')))
    successes = [result for result in results if isinstance(result, dict)]
    assert len(successes) == 1 and 'knowledge_revision_conflict' in results
    current = service.get(item['id'], context=steward())
    assert current['policy'] == successes[0]['policy']
    assert current['state_revision'] == item['state_revision'] + 1


def test_revoked_authority_rolls_back_policy_and_certification(empty_knowledge):
    service = empty_knowledge
    item = accept(service, proposed(service))
    before = snapshot(service)
    checks = []
    def revalidate(context):
        checks.append(True)
        return replace(context, authz_revision=1) if len(checks) > 1 else context
    service.revalidate = revalidate
    with pytest.raises(KnowledgeError) as caught:
        certify(service, item, policy={'consult': ['*'], 'exploit': ['*']})
    assert caught.value.code == 'knowledge_authority_changed'
    service.revalidate = None
    assert snapshot(service) == before


def test_certification_preserves_tenant_workspace_and_source_boundaries(empty_knowledge):
    service = empty_knowledge
    item = accept(service, proposed(service))
    certify(service, item, policy={'consult': ['*'], 'exploit': ['*']})
    for context in (actor('bob', tenant_id='other'), actor('bob', workspace_id='other'),
                    actor('bob', sources=set())):
        assert service.list(context=context)['total'] == 0
        with pytest.raises(KnowledgeError) as caught:
            service.get(item['id'], context=context)
        assert caught.value.code == 'knowledge_not_found'


def test_policy_capability_matches_the_version_that_can_be_modified(empty_knowledge):
    service = empty_knowledge
    owner = actor(permissions=actor().permissions | {'knowledge.policy.manage'})
    item = proposed(service)
    assert not service.get(item['id'], context=owner)['capabilities']['can_edit_policy']
    item = accept(service, item)
    assert service.get(item['id'], context=owner)['capabilities']['can_edit_policy']
    revised = service.revise(item['id'], content='A new proposed conclusion.',
        expected_revision=item['state_revision'], version_id=item['version_id'],
        idempotency_key='revision', context=actor(caller='model'))
    assert not service.get(item['id'], context=owner)['capabilities']['can_edit_policy']
    assert service.get(item['id'], version_id=item['version_id'], context=owner)['capabilities']['can_edit_policy']
    assert revised['status'] == 'proposed'
