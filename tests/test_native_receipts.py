"""Only exact native delivery copies cross a qualified generation fence."""
from copy import deepcopy

import pytest

from harness.context import TurnBudget, TokenEstimate
from harness.context.results import install_result_delivery
from harness.core import Capability, Registry, Runtime
from harness.product.native_receipts import NativeReceiptTracker


def tracker(provider='codex'):
    return NativeReceiptTracker(provider, version='codex-cli 0.167.0', qualified=True)


def result(identifier, **changes):
    return {'structuredContent': {'ok': True, 'data': {},
        'run_id': '1' * 32, 'call_id': '2' * 32,
        'delivery': {'context_delivery_id': identifier}, **changes}}


def observation(count, **changes):
    return {'threadId': 'native-thread', 'tokenUsage': {'total': {'inputTokens': count}}, **changes}


def test_only_completions_before_the_previous_distinct_input_generation_are_acknowledged():
    t = tracker()
    t.completed('harness', result('a' * 32))
    assert t.observe(observation(100)) == []
    t.completed('harness', result('b' * 32))
    assert t.observe(observation(100)) == []
    assert t.observe(observation(99)) == []
    assert t.observe(observation(200)) == ['a' * 32]
    assert t.observe(observation(300)) == ['b' * 32]
    assert t.observe(observation(400)) == []
    t.completed('harness', result('a' * 32))
    assert t.observe(observation(500)) == []
    assert t.observe(observation(600)) == []


@pytest.mark.parametrize('foreign', [
    ('other', result('a' * 32)), ('harness', {**result('a' * 32), 'isError': True}),
    ('harness', {'structuredContent': {'ok': True, 'data': {'delivery': {'context_delivery_id': 'a' * 32}}}}),
    ('harness', result('not-a-valid-delivery')), ('harness', {'isError': True}),
])
def test_foreign_incoherent_nested_or_malformed_results_never_acknowledge_a_receipt(foreign):
    t = tracker()
    t.completed(*foreign)
    assert t.observe(observation(100)) == t.observe(observation(200)) == []


@pytest.mark.parametrize('params', [observation(True), observation(-1), observation(2**53),
    {'threadId': 'native-thread', 'tokenUsage': {'last': {'inputTokens': 200}}},
    observation(200, threadId='different-thread'), {}])
def test_ambiguous_or_foreign_usage_does_not_advance_the_generation_fence(params):
    t = tracker()
    t.completed('harness', result('a' * 32))
    assert t.observe(observation(100)) == []
    assert t.observe(params) == []
    assert t.observe(observation(300)) == ['a' * 32]


def test_unqualified_protocol_retains_all_conservative_charges():
    for t in (NativeReceiptTracker(), NativeReceiptTracker(version='codex-cli future', qualified=True)):
        t.completed('harness', result('a' * 32))
        assert t.observe(observation(100)) == t.observe(observation(200)) == []
        assert t.status == 'deferred_unqualified_protocol'


def test_a_failed_canonical_delivery_is_input_too_but_not_a_preallocation_refusal():
    t = tracker()
    t.completed('harness', {**result('a' * 32, ok=False, error={'code': 'execution_failed'}), 'isError': True})
    t.completed('harness', result('b' * 32, ok=False, run_id='', call_id='',
        delivery={'mode': 'admission_refused', 'context_delivery_id': 'b' * 32}))
    assert t.observe(observation(100)) == []
    assert t.observe(observation(200)) == ['a' * 32]
    assert t.observe(observation(300)) == []


def test_claude_requires_distinct_qualified_assistant_message_generations():
    t = tracker('claude')
    t.completed('harness', result('a' * 32))
    assert t.observe_generation('msg-first') == []
    assert t.observe_generation('msg-first') == []
    assert t.observe_generation('msg-next') == ['a' * 32]
    assert t.observe_generation('msg-next') == []


@pytest.mark.parametrize('provider',['codex','claude'])
def test_context_observation_is_bound_to_a_distinct_qualified_generation(provider):
    t=tracker(provider)
    binding={'binding_id':'binding','task_id':'task'}
    assert t.context_observation(binding,'model') is None
    def observe(index):
        return t.observe(observation(index*100)) if provider=='codex' else t.observe_generation('message-'+str(index))
    observe(1)
    first=t.context_observation(binding,'model')
    assert first['sequence']==1 and first['provider']==provider
    assert first['model_id']=='model' and first['task_id']=='task' and first['binding_id']=='binding'
    observe(1)
    assert t.context_observation(binding,'model') is None
    observe(2)
    assert t.context_observation(binding,'model')['sequence']==2


def test_replayed_canonical_results_have_distinct_ephemeral_receipts_and_stable_views():
    registry = Registry()
    registry.register(Capability('fixture.read', 'Retained result', lambda args, ctx: {'sql': 'x' * 20000}))
    runtime = Runtime(registry)
    original = runtime.call('fixture.read', {})
    before = deepcopy(runtime.store.get_call(original.call_id))
    budget = TurnBudget(total=258400)
    delivery = install_result_delivery(runtime, budget=budget)
    try:
        first = delivery.project('fixture.read', {}, original)
        second = delivery.project('fixture.read', {}, original)
        first_id = first.delivery['context_delivery_id']
        second_id = second.delivery['context_delivery_id']
        assert first_id != second_id and first.call_id == second.call_id == original.call_id
        assert first.delivery['view_sha256'] == second.delivery['view_sha256']
        assert first.delivery['view_sha256'] == first.delivery['read_arguments']['view_sha256']
        assert runtime.store.get_call(original.call_id) == before
        assert original.delivery is None
        before_used = budget.snapshot().used
        first_size = delivery._wire_count(first.to_dict()).value
        budget.acknowledge_deliveries([first_id, 'f' * 32, first_id])
        assert budget.snapshot().used == before_used - first_size
        assert budget.snapshot().components['delivered_tools'] == delivery._wire_count(second.to_dict()).value
        assert budget.acknowledge_deliveries([first_id]).used == budget.snapshot().used
    finally:
        runtime.store.close()


def test_acknowledgements_cannot_retire_an_in_flight_reservation_or_unknown_id():
    budget = TurnBudget(total=258400)
    budget.reserve('a' * 32, 1000)
    assert budget.acknowledge_deliveries(['a' * 32, 'b' * 32]).reserved == 1000
    budget.commit('a' * 32, TokenEstimate(500, 'fixture', False))
    assert budget.acknowledge_deliveries(['a' * 32]).used == 0


def test_three_incident_turns_keep_only_generation_fenced_unacknowledged_copies():
    # Recorded-size regression: the third turn formerly retained every copy,
    # rejected both SQL reads and then could not admit knowledge discovery.
    # SDK counts below are fixture inputs, not independent provider billing.
    turns = [(194742, [31640, 33757, 34351, 37553, 39805, 41193, 42195, 44714, 45492, 47561, 48030, 48575]),
        (205518, [53286, 57157, 57989, 60195]),
        (205487, [65795, 67995, 70390, 72872, 74600, 76372, 77751, 81696, 84498, 84781, 87222, 87487])]
    sizes = [17598, 19925, 20313, 11605, 14653, 8243, 29639, 20564, 8000, 17514, 4000, 4000]
    for floor, observations in turns:
        budget = TurnBudget(total=258400)
        budget.raise_input_floor(TokenEstimate(floor, 'fixture-conservative', False))
        t = tracker()
        for index, used in enumerate(observations):
            identifier = format(index + 1, '032x')
            allocated = budget.reserve(identifier)
            assert allocated.result_limit >= sizes[index]
            budget.commit(identifier, TokenEstimate(sizes[index], 'fixture-wire-estimate', False))
            t.completed('harness', result(identifier))
            acknowledged = t.observe(observation(1000 * (index + 1)))
            budget.observe(used)
            budget.acknowledge_deliveries(acknowledged)
            assert budget.snapshot().components['delivered_tools'] == sizes[index]
        assert budget.snapshot().available > 100000
