"""Native preflight floors bound concurrent deliveries without resetting history."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from types import SimpleNamespace

import pytest

from harness.context import ContextPolicy, TokenEstimate, TurnBudget
from harness.context.budget import ContextBudgetError
from harness.product.runtime_bridge import MCPBroker


def estimated(value):
    return TokenEstimate(value, 'fixture-conservative-estimate', False)


def test_three_concurrent_maximum_results_share_the_remaining_native_input_space():
    budget = TurnBudget(total=258400)
    budget.update(schemas=estimated(129350), anchor=estimated(1000))
    budget.raise_input_floor(estimated(195654))
    with ThreadPoolExecutor(max_workers=3) as pool:
        reservations = list(pool.map(lambda name: budget.reserve(name, 32768), ['a', 'b', 'c']))
    snapshot = budget.snapshot()
    assert snapshot.used == 195654
    assert sum(item.result_limit for item in reservations) == snapshot.reserved == 56602
    assert sorted(item.result_limit for item in reservations) == [0, 23834, 32768]
    assert snapshot.used + snapshot.reserved == snapshot.input_limit
    zero = next(item for item in reservations if item.result_limit == 0)
    with pytest.raises(ContextBudgetError):
        budget.commit(zero.reservation_id, estimated(32768))
    for item in reservations:
        if item.result_limit:
            budget.commit(item.reservation_id, estimated(item.result_limit))
    final = budget.snapshot()
    assert final.used == final.input_limit and final.available == 0


def test_smaller_native_increment_keeps_floor_history_commits_and_reservations():
    budget = TurnBudget(total=258400)
    budget.update(history=estimated(1000), schemas=estimated(129350))
    budget.raise_input_floor(estimated(195654))
    budget.reserve('delivered', 10000)
    budget.commit('delivered', estimated(8000))
    budget.reserve('in-flight', 4000)
    before = budget.snapshot()
    after = budget.raise_input_floor(estimated(10000))
    assert after == before
    assert after.components['history'] == 1000 and after.components['native_input_floor'] == 195654
    assert after.components['delivered_tools'] == 8000 and after.reserved == 4000
    budget.commit('in-flight', estimated(4000))
    assert budget.snapshot().used == 195654 + 12000


def test_sdk_observation_removes_increment_floor_and_preserves_committed_receipts():
    budget = TurnBudget(total=258400)
    budget.raise_input_floor(estimated(195654))
    budget.reserve('result', 10000)
    budget.commit('result', estimated(8000))
    observed = budget.observe(31772)
    assert 'native_input_floor' not in observed.components
    assert observed.components['delivered_tools'] == 8000 and observed.used == 31772 + 8000
    assert budget.raise_input_floor(estimated(10000)).used == observed.used


def test_unknown_model_window_stays_unknown_after_native_increment():
    budget = TurnBudget(policy=ContextPolicy())
    floor = budget.raise_input_floor(estimated(195654))
    assert floor.total is floor.input_limit is floor.available is None
    assert floor.result_limit == 16384 and floor.exact is False


def test_zero_floor_keeps_unknown_window_and_does_not_invent_exactness():
    budget = TurnBudget()
    baseline = budget.snapshot()
    assert baseline.total is None and baseline.used == 0
    zero = budget.raise_input_floor(estimated(0))
    assert zero.used == baseline.used and zero.total is zero.available is None
    assert zero.exact is False and zero.components['native_input_floor'] == 0


def test_native_estimated_floor_dominates_exact_local_components_without_claiming_exactness():
    budget = TurnBudget(total=258400)
    budget.update(schemas=TokenEstimate(1000, 'qualified-fixture-tokenizer', True))
    assert budget.snapshot().exact is True
    floor = budget.raise_input_floor(estimated(195654))
    assert floor.used == 195654 and floor.exact is False


def test_explicit_complete_api_preflight_rebases_input_and_removes_an_old_native_floor():
    budget = TurnBudget(total=258400)
    budget.raise_input_floor(estimated(195654))
    budget.reserve('result', 10000)
    budget.commit('result', estimated(8000))
    current = budget.observe_preflight(estimated(100000))
    assert current.used == 100000 and current.components['delivered_tools'] == 0
    assert 'native_input_floor' not in current.components


def rig(provider='codex'):
    binding = {'user_id': 'alice', 'workspace_id': 'main', 'binding_id': 'binding', 'task_id': 'task',
        'provider': provider, 'model_context_limit': 258400}
    budget = TurnBudget(total=258400)
    broker = MCPBroker(SimpleNamespace(), SimpleNamespace(), None)
    broker.identities['fixture'] = {'key': broker._key(binding), 'context_budget': budget}
    return binding, budget, broker


def payload(provider='codex'):
    return {'source': provider + '.native.preflight', 'scope': 'native_request_increment',
        'status': 'estimated', 'estimated_input_tokens': 195654,
        'estimate_method': 'fixture-conservative-estimate', 'estimate_exact': False,
        'schemas_included': True, 'sdk_history_included': False, 'max_tokens': 258400}


@pytest.mark.parametrize('provider', ['codex', 'claude'])
def test_bridge_native_internal_preflight_raises_floor_without_resetting_receipts(provider):
    binding, budget, broker = rig(provider)
    budget.reserve('result', 10000)
    budget.commit('result', estimated(8000))
    broker.update_context_budget(binding, 'internal.context', payload(provider))
    assert budget.snapshot().used == 195654 + 8000
    broker.update_context_budget(binding, 'internal.context', {**payload(provider), 'estimated_input_tokens': 10000})
    assert budget.snapshot().used == 195654 + 8000
    broker.update_context_budget(binding, 'context.usage', {'used_tokens': 31772, 'max_tokens': 258400})
    assert budget.snapshot().used == 31772 + 8000
    assert 'native_input_floor' not in budget.snapshot().components


@pytest.mark.parametrize('change', [{'source': 'hook'}, {'source': 'claude.native.preflight'},
    {'scope': 'request'}, {'status': 'blocked'}, {'sdk_history_included': True},
    {'schemas_included': False}, {'estimated_input_tokens': True}, {'estimated_input_tokens': -1},
    {'estimated_input_tokens': 2**53}, {'estimate_exact': 'false'}, {'estimate_method': 'x' * 161}])
def test_bridge_ignores_untrusted_or_malformed_native_increment_metadata(change):
    binding, budget, broker = rig()
    before = deepcopy(budget.snapshot())
    broker.update_context_budget(binding, 'internal.context', {**payload(), **change})
    assert budget.snapshot() == before


def ordered_payload(sequence=1, count=100, used=1000, **changes):
    value={'source':'codex.native.last','model_id':'fixture-model','used_tokens':used,'max_tokens':258400,
        'context_observation':{'task_id':'task','binding_id':'binding','provider':'codex',
            'model_id':'fixture-model','sequence':sequence,'generation':str(count),
            'thread_id':'thread','cumulative_input_tokens':count}}
    value['context_observation'].update(changes)
    return value


@pytest.mark.parametrize('change',[{'task_id':'foreign'},{'binding_id':'foreign'},{'provider':'claude'},
    {'model_id':'foreign'},{'sequence':True},{'sequence':1},{'generation':'100'},
    {'thread_id':'foreign'},{'cumulative_input_tokens':99}])
def test_ordered_native_observations_ignore_foreign_duplicate_and_late_counts_without_releasing_receipts(change):
    binding,budget,broker=rig()
    binding['selection']={'model_id':'fixture-model'}
    broker.update_context_budget(binding,'context.usage',ordered_payload())
    budget.reserve('a'*32,1000);budget.commit('a'*32,estimated(500))
    before=budget.snapshot()
    stale=ordered_payload(2,200,100)
    stale['context_observation'].update(change)
    stale['acknowledged_delivery_ids']=['a'*32]
    broker.update_context_budget(binding,'context.usage',stale)
    assert budget.snapshot()==before
    current=ordered_payload(2,200,2000)
    current['acknowledged_delivery_ids']=['a'*32]
    broker.update_context_budget(binding,'context.usage',current)
    assert budget.snapshot().used==2000 and budget.snapshot().components['delivered_tools']==0


def test_late_count_cannot_free_capacity_without_qualified_compaction_boundary():
    binding,budget,broker=rig()
    binding['selection']={'model_id':'fixture-model'}
    broker.update_context_budget(binding,'context.usage',ordered_payload(1,100,5000))
    broker.update_context_budget(binding,'context.usage',ordered_payload(2,200,1000))
    assert budget.snapshot().used==5000
    budget.reserve('a'*32,1000);budget.commit('a'*32,estimated(500))
    broker.update_context_budget(binding,'context.compaction',{'status':'compacting'})
    budget.reserve('b'*32,1000);budget.commit('b'*32,estimated(700))
    broker.update_context_budget(binding,'context.compaction',{'status':'compacting'})
    broker.update_context_budget(binding,'context.compaction',{'status':'awaiting_update'})
    broker.update_context_budget(binding,'context.usage',ordered_payload(2,200,100))
    assert budget.snapshot().used==6200
    broker.update_context_budget(binding,'context.usage',ordered_payload(3,300,2000))
    assert budget.snapshot().used==2700
    assert budget.snapshot().components['delivered_tools']==700


def test_unqualified_native_protocol_cannot_clear_estimated_floor_or_retire_receipts():
    binding,budget,broker=rig()
    budget.raise_input_floor(estimated(10000))
    budget.reserve('a'*32,1000);budget.commit('a'*32,estimated(500))
    broker.update_context_budget(binding,'context.usage',{'source':'codex.native.last',
        'used_tokens':1000,'acknowledged_delivery_ids':['a'*32]})
    assert budget.snapshot().used==10500
    assert budget.snapshot().components['delivered_tools']==500


def test_old_native_binding_uses_only_the_profile_model_resolved_by_the_server():
    binding,budget,broker=rig()
    budget.raise_input_floor(estimated(10000))
    broker.update_context_budget(binding,'context.usage',ordered_payload())
    assert budget.snapshot().used==10000
    binding['effective_context_model_id']='fixture-model'
    broker.update_context_budget(binding,'context.usage',ordered_payload())
    assert budget.snapshot().used==1000
    foreign=ordered_payload(2,200,10,model_id='foreign-model')
    broker.update_context_budget(binding,'context.usage',foreign)
    assert budget.snapshot().used==1000
