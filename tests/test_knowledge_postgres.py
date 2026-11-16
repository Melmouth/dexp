"""Opt-in RLS qualification against disposable state namespaces, never sources."""
from dataclasses import replace
import os
from uuid import uuid4

import pytest

from harness.data import DataService
from harness.knowledge import KnowledgeContext
from harness.persistence import PersistenceSettings, migration_context, register_tree


pytestmark = pytest.mark.skipif(not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'),
    reason='An explicitly authorized disposable state PostgreSQL is required')


@pytest.fixture
def service(tmp_path):
    settings = PersistenceSettings(mode='postgres', dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
        migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
        application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'],
        namespace='knowledge-08-test-' + uuid4().hex)
    schema = settings.database('data/catalog.sqlite3').schema
    try:
        register_tree(tmp_path, settings)
        with migration_context():
            data = DataService(tmp_path / 'data')
        # This domain recipe uses declared URIs, with no source connector and no
        # source query. Sources here are only authorization aliases.
        data.knowledge.resource_resolver = None
        yield data.knowledge
    finally:
        import psycopg2
        from psycopg2 import sql
        with psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN']) as db:
            with db.cursor() as cursor:
                cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))


def ctx(name='alice', caller='human', **kw):
    permissions = {'knowledge.consult', 'knowledge.propose', 'knowledge.accept',
        'knowledge.exploit.personal', 'knowledge.exploit.certified', 'conversation.execute'}
    if name == 'steward':
        permissions = {'knowledge.consult', 'knowledge.review', 'knowledge.certify', 'knowledge.policy.manage', 'knowledge.withdraw'}
    values = dict(tenant_id='tenant', workspace_id='workspace', actor_id=name,
        sources={'source'}, permissions=permissions, caller=caller, session_id='conversation', task_id='task')
    values.update(kw)
    return KnowledgeContext(**values)


def test_postgres_governance_under_non_owner_application_role(service):
    service.set_workspace_policy(policy={'consult': ['*'], 'exploit': ['*']}, expected_revision=0,
        idempotency_key='policy', context=ctx('steward'))
    item = service.propose(kind='annotation', content='Exact accepted business rule',
        category='rule', scope={'resource': 'data://source/schema/table'}, provenance='declared contract',
        idempotency_key='propose', context=ctx(caller='model'))
    assert service.list(context=ctx('bob'))['total'] == 0
    item = service.decide(item['id'], decision='accept', expected_revision=item['state_revision'],
        version_id=item['version_id'], idempotency_key='accept', context=ctx())
    assert service.get(item['id'], purpose='exploit', context=ctx())['status'] == 'personal'
    assert service.list(view='review', context=ctx('steward'))['total'] == 1
    item = service.certify(item['id'], expected_revision=item['state_revision'], version_id=item['version_id'],
        idempotency_key='certify', context=ctx('steward'))
    assert service.get(item['id'], purpose='exploit', context=ctx('bob'))['status'] == 'certified'
    item = service.change_policy(item['id'], policy={'consult': ['alice'], 'exploit': ['alice']},
        expected_revision=item['state_revision'], version_id=item['version_id'],
        idempotency_key='restrict', context=ctx('steward'))
    assert service.list(context=ctx('bob'))['total'] == 0
    with service.connect_factory() as db:
        # No trusted context: the application role sees no KM authority rows.
        diagnostics = db.execute("SELECT current_user AS role,current_setting('harness.km_actor',true) AS actor,current_setting('harness.km_lookup',true) AS lookup,current_setting('harness.km_tenant',true) AS tenant,current_setting('harness.km_workspace',true) AS workspace,harness_km_scope('tenant','workspace') AS allowed").fetchone()
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 0, tuple(diagnostics)
        assert db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0] == 0
    with service._db(ctx('bob')) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 0
    with service._db(ctx(caller='model')) as db:
        changed = db.execute("UPDATE knowledge_version_states SET certification='certified',certified_by='alice' WHERE version_id=?", (item['version_id'],))
        assert changed.rowcount == 0
    assert service.get(item['id'], context=ctx('steward'))['certification_status'] == 'certified'


def test_postgres_private_versions_and_transaction_scope_do_not_bleed(service):
    item = service.propose(kind='annotation', content='Private original', category='tip',
        scope={'resource': 'data://source/schema/table'}, provenance='receipt',
        idempotency_key='propose', context=ctx(caller='model'))
    assert service.get(item['id'], context=ctx())['content'] == 'Private original'
    assert service.list(context=ctx('bob'))['total'] == 0
    assert service.list(context=ctx(sources=set()))['total'] == 0
    assert service.list(context=ctx(workspace_id='foreign'))['total'] == 0
    revised = service.revise(item['id'], content='Private correction', expected_revision=item['state_revision'],
        idempotency_key='revise', context=ctx(caller='model'))
    assert revised['heads']['personal'] is None and revised['heads']['certified'] is None
    assert len(service.history(item['id'], context=ctx())['items']) == 2
