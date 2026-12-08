"""Cached KM observations are reprojected without touching source payloads."""
import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from harness.core import ActionContext, AuthorizationPolicy, Capability, Registry, Result, Runtime
from harness.knowledge.assistance import prepare
from harness.product.knowledge_delivery import project_delivery, project_intercept
from harness.transports.approval import MCPActionGate

from test_tool_methodology import base_system, context, observed, system  # noqa: F401


def versions(observed, *, publish):
    authority, _, _, _, ctx, report = observed
    service = authority.service('space')
    offer = prepare(service, report, call_id='ancestor-control', context=ctx)
    first = service.propose_assisted(offer['assistance_id'], idempotency_key='ancestor', context=ctx)
    accepted = service.decide(first['id'], decision='accept', expected_revision=first['state_revision'],
        version_id=first['version_id'], idempotency_key='accept-ancestor',
        context=authority.context('alice', 'space'))
    current = service.revise(first['id'], content={**first['content'], 'cardinality': 'N:1'},
        version_id=first['version_id'], expected_revision=accepted['state_revision'],
        idempotency_key='new-definition', context=ctx)
    if publish:
        current = service.decide(current['id'], decision='accept', expected_revision=current['state_revision'],
            version_id=current['version_id'], idempotency_key='accept-current',
            context=authority.context('alice', 'space'))
        service.certify(current['id'], expected_revision=current['state_revision'],
            version_id=current['version_id'], idempotency_key='publish-current',
            context=authority.context('steward', 'space'))
    current = service.get(first['id'], context=ctx)
    assert current['relation_cardinality']['status'] == 'previous_version'
    return first, current


def wrapped(item, shape):
    if shape == 'item':
        return item
    if shape == 'items':
        return {'items': [item], 'total': 1, 'next_cursor': None}
    if shape == 'batch':
        return {'results': [{'query': 'supplier', 'result': {'items': [item], 'total': 1}}]}
    return {'knowledge': item, 'rows': [[deepcopy(item)]]}


def unwrapped(value, shape):
    if shape == 'item':
        return value
    if shape == 'items':
        return value['items'][0]
    if shape == 'batch':
        return value['results'][0]['result']['items'][0]
    return value['knowledge']


@pytest.mark.parametrize('shape', ['item', 'items', 'batch', 'embedded'])
def test_cached_read_drops_private_ancestor_observation_and_keeps_opaque_rows(observed, shape):
    authority, store, _, binding, _, _ = observed
    _, current = versions(observed, publish=True)
    payload = wrapped(current, shape)
    original = deepcopy(payload)
    name = 'data.query' if shape == 'embedded' else 'legacy.km_list'
    calls = []
    registry = Registry()
    registry.register(Capability(name, 'Fixture immutable KM read',
        lambda args, execution: calls.append(1) or Result(data=payload), cache_ttl=60))
    runtime = Runtime(registry)
    runtime.delivery_projection = lambda capability, arguments, result: project_delivery(
        authority, binding, capability, arguments, result)
    gate = MCPActionGate(runtime, transport='stdio')

    async def scenario():
        first = await gate.execute(name, {}, None)
        assert first.ok
        assert unwrapped(first.data, shape)['relation_cardinality']['observation'] is None
        store.share_session(binding['session_id'], 'alice', 'bob', 'reader')
        again = await gate.execute(name, {}, None)
        assert again.ok and again.cached
        assert unwrapped(again.data, shape)['relation_cardinality']['status'] == 'unmeasured'
        if shape == 'embedded':
            assert first.data['rows'] == again.data['rows'] == original['rows']
        if shape == 'batch':
            assert again.data['results'][0]['query'] == 'supplier'
        expected = deepcopy(original)
        unwrapped(expected, shape)['relation_cardinality'] = unwrapped(again.data, shape)['relation_cardinality']
        assert again.data == expected, 'only the cardinality projection changes'

    try:
        asyncio.run(scenario())
        assert calls == [1] and payload == original
        raw = runtime.store._connection.execute('SELECT result FROM calls WHERE capability=?', (name,)).fetchone()[0]
        assert unwrapped(json.loads(raw)['data'], shape)['relation_cardinality']['status'] == 'previous_version'
    finally:
        runtime.store.close()


def test_private_proposal_runtime_replay_rechecks_ancestor_access(observed, monkeypatch):
    authority, _, _, binding, _, _ = observed
    ancestor, current = versions(observed, publish=False)
    service = authority.service('space')
    allowed = service._source_allowed
    revoked = False
    monkeypatch.setattr(service, '_source_allowed', lambda version, ctx:
        allowed(version, ctx) and not (revoked and version['id'] == ancestor['version_id']))
    calls = []
    name = 'legacy.km_add'
    registry = Registry()
    registry.register(Capability(name, 'Fixture recorded proposal',
        lambda args, execution: calls.append(1) or Result(data=current),
        read_only=False, mutation_class='technical', permission='knowledge.propose'))
    runtime = Runtime(registry, grants=['knowledge.propose'],
        authorization=AuthorizationPolicy(technical_capabilities=(name,)))
    runtime.delivery_projection = lambda capability, arguments, result: project_delivery(
        authority, binding, capability, arguments, result)
    gate = MCPActionGate(runtime, transport='stdio', actor_id='alice',
        caller_context=lambda key: ActionContext('alice', binding['task_id'], 'main'))
    class Session:
        pass
    protocol = SimpleNamespace(request_context=SimpleNamespace(session=Session()))

    async def scenario():
        nonlocal revoked
        first = await gate.execute(name, {}, protocol, idempotency_key='once')
        assert first.ok and first.data['relation_cardinality']['status'] == 'previous_version'
        revoked = True
        direct = project_intercept(authority, binding, name, {}, current)
        assert direct['relation_cardinality']['observation'] is None
        replay = await gate.execute(name, {}, protocol, idempotency_key='once')
        assert replay.ok and replay.replayed
        assert replay.data['relation_cardinality']['status'] == 'unmeasured'
        assert replay.data['relation_cardinality']['observation'] is None

    try:
        asyncio.run(scenario())
        assert calls == [1] and current['relation_cardinality']['status'] == 'previous_version'
        raw = runtime.store._connection.execute('SELECT result FROM calls WHERE capability=?', (name,)).fetchone()[0]
        assert json.loads(raw)['data']['relation_cardinality']['status'] == 'previous_version'
    finally:
        runtime.store.close()
