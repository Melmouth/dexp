"""No invented quota, entitlement or currency conversion in telemetry."""
import pytest

from harness.product.config import Workspace
from harness.product.frontend_usage import usage_summary,claude_usage,codex_usage
from harness.product.store import ProductStore


@pytest.fixture
def store(tmp_path):
    value=ProductStore(tmp_path)
    yield value
    value.close()


def setup(store,user='alice',price=None):
    selected={'provider_instance_id':'company','pricing':price} if price else {'provider_instance_id':'company'}
    s=store.create_session(user,Workspace('main'),'codex','personal','Usage',selection=selected)
    t,_=store.create_task(s,'Question','key',per_user=10,total=10)
    return s,t


def emit(store,s,t,**values):
    store.event(s['id'],'usage.sample',{'source':'fixture','sample_id':'sample','mode':'delta','scope':'task',**values},t['id'])


def test_unknown_is_not_zero_or_unlimited(store):
    result=usage_summary(store,'alice','main')
    assert result['usage']['status']=='unavailable' and result['usage']['input_tokens'] is None
    assert result['quota']['status']=='unavailable' and result['quota']['windows']==[]
    assert result['cost']['amount'] is None


def test_idempotent_delta_and_private_user_scope(store):
    s,t=setup(store)
    emit(store,s,t,input_tokens=100,output_tokens=10)
    emit(store,s,t,input_tokens=100,output_tokens=10)
    other,task=setup(store,'bob')
    emit(store,other,task,input_tokens=999)
    result=usage_summary(store,'alice','main')
    assert result['usage']['input_tokens']==100 and result['usage']['output_tokens']==10
    assert result['cost']['status']=='unavailable'


def test_cumulative_not_double_counted_and_counter_reset_visible(store):
    s,t=setup(store)
    for i,value in enumerate([100,120,120,5]):
        emit(store,s,t,mode='cumulative',scope='conversation',sample_id=str(i),input_tokens=value)
    result=usage_summary(store,'alice','main')
    assert result['usage']['input_tokens']==120
    assert result['usage']['status']=='partial'


def test_sparse_cumulative_samples_preserve_each_counter_baseline(store):
    s,t=setup(store)
    for i,values in enumerate([{'input_tokens':100,'output_tokens':20},
                               {'input_tokens':110}, {'input_tokens':120,'output_tokens':30}]):
        emit(store,s,t,mode='cumulative',scope='conversation',sample_id=str(i),**values)
    result=usage_summary(store,'alice','main')
    assert result['usage']['input_tokens']==120
    assert result['usage']['output_tokens']==30


def test_versioned_prices_and_mixed_cost_coverage(store):
    s,t=setup(store,price={'revision':'p1','currency':'EUR','input_per_million':2,'output_per_million':4})
    emit(store,s,t,input_tokens=1_000_000,output_tokens=1_000_000)
    result=usage_summary(store,'alice','main')
    assert result['cost']['amount']==6 and result['cost']['status']=='estimated'
    assert result['cost']['price_revision']==['p1']
    s2,t2=setup(store)
    emit(store,s2,t2,input_tokens=10)
    assert usage_summary(store,'alice','main')['cost']['status']=='partial'


def test_different_currencies_never_added(store):
    s,t=setup(store)
    for i,currency in enumerate(['USD','EUR']):
        emit(store,s,t,sample_id=str(i),input_tokens=10,cost={'status':'estimated','amount':1,'currency':currency})
    result=usage_summary(store,'alice','main')
    assert result['cost']['amount'] is None and result['cost']['by_currency']=={'USD':1,'EUR':1}


def test_cache_unknown_with_distinct_cache_price_is_not_assumed_zero(store):
    s,t=setup(store,price={'revision':'p1','currency':'USD','input_per_million':2,'output_per_million':4,'cached_input_per_million':.5})
    emit(store,s,t,input_tokens=1_000_000,output_tokens=1_000_000)
    result=usage_summary(store,'alice','main')
    assert result['cost']['status']=='unavailable' and result['cost']['amount'] is None


def test_quota_is_latest_snapshot_and_not_entitlement(store):
    s,t=setup(store)
    store.event(s['id'],'quota',{'rate_limits':{'primary':{'usedPercent':15,'windowDurationMins':300,'secret':'NO'}}},t['id'])
    result=usage_summary(store,'alice','main')
    assert result['quota']['status']=='reported'
    assert result['quota']['windows'][0]['used_percent']==15
    assert 'NO' not in str(result) and 'unlimited' not in str(result)


def test_native_normalizers_preserve_semantics():
    assert codex_usage({'threadId':'t','tokenUsage':{'total':{'inputTokens':10,'outputTokens':2}}})['mode']=='cumulative'
    c=claude_usage({'uuid':'u','usage':{'input_tokens':10,'cache_read_input_tokens':5,'output_tokens':3},'total_cost_usd':.5})
    assert c['input_tokens']==15 and c['cached_input_tokens']==5
    assert c['cost']['status']=='estimated'
