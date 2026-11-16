"""Backend work shares its parent envelope, never the parent's permissions."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from harness.context import ContextPolicy, TokenCounter, TokenEstimate, TurnBudget
from harness.context.results import install_result_delivery
from harness.core import ActionContext, Capability, Registry, Runtime, StoreError
from harness.transports.approval import MCPActionGate


class Session:
    pass


def build(tmp_path, *, child=None, maximum=5900, total=10000, result_bytes=1000000):
    effects = []
    def write(arguments, execution):
        effects.append(arguments)
        return child(arguments, execution) if child else {'saved': True}
    registry = Registry()
    registry.register(Capability('fixture.read', 'Observed fact', lambda args, ctx: {'observed': True},
        permission='read'))
    registry.register(Capability('fixture.propose', 'Prepared proposal', write,
        read_only=False, permission='write'))
    runtime = Runtime(registry, tmp_path / 'runtime.db', grants={'read', 'write'},
        max_result_bytes=result_bytes)
    policy = ContextPolicy(max_single_tool_tokens=maximum, unknown_context_tool_tokens=maximum,
        output_reserve_tokens=0, safety_margin_tokens=0, tool_response_reserve_tokens=0)
    budget = TurnBudget(total=total, counter=TokenCounter(), policy=policy)
    service = install_result_delivery(runtime, counter=budget.counter, budget=budget)
    gate = MCPActionGate(runtime, transport='stdio', actor_id='alice',
        caller_context=lambda key: ActionContext('alice', 'prepared-task:' + str(key)))
    context = SimpleNamespace(request_context=SimpleNamespace(session=Session()))
    return SimpleNamespace(runtime=runtime, budget=budget, service=service, gate=gate,
        context=context, effects=effects)


@pytest.mark.parametrize('result_bytes', [1000000, 1000])
def test_parent_capacity_admits_internal_proposal_and_charges_only_delivered_envelope(tmp_path, result_bytes):
    app = build(tmp_path, child=lambda args, ctx: {'saved': True, 'proof': 'x' * 15000},
        result_bytes=result_bytes)
    app.budget.observe_preflight(TokenEstimate(4500, 'input', True))
    children, notes = [], {}
    def projection(name, arguments, result):
        return replace(result, methodology=notes[result.call_id]) if result.call_id in notes else result
    app.runtime.delivery_projection = projection
    async def observer(name, arguments, result, execute):
        assert name == 'fixture.read'
        # The former recursive execute() cannot acquire a second minimum-sized
        # reservation: the parent owns all 5,500 available tokens already.
        assert app.budget.snapshot().available == 0
        saved = await execute('fixture.propose', {'fact': 'established'}, 'one-fact')
        children.append(saved)
        assert saved.ok and saved.data['proof'] == 'x' * 15000
        notes[result.call_id] = {'proposal': {'call_id': saved.call_id, 'ok': saved.ok}}
        return result
    app.gate.result_observer = observer
    try:
        response = asyncio.run(app.gate.execute('fixture.read', {}, app.context))
        assert response.ok and len(app.effects) == 1
        assert app.runtime.store.get_call(children[0].call_id)['result']['data']['proof'] == 'x' * 15000
        assert 'x' * 100 not in str(response.to_dict())
        assert app.budget.snapshot().reserved == 0
        assert app.budget.snapshot().components['delivered_tools'] == app.service._wire_count(response.to_dict()).value
    finally:
        app.runtime.store.close()


def test_prepared_proposal_keeps_permission_and_idempotency_checks(tmp_path):
    app = build(tmp_path)
    children = []
    async def observer(name, arguments, result, execute):
        denied = await execute('fixture.propose', {}, 'one-fact')
        children.append(denied)
        assert not denied.ok and denied.error.code == 'permission_denied'
        assert app.effects == []
        app.runtime.grants = app.runtime.grants | {'write'}
        first = await execute('fixture.propose', {}, 'one-fact')
        replay = await execute('fixture.propose', {}, 'one-fact')
        assert first.ok and replay.ok and replay.replayed
        assert replay.call_id == first.call_id and len(app.effects) == 1
        children.extend([first, replay])
        return result
    app.runtime.grants = app.runtime.grants - {'write'}
    app.gate.result_observer = observer
    try:
        response = asyncio.run(app.gate.execute('fixture.read', {}, app.context))
        assert response.ok and len(children) == 3
    finally:
        app.runtime.store.close()


def test_prepared_proposal_rechecks_authority_after_committed_effect(tmp_path):
    app = build(tmp_path, child=lambda args, ctx: {'saved': True, 'private': 'SECRET BODY'})
    children = []
    def authority(name, arguments):
        if name == 'fixture.propose' and app.effects:
            raise StoreError('authorization_changed', 'Permissions changed')
    async def observer(name, arguments, result, execute):
        saved = await execute('fixture.propose', {}, 'one-fact')
        children.append(saved)
        assert not saved.ok and saved.error.code == 'authorization_changed'
        assert saved.delivery['receipt_available'] is True
        assert 'SECRET BODY' not in str(saved.to_dict())
        return result
    app.gate.validate_authority = authority
    app.gate.result_observer = observer
    try:
        response = asyncio.run(app.gate.execute('fixture.read', {}, app.context))
        assert response.ok and len(app.effects) == 1
        assert app.runtime.store.get_call(children[0].call_id)['result']['ok'] is True
    finally:
        app.runtime.store.close()


def test_stored_prepared_receipt_is_resolved_before_business_identity_projection(tmp_path):
    """The shared KM projection requires real IDs, not a storage descriptor."""
    app = build(tmp_path, result_bytes=1000, child=lambda args, ctx: {
        'id': 'a' * 32, 'version_id': 'b' * 32, 'proof': 'private-proof ' * 1500})
    children = []
    def projection(name, arguments, result):
        if name == 'fixture.propose':
            if 'id' not in result.data or 'version_id' not in result.data:
                raise StoreError('knowledge_delivery_invalid', 'Knowledge identity cannot be verified')
            return replace(result, data={key: result.data[key] for key in ('id', 'version_id')})
        return result
    async def observer(name, arguments, result, execute):
        saved = await execute('fixture.propose', {}, 'one-fact')
        children.append(saved)
        assert saved.ok and saved.data == {'id': 'a' * 32, 'version_id': 'b' * 32}
        return result
    app.runtime.delivery_projection = projection
    app.gate.result_observer = observer
    try:
        response = asyncio.run(app.gate.execute('fixture.read', {}, app.context))
        assert response.ok and len(app.effects) == 1
        assert 'private-proof' not in str(children[0].to_dict())
        assert app.runtime.store.get_call(children[0].call_id)['result']['data']['proof'].startswith('private-proof')
        assert app.budget.snapshot().reserved == 0
    finally:
        app.runtime.store.close()


def test_parent_reservation_shrink_refuses_prepared_effect_before_execution(tmp_path):
    app = build(tmp_path)
    children = []
    async def observer(name, arguments, result, execute):
        app.budget.observe_preflight(TokenEstimate(9000, 'updated-input', True))
        denied = await execute('fixture.propose', {}, 'one-fact')
        children.append(denied)
        assert not denied.ok and denied.error.code == 'context_result_budget_exceeded'
        assert denied.delivery['handler_executed'] is False and not denied.call_id
        return result
    app.gate.result_observer = observer
    try:
        asyncio.run(app.gate.execute('fixture.read', {}, app.context))
        assert len(children) == 1 and app.effects == []
        assert app.budget.snapshot().reserved == 0
    finally:
        app.runtime.store.close()


def test_prepared_callback_without_parent_uses_own_context_admission(tmp_path):
    app = build(tmp_path)
    callbacks = []
    async def observer(name, arguments, result, execute):
        callbacks.append(execute)
        return result
    app.gate.result_observer = observer
    async def scenario():
        first = await app.gate.execute('fixture.read', {}, app.context)
        assert first.ok
        app.budget.observe_preflight(TokenEstimate(9000, 'full-input', True))
        denied = await callbacks[0]('fixture.propose', {}, 'one-fact')
        assert not denied.ok and denied.error.code == 'context_result_budget_exceeded'
        assert app.effects == []
        app.budget.observe_preflight(TokenEstimate(0, 'compacted-input', True))
        accepted = await callbacks[0]('fixture.propose', {}, 'one-fact')
        assert accepted.ok and len(app.effects) == 1
        assert len(callbacks) == 1  # No observer recursion.
        assert accepted.delivery['context_delivery_id'] != first.delivery['context_delivery_id']
        assert app.budget.snapshot().reserved == 0
    try:
        asyncio.run(scenario())
    finally:
        app.runtime.store.close()


def test_inherited_context_cannot_reuse_a_failed_parent_delivery(tmp_path):
    app = build(tmp_path)
    async def scenario():
        release = asyncio.Event()
        tasks = []
        async def observer(name, arguments, result, execute):
            async def later():
                await release.wait()
                return await execute('fixture.propose', {}, 'one-fact')
            tasks.append(asyncio.create_task(later()))
            raise StoreError('observer_failed', 'Parent delivery failed')
        app.gate.result_observer = observer
        parent = await app.gate.execute('fixture.read', {}, app.context)
        assert not parent.ok and parent.error.code == 'observer_failed'
        release.set()
        child = await tasks[0]
        assert child.ok and len(app.effects) == 1
        assert child.delivery['context_delivery_id'] != parent.delivery['context_delivery_id']
        assert app.budget.snapshot().reserved == 0
    try:
        asyncio.run(scenario())
    finally:
        app.runtime.store.close()
