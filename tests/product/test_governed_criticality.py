"""Criticality uses the existing KM proposal and human validation lifecycle."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import asyncio

import pytest

from harness.core import ActionContext, AuthorizationPolicy, Capability, Registry, Runtime
from harness.knowledge import KnowledgeError
from harness.product.capability_pipeline import ProductCapabilityComposer
from harness.product.tool_methodology import _quality_criticality
from harness.transports.approval import MCPActionGate
from test_tool_methodology import base_system, system  # noqa: F401

ARGS = {'db': 'business', 'schema_name': 'main', 'table_name': 'orders',
        'impact': 'Une défaillance de ce référentiel compromet l’attribution des factures.', 'dependents': 3}


def proposed(system, key='criticality'):
    authority, _, _, binding = system
    handled, item = authority.intercept(binding, 'legacy.quality_set_spof', ARGS, key)
    assert handled
    return item


def quality(system, binding=None):
    authority, _, _, default = system
    return _quality_criticality(authority, binding or default, 'legacy.quality_score', {
        'format': 'tool_result', 'family': 'quality', 'data': {'reports': [{
            'db': 'business', 'schema': 'main', 'table': 'orders', 'is_spof': False,
            'spof_impact': '', 'anomalies': [], 'global_score': 67}]}})


def test_criticality_is_a_private_idempotent_warning_not_an_accepted_rule(system):
    authority, _, _, binding = system
    item = proposed(system)
    assert item['kind'] == 'annotation' and item['category'] == 'warning'
    assert item['acceptance_status'] == 'proposed' and item['certification_status'] == 'none'
    assert item['scope']['resource'] == 'data://business/main/orders'
    assert item['provenance']['criticality']['dependents'] == 3
    assert item['content'] == ARGS['impact']
    again = proposed(system)
    assert again['id'] == item['id'] and again['version_id'] == item['version_id']
    assert quality(system).data['data']['reports'][0]['is_spof'] is False
    with pytest.raises(KnowledgeError):
        authority.intercept({**binding, 'role': 'subagent'}, 'legacy.quality_set_spof', ARGS, 'child')


def test_only_accepted_authorized_criticality_is_used_and_scores_remain_measured(system):
    authority, _, _, binding = system
    item = proposed(system)
    human = authority.context(binding['user_id'], binding['workspace_id'])
    accepted = authority.service('space').decide(item['id'], decision='accept',
        expected_revision=item['state_revision'], version_id=item['version_id'],
        idempotency_key='accept', context=human)
    result = quality(system)
    report = result.data['data']['reports'][0]
    assert report['is_spof'] and report['spof_impact'] == ARGS['impact']
    assert report['global_score'] == 67
    assert result.data['knowledge_dependencies'][0]['version_id'] == accepted['version_id']
    authority.service('space').certify(accepted['id'], expected_revision=accepted['state_revision'],
        idempotency_key='certify', context=authority.context('steward', 'space'))
    # A different actor receives a sanitized provenance DTO. Read-side resolution
    # still uses the exact authorized canonical version, never a proposal.
    bob = {**binding, 'user_id': 'bob', 'session_id': '', 'task_id': ''}
    shared = quality(system, bob)
    assert shared.data['data']['reports'][0]['is_spof'] is True
    assert shared.data['knowledge_dependencies'][0]['personal'] is False


def test_product_composition_bypasses_chat_consent_but_never_the_km_authority(system, tmp_path):
    authority, _, _, binding = system
    invocations = []
    original = Capability('legacy.quality_set_spof', 'Legacy criticality',
        lambda arguments, context: invocations.append(arguments), permission='legacy',
        read_only=False, mutation_class='knowledge', input_schema={
            'type': 'object', 'properties': {k: {'type': 'integer' if k == 'dependents' else 'string'} for k in ARGS},
            'required': list(ARGS), 'additionalProperties': False})
    composer = ProductCapabilityComposer(binding, authority, None, None, '', lambda *args: None)
    cap = composer.build(original).capability
    assert cap.permission == 'knowledge.propose' and cap.mutation_class == 'technical'
    assert cap.semantics.role == 'proposal' and cap.prepare_action is None
    registry = Registry(); registry.register(cap)
    from harness.persistence import migration_context
    from harness.core import Store
    with migration_context():
        store = Store(tmp_path / 'runtime.sqlite3'); store.close()
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite3', grants=['knowledge.propose'],
        authorization=AuthorizationPolicy(technical_capabilities=(cap.name,)))
    gate = MCPActionGate(runtime, transport='stdio', actor_id='alice', caller_context=lambda key: ActionContext('alice', 'scope', 'main'))
    class Session:
        pass
    result = asyncio.run(gate.execute(cap.name, ARGS,
        SimpleNamespace(request_context=SimpleNamespace(session=Session())), idempotency_key='spof-without-chat-consent'))
    assert result.ok and result.data['acceptance_status'] == 'proposed'
    assert not invocations
    with runtime.store._lock:
        assert runtime.store._connection.execute('SELECT count(*) FROM action_authorizations').fetchone()[0] == 0
    runtime.store.close()
