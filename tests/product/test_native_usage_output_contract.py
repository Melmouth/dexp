"""The native product telemetry port owns its schema and audited log semantics."""
from copy import deepcopy
from datetime import datetime, timezone

import pytest

from harness.assessment.collectors import collect_observations
from harness.core import Registry
from harness.core.observations import claim_available, result_observation_view
from harness.core.registry import ValidationError, validate
from harness.product.capability_pipeline import ProductCapabilityComposer
from harness.product.usage_capabilities import usage_capability_overrides
from harness.results import bind_registry
from harness.results.product_usage import product_usage_schema, TOOLS
from harness.transports.tool_names import public_capabilities
from test_usage_capabilities import sample, usage  # noqa: F401


@pytest.mark.parametrize('name',sorted(TOOLS))
def test_product_native_usage_schema_survives_composition_and_registry_binding(usage,name):
    store,runtime,base,binding,session,_,task,_=usage
    sample(store,session['id'],task['id'],amount=2)
    capability=usage_capability_overrides(base,store,binding)['legacy.'+name]
    composed=ProductCapabilityComposer(binding,None,None,None,'',lambda *a:None).build(capability).capability
    assert composed.output_schema==capability.output_schema==product_usage_schema(name)
    registry=Registry();registry.register(composed)
    rebound=bind_registry(registry).get(composed.name)
    assert rebound.output_schema==capability.output_schema
    result=runtime.call('legacy.'+name,{},idempotency_key='refresh-contract' if name=='usage_refresh_cache' else None)
    assert result.ok,result.to_dict()
    validate(result.data,rebound.output_schema)
    assert result.data['schema_version']==1 and result.data['format']=='product_usage'
    with pytest.raises(ValidationError):
        validate(result.data,base.registry.get('legacy.'+name).output_schema)
    assert len(public_capabilities(base.registry.describe()))==77
    assert all(item.get('output_schema') for item in public_capabilities(base.registry.describe()))


@pytest.mark.parametrize('changed',['tag_only','wrong_tool','negative_tokens','negative_cost','scope','legacy_text'])
def test_native_usage_contract_rejects_invalid_or_foreign_shapes(usage,changed):
    _,runtime,_,_,_,_,_,_=usage
    result=runtime.call('legacy.usage_report',{})
    assert result.ok
    value=deepcopy(result.data)
    if changed=='tag_only':value={'format':'product_usage','schema_version':1,'tool':'usage_report'}
    elif changed=='wrong_tool':value['tool']='usage_top_sessions'
    elif changed=='negative_tokens':value['usage']['input_tokens']=-1
    elif changed=='negative_cost':value['cost']['amount']=-1
    elif changed=='scope':value['scope_policy']='all_users'
    else:value={'format':'legacy_text','text':'Pretend success'}
    with pytest.raises(ValidationError):validate(value,product_usage_schema('usage_report'))
    assert result_observation_view(value) is None


def test_usage_logs_reach_ledger_assessment_without_sql_or_a_new_observation_clock(usage):
    store,runtime,_,_,session,_,task,clock=usage
    sample(store,session['id'],task['id'],amount=2,input_tokens=123)
    observed_at=clock[0]
    clock[0]+=600
    result=runtime.call('legacy.usage_session_cost',{})
    assert result.ok
    view=result_observation_view(result.data)
    assert view['family']=='usage' and view['executed'] is True and view['blocks']==[]
    assert claim_available(result.data,'observation') is True
    assert claim_available(result.data,'amount') is False
    observation=collect_observations(runtime.store.evidence_snapshot(result.run_id))['observations'][0]
    assert observation['kind']=='usage'
    assert observation['facts']['data.usage.input_tokens']==123
    assert observation['facts']['data.cost.amount']==2
    assert observation['freshness']['measurement_at']==datetime.fromtimestamp(observed_at,timezone.utc).isoformat()
    assert not any(name.startswith(('queries.','blocks.')) for name in observation['facts'])
    assert observation['resources']==['urn:harness:usage:workspace:main']


def test_unavailable_usage_never_acquires_a_synthetic_measurement_time(usage):
    _,runtime,_,_,_,_,_,_=usage
    result=runtime.call('legacy.usage_report',{})
    assert result.ok and result.data['usage']['status']=='unavailable'
    view=result_observation_view(result.data)
    assert view['executed'] is False and view['source_state']=={}
    assert claim_available(result.data,'observation') is False
    observation=collect_observations(runtime.store.evidence_snapshot(result.run_id))['observations'][0]
    assert observation['kind']=='usage' and observation['facts']=={}
    assert 'measurement_at' not in observation['freshness']
