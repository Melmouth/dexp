"""Population annotations retain exact applicability through the KM lifecycle."""
from copy import deepcopy
import json

import pytest

from harness.core import Capability
from harness.core.registry import validate
from harness.knowledge import KnowledgeError
from harness.knowledge.adapters import intercept_model_call
from harness.knowledge.comparison import discovery_item
from harness.knowledge.context import VerificationTarget
from harness.knowledge.identity import identity_hash
from harness.product.knowledge_capabilities import proposal_contract, proposal_read_contract
from harness.product.knowledge_delivery import _metadata
from test_knowledge_governance import actor, accept
from test_knowledge_relation_comparison import service  # noqa: F401


RESOURCE = 'data://business/main/events'
CONDITION = {'op': 'eq', 'left': {'side': 'source', 'column': 'status'},
    'right': {'type': 'string', 'value': 'posted'}}
CONTENT = 'Les écritures comptabilisées alimentent le montant engagé.'


def scope(condition=None, **extra):
    return {'scope': 'data', 'resource': RESOURCE,
        'conditions': deepcopy(condition or CONDITION), **extra}


def propose(service, *, population=None, key='scope', context=None):
    return service.propose(kind='annotation', content=CONTENT, category='rule',
        scope=population or scope(), provenance={'ref': 'verified-source-contract'},
        idempotency_key=key, context=context or actor(caller='model'))


def test_population_and_column_survive_acceptance_reads_and_distinct_scope_dedup(service):
    first = propose(service, population=scope(column='amount'))
    assert first['status'] == 'proposed'
    assert first['scope'] == scope(column='amount')
    accepted = accept(service, first)
    assert service.get(first['id'], purpose='exploit', context=actor())['scope'] == first['scope']
    duplicate = propose(service, population=scope(column='amount'), key='same-population')
    assert duplicate['id'] == first['id'] and duplicate['outcome'] == 'already_exists'
    other = deepcopy(CONDITION)
    other['right']['value'] = 'cancelled'
    distinct = propose(service, population=scope(other, column='amount'), key='other-population')
    assert distinct['id'] != first['id']
    global_rule = propose(service, population={'resource': RESOURCE, 'column': 'amount'}, key='whole-column')
    assert global_rule['id'] not in (first['id'], distinct['id'])
    handled, rows = intercept_model_call(service, 'legacy.doc_lookup',
        {'db': 'business', 'schema_name': 'main', 'table_name': 'events'}, context=actor(caller='model'))
    assert handled and rows['total'] == 1
    assert rows['items'][0]['scope'] == accepted['scope']
    assert service.list(context=actor('bob'))['total'] == 0
    assert service.list(context=actor(sources=set()))['total'] == 0


def test_predicate_order_does_not_duplicate_but_temporal_boundaries_remain_material(service):
    date = {'op': 'gte', 'left': {'side': 'source', 'column': 'posted_at'},
        'right': {'type': 'datetime', 'value': '2026-05-01T00:00:00Z'}}
    first = propose(service, population=scope({'all': [CONDITION, date]}))
    date['right']['value'] = '2026-05-01T00:00:00+00:00'
    duplicate = propose(service, population=scope({'all': [date, CONDITION]}), key='reordered')
    assert duplicate['id'] == first['id'] and duplicate['created'] is False
    date['op'] = 'gt'
    distinct = propose(service, population=scope({'all': [date, CONDITION]}), key='exclusive')
    assert distinct['id'] != first['id']


@pytest.mark.parametrize('population', [
    scope({'op': 'eq', 'left': {'side': 'target', 'column': 'status'},
        'right': {'type': 'string', 'value': 'posted'}}),
    scope({'sql': 'status = 1'}),
    scope({'op': 'eq', 'left': {'side': 'source', 'column': 'amount'},
        'right': {'type': 'number', 'value': float('inf')}}),
    scope({'op': 'eq', 'left': {'side': 'source', 'column': 'posted_at'},
        'right': {'type': 'datetime', 'value': '2026-05-01T00:00:00'}}),
    scope({'op': 'eq', 'left': {'side': 'source', 'column': 'amount'},
        'right': {'type': 'decimal', 'value': '0.01'}}),
    {'scope': 'data', 'resource': RESOURCE},
    {'scope': 'table', 'resource': RESOURCE, 'conditions': CONDITION},
    scope(source='secret'),
    scope(target='data://secret/main/persons'),
])
def test_bad_or_widened_populations_fail_before_persistence(service, population):
    with pytest.raises((KnowledgeError, ValueError)):
        propose(service, population=population)
    with service.connect_factory() as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 0


def test_data_scope_obeys_source_rights_and_reassessment_cannot_widen_population(service):
    with pytest.raises(KnowledgeError) as denied:
        propose(service, context=actor(caller='model', sources=set()))
    assert denied.value.code == 'knowledge_source_denied'
    first = propose(service)
    target = VerificationTarget(first['id'], first['version_id'], first['state_revision'],
        first['revision'], 'annotation', 'rule', json.dumps(first['scope']), ('business',))
    context = actor(caller='model', verification_origin=(first['id'], first['version_id']),
        verification_target=target)
    changed = deepcopy(CONDITION)
    changed['right']['value'] = 'draft'
    for population in ({'resource': RESOURCE}, scope(changed)):
        with pytest.raises(KnowledgeError) as error:
            propose(service, population=population, context=context, key='changed')
        assert error.value.code == 'knowledge_verification_scope_mismatch'
    retained = propose(service, context=context, key='unchanged')
    assert retained['scope'] == first['scope']


def test_shared_discovery_never_exposes_population_values_or_widens_to_table(service):
    item = propose(service)
    personal = discovery_item(item, actor(caller='model'))
    shared = discovery_item(item, actor(caller='model', shared=True))
    assert personal['scope']['conditions'] == CONDITION
    assert shared['scope']['scope'] == 'data'
    assert shared['scope']['conditions_requires_authorized_read'] is True
    assert 'posted' not in json.dumps(shared) and 'conditions_sha256' not in shared['scope']
    assert _metadata(item)['scope'] == shared['scope']


@pytest.mark.parametrize('name', ['legacy.doc_add', 'data.annotate'])
def test_existing_proposal_tools_admit_and_preserve_population_arguments(service, name):
    from harness.compat.contracts import input_schema
    if name == 'legacy.doc_add':
        from harness.compat import LegacyBridge
        tool = next(item for item in LegacyBridge.manifest() if item['name'] == 'doc_add')
        contract = input_schema(tool)
        arguments = {'scope': 'data', 'db': 'business', 'schema_name': 'main', 'table_name': 'events',
            'column_name': 'amount', 'conditions': CONDITION, 'content': CONTENT, 'category': 'rule'}
    else:
        contract = {'type': 'object', 'properties': {'resource': {'type': 'string'},
            'text': {'type': 'string'}, 'kind': {'type': 'string'}, 'provenance': {'type': 'string'}},
            'required': ['resource', 'text'], 'additionalProperties': False}
        arguments = {'resource': RESOURCE, 'text': CONTENT, 'kind': 'rule', 'provenance': 'verified',
            'data_scope': {'conditions': CONDITION, 'column': 'amount'}}
    capability = proposal_contract(Capability(name, 'Add note', lambda *_: {}, input_schema=contract,
        read_only=False, permission='write'))
    validate(arguments, capability.input_schema)
    handled, result = intercept_model_call(service, name, arguments, context=actor(caller='model'),
        idempotency_key=name)
    assert handled and result['scope']['conditions'] == CONDITION
    assert result['scope']['column'] == 'amount'


def test_existing_scope_identity_and_search_contract_are_preserved():
    original = {'resource': RESOURCE, 'column': 'amount'}
    assert identity_hash('annotation', CONTENT, original, 'rule') == identity_hash(
        'annotation', CONTENT, dict(original, scope='column'), 'rule')
    capability = Capability('legacy.doc_search', 'Find', lambda *_: {}, input_schema={
        'type': 'object', 'properties': {'scope': {'type': 'string', 'enum': ['', 'schema', 'table', 'column']}}})
    changed = proposal_read_contract(capability)
    validate({'scope': 'data', 'for_proposal': True}, changed.input_schema)
    assert 'data' not in capability.input_schema['properties']['scope']['enum']


def test_deep_predicate_is_rejected_and_historical_receipt_cannot_attest_a_population(service):
    condition = deepcopy(CONDITION)
    for _ in range(10):
        condition = {'not': condition}
    with pytest.raises(KnowledgeError) as error:
        propose(service, population=scope(condition))
    assert error.value.code == 'knowledge_scope_invalid'
    from harness.product.knowledge_operator import _retained_annotation
    record = {'kind': 'annotation', 'scope': scope(), 'content': CONTENT, 'category': 'rule',
        'sources': ['business']}
    assert not _retained_annotation(record, CONTENT, 'rule', {'resource': RESOURCE})
