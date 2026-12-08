"""Real local product/catalogue contracts for privacy and outbox reconciliation."""
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from itertools import count
import json
import sqlite3
import os
from uuid import uuid4

import pytest

from harness.data import DataService, Source
from harness.knowledge import KnowledgeService, install_schema, knowledge_scope
from harness.persistence import PersistenceSettings, migration_context, register_tree, target_for
from harness.product.admin_service import AdminService
from harness.product.config import ProductConfig, Workspace
from harness.product.knowledge_authority import ProductKnowledge
from harness.product.store import ProductError, ProductStore


@pytest.fixture(params=['sqlite', 'postgres'])
def system(tmp_path, request, monkeypatch):
    # Synthetic observations are ordered by the fixture, independently of host
    # clock corrections. Production still rejects observations going backwards.
    observation_start = datetime.now(timezone.utc)
    observations = count()
    monkeypatch.setattr('harness.connectors.sql.utc_now', lambda:
        (observation_start + timedelta(microseconds=next(observations))).isoformat())
    settings = None
    if request.param == 'postgres':
        if not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'):
            pytest.skip('Explicit disposable state PostgreSQL required')
        settings = PersistenceSettings(mode='postgres', dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
            migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
            application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'],
            namespace='product-knowledge-08-' + uuid4().hex)
        register_tree(tmp_path, settings)
    source = tmp_path / 'source.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE orders(id INTEGER)')
    with migration_context():
        data = DataService(tmp_path / 'data', [Source('business', 'sqlite', str(source))])
    data.refresh('business')
    with migration_context(), data._connect() as db:
        install_schema(db)
    with migration_context():
        store = ProductStore(tmp_path / 'product', persistence=settings)
    store.ensure_workspace('space', 'company', 'alice', sources=['business'])
    for user, role in (('bob', 'analyst'), ('steward', 'curator'), ('viewer', 'viewer')):
        store.set_member('space', 'alice', user, role, sources=['business'])
    workspace = Workspace('space', managed=True, sources=('business',))
    config = ProductConfig(state=tmp_path / 'product', tenant_id='company', workspaces=(workspace,),
        persistence=settings, auth_state_key_env='HARNESS_TEST_UNUSED_KEY' if settings else None)
    admin = AdminService(store, config, SimpleNamespace(is_operator=lambda user: False))
    bridge = SimpleNamespace(runtime=lambda workspace: SimpleNamespace(data_service=data))
    authority = ProductKnowledge(config, store, bridge, admin,
        lambda user, workspace_id: store.effective_workspace(workspace, user))
    steward = authority.context('steward', 'space')
    authority.service('space').set_workspace_policy(policy={'consult': ['*'], 'exploit': ['*']},
        expected_revision=0, idempotency_key='initial-policy', context=steward)
    session = store.create_session('alice', workspace, 'codex', 'personal', 'Orders')
    task, _ = store.create_task(session, 'Inspect orders', 'first', per_user=2, total=10)
    binding = store.binding(session['binding_id']) | {'task_id': task['id']}
    yield authority, store, data, binding
    store.close()
    if settings:
        import psycopg2
        from psycopg2 import sql
        schemas = {target_for(path).schema for path in (data.path, store.path)}
        with psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN']) as db:
            with db.cursor() as cursor:
                for schema in schemas:
                    cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))


def proposal(authority, binding):
    context = authority.context('alice', 'space', binding['session_id'], binding['task_id'], 'model')
    with knowledge_scope(context):
        return authority.service('space').propose(kind='annotation', content='PRIVATE EFFECTIVE DATE RULE',
            scope={'resource': 'data://business/main/orders'}, category='rule', provenance='observed contract',
            idempotency_key='proposal', context=context)


def accepted(authority, item):
    return authority.service('space').decide(item['id'], decision='accept', expected_revision=item['state_revision'],
        version_id=item['version_id'], idempotency_key='accept', context=authority.context('alice', 'space'))


def test_private_dependencies_prevent_share_then_follow_certification_and_acl(system):
    authority, store, _, binding = system
    item = accepted(authority, proposal(authority, binding))
    context = authority.context('alice', 'space', binding['session_id'], binding['task_id'], 'model')
    used = authority.service('space').get(item['id'], purpose='exploit', context=context)
    authority.record_dependencies(binding, used)
    with pytest.raises(ProductError) as private:
        authority.authorize_share(binding['session_id'], 'alice', 'bob')
    assert private.value.code == 'conversation_knowledge_share_denied'
    item = authority.service('space').certify(item['id'], expected_revision=item['state_revision'],
        idempotency_key='certify', context=authority.context('steward', 'space'))
    assert authority.authorize_share(binding['session_id'], 'alice', 'bob')['authorized']
    store.share_session(binding['session_id'], 'alice', 'bob', 'reader')
    assert authority.context('alice', 'space', binding['session_id']).shared is True
    assert authority.authorize_conversation(binding['session_id'], 'bob')['authorized']
    authority.service('space').change_policy(item['id'], policy={'consult': ['alice'], 'exploit': ['alice']},
        expected_revision=item['state_revision'], idempotency_key='restrict', context=authority.context('steward', 'space'))
    with pytest.raises(ProductError) as revoked:
        authority.authorize_conversation(binding['session_id'], 'bob')
    assert revoked.value.code in ('conversation_knowledge_denied', 'not_found')
    assert authority.authorize_conversation(binding['session_id'], 'alice')['authorized']


def test_proposal_does_not_taint_shared_conversation_and_notification_is_private(system):
    authority, store, _, binding = system
    store.share_session(binding['session_id'], 'alice', 'bob', 'reader')
    item = proposal(authority, binding)
    assert authority.record_dependencies(binding, item)['recorded'] == 0
    context = authority.context('alice', 'space')
    first = authority.flush(context)
    second = authority.flush(context)
    assert first['projected'] == 1 and second['projected'] == 0
    assert authority.authorize_conversation(binding['session_id'], 'bob')['authorized']
    with store.read_db() as db:
        notifications = list(db.execute("SELECT e.*,a.actor_id FROM events e JOIN product_event_audiences a ON a.sequence=e.sequence WHERE e.type='knowledge.changed'"))
        assert len(notifications) == 1 and notifications[0]['actor_id'] == 'alice'
        assert 'PRIVATE EFFECTIVE DATE RULE' not in notifications[0]['payload']
        assert db.execute('SELECT count(*) FROM knowledge_dependencies').fetchone()[0] == 0


@pytest.mark.parametrize('permission,purpose', [('conversation.read', 'history'), ('conversation.execute', 'exploit')])
def test_conversation_without_knowledge_still_checks_current_iam_and_identity(system, permission, purpose):
    authority, store, _, binding = system
    clock = [store.clock()]
    store.clock = lambda: clock[0]
    store.admin = authority.admin
    store.share_session(binding['session_id'], 'alice', 'bob', 'contributor')
    principal = SimpleNamespace(user_id='bob', expires_at=store.clock() + 60)
    assert authority.authorize_conversation(binding['session_id'], principal, purpose=purpose) == {
        'authorized': True, 'dependency_count': 0}
    clock[0] = principal.expires_at
    with pytest.raises(ProductError) as expired:
        authority.authorize_conversation(binding['session_id'], principal, purpose=purpose)
    assert expired.value.code == 'identity_expired'
    clock[0] -= 60
    admin = authority.admin
    owner = SimpleNamespace(user_id='alice')
    permissions = sorted(admin.effective('bob', 'space')['permissions'] - {permission})
    admin.mutate(owner, 'profile', 'revoked-conversation', {
        'label': 'Restricted conversation', 'permissions': permissions,
        'expected_revision': admin.state(owner)['revision'], 'idempotency_key': 'restricted-profile'})
    admin.mutate(owner, 'assignment', 'bob', {'workspace_id': 'space',
        'profile_ids': ['revoked-conversation'], 'sources': ['business'], 'connections': [], 'active': True,
        'expected_revision': admin.state(owner)['revision'], 'idempotency_key': 'restrict-bob'})
    with pytest.raises(ProductError) as denied:
        authority.authorize_conversation(binding['session_id'], principal, purpose=purpose)
    # PostgreSQL RLS also hides the row after read revocation, preserving its
    # anti-enumeration 404 before the explicit permission check can run.
    assert denied.value.code in ('conversation_read_denied', 'conversation_execute_denied', 'permission_denied', 'not_found')


def test_outbox_ack_crash_reuses_committed_product_receipt(system, monkeypatch):
    authority, store, _, binding = system
    proposal(authority, binding)
    context = authority.context('alice', 'space')
    original = KnowledgeService.acknowledge_outbox
    def interrupted(self, event_id, *, context=None):
        # The initial template event has no notification; interrupt after the
        # proposal event was committed to the product authority.
        with store.read_db() as db:
            if db.execute("SELECT 1 FROM events WHERE type='knowledge.changed'").fetchone():
                raise ConnectionError('ack interrupted')
        return original(self, event_id, context=context)
    monkeypatch.setattr(KnowledgeService, 'acknowledge_outbox', interrupted)
    with pytest.raises(ConnectionError):
        authority.flush(context)
    monkeypatch.setattr(KnowledgeService, 'acknowledge_outbox', original)
    authority.flush(context)
    with store.read_db() as db:
        assert db.execute("SELECT count(*) FROM events WHERE type='knowledge.changed'").fetchone()[0] == 1


def test_context_uses_current_source_grants_and_never_accepts_steward_as_requester(system):
    authority, store, _, binding = system
    item = proposal(authority, binding)
    with pytest.raises(Exception) as denied:
        authority.service('space').decide(item['id'], decision='accept', expected_revision=item['state_revision'],
            idempotency_key='steward-accept', context=authority.context('steward', 'space'))
    assert denied.value.code == 'knowledge_not_found'
    with store.read_db() as db:
        revision = db.execute("SELECT revision FROM collab_memberships WHERE workspace_id='space' AND user_id='alice'").fetchone()[0]
    # Keep another owner before withdrawing the original owner's source grant.
    store.set_member('space', 'alice', 'other-owner', 'owner', sources=['business'])
    store.set_member('space', 'alice', 'alice', 'owner', sources=[], expected_revision=revision)
    assert authority.context('alice', 'space').sources == frozenset()
    assert authority.service('space').list(context=authority.context('alice', 'space'))['total'] == 0


def test_review_right_cannot_lend_private_history_or_contribution_rights(system):
    authority, store, _, binding = system
    with store.db() as db:
        db.execute("UPDATE authz_assignments SET profile_ids='[\"viewer\",\"steward\"]' WHERE workspace_id='space' AND user_id='steward'")
    item = accepted(authority, proposal(authority, binding))
    assert authority.service('space').list(view='review', context=authority.context('steward', 'space'))['total'] == 1
    # Record an actual use first; a private proposal by itself is not a dependency.
    context = authority.context('alice', 'space', binding['session_id'], binding['task_id'], 'model')
    authority.record_dependencies(binding, authority.service('space').get(item['id'], purpose='exploit', context=context))
    with pytest.raises(ProductError):
        authority.authorize_share(binding['session_id'], 'alice', 'steward')
    authority.service('space').certify(item['id'], expected_revision=item['state_revision'],
        idempotency_key='certify', context=authority.context('steward', 'space'))
    assert authority.authorize_share(binding['session_id'], 'alice', 'steward', role='reader')['authorized']
    with pytest.raises(ProductError):
        authority.authorize_share(binding['session_id'], 'alice', 'steward', role='contributor')


def test_shared_model_read_checks_every_current_recipient_before_enrichment(system):
    authority, store, _, binding = system
    store.share_session(binding['session_id'], 'alice', 'bob', 'reader')
    item = accepted(authority, proposal(authority, binding))
    item = authority.service('space').change_policy(item['id'], policy={'consult': ['alice'], 'exploit': ['alice']},
        expected_revision=item['state_revision'], idempotency_key='restricted', context=authority.context('steward', 'space'))
    authority.service('space').certify(item['id'], expected_revision=item['state_revision'],
        idempotency_key='certify', context=authority.context('steward', 'space'))
    context = authority.context('alice', 'space', binding['session_id'], binding['task_id'], 'model')
    with pytest.raises(Exception) as denied:
        authority.service('space').get(item['id'], purpose='exploit', context=context)
    assert denied.value.code == 'knowledge_not_found'
    assert authority.service('space').list(purpose='exploit', context=context)['total'] == 0


def test_raw_product_sql_hides_known_history_after_canonical_acl_revocation(system):
    from harness.persistence.security import state_scope
    authority, store, _, binding = system
    if not store.is_postgres:
        pytest.skip('Raw RLS is PostgreSQL; SQLite BFF privacy is covered separately')
    item = accepted(authority, proposal(authority, binding))
    context = authority.context('alice', 'space', binding['session_id'], binding['task_id'], 'model')
    authority.record_dependencies(binding, authority.service('space').get(item['id'], purpose='exploit', context=context))
    store.event(binding['session_id'], 'assistant.message', {'text': item['content']}, binding['task_id'])
    item = authority.service('space').certify(item['id'], expected_revision=item['state_revision'],
        idempotency_key='certify', context=authority.context('steward', 'space'))
    store.share_session(binding['session_id'], 'alice', 'bob', 'reader')
    with state_scope(actor_id='bob', workspace_id='space'), store.read_db() as db:
        assert db.execute('SELECT count(*) FROM events WHERE session_id=?', (binding['session_id'],)).fetchone()[0] > 0
    authority.service('space').change_policy(item['id'], policy={'consult': ['alice'], 'exploit': ['alice']},
        expected_revision=item['state_revision'], idempotency_key='restrict-raw', context=authority.context('steward', 'space'))
    with state_scope(actor_id='bob', workspace_id='space'), store.read_db() as db:
        for table, column in (('sessions', 'id'), ('events', 'session_id'), ('tasks', 'session_id'),
                              ('bindings', 'session_id'), ('knowledge_dependencies', 'session_id')):
            assert db.execute(f'SELECT count(*) FROM {table} WHERE {column}=?', (binding['session_id'],)).fetchone()[0] == 0


def test_removing_consultation_blocks_own_history_despite_retained_proposal_right(system):
    from harness.persistence.security import state_scope
    authority, store, _, binding = system
    item = accepted(authority, proposal(authority, binding))
    context = authority.context('alice', 'space', binding['session_id'], binding['task_id'], 'model')
    authority.record_dependencies(binding, authority.service('space').get(item['id'], purpose='exploit', context=context))
    with store.db() as db:
        permissions = sorted(authority.admin.effective('alice', 'space')['permissions'] - {'knowledge.consult'})
        db.execute('INSERT INTO authz_profiles VALUES(?,?,?,?,?)', ('no-consult', 'No consultation', json.dumps(permissions), 0, 1))
        db.execute("UPDATE authz_assignments SET profile_ids='[\"no-consult\"]' WHERE workspace_id='space' AND user_id='alice'")
    with pytest.raises(Exception):
        authority.authorize_conversation(binding['session_id'], 'alice')
    if store.is_postgres:
        with state_scope(actor_id='alice', workspace_id='space'), store.read_db() as db:
            assert db.execute('SELECT count(*) FROM events WHERE session_id=?', (binding['session_id'],)).fetchone()[0] == 0


def test_old_personal_dependency_remains_readable_but_cannot_enter_a_new_model_turn(system):
    authority, _, _, binding = system
    item = accepted(authority, proposal(authority, binding))
    model = authority.context('alice', 'space', binding['session_id'], binding['task_id'], 'model')
    authority.record_dependencies(binding, authority.service('space').get(item['id'], purpose='exploit', context=model))
    assert authority.authorize_conversation(binding['session_id'], 'alice', purpose='exploit')['authorized']
    revised = authority.service('space').revise(item['id'], content='A superseding effective date rule.',
        expected_revision=item['state_revision'], version_id=item['version_id'],
        idempotency_key='superseding-rule', context=model)
    authority.service('space').decide(item['id'], decision='accept', expected_revision=revised['state_revision'],
        version_id=revised['version_id'], idempotency_key='accept-superseding-rule',
        context=authority.context('alice', 'space'))
    assert authority.authorize_conversation(binding['session_id'], 'alice')['authorized']
    with pytest.raises(ProductError) as stale:
        authority.authorize_conversation(binding['session_id'], 'alice', purpose='exploit')
    assert stale.value.code == 'conversation_knowledge_denied'


@pytest.mark.parametrize('certified', [False, True])
def test_exploitation_revocation_blocks_activity_without_removing_history(system, certified):
    from harness.persistence.security import state_scope
    authority, store, _, binding = system
    item = accepted(authority, proposal(authority, binding))
    actor = 'alice'
    if certified:
        item = authority.service('space').certify(item['id'], expected_revision=item['state_revision'],
            version_id=item['version_id'], idempotency_key='certify-before-use',
            context=authority.context('steward', 'space'))
        actor = 'bob'
        session = store.create_session(actor, authority.admin.workspace('space'), 'codex', 'personal', 'Certified rule')
        task, _ = store.create_task(session, 'Use certified rule', 'certified-task', per_user=2, total=10)
        binding = store.binding(session['binding_id']) | {'task_id': task['id']}
    model = authority.context(actor, 'space', binding['session_id'], binding['task_id'], 'model')
    authority.record_dependencies(binding, authority.service('space').get(item['id'], purpose='exploit', context=model))
    assert authority.authorize_conversation(binding['session_id'], actor, purpose='exploit')['authorized']
    permission = 'knowledge.exploit.certified' if certified else 'knowledge.exploit.personal'
    permissions = sorted(authority.admin.effective(actor, 'space')['permissions'] - {permission})
    with state_scope(service=True), store.db() as db:
        db.execute('INSERT INTO authz_profiles VALUES(?,?,?,?,?)', ('consult-only', 'Consult only', json.dumps(permissions), 0, 1))
        db.execute('UPDATE authz_assignments SET profile_ids=? WHERE workspace_id=? AND user_id=?',
                   ('["consult-only"]', 'space', actor))
    assert authority.authorize_conversation(binding['session_id'], actor)['authorized']
    with pytest.raises(ProductError) as denied:
        authority.authorize_conversation(binding['session_id'], actor, purpose='exploit')
    assert denied.value.code == 'conversation_knowledge_denied'


def test_revision_from_another_conversation_notifies_and_lists_its_current_origin(system):
    authority, store, _, binding = system
    item = accepted(authority, proposal(authority, binding))
    session = store.create_session('alice', authority.admin.workspace('space'), 'codex', 'personal', 'Correction')
    task, _ = store.create_task(session, 'Correct the rule', 'correction-task', per_user=2, total=10)
    current = authority.context('alice', 'space', session['id'], task['id'], 'model')
    revised = authority.service('space').revise(item['id'], content='The corrected rule.',
        expected_revision=item['state_revision'], version_id=item['version_id'],
        idempotency_key='new-conversation-rule', context=current)
    assert revised['session_id'] == session['id'] and revised['task_id'] == task['id']
    assert revised['original_origin']['session_id'] == binding['session_id']
    page = authority.service('space').list(view='proposals', session_id=session['id'], context=current)
    assert [row['version_id'] for row in page['items']] == [revised['version_id']]
    authority.flush(authority.context('alice', 'space'))
    with store.read_db() as db:
        notifications = [dict(row) for row in db.execute("SELECT session_id,payload FROM events WHERE type='knowledge.changed'")]
    notification = next(row for row in notifications if json.loads(row['payload'])['change'] == 'knowledge.revised')
    assert notification['session_id'] == session['id']


def test_document_duplicates_serialize_across_replicas_under_current_governance(system,tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from harness.product.artifacts import ArtifactRepository, FileObjects
    from harness.product.documents import DocumentRepository

    authority,store,_,binding=system
    replica=ProductStore(store.state,persistence=store.persistence) if store.is_postgres else store
    objects=FileObjects(tmp_path/'shared-objects')
    jobs=[]
    def authorize(user,workspace,permission,*,session_id=''):
        authority.admin.require(user.user_id,workspace,permission)
        if session_id:
            authority.authorize_conversation(session_id,user.user_id)
    def job(**arguments):
        jobs.append(arguments['payload'])
        return {'task_id':'extraction-fixture','status':'queued'}
    repositories=[DocumentRepository(authority.config,current,ArtifactRepository(current,objects),
        create_job=job,authorize_action=authorize) for current in (store,replica)]
    def upload(index):
        try:
            return repositories[index].upload(binding['session_id'],'alice','factures.md',
                b'# Input\nSame immutable source','request-'+str(index))
        except ProductError as error:
            assert error.code=='document_already_uploaded'
            return error.details['document']
    try:
        with ThreadPoolExecutor(2) as workers:
            copies=list(workers.map(upload,range(2)))
        assert copies[0]['id']==copies[1]['id'] and len(jobs)==1
        assert len(list(objects.root.iterdir()))==1
        assert repositories[0].resolve_references(binding['session_id'],'alice','Lis @{factures.md}',[])==[copies[0]['id']]
    finally:
        if replica is not store:
            replica.close()
