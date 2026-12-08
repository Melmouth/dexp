"""Context observations are instantaneous, scoped and distinct from token bills."""
import asyncio
from types import SimpleNamespace

import pytest

from harness.product.config import Workspace
from harness.product.frontend_context import codex_context, normalize_context, normalize_preflight
from harness.product.frontend_usage import usage_summary
from harness.product.native_codex import CodexDriver
from harness.product.presentation_history import PresentationHistory
from harness.product.store import ProductStore


@pytest.fixture
def store(tmp_path):
    value = ProductStore(tmp_path)
    yield value
    value.close()


def create(store, user='alice'):
    selected = {'provider_instance_id': 'native', 'driver_kind': 'codex', 'model_id': 'model-a'}
    session = store.create_session(user, Workspace('main'), 'codex', 'personal', 'Contexte', selection=selected)
    task, _ = store.create_task(session, 'Question', 'first', per_user=4, total=4)
    return session, task


def context(store, session, task, used=100, **values):
    store.event(session['id'], 'context.usage', {'source': 'codex.native.last', 'status': 'reported',
        'model_id': 'model-a', 'used_tokens': used, 'max_tokens': 1000, **values}, task['id'])


def summary(store, session, user='alice'):
    return usage_summary(store, user, 'main', session_id=session['id'])


def test_codex_context_uses_last_total_without_adding_cached_or_reasoning_again():
    params = {'tokenUsage': {'total': {'totalTokens': 9000000}, 'last': {
        'totalTokens': 120, 'inputTokens': 100, 'outputTokens': 20,
        'cachedInputTokens': 90, 'reasoningOutputTokens': 5}, 'modelContextWindow': 1000}}
    value = codex_context(params, model_id='model-a')
    assert value['used_tokens'] == 120 and value['max_tokens'] == 1000
    assert value['compact_at_tokens'] is None
    assert codex_context({'tokenUsage': {'total': {'totalTokens': 9000000}}}) is None
    del params['tokenUsage']['last']['totalTokens']
    assert codex_context(params)['used_tokens'] == 120


@pytest.mark.parametrize('used', [True, -1, 1.5, float('inf'), 2**54])
def test_invalid_measurement_does_not_become_a_count(used):
    value = normalize_context({'source': 'fixture', 'status': 'reported', 'used_tokens': used, 'max_tokens': 1000})
    assert value['used_tokens'] is None and value['max_tokens'] == 1000


def test_zero_and_explicit_compaction_threshold_have_distinct_meaning():
    value = normalize_context({'source': 'fixture', 'status': 'reported', 'used_tokens': 0,
        'max_tokens': 1000, 'compact_at_tokens': 800, 'threshold_source': 'qualified_native_catalog'})
    assert value['used_tokens'] == 0 and value['compact_at_tokens'] == 800
    assert normalize_context({**value, 'threshold_source': 'guessed'})['compact_at_tokens'] is None
    assert normalize_context({**value, 'compact_at_tokens': 2000})['compact_at_tokens'] is None
    assert normalize_context({**value, 'password': 'must-not-leak'}) == value


def test_context_decreases_without_resetting_or_summing_billing(store):
    session, task = create(store)
    for used in [100, 150, 40]:
        context(store, session, task, used)
    store.event(session['id'], 'usage.sample', {'source': 'fixture', 'sample_id': 'bill', 'mode': 'delta',
        'scope': 'task', 'input_tokens': 10000}, task['id'])
    result = summary(store, session)
    assert result['context']['used_tokens'] == 40
    assert result['context']['max_tokens'] == 1000
    assert result['usage']['input_tokens'] == 10000
    assert result['usage']['status'] == 'reported'
    assert summary(store, session, 'bob')['context']['status'] == 'unavailable'
    assert usage_summary(store, 'alice', 'other', session_id=session['id'])['context']['status'] == 'unavailable'
    assert usage_summary(store, 'alice', 'main')['context']['status'] == 'unavailable'


def test_model_change_waits_for_a_new_context_snapshot(store):
    session, task = create(store)
    context(store, session, task)
    store.task_state(task['id'], 'completed')
    revised = store.revise(session, Workspace('main'), 'personal', selection={
        'provider_instance_id': 'native', 'driver_kind': 'codex', 'model_id': 'model-b'})
    assert summary(store, session)['context']['status'] == 'stale'
    next_task, _ = store.create_task(revised, 'Question suivante', 'next', per_user=4, total=4)
    context(store, revised, next_task, 60, model_id='model-b')
    assert summary(store, revised)['context']['used_tokens'] == 60
    assert summary(store, revised)['context']['model_id'] == 'model-b'


def test_compaction_invalidates_old_snapshot_until_next_measurement(store):
    session, task = create(store)
    context(store, session, task, 900)
    store.event(session['id'], 'context.compaction', {'source': 'codex.native', 'status': 'compacting',
        'model_id': 'model-a'}, task['id'])
    assert summary(store, session)['context']['status'] == 'compacting'
    assert summary(store, session)['context']['used_tokens'] is None
    store.event(session['id'], 'context.compaction', {'source': 'codex.native', 'status': 'awaiting_update',
        'model_id': 'model-a'}, task['id'])
    context(store, session, task, 30)
    assert summary(store, session)['context']['used_tokens'] == 30
    items = PresentationHistory(store).page(session['id'], 'alice')['items']
    assert any(item.get('type') == 'context.usage' for item in items)
    assert any(item.get('type') == 'context.compaction' for item in items)


def test_driver_emits_context_and_compaction_without_inventing_threshold(tmp_path):
    async def run():
        driver = CodexDriver(SimpleNamespace(model='model-a', catalog=tmp_path/'missing.json'),
                             None, tmp_path, 'http://127.0.0.1:1', 'fixture-token')
        driver.binding = {'selection': {'provider_instance_id': 'native'}}
        events = []
        async def emit(kind, payload): events.append((kind, payload))
        driver.emit = emit
        await driver._notification('thread/tokenUsage/updated', {'threadId': 'thread', 'tokenUsage': {
            'total': {'inputTokens': 10000}, 'last': {'totalTokens': 100}, 'modelContextWindow': 1000}})
        await driver._notification('item/started', {'item': {'type': 'contextCompaction', 'id': 'compact'}})
        await driver._notification('item/completed', {'item': {'type': 'contextCompaction', 'id': 'compact'}})
        await driver._notification('thread/compacted', {'threadId': 'thread'})
        assert [kind for kind, _ in events] == ['context.usage', 'usage.sample', 'context.compaction', 'context.compaction']
        assert events[0][1]['used_tokens'] == 100 and events[0][1]['compact_at_tokens'] is None
        assert events[-1][1]['status'] == 'awaiting_update'
    asyncio.run(run())


def test_qualified_native_driver_does_not_publish_foreign_or_replayed_context(tmp_path):
    driver=CodexDriver(SimpleNamespace(model='model-a',catalog=tmp_path/'missing.json',version='codex-cli 0.167.0'),
        None,tmp_path,'http://127.0.0.1:1','fixture-token')
    driver.binding={'task_id':'task','binding_id':'binding','selection':{'model_id':'model-a'}}
    driver.thread_id='own-thread'
    def events(thread,count):
        return driver._optional_notifications('thread/tokenUsage/updated',{'threadId':thread,'tokenUsage':{
            'total':{'inputTokens':count},'last':{'totalTokens':100},'modelContextWindow':1000}})
    assert events('foreign-thread',100)==[]
    first=[payload for kind,payload in events('own-thread',100) if kind=='context.usage']
    assert len(first)==1 and first[0]['context_observation']['task_id']=='task'
    assert not any(kind=='context.usage' for kind,_ in events('own-thread',100))
    assert not any(kind=='context.usage' for kind,_ in events('own-thread',99))
    next_frame=[payload for kind,payload in events('own-thread',200) if kind=='context.usage']
    assert next_frame[0]['context_observation']['sequence']==2


def preflight(store,session,task,**values):
    payload={'source':'api.preflight','status':'estimated','model_id':'model-a',
        'estimated_input_tokens':800,'estimate_method':'utf8-conservative-estimate:no-qualified-tokenizer',
        'estimate_exact':False,'max_tokens':1000,'input_limit':900,'removed_units':2,'total_units':5,
        **values}
    store.event(session['id'],'context.preflight',payload,task['id'])


def test_preflight_is_stored_separately_and_never_counts_as_consumption_or_cost(store):
    session,task=create(store)
    preflight(store,session,task)
    result=summary(store,session)
    assert result['context']['status']=='unavailable'
    assert result['context']['used_tokens'] is None
    assert result['context']['preflight']['estimated_input_tokens']==800
    assert result['context']['preflight']['estimate_exact'] is False
    assert result['usage']['status']=='unavailable' and result['usage']['input_tokens'] is None
    assert result['cost']['status']=='unavailable'
    context(store,session,task,120)
    store.event(session['id'],'usage.sample',{'source':'fixture','sample_id':'actual-bill','mode':'delta',
        'scope':'task','input_tokens':100,'output_tokens':20,
        'cost':{'amount':0.01,'currency':'EUR','status':'reported'}},task['id'])
    result=summary(store,session)
    assert result['context']['used_tokens']==120
    assert result['context']['preflight']['estimated_input_tokens']==800
    assert result['usage']['input_tokens']==100 and result['usage']['output_tokens']==20
    assert result['cost']['amount']==0.01 and result['cost']['status']=='reported'
    assert 'preflight' not in summary(store,session,'bob')['context']
    assert 'preflight' not in usage_summary(store,'alice','other',session_id=session['id'])['context']
    page=PresentationHistory(store).page(session['id'],'alice')
    assert any(item.get('type')=='context.preflight' for item in page['items'])


def test_model_changes_and_compaction_do_not_reuse_stale_preflight(store):
    session,task=create(store)
    preflight(store,session,task)
    store.event(session['id'],'context.compaction',{'source':'codex.native','status':'compacting',
        'model_id':'model-a'},task['id'])
    assert 'preflight' not in summary(store,session)['context']
    preflight(store,session,task,estimated_input_tokens=300)
    assert summary(store,session)['context']['preflight']['estimated_input_tokens']==300
    store.task_state(task['id'],'completed')
    revised=store.revise(session,Workspace('main'),'personal',selection={
        'provider_instance_id':'native','driver_kind':'codex','model_id':'model-b'})
    assert 'preflight' not in summary(store,revised)['context']
    task2,_=store.create_task(revised,'Question suivante','next',per_user=4,total=4)
    preflight(store,revised,task2,model_id='model-b',estimated_input_tokens=90,max_tokens=None,input_limit=None)
    value=summary(store,revised)['context']['preflight']
    assert value['estimated_input_tokens']==90 and value['max_tokens'] is None
    assert 'preflight' not in usage_summary(store,'alice','main',session_id=session['id'],
        account_id='another-account')['context']


@pytest.mark.parametrize('invalid',[{'source':'provider-report'}, {'status':'reported'},
    {'estimated_input_tokens':True},{'estimated_input_tokens':-1},{'estimate_exact':1},
    {'estimate_method':''},{'input_limit':1001},{'removed_units':6}])
def test_invalid_preflight_cannot_become_a_provider_measurement(invalid):
    payload={'source':'api.preflight','status':'estimated','estimated_input_tokens':800,
        'estimate_method':'fixture-estimate','estimate_exact':False,'max_tokens':1000,'input_limit':900,
        'removed_units':2,'total_units':5,**invalid}
    assert normalize_preflight(payload) is None


def test_preflight_normalization_only_keeps_closed_provenance_fields():
    payload={'source':'api.preflight','status':'estimated','estimated_input_tokens':0,
        'estimate_method':'fixture-local-tokenizer','estimate_exact':True,'secret':'PRIVATE'}
    normalized=normalize_preflight(payload)
    assert normalized['estimated_input_tokens']==0 and normalized['estimate_exact'] is True
    assert normalized['max_tokens'] is None and normalized['input_limit'] is None
    assert 'secret' not in normalized and 'used_tokens' not in normalized
