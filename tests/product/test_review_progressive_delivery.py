"""Large canonical review ledgers remain discoverable in bounded model views."""
from copy import deepcopy
import hashlib
import json

import pytest

from harness.context import ContextPolicy, TurnBudget
from harness.context.results import install_result_delivery
from harness.core import Capability, Registry, Result, Runtime


def review_fixture():
    relations, actions, checks = [], [], []
    for index in range(24):
        definition = {'schema_version': 1, 'name': 'Observed relation '+str(index),
            'source': 'data://business/main/orders', 'target': 'data://business/main/users',
            'keys': [{'source': 'user_id', 'target': 'id'}],
            'conditions': {'op': 'and', 'args': [{'op': 'eq',
                'left': {'side': 'target', 'column': 'flag_'+str(number)},
                'right': {'type': 'integer', 'value': index}} for number in range(18)]},
            'provenance': {'ref': 'fixture-snapshot', 'method': 'observed'}}
        identifier = hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()
        action = {'name': 'validate_join', 'arguments': {'definition': definition},
            'purpose': 'measure_complete_relation', 'automatic': False,
            'claim_scope': 'physical_datasets_complete_on_predicate'}
        relations.append({'id': identifier, 'predicate_key': identifier, 'status': 'observed',
            'definition': definition, 'predicate_complete': True,
            'semantic_scope': 'binary_join_predicate_only', 'population_status': 'unresolved',
            'next_actions': [action]})
        actions.append(action)
        checks.append({'id': identifier, 'kind': 'relation_structure_coverage_multiplicity',
            'status': 'required', 'required_when': 'relation_used_in_answer', 'next_action': action})
    return {'schema_version': 1, 'intent': {'kind': 'analysis', 'empirical_required': True,
        'capitalization_forbidden': False, 'measurement_family': 'data'}, 'phase': 'metadata',
        'focus_subjects': ['data://business/main/orders'], 'observed_subjects': [],
        'relations': relations, 'empirical_checks': checks, 'next_actions': actions,
        'annotation_review': {'status': 'review_required', 'blocking': False, 'eligible': False},
        'population_scopes': {'fixture': {'sql': 'SELECT authoritative_context\n'*200}},
        'statement_observations': [], 'frontier': [], 'deferred_count': 0,
        'business_acceptance': False}


@pytest.mark.parametrize('ceiling', [32768, 16384, 4096])
def test_progressive_review_keeps_intent_actions_and_references_without_copying_the_ledger(ceiling):
    canonical = review_fixture()
    assert len(json.dumps(canonical)) > 117000
    calls = []
    registry = Registry()
    registry.register(Capability('fixture.read', 'Observe retained metadata', lambda args, ctx:
        calls.append(args) or Result(data={'blob': 'é漢字'*10000}, methodology={'phase': 'metadata', 'review': canonical})))
    runtime = Runtime(registry)
    policy = ContextPolicy(max_single_tool_tokens=ceiling, unknown_context_tool_tokens=min(ceiling, 16384))
    budget = TurnBudget(total=258400, policy=policy)
    delivery = install_result_delivery(runtime, budget=budget)
    try:
        original = runtime.call('fixture.read', {})
        before = deepcopy(runtime.store.get_call(original.call_id))
        projected = delivery.project('fixture.read', {}, original)
        assert delivery._wire_count(projected.to_dict()).value <= ceiling
        assert projected.delivery['complete'] is False and projected.delivery['mode'] == 'progressive'
        preview = projected.methodology['review']
        assert preview['complete'] is False and preview['section']['path'] == '/methodology/review'
        assert preview['intent']['kind'] == 'analysis' and preview['intent']['empirical_required'] is True
        assert preview['phase'] == 'metadata'
        assert preview['next_actions_section']['path'] == '/methodology/review/next_actions'
        if ceiling >= 16384:
            relation = preview['relations'][0]
            assert relation['id'] == canonical['relations'][0]['id']
            assert relation['semantic_scope'] == 'binary_join_predicate_only'
            assert relation['status'] == 'observed'
            assert relation['definition_section']['path'] == '/methodology/review/relations/0/definition'
            assert preview['empirical_checks'][0]['id'] == canonical['empirical_checks'][0]['id']
        if ceiling == 32768:
            ready = preview['next_actions'][0]
            assert ready['name'] == 'validate_join'
            assert ready['arguments']['definition'] == canonical['next_actions'][0]['arguments']['definition']
        # Definitions are exact canonical sections, independently readable from
        # the authorized receipt; the source handler never runs a second time.
        page = delivery.read({'result_id': original.call_id,
            'path': '/methodology/review/relations/0/definition', 'fields': ['keys'], 'limit': 1})
        assert page['content']['keys'] == canonical['relations'][0]['definition']['keys']
        assert runtime.store.get_call(original.call_id) == before
        assert calls == [{}] and original.methodology['review'] == canonical
    finally:
        runtime.store.close()


@pytest.mark.parametrize('ceiling', [4096, 16384])
def test_minimal_receipt_frame_defers_headers_that_cannot_fit_without_losing_canonical_access(ceiling):
    header = {f'field_{index}': 'Observed metadata ' * 8 for index in range(180)}
    review = review_fixture()
    registry = Registry()
    registry.register(Capability('fixture.read', 'Observe retained metadata', lambda args, ctx:
        Result(data={'status': 'valid', 'capitalization': header}, methodology={
            'phase': 'observation', 'human_decisions_unchanged': True,
            'capitalization': header, 'review': review})))
    runtime = Runtime(registry)
    policy = ContextPolicy(max_single_tool_tokens=ceiling, unknown_context_tool_tokens=min(ceiling, 16384))
    delivery = install_result_delivery(runtime, budget=TurnBudget(total=258400, policy=policy))
    try:
        original = runtime.call('fixture.read', {})
        immutable = deepcopy(runtime.store.get_call(original.call_id))
        projected = delivery.project('fixture.read', {}, original)
        assert projected.ok and projected.data['status'] == 'valid'
        assert delivery._wire_count(projected.to_dict()).value <= ceiling
        assert projected.delivery['complete'] is False
        assert projected.data['section']['path'] == '/data'
        assert projected.methodology['section']['path'] == '/methodology'
        assert projected.methodology['human_decisions_unchanged'] is True
        assert projected.methodology['review']['intent']['empirical_required'] is True
        page = delivery.read({'result_id': original.call_id, 'path': '/data/capitalization',
                              'fields': ['field_179'], 'limit': 1})
        assert page['content'] == {'field_179': header['field_179']}
        assert runtime.store.get_call(original.call_id) == immutable
    finally:
        runtime.store.close()
