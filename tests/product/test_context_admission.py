"""Context capacity is admitted before source execution or a business effect."""
import asyncio
from threading import Event,Lock
from types import SimpleNamespace

import pytest

from harness.context import ContextPolicy,TokenCounter,TokenEstimate,TurnBudget
from harness.context.results import install_result_delivery
from harness.core import ActionContext,Capability,Registry,Runtime,StoreError
from harness.transports.approval import MCPActionGate


class Session:
    pass


def build(tmp_path,handler,*,write=False,cache=0,total=11000,maximum=5900):
    registry=Registry()
    registry.register(Capability('fixture.effect' if write else 'fixture.read','Local fixture',handler,
        read_only=not write,permission='write' if write else 'read',cache_ttl=cache))
    runtime=Runtime(registry,tmp_path/'runtime.db',grants={'read','write'})
    policy=ContextPolicy(max_single_tool_tokens=maximum,unknown_context_tool_tokens=maximum,
        output_reserve_tokens=0,safety_margin_tokens=0,tool_response_reserve_tokens=0)
    budget=TurnBudget(total=total,counter=TokenCounter(),policy=policy)
    delivery=install_result_delivery(runtime,budget=budget,counter=budget.counter)
    gate=MCPActionGate(runtime,transport='stdio',actor_id='alice',
        caller_context=lambda key:ActionContext('alice','fixture-task:'+str(key)))
    context=SimpleNamespace(request_context=SimpleNamespace(session=Session()))
    return runtime,budget,delivery,gate,context


def test_no_reply_capacity_prevents_handler_idempotency_claim_and_business_effect(tmp_path):
    effects=[]
    runtime,budget,_,gate,context=build(tmp_path,lambda arguments,execution:effects.append(1) or {'saved':True},write=True)
    budget.observe_preflight(TokenEstimate(10000,'fixture-input',True))
    async def scenario():
        refused=await gate.execute('fixture.effect',{},context,idempotency_key='exact-intent')
        assert not refused.ok and refused.error.code=='context_result_budget_exceeded'
        assert refused.error.details['handler_executed'] is False
        assert not refused.call_id and effects==[]
        assert runtime.store._connection.execute('SELECT count(*) FROM calls').fetchone()[0]==0
        assert runtime.store._connection.execute('SELECT count(*) FROM idempotency').fetchone()[0]==0
        assert budget.snapshot().reserved==0
        budget.observe_preflight(TokenEstimate(0,'compacted-fixture-input',True))
        accepted=await gate.execute('fixture.effect',{},context,idempotency_key='exact-intent')
        assert accepted.ok and effects==[1]
        replay=await gate.execute('fixture.effect',{},context,idempotency_key='exact-intent')
        assert replay.ok and replay.replayed and replay.call_id==accepted.call_id
        assert effects==[1] and budget.snapshot().reserved==0
    try:asyncio.run(scenario())
    finally:runtime.store.close()


def test_recovery_candidate_retains_exact_unexecuted_request_until_corrected_capacity(tmp_path):
    effects=[]
    runtime,budget,delivery,gate,context=build(tmp_path,lambda arguments,execution:effects.append(arguments) or {'saved':True},write=True)
    budget.observe_preflight(TokenEstimate(10000,'fixture-input',True))
    async def scenario():
        arguments={'nested':{'literal':'business value'}}
        refused=await gate.execute('fixture.effect',arguments,context,idempotency_key='exact-intent')
        assert not refused.ok and not refused.call_id and effects==[]
        assert delivery.recovery_candidate() is None
        budget.observe_preflight(TokenEstimate(9000,'still-full',True))
        assert delivery.recovery_candidate() is None
        budget.observe_preflight(TokenEstimate(0,'compacted-input',True))
        candidate=delivery.recovery_candidate()
        assert candidate['arguments']==arguments and candidate['idempotency_key']=='exact-intent'
        assert candidate['call_allocated'] is candidate['handler_executed'] is False
        candidate['arguments']['nested']['literal']='cannot mutate the retained request'
        assert delivery.recovery_candidate()['arguments']==arguments
        accepted=await gate.execute('fixture.effect',arguments,context,idempotency_key='exact-intent')
        assert accepted.ok and effects==[arguments]
        assert delivery.recovery_candidate() is None
    try:asyncio.run(scenario())
    finally:runtime.store.close()


def test_shrinking_window_after_effect_keeps_receipt_and_same_key_never_repeats_effect(tmp_path):
    effects=[];state={}
    def effect(arguments,execution):
        effects.append(1)
        state['budget'].observe_preflight(TokenEstimate(11000,'new-observed-context',True))
        return {'saved':True,'private_value':'PRIVATE BUSINESS BODY'}
    runtime,budget,_,gate,context=build(tmp_path,effect,write=True)
    state['budget']=budget
    async def scenario():
        failed_delivery=await gate.execute('fixture.effect',{},context,idempotency_key='single-effect')
        assert not failed_delivery.ok and failed_delivery.error.code=='context_result_budget_exceeded'
        assert failed_delivery.call_id and failed_delivery.run_id
        assert failed_delivery.delivery['result_id']==failed_delivery.call_id
        assert failed_delivery.delivery['mode']=='delivery_failed'
        assert runtime.result_delivery.recovery_candidate() is None
        assert 'PRIVATE BUSINESS BODY' not in str(failed_delivery.to_dict())
        recorded=runtime.store.get_call(failed_delivery.call_id)
        assert recorded['result']['ok'] and recorded['result']['data']['saved'] is True
        assert effects==[1] and budget.snapshot().reserved==0
        budget.observe_preflight(TokenEstimate(0,'compacted-fixture-input',True))
        replay=await gate.execute('fixture.effect',{},context,idempotency_key='single-effect')
        assert replay.ok and replay.replayed and replay.call_id==failed_delivery.call_id
        assert effects==[1]
    try:asyncio.run(scenario())
    finally:runtime.store.close()


def test_parallel_source_calls_share_capacity_and_keep_distinct_reservations_across_threads(tmp_path):
    entered=Event();release=Event();lock=Lock();calls=[]
    def source(arguments,execution):
        with lock:
            calls.append(arguments['number'])
            if len(calls)==2:entered.set()
        assert release.wait(5),'test coordinator must release source fixtures'
        return {'number':arguments['number']}
    runtime,budget,delivery,gate,context=build(tmp_path,source)
    async def scenario():
        first=asyncio.create_task(gate.execute('fixture.read',{'number':1},context))
        second=asyncio.create_task(gate.execute('fixture.read',{'number':2},context))
        try:
            assert await asyncio.to_thread(entered.wait,3)
            assert budget.snapshot().reserved==11000
            refused=await gate.execute('fixture.read',{'number':3},context)
            assert not refused.ok and refused.error.code=='context_result_budget_exceeded'
            assert sorted(calls)==[1,2]
        finally:release.set()
        results=await asyncio.gather(first,second)
        assert all(result.ok for result in results)
        assert {result.data['number'] for result in results}=={1,2}
        assert budget.snapshot().reserved==0
        assert budget.snapshot().components['delivered_tools']==sum(delivery._wire_count(result.to_dict()).value for result in results)
    try:asyncio.run(scenario())
    finally:release.set();runtime.store.close()


def test_cached_reads_keep_original_cache_and_charge_each_delivered_receipt_once(tmp_path):
    calls=[]
    runtime,budget,delivery,gate,context=build(tmp_path,lambda args,ctx:calls.append(1) or {'value':42},cache=60)
    async def scenario():
        first=await gate.execute('fixture.read',{},context)
        second=await gate.execute('fixture.read',{},context)
        assert first.ok and second.ok and second.cached
        assert calls==[1] and first.call_id!=second.call_id
        assert runtime.store.get_call(first.call_id)['result']['data']==runtime.store.get_call(second.call_id)['result']['data']
        assert budget.snapshot().reserved==0
        assert budget.snapshot().components['delivered_tools']==sum(delivery._wire_count(item.to_dict()).value for item in (first,second))
    try:asyncio.run(scenario())
    finally:runtime.store.close()


def test_post_handler_authority_failure_preserves_only_opaque_receipt(tmp_path):
    effects=[]
    runtime,budget,_,gate,context=build(tmp_path,lambda args,ctx:effects.append(1) or {
        'private':'PRIVATE AUTHORITY BODY','result_id':'f'*32},write=True)
    def projection(name,args,result):raise StoreError('authority_changed','Authority changed after execution')
    runtime.delivery_projection=projection
    async def scenario():
        response=await gate.execute('fixture.effect',{},context,idempotency_key='effect')
        assert not response.ok and response.error.code=='authority_changed'
        assert response.call_id and response.run_id and response.delivery['receipt_available']
        assert response.delivery['result_id']==response.call_id
        assert 'f'*32 not in str(response.to_dict())
        assert effects==[1] and 'PRIVATE AUTHORITY BODY' not in str(response.to_dict())
        assert runtime.store.get_call(response.call_id)['result']['ok']
        assert budget.snapshot().reserved==0
    try:asyncio.run(scenario())
    finally:runtime.store.close()


@pytest.mark.parametrize('count_to_share',[1,2])
def test_privacy_view_changed_during_counting_never_delivers_the_old_body(tmp_path,count_to_share):
    state={'shared':False};calls=[]
    runtime,budget,delivery,gate,context=build(tmp_path,lambda args,ctx:calls.append(1) or {'private':'PRIVATE BEFORE SHARE'})
    def projection(name,args,result):
        from dataclasses import replace
        return replace(result,data={'metadata_only':True}) if state['shared'] else result
    runtime.delivery_projection=projection
    counter=delivery.counter
    class SharingCounter:
        calls=0
        def count(self,value):
            counted=counter.count(value)
            self.calls+=1
            if self.calls==count_to_share:state['shared']=True
            return counted
    delivery.counter=SharingCounter()
    async def scenario():
        response=await gate.execute('fixture.read',{},context)
        assert not response.ok and response.error.code=='result_view_changed'
        assert 'PRIVATE BEFORE SHARE' not in str(response.to_dict())
        assert response.delivery['receipt_available'] and response.call_id
        assert runtime.store.get_call(response.call_id)['result']['data']=={'private':'PRIVATE BEFORE SHARE'}
        assert calls==[1] and budget.snapshot().reserved==0
    try:asyncio.run(scenario())
    finally:runtime.store.close()
