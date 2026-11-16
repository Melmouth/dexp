"""Object-free preflight receipts keep strict PostgreSQL identity and source scope."""
from dataclasses import replace
import json
import sqlite3

import pytest

from harness.knowledge import knowledge_scope
from test_tool_methodology import annotation, base_system, context, system  # noqa: F401


@pytest.mark.parametrize('change', ['actor', 'session', 'source', 'permission', 'caller'])
def test_object_free_comparison_receipt_rls_refuses_changed_authority(system, change):
    authority, _, data, binding = system
    ctx = context(authority, binding)
    service = authority.service('space')
    annotation(service, ctx)
    result = annotation(service, ctx, 'preflight', 'Les avoirs ne réduisent pas le montant net.')
    assert result['outcome'] == 'comparison_required' and 'id' not in result
    assert '_harness_comparison_receipt' not in result
    with knowledge_scope(ctx), data._connect() as db:
        if not getattr(db, 'is_postgres', False):
            pytest.skip('PostgreSQL RLS; SQLite service-bound replay is tested separately')
        row = db.execute("SELECT * FROM knowledge_receipts WHERE idempotency_key='preflight'").fetchone()
        assert row is not None
        record = dict(row)
        saved = json.loads(record['result_json'])
        assert saved['_harness_comparison_receipt'] == {
            'schema_version': 1, 'session_id': ctx.session_id, 'sources': ['business']}
        assert 'id' not in saved and 'version_id' not in saved
    changed = {
        'actor': replace(ctx, actor_id='bob'),
        'session': replace(ctx, session_id='other-conversation'),
        'source': replace(ctx, sources=frozenset()),
        'permission': replace(ctx, permissions=ctx.permissions - {'knowledge.propose'}),
        'caller': replace(ctx, caller='human'),
    }[change]
    with knowledge_scope(changed), data._connect() as db:
        assert db.execute("SELECT * FROM knowledge_receipts WHERE idempotency_key='preflight'").fetchone() is None
    # The adapter's INSERT ... RETURNING cannot make the same foreign-scoped
    # receipt visible: the whole transaction must roll back under RLS.
    with pytest.raises(sqlite3.OperationalError, match='SQLSTATE 42501'):
        with knowledge_scope(changed), data._connect() as db:
            db.execute('INSERT INTO knowledge_receipts VALUES(?,?,?,?,?,?,?,?)',
                (record['tenant_id'], record['workspace_id'], record['actor_id'], 'foreign-' + change,
                 record['operation'], record['fingerprint'], record['result_json'], record['created_at']))
    with knowledge_scope(ctx), data._connect() as db:
        assert db.execute("SELECT count(*) FROM knowledge_receipts WHERE idempotency_key LIKE 'foreign-%'").fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0] == 1


def test_comparison_receipt_binds_session_and_sources_before_replaying_without_rls(system):
    authority, _, data, binding = system
    with data._connect() as db:
        if getattr(db,'is_postgres',False):
            pytest.skip('SQLite service boundary; PostgreSQL hides the old receipt through RLS')
    ctx = context(authority, binding)
    service = authority.service('space')
    annotation(service, ctx)
    content = 'Les avoirs ne réduisent pas le montant net.'
    result = annotation(service, ctx, 'preflight', content)
    assert result['outcome'] == 'comparison_required'
    value = service._normalize('annotation', content, {'resource': 'data://business/main/orders'}, 'rule', {'ref': 'source'}, ctx)
    service.revalidate = None
    from harness.knowledge import KnowledgeError
    for changed in (replace(ctx, session_id='other-conversation'), replace(ctx, sources=frozenset())):
        with pytest.raises(KnowledgeError) as failure:
            service._write('propose', value, 'preflight', changed,
                           lambda db: pytest.fail('A replay never executes a proposal handler'))
        assert failure.value.code in ('knowledge_comparison_receipt_denied', 'knowledge_not_found')
