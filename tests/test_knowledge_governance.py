"""Adversarial domain contracts for the canonical 0.8 KM authority."""
from contextlib import contextmanager
from dataclasses import replace
import sqlite3

import pytest

from harness.knowledge import KnowledgeContext, KnowledgeError, KnowledgeService, install_schema


USER = frozenset({'knowledge.propose', 'knowledge.accept', 'knowledge.consult',
                  'knowledge.exploit.personal', 'knowledge.exploit.certified', 'knowledge.verify'})
STEWARD = frozenset({'knowledge.consult', 'knowledge.review', 'knowledge.certify',
                     'knowledge.withdraw', 'knowledge.policy.manage'})


@pytest.fixture
def service(tmp_path):
    path = tmp_path / 'knowledge.sqlite3'
    @contextmanager
    def connection():
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()
    with connection() as db:
        install_schema(db)
    service = KnowledgeService(connection)
    service.set_workspace_policy(policy={'consult': ['*'], 'exploit': ['*']}, expected_revision=0,
        idempotency_key='fixture-policy', context=actor('steward', STEWARD))
    return service


def actor(name='alice', permissions=USER, caller='human', **kw):
    values = dict(tenant_id='company', workspace_id='space', actor_id=name, sources={'business'},
        permissions=permissions, session_id='conversation', task_id='task', caller=caller)
    values.update(kw)
    return KnowledgeContext(**values)


def proposed(service, ctx=None, key='propose', resource='data://business/main/orders'):
    return service.propose(kind='annotation', content='Use the business effective date.',
        scope={'resource': resource}, category='rule',
        provenance={'ref': 'observation:one'}, idempotency_key=key, context=ctx or actor(caller='model'))


def accept(service, item, key='accept'):
    return service.decide(item['id'], decision='accept', expected_revision=item['state_revision'],
        version_id=item['version_id'], idempotency_key=key, context=actor())


def test_private_proposal_exact_requester_and_personal_scope(service):
    item = proposed(service)
    assert item['status'] == 'proposed'
    assert item['capabilities']['can_exploit'] is False
    with pytest.raises(KnowledgeError, match='not found'):
        service.decide(item['id'], decision='accept', expected_revision=1,
            idempotency_key='steal', context=actor('bob'))
    assert service.list(context=actor('bob'))['total'] == 0
    assert service.list(view='review', context=actor('steward', STEWARD))['total'] == 0
    accepted = accept(service, item)
    assert accepted['status'] == 'personal'
    assert service.get(item['id'], purpose='exploit', context=actor())['content'] == item['content']
    with pytest.raises(KnowledgeError):
        service.get(item['id'], purpose='exploit', context=actor(shared=True))
    assert service.list(context=actor('bob'))['total'] == 0
    review = service.list(view='review', context=actor('steward', STEWARD))
    assert review['total'] == 1
    assert review['items'][0]['capabilities']['can_exploit'] is False


def test_only_model_proposes_only_human_decides(service):
    with pytest.raises(KnowledgeError):
        proposed(service, actor())
    item = proposed(service)
    with pytest.raises(KnowledgeError):
        service.decide(item['id'], decision='accept', expected_revision=1,
            idempotency_key='bot-accept', context=actor(caller='model'))
    with pytest.raises(KnowledgeError):
        service.certify(item['id'], expected_revision=1, idempotency_key='not-accepted',
            context=actor('steward', STEWARD))


def test_archive_capability_matches_current_human_rights_and_exact_head(service):
    item = proposed(service)
    owner = actor(permissions=USER | {'knowledge.archive'})
    assert not service.get(item['id'], context=actor())['capabilities']['can_archive']
    assert not service.get(item['id'], context=replace(owner, caller='model'))['capabilities']['can_archive']
    assert service.get(item['id'], context=owner)['capabilities']['can_archive']
    accepted = accept(service, item)
    reviewer = actor('steward', STEWARD | {'knowledge.archive'})
    assert service.get(item['id'], context=reviewer)['capabilities']['can_archive']
    revised = service.revise(item['id'], content='A new revision awaiting the requester.',
        expected_revision=accepted['state_revision'], version_id=accepted['version_id'],
        idempotency_key='archive-revise', context=actor(caller='model'))
    assert not service.get(item['id'], version_id=accepted['version_id'],
        context=owner)['capabilities']['can_archive']
    assert not service.get(item['id'], context=reviewer)['capabilities']['can_archive']
    archived = service.decide(item['id'], decision='archive', reason='No longer applicable.',
        version_id=revised['version_id'], expected_revision=revised['state_revision'],
        idempotency_key='archive-current', context=owner)
    assert archived['status'] == 'archived' and not archived['capabilities']['can_archive']


def test_three_heads_keep_published_version_until_atomic_replacement(service):
    item = accept(service, proposed(service))
    certified = service.certify(item['id'], expected_revision=item['state_revision'],
        version_id=item['version_id'], idempotency_key='certify', context=actor('steward', STEWARD))
    assert certified['capabilities']['can_certify'] is False
    assert certified['capabilities']['can_withdraw'] is True
    assert service.get(item['id'], purpose='exploit', context=actor('bob'))['version_id'] == certified['version_id']
    revised = service.revise(item['id'], content='Use the corrected effective date.',
        expected_revision=certified['state_revision'], version_id=certified['version_id'],
        idempotency_key='revise', context=actor(caller='model'))
    assert revised['heads']['certified'] == certified['version_id']
    assert revised['certification_status'] == 'none'
    assert service.get(item['id'], purpose='exploit', context=actor('bob'))['content'] == item['content']
    accepted = accept(service, revised, 'accept-v2')
    assert service.get(item['id'], purpose='exploit', context=actor())['version_id'] == accepted['version_id']
    assert service.get(item['id'], purpose='exploit', context=actor('bob'))['version_id'] == certified['version_id']
    with pytest.raises(KnowledgeError, match='Knowledge changed'):
        service.certify(item['id'], expected_revision=accepted['state_revision'],
            version_id=certified['version_id'], idempotency_key='stale-certify', context=actor('steward', STEWARD))
    published = service.certify(item['id'], expected_revision=accepted['state_revision'],
        version_id=accepted['version_id'], idempotency_key='certify-v2', context=actor('steward', STEWARD))
    assert service.get(item['id'], purpose='exploit', context=actor('bob'))['version_id'] == published['version_id']


def test_revision_origin_is_current_server_task_and_initial_origin_remains_immutable(service):
    import json
    first = accept(service, proposed(service))
    current = actor(caller='model', session_id='new-conversation', task_id='new-task')
    revised = service.revise(first['id'], content='A corrected rule in a different conversation.',
        provenance={'ref': 'new observation', '_harness_origin': {'session_id': 'forged', 'task_id': 'forged'}},
        expected_revision=first['state_revision'], version_id=first['version_id'],
        idempotency_key='cross-conversation-revision', context=current)
    assert revised['session_id'] == 'new-conversation' and revised['task_id'] == 'new-task'
    assert revised['original_origin'] == {'session_id': 'conversation', 'task_id': 'task'}
    assert revised['provenance']['_harness_origin'] == {'session_id': 'new-conversation', 'task_id': 'new-task'}
    assert service.list(view='proposals', session_id='new-conversation', context=actor())['total'] == 1
    assert service.list(view='proposals', session_id='conversation', context=actor())['total'] == 0
    history = service.history(first['id'], context=actor())['items']
    assert {item['session_id'] for item in history} == {'conversation', 'new-conversation'}
    accepted = service.decide(first['id'], decision='accept', expected_revision=revised['state_revision'],
        version_id=revised['version_id'], idempotency_key='accept-revision', context=actor())
    with service.connect_factory() as db:
        row = db.execute('SELECT session_id,task_id FROM knowledge_objects WHERE id=?', (first['id'],)).fetchone()
        assert tuple(row) == ('conversation', 'task')
        payloads = [json.loads(row[0]) for row in db.execute('SELECT payload_json FROM knowledge_outbox')]
    for payload in payloads:
        if payload['version_id'] == accepted['version_id']:
            assert payload['session_id'] == 'new-conversation' and payload['task_id'] == 'new-task'
    with pytest.raises(KnowledgeError) as denied:
        service.revise(first['id'], content='Missing task origin.', expected_revision=accepted['state_revision'],
            version_id=accepted['version_id'], idempotency_key='missing-origin',
            context=actor(caller='model', session_id='', task_id=''))
    assert denied.value.code == 'knowledge_origin_required'


def test_policy_consult_exploit_sources_and_revocation(service):
    item = accept(service, proposed(service))
    item = service.change_policy(item['id'], policy={'consult': ['alice', 'bob'], 'exploit': ['alice']},
        expected_revision=item['state_revision'], idempotency_key='policy', context=actor('steward', STEWARD))
    item = service.certify(item['id'], expected_revision=item['state_revision'],
        idempotency_key='certify', context=actor('steward', STEWARD))
    assert service.get(item['id'], context=actor('bob'))['status'] == 'certified'
    with pytest.raises(KnowledgeError):
        service.get(item['id'], purpose='exploit', context=actor('bob'))
    assert service.list(context=actor('charlie'))['total'] == 0
    assert service.list(context=actor('bob', sources=set()))['total'] == 0
    with pytest.raises(KnowledgeError):
        service.get(item['id'], context=actor('alice', workspace_id='other'))
    with pytest.raises(KnowledgeError):
        service.change_policy(item['id'], policy={'consult': ['bob'], 'exploit': ['charlie']},
            expected_revision=item['state_revision'], idempotency_key='invalid', context=actor('steward', STEWARD))


def test_idempotence_private_duplicate_and_atomic_outbox(service):
    item = proposed(service)
    replay = proposed(service)
    assert replay['id'] == item['id'] and replay['replayed'] is True
    with pytest.raises(KnowledgeError) as conflict:
        service.propose(kind='annotation', content='Different', scope=item['scope'], category='rule',
            provenance='another', idempotency_key='propose', context=actor(caller='model'))
    assert conflict.value.code == 'idempotency_conflict'
    other = proposed(service, actor('bob', caller='model'))
    assert other['id'] != item['id']
    assert service.list(context=actor())['total'] == 1
    with service.connect_factory() as db:
        assert db.execute("SELECT count(*) FROM knowledge_events WHERE operation<>'workspace_policy_changed'").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM knowledge_outbox WHERE topic<>'knowledge.workspace_policy_changed'").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM knowledge_receipts WHERE operation<>'workspace_policy'").fetchone()[0] == 2
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE knowledge_versions SET content_json='{}'")


def test_revocation_fences_transaction_before_commit(service):
    checks = []
    def revalidate(ctx):
        checks.append(True)
        return replace(ctx, authz_revision=1) if len(checks) > 1 else ctx
    service.revalidate = revalidate
    with pytest.raises(KnowledgeError) as conflict:
        proposed(service)
    assert conflict.value.code == 'knowledge_authority_changed'
    with service.connect_factory() as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM knowledge_outbox WHERE topic<>'knowledge.workspace_policy_changed'").fetchone()[0] == 0


def test_relation_definition_and_revision_are_lossless(service):
    from harness.relations.models import definition_revision
    definition = {'schema_version': 1, 'name': 'Effective supplier',
        'source': 'data://business/main/orders', 'target': 'data://business/main/suppliers',
        'keys': [{'source': 'supplier_id', 'target': 'id'}, {'source': 'org', 'target': 'org'}],
        'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'deleted'},
                       'right': {'type': 'boolean', 'value': False}},
        'temporal': {'at': {'side': 'source', 'column': 'effective_at'},
            'start': {'side': 'target', 'column': 'valid_from'}, 'end': {'side': 'target', 'column': 'valid_to'}},
        'cardinality': 'N:1', 'source_grain': ['id'], 'target_grain': ['id', 'org', 'valid_from'],
        'provenance': {'ref': 'source-contract', 'method': 'declared'}}
    item = service.propose(kind='relation', content=definition, scope={}, provenance='source-contract',
        idempotency_key='relation', context=actor(caller='model'))
    assert item['revision'] == definition_revision(item['content'])
    assert len(item['content']['keys']) == 2
    assert item['content']['temporal']['end_inclusive'] is False
    assert item['content']['conditions'] == definition['conditions']
    with pytest.raises(KnowledgeError):
        service.revise(item['id'], content=definition, expected_revision=1,
            idempotency_key='steward-correction', context=actor('steward', STEWARD | {'knowledge.propose'}, caller='model'))


def test_rejected_certification_keeps_personal_use_and_withdrawal_stops_general_use(service):
    item = accept(service, proposed(service))
    rejected = service.certify(item['id'], decision='reject', reason='Needs stronger evidence.',
        expected_revision=item['state_revision'], idempotency_key='reject', context=actor('steward', STEWARD))
    assert service.get(item['id'], purpose='exploit', context=actor())['status'] == 'personal'
    assert service.list(context=actor('bob'))['total'] == 0
    certified = service.certify(item['id'], expected_revision=rejected['state_revision'],
        idempotency_key='certify', context=actor('steward', STEWARD))
    withdrawn = service.certify(item['id'], decision='withdraw', reason='Source contract withdrawn.',
        expected_revision=certified['state_revision'], idempotency_key='withdraw', context=actor('steward', STEWARD))
    assert withdrawn['heads']['certified'] is None
    assert service.get(item['id'], purpose='exploit', context=actor())['status'] == 'personal'
    assert service.list(context=actor('bob'))['total'] == 0


def test_cursor_is_bound_to_rights_and_filters_and_counts_only_visible_items(service):
    for index in range(3):
        resource = 'data://business/main/orders_' + str(index)
        proposed(service, key='propose-' + str(index), resource=resource)
        proposed(service, actor('bob', caller='model'), key='other-' + str(index), resource=resource)
    first = service.list(limit=2, context=actor())
    assert first['total'] == 3 and first['next_cursor']
    second = service.list(limit=2, cursor=first['next_cursor'], context=actor())
    assert len(second['items']) == 1 and second['total'] == 3
    assert not {v['id'] for v in first['items']} & {v['id'] for v in second['items']}
    with pytest.raises(KnowledgeError) as invalid:
        service.list(limit=2, cursor=first['next_cursor'], context=actor(authz_revision=1))
    assert invalid.value.code == 'knowledge_cursor_invalid'
    assert service.list(q='effective', requester_id='bob', context=actor())['total'] == 0


def test_concurrent_human_decisions_have_one_winner(service):
    from concurrent.futures import ThreadPoolExecutor
    item = proposed(service)
    def decision(value):
        try:
            return service.decide(item['id'], decision=value, expected_revision=1,
                version_id=item['version_id'], idempotency_key=value, context=actor())
        except KnowledgeError as error:
            return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(decision, ('accept', 'refuse')))
    assert sum(isinstance(result, dict) for result in results) == 1
    assert 'knowledge_revision_conflict' in results


def test_scoped_enrichment_ignores_global_legacy_fts_and_private_candidates(tmp_path):
    from harness.data import DataService, Source
    from harness.knowledge import knowledge_scope
    from harness.persistence import migration_context
    source = tmp_path / 'source.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE orders(id INTEGER)')
    data = DataService(tmp_path / 'catalog', [Source('business', 'sqlite', str(source))])
    data.refresh('business')
    data.annotate('data://business/main/orders', 'SECRETUNREVIEWED', provenance='legacy', confirmed=True)
    with migration_context(), data._connect() as db:
        install_schema(db)
    item = proposed(data.knowledge)
    with knowledge_scope(actor('bob')):
        assert data.investigate('data://business/main/orders', measure='never')['annotations'] == []
        assert data.search('SECRETUNREVIEWED')['matches'] == []
        with pytest.raises(KnowledgeError):
            data.annotate('data://business/main/orders', 'Bypass', provenance='bad')
    accept(data.knowledge, item)
    with knowledge_scope(actor()):
        enriched = data.investigate('data://business/main/orders', measure='never')['annotations']
        assert len(enriched) == 1 and enriched[0]['id'] == item['id']
        assert len(data.search('effective')['matches']) == 1
    with knowledge_scope(actor(shared=True)):
        assert data.investigate('data://business/main/orders', measure='never')['annotations'] == []
    with knowledge_scope(actor('bob')):
        assert data.search('effective')['matches'] == []


def test_read_only_source_context_allows_shared_viewer_without_borrowing_binding():
    from types import SimpleNamespace
    from harness.access import SourceAccessDenied, SourceAccessPolicy
    calls = []
    def authorize(session, user, *, write):
        calls.append(write)
        return {'workspace_id': 'space', 'requires_own_binding': True, 'effective_sources': ['business']}
    store = SimpleNamespace(clock=lambda: 0, collaboration_enabled=lambda workspace: False,
                            authorize_session=authorize)
    gate = SourceAccessPolicy()
    gate.require_actor_scope()
    with gate.actor_scope(store=store, workspace_id='space', user_id='viewer', sources=['business'],
                          expires_at=100, session_id='shared', read_only=True):
        gate.require('business')
        with pytest.raises(SourceAccessDenied, match='read-only'):
            gate.require('business', mutation=True)
    assert calls and all(value is False for value in calls)
    with gate.actor_scope(store=store, workspace_id='space', user_id='viewer', sources=['business'],
                          expires_at=100, session_id='shared'):
        with pytest.raises(SourceAccessDenied, match='active source connection'):
            gate.require('business')
