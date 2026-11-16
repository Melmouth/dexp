"""Only an exact retained human authorization can restore personal acceptance."""
import copy
import json

import pytest

from harness.core import ActionContext,AuthorizationPolicy,Capability,Registry,Runtime
from harness.core.store import digest
from harness.product.knowledge_operator import _acceptance_verifier


def receipt(tmp_path,*,approved=True):
    arguments={'scope':'table','db':'source','schema_name':'main','table_name':'supplier',
        'column_name':'','category':'warning','content':'Une version par organisation.'}
    registry=Registry()
    registry.register(Capability('legacy.doc_add','Fixture',lambda _args,_ctx:{'saved':True},
        permission='write',read_only=False,mutation_class='knowledge'))
    runtime=Runtime(registry,tmp_path/'runtime.db',grants=frozenset({'write'}),
        authorization=AuthorizationPolicy(mode='required' if approved else 'trusted'))
    context=ActionContext('recorded-alice','request')
    if approved:
        runtime.authorize_action('legacy.doc_add',arguments,idempotency_key='exact',
            action_context=context,approved_by='recorded-alice')
    result=runtime.call('legacy.doc_add',arguments,idempotency_key='exact',action_context=context)
    assert result.ok
    record={'legacy_kind':'data_annotations','legacy_id':'one','complete':True,
        'snapshots':[{'table':'data_annotations','row':dict(arguments,id='one')}],
        'kind':'annotation','category':arguments['category'],'sources':['source'],
        'scope':{'scope':'table','resource':'data://source/main/supplier','source':'source','namespace':'main'},
        'content':arguments['content'],'original_hash':digest(arguments)}
    verify=_acceptance_verifier(runtime,{'data_annotations:one':'current-alice'},
        {'data_annotations:one':{'call_id':result.call_id,'actor_id':'recorded-alice'}})
    return runtime,record,verify


def test_exact_authorization_restores_only_the_mapped_requester(tmp_path):
    runtime,record,verify=receipt(tmp_path)
    try:
        proof=verify(record)
        assert proof['actor_id']=='current-alice' and proof['original_hash']==record['original_hash']
        assert proof['authority']=='runtime.action_authorizations'
        changed=copy.deepcopy(record);changed['snapshots'][0]['row']['content']='Toute organisation.'
        with pytest.raises(ValueError,match='content and complete scope'):verify(changed)
        changed=copy.deepcopy(record);changed['snapshots'][0]['row']['table_name']='contract'
        with pytest.raises(ValueError,match='content and complete scope'):verify(changed)
    finally:runtime.store.close()


def test_technical_success_or_trusted_write_does_not_manufacture_human_acceptance(tmp_path):
    runtime,record,verify=receipt(tmp_path,approved=False)
    try:
        with pytest.raises(ValueError,match='missing'):verify(record)
        assert _acceptance_verifier(runtime,{},{})(record) is None
    finally:runtime.store.close()


@pytest.mark.parametrize('field,value', [
    ('request_hash', 'different-request'), ('capability', 'data.annotate'),
    ('mutation_class', 'technical'),
    ('actor_hash', digest('different-actor')), ('approved_by_hash', digest('different-approver')),
    ('revoked_at', 0), ('claimed_at', 0),
])
def test_modified_authorization_cannot_be_used_as_an_exact_receipt(tmp_path, field, value):
    runtime, record, verify = receipt(tmp_path)
    try:
        with runtime.store._connection:
            runtime.store._connection.execute('UPDATE action_authorizations SET ' + field + '=?', (value,))
        with pytest.raises(ValueError, match='exactly authorized'):
            verify(record)
    finally:
        runtime.store.close()


def test_missing_explicit_identity_mapping_does_not_assign_the_operator(tmp_path):
    runtime, record, _ = receipt(tmp_path)
    try:
        call_id = runtime.store._connection.execute('SELECT id FROM calls').fetchone()[0]
        verify = _acceptance_verifier(runtime, {},
            {'data_annotations:one': {'call_id': call_id, 'actor_id': 'recorded-alice'}})
        with pytest.raises(ValueError, match='explicit identity mapping'):
            verify(record)
    finally:
        runtime.store.close()


def test_complete_relation_receipt_does_not_approve_an_altered_condition(tmp_path):
    from harness.relations import validate_definition
    definition = validate_definition({'schema_version': 1, 'name': 'Full retained rule',
        'source': 'data://source/main/orders', 'target': 'data://source/main/suppliers',
        'keys': [{'source': 'supplier_id', 'target': 'id'}, {'source': 'org', 'target': 'org'}],
        'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'deleted'},
                       'right': {'type': 'boolean', 'value': False}},
        'provenance': {'ref': 'retained rule', 'method': 'declared'}})
    arguments = {'definition': definition}
    registry = Registry()
    registry.register(Capability('legacy.km_add', 'Fixture', lambda _args, _ctx: {'saved': True},
        permission='write', read_only=False, mutation_class='knowledge'))
    runtime = Runtime(registry, tmp_path / 'runtime.db', grants=frozenset({'write'}),
                      authorization=AuthorizationPolicy(mode='required'))
    action = ActionContext('recorded-alice', 'request')
    try:
        runtime.authorize_action('legacy.km_add', arguments, idempotency_key='exact',
            action_context=action, approved_by='recorded-alice')
        result = runtime.call('legacy.km_add', arguments, idempotency_key='exact', action_context=action)
        record = {'legacy_kind': 'relation_definitions', 'legacy_id': 'full', 'complete': True,
            'snapshots': [{'table': 'relation_revisions', 'row': {'definition_json': json.dumps(definition)}}],
            'content': definition, 'original_hash': digest(definition)}
        verify = _acceptance_verifier(runtime, {'relation_definitions:full': 'current-alice'},
            {'relation_definitions:full': {'call_id': result.call_id, 'actor_id': 'recorded-alice'}})
        assert verify(record)['actor_id'] == 'current-alice'
        altered = copy.deepcopy(record)
        altered['content']['conditions']['right']['value'] = True
        with pytest.raises(ValueError, match='complete scope'):
            verify(altered)
    finally:
        runtime.store.close()


@pytest.mark.parametrize('altered', ['content', 'category', 'scope', 'sources'])
def test_receipt_for_a_projected_annotation_cannot_accept_different_retained_semantics(tmp_path, altered):
    arguments = {'resource': 'data://source/main/supplier', 'kind': 'warning', 'text': 'Exact native note.'}
    registry = Registry()
    registry.register(Capability('data.annotate', 'Fixture', lambda _args, _ctx: {'saved': True},
        permission='write', read_only=False, mutation_class='knowledge'))
    runtime = Runtime(registry, tmp_path / 'runtime.db', grants=frozenset({'write'}),
                      authorization=AuthorizationPolicy(mode='required'))
    action = ActionContext('recorded-alice', 'request')
    try:
        runtime.authorize_action('data.annotate', arguments, idempotency_key='exact',
            action_context=action, approved_by='recorded-alice')
        result = runtime.call('data.annotate', arguments, idempotency_key='exact', action_context=action)
        record = {'legacy_kind': 'data_annotations', 'legacy_id': 'old', 'complete': True,
            'kind': 'annotation', 'content': arguments['text'], 'category': arguments['kind'], 'sources': ['source'],
            'scope': {'scope': 'table', 'resource': arguments['resource'], 'source': 'source', 'namespace': 'main'},
            'snapshots': [{'table': 'annotations', 'row': {'id': 'projected', 'resource': arguments['resource'],
                'kind': arguments['kind'], 'text': arguments['text']}}], 'original_hash': digest(arguments)}
        verify = _acceptance_verifier(runtime, {'data_annotations:old': 'current-alice'},
            {'data_annotations:old': {'call_id': result.call_id, 'actor_id': 'recorded-alice'}})
        assert verify(record)['actor_id'] == 'current-alice'
        changed = copy.deepcopy(record)
        changed[altered] = {'content': 'Different retained note.', 'category': 'rule',
            'scope': {'resource': 'data://source/main/contract'}, 'sources': ['other']}[altered]
        with pytest.raises(ValueError, match='complete scope'):
            verify(changed)
    finally:
        runtime.store.close()
