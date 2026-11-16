"""Context size accounting is model-aware, local and atomic across parallel tools."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
from types import SimpleNamespace

import pytest

from harness.context import (BudgetCounter,TokenCounter,TokenEstimate,register_tokenizer,ContextPolicy,
    DeliveryBudget,TurnBudget,ContextBudgetError,model_context_tokens)
from harness.product.config import ProductConfig


def exact_counter():return BudgetCounter('fixture-character-model',tokenizer=lambda text:list(text),method='fixture-local-character-tokenizer')


def small_policy(**values):
    return ContextPolicy(max_single_tool_tokens=values.pop('max_single_tool_tokens',300),
        unknown_context_tool_tokens=values.pop('unknown_context_tool_tokens',50),
        output_reserve_tokens=0,safety_margin_tokens=0,tool_response_reserve_tokens=0,**values)


@pytest.mark.parametrize('value',['texte français éèà','漢字とひらがな','🙂🧬','SELECT sku_id, SUM(net_amount) FROM invoices GROUP BY sku_id',
    'cfe329c784c249ea94034afb289b693f',{'properties':{'nom':{'type':'string'}},'required':['nom']}])
def test_unknown_tokenizers_use_labelled_utf8_estimates_instead_of_universal_character_ratio(value):
    counted=TokenCounter('unknown-model').count(value)
    raw=value if isinstance(value,str) else json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    assert not counted.exact and 'conservative-estimate' in counted.method
    assert counted.value>=len(raw.encode('utf-8'))
    assert counted.value!=len(raw)//4


def test_exact_count_requires_a_qualified_model_local_tokenizer_and_counts_actual_serialization():
    register_tokenizer('qualified-fixture-v1',lambda text:list(text),method='qualified-fixture-v1-local')
    counter=BudgetCounter('qualified-fixture-v1')
    assert counter.count('abc')==TokenEstimate(3,'qualified-fixture-v1-local',True)
    assert counter.count({'b':2,'a':1}).value==len('{"a":1,"b":2}')
    assert BudgetCounter('different-model').count('abc').exact is False
    with pytest.raises(ValueError):BudgetCounter(tokenizer=lambda text:text)


def test_tokenizer_failure_never_claims_exactness_or_exposes_the_text():
    def failed(text):raise RuntimeError('PRIVATE '+text)
    estimate=BudgetCounter('fixture',tokenizer=failed,method='configured').count('PRIVATE-SOURCE')
    assert not estimate.exact and 'tokenizer-unavailable' in estimate.method
    assert 'PRIVATE' not in estimate.method
    with pytest.raises(ValueError):BudgetCounter().count({'invalid':float('nan')})


def test_product_policy_is_typed_closed_and_accepts_legacy_transport_dictionary_alias(tmp_path):
    policy=ProductConfig(tmp_path,context_policy={'max_tool_result_tokens':6000}).context_policy
    assert isinstance(policy,ContextPolicy) and policy.max_single_tool_tokens==policy.max_tool_result_tokens==6000
    assert ContextPolicy.parse(asdict(policy)).to_dict()==policy.to_dict()
    for value in (True,0,[],{'max_calls':4},{'context_tokens':1_000_000},{'max_single_tool_tokens':True},
            {'unknown_context_tool_tokens':40000},{'safety_margin_tokens':-1}):
        with pytest.raises(ValueError):ContextPolicy.parse(value)


def test_binding_uses_actual_model_catalogue_window_and_reserves_output_and_future_tool_space(tmp_path):
    catalog=tmp_path/'models.json'
    catalog.write_text(json.dumps({'models':[{'id':'small','context_tokens':32768,'auto_compact_token_limit':10000}]}))
    profile=SimpleNamespace(model='small',catalog=catalog)
    policy=ContextPolicy.from_binding(profile,{'selection':{'model_id':'small','model_options':{'max_output_tokens':8000}}})
    assert policy.context_tokens==32768 and policy.output_reserve_tokens==8000
    assert policy.input_limit==32768-8000-2048
    assert policy.request_input_limit==policy.input_limit-policy.input_limit//4
    unknown=SimpleNamespace(model='unlisted',catalog=catalog)
    assert ContextPolicy.from_binding(unknown,{}).context_tokens is None
    assert model_context_tokens(model={'max_output_tokens':8192,'auto_compact_token_limit':16000}) is None
    assert model_context_tokens(SimpleNamespace(model='old',model_descriptor={'context_tokens':1000000}),
        {'selection':{'model_id':'new'}}) is None
    assert ContextPolicy.from_binding(profile,{'model_context_limit':16000,
        'model_context_policy':{'max_tool_result_tokens':5000}}).context_tokens==16000


def test_independent_model_input_ceiling_is_enforced_without_losing_output_reservation():
    descriptor={'id':'model-v1','context_tokens':1_050_000,'maximum_input_tokens':922_000}
    policy=ContextPolicy.from_model(descriptor,output_tokens=4096)
    assert policy.maximum_input_tokens==922_000
    assert policy.input_limit==922_000-2048
    assert policy.request_input_limit==922_000-2048-32768
    view=TurnBudget(policy=policy,counter=exact_counter()).observe(900_000)
    assert view.total==1_050_000 and view.input_limit==919_952
    assert view.available==19_952 and view.result_limit==19_952
    large_output=ContextPolicy.from_model(descriptor,output_tokens=200_000)
    assert large_output.input_limit==1_050_000-200_000-2048
    assert set(policy.to_dict())=={'max_single_tool_tokens','unknown_context_tool_tokens',
        'output_reserve_tokens','safety_margin_tokens','tool_response_reserve_tokens'}
    with pytest.raises(ValueError):ContextPolicy.parse({'maximum_input_tokens':1_050_000})


@pytest.mark.parametrize('window',[16384,32768])
def test_small_model_windows_reserve_an_effective_tool_share_instead_of_becoming_unusable(window):
    policy=ContextPolicy.from_model({'context_tokens':window})
    ceiling=window-policy.output_reserve_tokens-policy.safety_margin_tokens
    assert policy.effective_tool_response_reserve_tokens==ceiling//4
    assert policy.request_input_limit==ceiling-ceiling//4>0
    book=TurnBudget(total=window,policy=policy,counter=exact_counter())
    assert book.snapshot().request_input_limit==policy.request_input_limit
    book.observe(policy.request_input_limit)
    assert book.snapshot().result_limit==ceiling//4
    # Passing a numeric total at the transport boundary has the same behavior
    # even when the serialized administrator policy contains no model metadata.
    assert TurnBudget(total=window,policy=policy.to_dict()).snapshot().request_input_limit==policy.request_input_limit


def test_declared_input_ceiling_survives_server_binding_and_current_model_selection(tmp_path):
    catalog=tmp_path/'models-input.json'
    catalog.write_text(json.dumps({'models':[{'slug':'native-v1','context_window':1_050_000,
        'maximum_input_tokens':922_000}]}))
    profile=SimpleNamespace(model='native-v1',catalog=catalog)
    policy=ContextPolicy.from_binding(profile,{})
    assert policy.maximum_input_tokens==922_000 and policy.input_limit==919_952
    portable=ContextPolicy.from_binding(None,{'model_context_limit':policy.context_tokens,
        'model_input_limit':policy.maximum_input_tokens,'model_context_policy':policy.to_dict()})
    assert portable.input_limit==policy.input_limit
    selected=ContextPolicy.from_binding(profile,{'selection':{'model_id':'other'}})
    assert selected.maximum_input_tokens is None and selected.context_tokens is None


def test_unknown_window_never_reports_invented_capacity_and_keeps_a_prudent_tool_ceiling():
    book=TurnBudget(counter=exact_counter())
    result=book.update(prompt='abc',schemas={'tools':[]},history=['earlier'],anchor={'objective':'question'})
    assert isinstance(result,DeliveryBudget)
    assert result.total is result.available is result.input_limit is result.request_input_limit is None
    assert result.result_limit==16384 and not result.exhausted
    reserved=book.reserve('first')
    assert reserved.result_limit==16384 and reserved.available is None


def test_native_catalogue_context_window_alias_is_not_inferred_for_api_descriptors(tmp_path):
    catalog=tmp_path/'native-models.json'
    catalog.write_text(json.dumps({'models':[{'slug':'native-qualified','context_window':272000}]}))
    profile=SimpleNamespace(model='native-qualified',catalog=catalog)
    assert model_context_tokens(profile)==272000
    assert model_context_tokens(profile,{'selection':{'model_id':'different'}}) is None
    assert model_context_tokens(model={'id':'api-model','context_window':272000}) is None


@pytest.mark.parametrize('percent,expected',[(95,258400),(100,272000),(None,272000),(0,None),(101,None),(True,None),(95.0,None)])
def test_native_effective_window_is_declared_not_inferred_or_discounted_twice(tmp_path,percent,expected):
    from harness.context import native_catalog_context_tokens
    catalog=tmp_path/'native-effective.json'
    model={'slug':'native-qualified','context_window':272000,'max_context_window':872000}
    if percent is not None:model['effective_context_window_percent']=percent
    catalog.write_text(json.dumps({'models':[model]}))
    profile=SimpleNamespace(model='native-qualified',catalog=catalog)
    assert model_context_tokens(profile)==expected
    assert native_catalog_context_tokens(profile,effective=False)==272000
    assert native_catalog_context_tokens(profile,{'selection':{'model_id':'different'}}) is None


def test_native_normalized_context_tokens_are_already_effective_and_sdk_raw_window_is_preserved(tmp_path):
    from harness.context import native_catalog_context_tokens
    catalog=tmp_path/'native-normalized.json'
    catalog.write_text(json.dumps({'models':[{'slug':'native','context_window':272000,
        'context_tokens':258400,'effective_context_window_percent':95}]}))
    profile=SimpleNamespace(model='native',catalog=catalog)
    assert model_context_tokens(profile)==258400
    assert native_catalog_context_tokens(profile,effective=False)==272000


def test_complete_input_components_are_counted_once_and_output_safety_are_not_available():
    counter=exact_counter();policy=ContextPolicy()
    book=TurnBudget(total=32768,counter=counter,policy=policy)
    values={'prompt':'instruction','schemas':[{'name':'tool'}],'history':[{'role':'user','content':'question'}],
        'tools':[{'response':'recorded'}],'anchor':{'objective':'retained'}}
    expected=sum(counter.count(value).value for value in values.values())
    view=book.update(**values)
    assert view.used==expected and view.available==32768-4096-2048-expected
    assert view.exact
    replaced=book.update(prompt='new instruction')
    assert replaced.used==expected-counter.count(values['prompt']).value+counter.count('new instruction').value


def test_parallel_batch_reserves_fair_shares_and_unused_tokens_are_released_on_commit():
    book=TurnBudget(total=1000,counter=exact_counter(),policy=small_policy())
    book.update(prompt='x'*400)
    batch=book.reserve_many(['a','b','c'])
    assert [batch[key].result_limit for key in batch]==[200,200,200]
    assert book.snapshot().available==0 and book.snapshot().reserved==600
    after=book.commit('a','x'*100)
    assert after.used==500 and after.available==100 and after.reserved==400
    assert book.commit('a','x'*100)==after
    with pytest.raises(ContextBudgetError):book.commit('a','different')
    book.release('b')
    assert book.snapshot().available==300


def test_atomic_parallel_reservations_never_oversubscribe_and_do_not_limit_number_of_calls():
    book=TurnBudget(total=1000,counter=exact_counter(),policy=small_policy(max_single_tool_tokens=100))
    with ThreadPoolExecutor(16) as pool:
        values=list(pool.map(lambda index:book.reserve('call-'+str(index)),range(100)))
    assert sum(value.result_limit for value in values)==1000
    assert book.snapshot().reserved==1000 and book.snapshot().available==0
    assert len(values)==100 and any(value.result_limit==0 for value in values)
    assert book.reserve('call-0').result_limit==values[0].result_limit


def test_oversized_commit_fails_without_spending_or_losing_the_reservation():
    book=TurnBudget(total=1000,counter=exact_counter(),policy=small_policy())
    book.reserve('a',10)
    before=book.snapshot()
    with pytest.raises(ContextBudgetError) as failed:book.commit('a','x'*11)
    assert failed.value.code=='context_budget_exceeded' and book.snapshot()==before


def test_observed_usage_keeps_unacknowledged_tools_and_shrinks_inflight_reservations():
    book=TurnBudget(total=1000,counter=exact_counter(),policy=small_policy(max_single_tool_tokens=600))
    book.reserve_many(['a','b'])
    view=book.observe(900)
    assert view.exact and view.used==900 and view.reserved==100
    assert book.reserve('a').result_limit==50
    with pytest.raises(ContextBudgetError):book.commit('a','x'*51)
    book.commit('a','x'*50)
    assert book.snapshot().used==950
    reset=book.observe(960)
    assert reset.used==1010 and reset.components.get('delivered_tools')==50 and reset.reserved==0
    assert reset.available==0


def test_late_native_observations_cannot_forget_a_result_delivered_on_another_channel():
    book=TurnBudget(total=1000,counter=exact_counter(),policy=small_policy())
    book.update(observed_input_tokens=500)
    book.reserve('returned',100);book.commit('returned','x'*80)
    assert book.snapshot().used==580
    late=book.observe(500)
    assert late.used==580 and late.components['delivered_tools']==80
    assert book.observe(600).used==680
    # A complete API payload is an explicit inclusion boundary; native usage
    # notifications alone cannot provide this proof.
    assert book.observe_preflight(TokenEstimate(650,'full-request',True)).used==650
    assert book.snapshot().components['delivered_tools']==0


def test_explicit_compaction_absorbs_only_receipts_captured_before_its_boundary():
    book=TurnBudget(total=1000,counter=exact_counter(),policy=small_policy())
    book.observe(500)
    book.reserve('before',100);book.commit('before','x'*100)
    book.mark_compaction()
    book.reserve('during',80);book.commit('during','x'*80)
    book.reserve('inflight',50)
    after=book.observe(200,after_compaction=True)
    assert after.used==280 and after.components['delivered_tools']==80
    assert after.reserved==50 and book.reserve('inflight').result_limit==50
    # Repeated completion observations cannot remove a post-boundary receipt.
    assert book.observe(200,after_compaction=True).used==280


def test_preflight_payload_rebases_once_without_double_counting_schemas_or_old_tool_results():
    book=TurnBudget(total=1000,counter=exact_counter(),policy=small_policy())
    book.update(prompt='old',schemas=['old-schema'])
    book.reserve('done',30);book.commit('done','tool-result')
    value=TokenEstimate(500,'full-api-payload-estimate',False)
    view=book.observe_preflight(value)
    assert view.used==500 and not view.exact and view.components=={'input':500,'delivered_tools':0}
    assert book.reserve('next').result_limit==300


def test_tiny_or_exhausted_windows_have_zero_allowance_without_a_hidden_minimum_clamp():
    view=TurnBudget(total=4096,counter=exact_counter()).snapshot()
    assert view.available==view.result_limit==0 and view.exhausted
