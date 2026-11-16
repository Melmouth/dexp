"""Legacy flags preserve history but never invent acceptance or certification."""
from contextlib import contextmanager
import sqlite3

import pytest

from harness.knowledge import KnowledgeContext, KnowledgeError, KnowledgeService, install_schema


def context(actor='alice', *, operator=False, steward=False):
    permissions = {'knowledge.consult', 'knowledge.accept', 'knowledge.propose', 'knowledge.exploit.personal',
                   'knowledge.exploit.certified'}
    if operator:
        permissions = {'knowledge.migrate'}
    if steward:
        permissions = {'knowledge.consult', 'knowledge.review', 'knowledge.certify', 'knowledge.policy.manage'}
    return KnowledgeContext('tenant', 'workspace', actor, {'business'}, permissions,
        caller='operator' if operator else 'human')


@pytest.fixture
def service(tmp_path):
    path = tmp_path / 'catalog.sqlite3'
    @contextmanager
    def connection():
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()
    with connection() as db:
        install_schema(db)
        db.execute('CREATE TABLE resources(id TEXT PRIMARY KEY,source TEXT NOT NULL)')
        db.execute('INSERT INTO resources VALUES(?,?)', ('data://business/main/orders', 'business'))
        db.execute('''CREATE TABLE annotations(id TEXT PRIMARY KEY,resource TEXT,kind TEXT,text TEXT,
            status TEXT,provenance TEXT,created_at TEXT)''')
        db.execute('INSERT INTO annotations VALUES(?,?,?,?,?,?,?)',
            ('original-note', 'data://business/main/orders', 'rule', 'Keep the business date.',
             'confirmed', 'A historical confirmation is not an exact acceptance receipt.', '2026-01-01'))
    return KnowledgeService(connection)


def test_confirmed_import_is_visible_historical_and_steward_review_without_exploitation(service):
    report = service.import_legacy(idempotency_key='migrate', context=context('operator', operator=True))
    assert report['created'] == report['historical'] == 1
    assert report['personal'] == report['certified'] == 0 and report['cutover_ready'] is False
    replay = service.import_legacy(idempotency_key='migrate', context=context('operator', operator=True))
    assert replay['replayed'] and replay['items'] == report['items']
    history = service.list(view='historical', context=context('bob'))
    assert history['total'] == 1 and history['items'][0]['status'] == 'historical'
    item = history['items'][0]
    assert item['legacy_review_required'] and not item['capabilities']['can_exploit']
    assert not item['capabilities']['can_accept'] and not item['capabilities']['can_certify']
    assert service.list(view='review', context=context('steward', steward=True))['total'] == 1
    assert service.list(purpose='exploit', context=context('bob'))['total'] == 0
    with service.connect_factory() as db:
        assert db.execute("SELECT text,status FROM annotations WHERE id='original-note'").fetchone()[:] == (
            'Keep the business date.', 'confirmed')
        assert db.execute('SELECT count(*) FROM knowledge_legacy_map').fetchone()[0] == 1


def test_only_verified_exact_backend_receipt_can_resume_personal_use(service):
    def verify(record):
        return {'actor_id': 'alice', 'original_hash': record['original_hash'], 'receipt_id': 'exact-runtime-consent'}
    result = service.import_legacy(idempotency_key='verified', actor_map={'annotations:original-note': 'alice'},
        proof_verifier=verify, context=context('operator', operator=True))
    assert result['personal'] == 1 and result['certified'] == 0 and result['cutover_ready'] is True
    item = service.get(result['items'][0]['id'], purpose='exploit', context=context())
    assert item['status'] == 'personal' and item['certification_status'] == 'pending'
    assert service.list(purpose='exploit', context=context('bob'))['total'] == 0


def test_technical_relations_require_explicit_opt_in_and_remain_unaccepted_with_exact_snapshots(service):
    import json
    from harness.relations import RelationStore,validate_definition
    definition=validate_definition({'schema_version':1,'name':'Observed composite FK',
        'source':'data://business/main/orders','target':'data://business/main/suppliers',
        'keys':[{'source':'supplier_id','target':'id'},{'source':'org','target':'org'}],
        'provenance':{'ref':'fixture foreign key','method':'observed'}})
    with service.connect_factory() as db:
        relations=RelationStore(db);relations.install()
        relations.put(definition,relation_id='observation:fixture',status='observed')
        original=[tuple(row) for row in db.execute('SELECT * FROM relation_revisions')]
    ctx=context('operator',operator=True)
    assert service.legacy_inventory(context=ctx)['total']==1
    assert service.legacy_inventory(include_observed_relations=True,context=ctx)['total']==2
    with pytest.raises(KnowledgeError):service.legacy_inventory(include_observed_relations='yes',context=ctx)
    result=service.import_legacy(idempotency_key='opt-in',include_observed_relations=True,context=ctx)
    assert result['created']==result['historical']==2 and result['personal']==result['certified']==0
    assert not result['cutover_ready']
    replay=service.import_legacy(idempotency_key='opt-in',include_observed_relations=True,context=ctx)
    assert replay['replayed'] and replay['items']==result['items']
    with pytest.raises(KnowledgeError) as changed:
        service.import_legacy(idempotency_key='opt-in',context=ctx)
    assert changed.value.code=='idempotency_conflict'
    item=next(item for item in service.list(view='review',context=context('steward',steward=True))['items'] if item['kind']=='relation')
    assert item['content']==definition and item['status']=='historical'
    assert not any(item['capabilities'][name] for name in ('can_accept','can_certify','can_exploit','can_verify'))
    legacy=item['provenance']['legacy_import']
    assert legacy['observed_only'] and legacy['review_reason']=='technical_observation_requires_review'
    assert json.loads(next(s['row']['definition_json'] for s in legacy['snapshots'] if s['table']=='relation_revisions'))==definition
    with service.connect_factory() as db:
        assert [tuple(row) for row in db.execute('SELECT * FROM relation_revisions')]==original


def test_only_authorized_human_reviewer_can_request_historical_reassessment(service):
    from dataclasses import replace
    service.import_legacy(idempotency_key='history',context=context('operator',operator=True))
    base=context('steward',steward=True)
    reviewer=replace(base,permissions=base.permissions|{'knowledge.propose','knowledge.accept','conversation.execute'})
    item=service.list(view='review',context=reviewer)['items'][0]
    assert item['capabilities']['can_verify'] and not item['capabilities']['can_accept']
    assert not service.get(item['id'],context=context('bob'))['capabilities']['can_verify']
    assert not service.get(item['id'],context=replace(reviewer,caller='model'))['capabilities']['can_verify']


def test_proof_for_different_content_is_rejected_atomically(service):
    with pytest.raises(KnowledgeError) as error:
        service.import_legacy(idempotency_key='bad-proof', actor_map={'annotations:original-note': 'alice'},
            proof_verifier=lambda record: {'actor_id': 'alice', 'original_hash': 'wrong', 'receipt_id': 'unrelated'},
            context=context('operator', operator=True))
    assert error.value.code == 'knowledge_legacy_proof_invalid'
    with service.connect_factory() as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 0


def test_source_remapping_does_not_expand_the_original_acceptance_scope(service):
    result = service.import_legacy(idempotency_key='remapped', source_map={'business': 'other'},
        actor_map={'annotations:original-note': 'alice'}, proof_verifier=lambda record: {
            'actor_id': 'alice', 'original_hash': record['original_hash'], 'receipt_id': 'old-scope-consent'},
        context=context('operator', operator=True))
    assert result['personal'] == 0 and result['historical'] == 1
    assert result['cutover_ready'] is False


def test_source_remapping_with_real_complete_receipt_preserves_history_without_acceptance(service, tmp_path):
    from harness.core import ActionContext, AuthorizationPolicy, Capability, Registry, Runtime
    from harness.product.knowledge_operator import _acceptance_verifier
    from harness.relations import RelationStore, validate_definition
    definition = validate_definition({'schema_version': 1, 'name': 'Retained complete scope',
        'source': 'data://business/main/orders', 'target': 'data://business/main/suppliers',
        'keys': [{'source': 'supplier_id', 'target': 'id'}, {'source': 'org', 'target': 'org'}],
        'provenance': {'ref': 'retained receipt', 'method': 'declared'}})
    with service.connect_factory() as db:
        RelationStore(db).install()
        RelationStore(db).put(definition, relation_id='retained-complete')
    registry = Registry()
    registry.register(Capability('legacy.km_add', 'Fixture', lambda _args, _ctx: {'saved': True},
        permission='write', read_only=False, mutation_class='knowledge'))
    runtime = Runtime(registry, tmp_path / 'runtime.db', grants=frozenset({'write'}),
                      authorization=AuthorizationPolicy(mode='required'))
    arguments = {'definition': definition}
    action = ActionContext('recorded-alice', 'request')
    try:
        runtime.authorize_action('legacy.km_add', arguments, idempotency_key='exact',
            action_context=action, approved_by='recorded-alice')
        call = runtime.call('legacy.km_add', arguments, idempotency_key='exact', action_context=action)
        mapping = {'relation_definitions:retained-complete': 'alice'}
        verify = _acceptance_verifier(runtime, mapping, {'relation_definitions:retained-complete': {
            'call_id': call.call_id, 'actor_id': 'recorded-alice'}})
        result = service.import_legacy(idempotency_key='full-remap', source_map={'business': 'other'},
            actor_map=mapping, proof_verifier=verify, context=context('operator', operator=True))
        assert result['historical'] == 2 and result['personal'] == result['certified'] == 0
        assert result['cutover_ready'] is False
    finally:
        runtime.store.close()


def test_legacy_delta_becomes_new_immutable_version_and_old_receipt_cannot_replay(service):
    ctx = context('operator', operator=True)
    initial = service.import_legacy(idempotency_key='first', context=ctx)
    with service.connect_factory() as db:
        db.execute("UPDATE annotations SET text='Corrected business date.' WHERE id='original-note'")
    with pytest.raises(KnowledgeError) as conflict:
        service.import_legacy(idempotency_key='first', context=ctx)
    assert conflict.value.code == 'idempotency_conflict'
    changed = service.import_legacy(idempotency_key='delta', context=ctx)
    assert changed['revised'] == 1 and changed['items'][0]['id'] == initial['items'][0]['id']
    history = service.history(changed['items'][0]['id'], context=context('steward', steward=True))
    assert len(history['items']) == 2
    assert {item['content'] for item in history['items']} == {'Keep the business date.', 'Corrected business date.'}


def test_projected_old_pair_never_replaces_retained_complete_temporal_revision(service):
    import json
    from harness.relations import RelationStore, validate_definition
    definition = validate_definition({'schema_version': 1, 'name': 'Exact temporal organisation rule',
        'source': 'data://business/main/orders', 'target': 'data://business/main/suppliers',
        'keys': [{'source': 'supplier_id', 'target': 'id'}, {'source': 'org', 'target': 'org'}],
        'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'deleted'},
                       'right': {'type': 'boolean', 'value': False}},
        'temporal': {'at': {'side': 'source', 'column': 'effective_at'},
            'start': {'side': 'target', 'column': 'valid_from'}, 'end': {'side': 'target', 'column': 'valid_to'}},
        'provenance': {'ref': 'retained complete contract', 'method': 'declared'}})
    with service.connect_factory() as db:
        db.execute('CREATE TABLE join_catalog(id INTEGER PRIMARY KEY,source_db TEXT,source_schema TEXT,source_table TEXT,source_column TEXT,target_db TEXT,target_schema TEXT,target_table TEXT,target_column TEXT,cardinality TEXT,is_scd2 INTEGER,context TEXT,notes TEXT)')
        db.execute("INSERT INTO join_catalog VALUES(1,'business','main','orders','supplier_id','business','main','suppliers','id','N:1',0,'','')")
        db.execute('CREATE TABLE relations(id TEXT PRIMARY KEY,source TEXT,target TEXT,kind TEXT,details_json TEXT)')
        db.execute('INSERT INTO relations VALUES(?,?,?,?,?)', ('projected', definition['source'], definition['target'],
            'join', json.dumps({'columns': ['supplier_id', 'id']})))
        db.execute('CREATE TABLE shared_join_map(legacy_id INTEGER,native_id TEXT)')
        db.execute("INSERT INTO shared_join_map VALUES(1,'projected')")
        RelationStore(db).install()
        RelationStore(db).put(definition, relation_id='legacy-join:projected')
    result = service.import_legacy(idempotency_key='collision', context=context('operator', operator=True))
    assert result['created'] == 2  # One annotation plus one deduplicated relation.
    relations = service.list(view='historical', kind='relation', context=context('steward', steward=True))
    assert relations['total'] == 1
    assert relations['items'][0]['content'] == definition
    assert len(relations['items'][0]['content']['keys']) == 2
    assert relations['items'][0]['content']['temporal']['end_inclusive'] is False
