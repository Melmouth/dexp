"""Regressions for the three-turn reader/admission incident; no external I/O."""
import asyncio
import json

import pytest

from harness.context import TurnBudget
from harness.context.results import install_result_delivery
from harness.core import Capability, Registry, Result, Runtime
from harness.product.native_events import project_mcp_result
from harness.transports.approval import MCPActionGate


def rig(value, used):
    registry = Registry()
    registry.register(Capability('fixture.read', 'Read retained local fixture', lambda args, ctx: {'sql': value}))
    runtime = Runtime(registry)
    original = runtime.call('fixture.read', {})
    budget = TurnBudget(total=258400)
    budget.observe(used)
    delivery = install_result_delivery(runtime, budget=budget)
    return runtime, original, budget, delivery


@pytest.mark.parametrize('used,requested,length', [(224236, 6000, 2074), (245899, 600, 600)])
def test_reader_uses_its_own_reserved_reply_near_the_context_boundary(used, requested, length):
    runtime, original, budget, delivery = rig('q' * length, used)
    before = budget.snapshot()
    token = delivery.begin()
    try:
        assert budget.snapshot().available == 0
        assert delivery._limit() == before.available
        page = delivery.read({'result_id': original.call_id, 'path': '/data/sql', 'limit': requested})
        assert page['content'] == 'q' * length and page['returned'] == length
        delivered = delivery.project('harness.read_result', {}, Result(data=page))
        assert delivered.ok and budget.snapshot().used <= before.input_limit
    finally:
        delivery.end(token)
        runtime.store.close()


def test_unicode_reader_reservations_remain_isolated_during_parallel_reads():
    value = 'é🦊漢' * 4000
    runtime, original, budget, delivery = rig(value, 180000)
    async def scenario():
        ready = asyncio.Event()
        count = 0
        async def read():
            nonlocal count
            token = delivery.begin()
            try:
                count += 1
                if count == 2:
                    ready.set()
                await ready.wait()
                page = delivery.read({'result_id': original.call_id, 'path': '/data/sql', 'limit': 6000})
                assert page['content'] == value[:page['returned']] and page['next_offset'] == page['returned']
                projected = delivery.project('harness.read_result', {}, Result(data=page))
                assert delivery._wire_count(projected.to_dict()).value <= 32768
                return page['returned']
            finally:
                delivery.end(token)
        assert all(result > 0 for result in await asyncio.gather(read(), read()))
    try:
        asyncio.run(scenario())
        assert budget.snapshot().reserved == 0
    finally:
        runtime.store.close()


def test_preallocation_context_refusal_is_visible_without_a_fabricated_execution():
    seen = []
    registry = Registry()
    registry.register(Capability('fixture.read', 'Read', lambda args, ctx: seen.append(args)))
    runtime = Runtime(registry)
    budget = TurnBudget(total=258400)
    budget.observe(249404)
    install_result_delivery(runtime, budget=budget)
    gate = MCPActionGate(runtime, transport='stdio')
    try:
        refusal = asyncio.run(gate.execute('fixture.read', {'private': 'PRIVATE_ARGUMENT'}, None))
        assert not refusal.ok and refusal.error.code == 'context_result_budget_exceeded'
        assert refusal.delivery['mode'] == 'admission_refused' and refusal.delivery['handler_executed'] is False
        assert not refusal.call_id and not refusal.run_id and seen == []
        assert runtime.store._connection.execute('SELECT count(*) FROM calls').fetchone()[0] == 0
        events = project_mcp_result('harness', 'fixture_read', {'structuredContent': refusal.to_dict()},
            canonical_runtime_events=True, native_call_id='native-refusal')
        assert len(events) == 1 and events[0][0] == 'tool.completed'
        assert events[0][1]['status'] == 'failed' and events[0][1]['call_allocated'] is False
        assert events[0][1]['code'] == 'context_result_budget_exceeded'
        assert 'PRIVATE' not in json.dumps(events)
    finally:
        runtime.store.close()
