"""Context references use real runtime receipts and current product authority.

No model, external source or network server is contacted. Only the trusted
workspace-to-runtime composition is supplied by the fixture; the broker,
ProductStore tables, core journal and progressive result reader are real.
"""
import asyncio
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import time

import pytest

from harness.core import Capability, Failure, Registry, Result, Runtime, StoreError
from harness.product.config import ProductConfig, Workspace
from harness.product.context_history import build_anchor
from harness.product.runtime_bridge import MCPBroker
from harness.product.store import ProductError, ProductStore, fingerprint
from harness.plugins.repository import register as register_repository

from test_runtime_privacy import session_task
from test_knowledge_authority import system as governed_system  # noqa: F401


def binding_context(store,binding):
    return {**binding,'principal_issued_at':store.clock()-1,
        'principal_expires_at':store.clock()+1800,'role':'main',
        'model_context_limit':272000,'context_anchor':build_anchor([],'Current business question.')}


def create_broker(store,config,runtime,knowledge=None):
    bridge=SimpleNamespace(admit=lambda binding:None,runtime=lambda workspace:runtime)
    broker=MCPBroker(config,bridge,store)
    if knowledge is not None:broker.knowledge=knowledge
    return broker


def register_receipt(store,config,runtime,binding,*,value='business conclusion',capability='example.read',
                     arguments=None,run_id=None):
    run=run_id or runtime.create_run('Observed local fixture')
    scope=fingerprint({'tenant':config.tenant_id,'workspace':binding['workspace_id']})
    store.bind_runtime_run(scope,run,binding)
    result=runtime.call(capability,arguments if arguments is not None else {'value':value},run_id=run,
        **({'idempotency_key':'fixture-receipt-'+run} if not runtime.registry.get(capability).read_only else {}))
    assert result.ok,result.to_dict()
    return result


@pytest.fixture
def rig(tmp_path):
    root=tmp_path/'product'
    store=ProductStore(root)
    # The host clock may be resynchronized while parallel suites run. Exercise
    # revocation ordering against one steadily advancing fixture authority.
    epoch,started=time.time(),time.monotonic()
    store.clock=lambda:epoch+time.monotonic()-started
    main=Workspace('main',capabilities=('read',),users=('alice','bob'))
    other=Workspace('other',capabilities=('read',),users=('alice','bob'))
    config=ProductConfig(state=root,tenant_id='company',workspaces=(main,other))
    calls=[]
    registry=Registry()
    def read(arguments,context):
        calls.append(deepcopy(arguments))
        return {'value':arguments.get('value'),'conditions':['same organization','valid at transaction date']}
    registry.register(Capability('example.read','Fixture source read',read))
    register_repository(registry,tmp_path)
    runtime=Runtime(registry,tmp_path/'journal.sqlite3',grants=('read',))
    runtime.data_service=SimpleNamespace(sources={},access_policy=None)
    broker=create_broker(store,config,runtime)
    session,task,binding=session_task(store)
    binding=binding_context(store,binding)
    yield SimpleNamespace(store=store,config=config,runtime=runtime,broker=broker,calls=calls,
        session=session,task=task,binding=binding,tmp_path=tmp_path)
    runtime.store.close()
    store.close()


def test_prepare_reads_previous_conversation_receipts_using_real_actor_column_without_executing_again(rig):
    r=rig
    receipt=register_receipt(r.store,r.config,r.runtime,r.binding)
    r.store.task_state(r.task['id'],'completed')
    task,_=r.store.create_task(r.session,'Second exchange','second',per_user=20,total=20)
    binding=binding_context(r.store,r.store.binding(task['binding_id'])|{'task_id':task['id']})
    before=r.runtime.store.get_call(receipt.call_id)
    async def scenario():
        try:
            await r.broker.prepare_model_context(binding)
            refs=binding['context_evidence_references']
            assert refs==binding['context_anchor']['evidence_references']
            assert [ref['result_id'] for ref in refs]==[receipt.call_id]
            assert refs[0]['run_id']==receipt.run_id
            assert refs[0]['evidence_ids']==receipt.evidence_ids
            assert binding['context_reference_coverage']['complete'] is True
            assert binding['model_tool_schemas']
            from harness.context.contracts import model_tool_contracts
            record=r.broker.identities[r.broker.bindings[r.broker._key(binding)]]
            budget=record['context_budget']
            assert budget.snapshot().components['schemas']==budget.counter.count(model_tool_contracts(binding['model_tool_schemas'])).value
            assert any('meta' in item for item in binding['model_tool_schemas'])
            assert 'harness_read_result' in {item['name'] for item in binding['model_tool_schemas']}
            assert 'runtime_context' in binding['model_mcp_instructions']
            current=r.broker.revalidate_context_result(binding,{'call_id':receipt.call_id})
            assert current['data']==receipt.data
            assert r.runtime.store.get_call(receipt.call_id)==before
            assert r.calls==[{'value':'business conclusion'}]
        finally:await r.broker.close()
    asyncio.run(scenario())


def test_reference_window_is_explicitly_bounded_and_older_complete_results_remain_readable(rig):
    r=rig
    receipts=[]
    run=r.runtime.create_run('Thirty observations')
    for i in range(30):
        receipts.append(register_receipt(r.store,r.config,r.runtime,r.binding,value=str(i),run_id=run))
    async def scenario():
        try:
            await r.broker.prepare_model_context(r.binding)
            refs=r.binding['context_evidence_references']
            assert len(refs)==24
            assert {ref['result_id'] for ref in refs}=={item.call_id for item in receipts[-24:]}
            coverage=r.binding['context_reference_coverage']
            assert coverage['complete'] is False and coverage['older_results_retained_in_server_journal']
            assert coverage['limit']==24 and coverage['denied']==0
            assert r.broker.revalidate_context_result(r.binding,{'call_id':receipts[0].call_id})['data']['value']=='0'
            assert len(r.calls)==30
        finally:await r.broker.close()
    asyncio.run(scenario())


def test_reading_result_pages_does_not_replace_business_evidence_with_reader_or_catalogue_receipts(rig):
    r=rig
    original=register_receipt(r.store,r.config,r.runtime,r.binding)
    async def scenario():
        try:
            await r.broker.prepare_model_context(r.binding)
            scoped=r.broker.identities[r.broker.bindings[r.broker._key(r.binding)]]['result_delivery'].runtime
            page=register_receipt(r.store,r.config,scoped,r.binding,capability='harness.read_result',
                arguments={'result_id':original.call_id,'path':'/data'})
            catalogue=register_receipt(r.store,r.config,scoped,r.binding,capability='harness.capabilities',arguments={})
            await r.broker.prepare_model_context(r.binding)
            refs=r.binding['context_evidence_references']
            assert [ref['result_id'] for ref in refs]==[original.call_id]
            assert {page.call_id,catalogue.call_id}.isdisjoint(ref['result_id'] for ref in refs)
            current=r.broker.revalidate_context_result(r.binding,{'call_id':page.call_id})
            assert current['call_id']==page.call_id
            assert current['data']['result_id']==original.call_id
            assert current['data']['content']==original.data
            r.store.revoke('alice')
            with pytest.raises(StoreError):
                r.broker.revalidate_context_result(r.binding,{'call_id':page.call_id})
            assert len(r.calls)==1
        finally:await r.broker.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('foreign',['actor','session','workspace'])
def test_known_journal_id_is_not_authority_to_cross_actor_session_or_workspace(rig,foreign):
    r=rig
    receipt=register_receipt(r.store,r.config,r.runtime,r.binding)
    if foreign=='workspace':
        session=r.store.create_session('alice',r.config.workspace('other'),'codex','personal','Other workspace')
        task,_=r.store.create_task(session,'Foreign question','one',per_user=20,total=20)
        binding=r.store.binding(task['binding_id'])|{'task_id':task['id']}
    else:
        _,_,binding=session_task(r.store,'bob' if foreign=='actor' else 'alice')
    binding=binding_context(r.store,binding)
    async def scenario():
        try:
            await r.broker.prepare_model_context(binding)
            assert not binding['context_evidence_references']
            with pytest.raises((StoreError,ProductError)):
                r.broker.revalidate_context_result(binding,{'call_id':receipt.call_id})
            assert len(r.calls)==1
        finally:await r.broker.close()
    asyncio.run(scenario())


def test_revoked_identity_cannot_reuse_an_old_result_or_regain_evidence_in_an_anchor(rig):
    r=rig
    receipt=register_receipt(r.store,r.config,r.runtime,r.binding)
    async def scenario():
        try:
            await r.broker.prepare_model_context(r.binding)
            assert len(r.binding['context_evidence_references'])==1
            r.store.revoke('alice')
            with pytest.raises(StoreError) as error:
                r.broker.revalidate_context_result(r.binding,{'call_id':receipt.call_id})
            assert error.value.code=='identity_expired'
            await r.broker.prepare_model_context(r.binding)
            assert r.binding['context_evidence_references']==[]
            assert not r.binding['context_reference_coverage']['complete']
            assert r.binding['context_reference_coverage']['denied']==1
            assert len(r.calls)==1
        finally:await r.broker.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('stored',[False,True])
def test_own_source_refusal_can_be_explained_without_regaining_source_access_or_old_payload(rig,stored):
    r=rig
    run=r.runtime.create_run('Refused source')
    scope=fingerprint({'tenant':r.config.tenant_id,'workspace':'main'})
    r.store.bind_runtime_run(scope,run,r.binding)
    if stored:
        r.runtime.registry.register(Capability('source.unavailable','Failed source',lambda args,ctx:Result(ok=False,
            error=Failure('capability_source_scope_denied','PRIVATE ORIGINAL SOURCE ERROR',details={'secret':'PRIVATE DETAIL'}))))
        receipt=r.runtime.call('source.unavailable',{},run_id=run)
    else:
        from uuid import uuid4
        receipt=r.runtime._reject('capability_source_scope_denied','PRIVATE ORIGINAL SOURCE ERROR',run,uuid4().hex,'hidden.source')
        with pytest.raises(StoreError):r.runtime.store.get_call(receipt.call_id)
    journal_count=len(r.runtime.store.list_calls(run))
    async def scenario():
        try:
            await r.broker.prepare_model_context(r.binding)
            current=r.broker.revalidate_context_result(r.binding,{'call_id':receipt.call_id})
            assert current['ok'] is False and current['error']['code']=='capability_source_scope_denied'
            assert current['data'] is None and not current['evidence_ids']
            assert 'PRIVATE' not in str(current)
            assert current['methodology']['current_identity_checked'] is True
            assert current['methodology']['source_reexecuted'] is False
            assert not r.calls and len(r.runtime.store.list_calls(run))==journal_count
            _,_,foreign=session_task(r.store,'bob')
            foreign=binding_context(r.store,foreign)
            await r.broker.prepare_model_context(foreign)
            with pytest.raises((StoreError,ProductError)):
                r.broker.revalidate_context_result(foreign,{'call_id':receipt.call_id})
            r.store.revoke('alice')
            with pytest.raises(StoreError) as error:
                r.broker.revalidate_context_result(r.binding,{'call_id':receipt.call_id})
            assert error.value.code=='identity_expired'
        finally:await r.broker.close()
    asyncio.run(scenario())


def test_refusal_event_port_returns_closed_metadata_and_refuses_ambiguous_events(rig):
    from uuid import uuid4
    r=rig
    run=r.runtime.create_run('Refusal metadata')
    identifier=uuid4().hex
    r.runtime.store.event('call.rejected',{'capability':'hidden.source','code':'permission_denied',
        'message':'PRIVATE SOURCE ERROR','arguments':{'secret':'PRIVATE'}},run,identifier)
    assert r.runtime.store.get_rejection(identifier)=={'call_id':identifier,'run_id':run,
        'capability':'hidden.source','code':'permission_denied'}
    r.runtime.store.event('call.rejected',{'capability':'hidden.source','code':'another_failure'},run,identifier)
    with pytest.raises(StoreError):r.runtime.store.get_rejection(identifier)


def test_admission_refusal_does_not_advertise_a_nonexistent_result_reader_reference(rig):
    from harness.transports.approval import MCPActionGate
    r=rig
    def authority(name,args=None):
        if name=='example.read':raise StoreError('capability_source_scope_denied','Source not admitted')
    gate=MCPActionGate(r.runtime,transport='stdio',validate_authority=authority)
    async def scenario():
        refused=await gate.execute('example.read',{},None)
        assert not refused.ok and refused.error.code=='capability_source_scope_denied'
        assert refused.delivery['receipt_available'] is False
        assert refused.delivery['rejection_event_recorded'] is True
        assert 'reader' not in refused.delivery and 'result_id' not in refused.delivery
        assert not r.calls
        with pytest.raises(StoreError):r.runtime.store.get_call(refused.call_id)
        assert r.runtime.store.get_rejection(refused.call_id)['code']=='capability_source_scope_denied'
    asyncio.run(scenario())


def test_collaborator_access_to_conversation_does_not_authorize_another_actors_raw_receipt(rig):
    r=rig
    r.store.ensure_workspace('main','company','alice',sources=())
    r.store.set_member('main','alice','bob','analyst',sources=())
    receipt=register_receipt(r.store,r.config,r.runtime,r.binding)
    r.store.task_state(r.task['id'],'completed')
    r.store.share_session(r.session['id'],'alice','bob','contributor')
    shared=r.store.session(r.session['id'],'bob')
    shared=r.store.revise(shared,r.config.workspace('main'),'bobs-account',actor_user_id='bob')
    task,_=r.store.create_task(shared,'Check shared history','bobs-question',actor_user_id='bob',per_user=20,total=20)
    binding=binding_context(r.store,r.store.binding(task['binding_id'])|{'task_id':task['id']})
    async def scenario():
        try:
            await r.broker.prepare_model_context(binding)
            assert not binding['context_evidence_references']
            with pytest.raises(StoreError) as error:
                r.broker.revalidate_context_result(binding,{'call_id':receipt.call_id})
            assert error.value.code=='result_scope_denied'
            assert len(r.calls)==1
        finally:await r.broker.close()
    asyncio.run(scenario())


def test_document_result_is_an_immutable_observation_but_rechecks_current_document_acl(rig):
    r=rig
    docs=r.tmp_path/'documents';docs.mkdir()
    source=docs/'contract.txt';source.write_text('Original approved contract.\n')
    r.config=replace(r.config,workspaces=(replace(r.config.workspace('main'),documents_root=docs),))
    r.broker=create_broker(r.store,r.config,r.runtime)
    class Documents:
        allowed=True
        validations=[]
        def authorize_path(self,session,user,path):
            self.validations.append((session,user,path))
            if not self.allowed:raise ProductError('document_access_denied','Document access revoked.',403)
    acl=Documents();r.broker.documents=acl
    async def scenario():
        try:
            await r.broker.prepare_model_context(r.binding)
            token=r.broker.bindings[r.broker._key(r.binding)]
            scoped=r.broker.identities[token]['result_delivery'].runtime
            receipt=register_receipt(r.store,r.config,scoped,r.binding,capability='repository.read',
                arguments={'path':'documents/contract.txt'})
            page=register_receipt(r.store,r.config,scoped,r.binding,capability='harness.read_result',
                arguments={'result_id':receipt.call_id,'path':'/data'})
            source.write_text('Changed source must never be substituted into an old observation.\n')
            current=r.broker.revalidate_context_result(r.binding,{'call_id':receipt.call_id})
            assert 'Original approved contract.' in str(current['data'])
            assert 'Changed source' not in str(current['data'])
            acl.allowed=False
            for call_id in (receipt.call_id,page.call_id):
                with pytest.raises(StoreError) as error:
                    r.broker.revalidate_context_result(r.binding,{'call_id':call_id})
                assert error.value.code=='document_access_denied'
            assert all(item[1]=='alice' for item in acl.validations)
        finally:await r.broker.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('governed_system',['sqlite'],indirect=True)
def test_protected_source_activation_is_rechecked_before_reusing_a_journal_observation(governed_system,tmp_path):
    from harness.access import SourceAccessPolicy,ACTIVATION_PASSPHRASE
    authority,store,data,original=governed_system
    binding=binding_context(store,original)
    policy=SourceAccessPolicy({'business':'production_identity_only'})
    calls=[]
    @contextmanager
    def guard(arguments):
        with policy.operation(('business',)):yield
    registry=Registry()
    registry.register(Capability('example.read','Protected fixture read',
        lambda arguments,context:calls.append(arguments) or {'value':'protected observed conclusion'},execution_guard=guard))
    runtime=Runtime(registry,tmp_path/'protected-journal.sqlite3',grants=('read',))
    runtime.data_service=data;runtime.source_access_policy=policy
    broker=create_broker(store,authority.config,runtime,authority)
    def actor():
        ctx=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
        return policy.actor_scope(store=store,workspace_id='space',user_id='alice',sources=ctx.sources,
            expires_at=binding['principal_expires_at'],session_id=binding['session_id'])
    async def scenario():
        try:
            with actor():policy.activate(ACTIVATION_PASSPHRASE)
            await broker.prepare_model_context(binding)
            scoped=broker.identities[broker.bindings[broker._key(binding)]]['result_delivery'].runtime
            receipt=register_receipt(store,authority.config,scoped,binding)
            assert broker.revalidate_context_result(binding,{'call_id':receipt.call_id})['ok']
            with actor():policy.deactivate()
            with pytest.raises(PermissionError):
                broker.revalidate_context_result(binding,{'call_id':receipt.call_id})
            await broker.prepare_model_context(binding)
            assert not binding['context_evidence_references']
            assert binding['context_reference_coverage']['denied']==1
            assert len(calls)==1
        finally:
            await broker.close();runtime.store.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('governed_system',['sqlite'],indirect=True)
def test_knowledge_receipt_is_reprojected_after_share_without_changing_its_complete_journal(governed_system,tmp_path):
    from test_knowledge_authority import proposal
    authority,store,data,original=governed_system
    binding=binding_context(store,original)
    item=proposal(authority,binding)
    registry=Registry()
    registry.register(Capability('legacy.doc_add','Governed proposal',lambda arguments,context:item,
        permission='knowledge.propose',read_only=False,mutation_class='technical'))
    runtime=Runtime(registry,tmp_path/'knowledge-journal.sqlite3',grants=('knowledge.propose',))
    runtime.data_service=data
    broker=create_broker(store,authority.config,runtime,authority)
    receipt=register_receipt(store,authority.config,runtime,binding,capability='legacy.doc_add',arguments={})
    journal=runtime.store.get_call(receipt.call_id)
    async def scenario():
        try:
            await broker.prepare_model_context(binding)
            assert 'PRIVATE EFFECTIVE DATE RULE' in str(broker.revalidate_context_result(binding,{'call_id':receipt.call_id}))
            store.share_session(binding['session_id'],'alice','bob','reader')
            current=broker.revalidate_context_result(binding,{'call_id':receipt.call_id})
            assert current['ok'] and current['data']['id']==item['id']
            assert 'PRIVATE EFFECTIVE DATE RULE' not in str(current)
            assert current['methodology']['shared_metadata_only'] is True
            assert current['evidence_ids']==[]
            assert runtime.store.get_call(receipt.call_id)==journal
            await broker.prepare_model_context(binding)
            assert binding['context_evidence_references'][0]['evidence_ids']==[]
            store.revoke('alice')
            with pytest.raises(StoreError) as error:
                broker.revalidate_context_result(binding,{'call_id':receipt.call_id})
            assert error.value.code=='identity_expired'
            assert runtime.store.get_call(receipt.call_id)==journal
        finally:
            await broker.close();runtime.store.close()
    asyncio.run(scenario())


def test_server_investigation_projection_survives_progressive_result_reauthorization(rig):
    """An observer note is not a mutation of the committed business receipt."""
    from mcp.shared.memory import create_connected_server_and_client_session
    r=rig
    async def observe(name, arguments, result, execute):
        return replace(result,methodology={**(result.methodology or {}),'investigation':{
            'ready_for_answer':True,'plan_revision':1,'required_count':0,
            'opportunity_count':0,'executed_count':0,'instructions':'Compose the answer.'}})
    r.binding['investigation_result_observer']=observe
    async def scenario():
        try:
            await r.broker.prepare_model_context(r.binding)
            record=r.broker.identities[r.broker.bindings[r.broker._key(r.binding)]]
            async with create_connected_server_and_client_session(record['server']) as client:
                response=await client.call_tool('example_read',{'value':'measured business fact'})
                value=response.structuredContent
                assert value['ok'],value.get('error')
                assert value['methodology']['investigation']['ready_for_answer'] is True
                stored=r.runtime.store.get_call(value['call_id'])['result']
                assert not (stored.get('methodology') or {}).get('investigation')
                page=await client.call_tool('harness_read_result',{
                    'result_id':value['call_id'],'path':'/methodology/investigation'})
                assert page.structuredContent['ok'],page.structuredContent
                assert page.structuredContent['data']['content']['ready_for_answer'] is True
                assert len(r.calls)==1
        finally:await r.broker.close()
    asyncio.run(scenario())


def test_broker_exposes_only_task_scoped_corrected_unexecuted_refusal(rig):
    from harness.context import TokenEstimate
    from mcp.shared.memory import create_connected_server_and_client_session
    r=rig
    async def scenario():
        try:
            await r.broker.prepare_model_context(r.binding)
            record=r.broker.identities[r.broker.bindings[r.broker._key(r.binding)]]
            budget=record['context_budget']
            budget.observe_preflight(TokenEstimate(272000,'full-fixture',True))
            async with create_connected_server_and_client_session(record['server']) as client:
                response=await client.call_tool('example_read',{'value':'exact pending question'})
                assert not response.structuredContent['ok'] and r.calls==[]
                assert r.broker.context_recovery_candidate(r.binding) is None
                budget.observe_preflight(TokenEstimate(0,'compacted-fixture',True))
                candidate=r.broker.context_recovery_candidate(r.binding)
                assert candidate['tool_name']=='example_read'
                assert candidate['arguments']=={'value':'exact pending question'}
                assert candidate['handler_executed'] is candidate['call_allocated'] is False
                assert r.broker.context_capacity(r.binding)['observation_revision']>candidate['observation_revision']
                assert r.broker.context_recovery_candidate(r.binding|{'task_id':'another-task'}) is None
                assert not r.calls
        finally:await r.broker.close()
    asyncio.run(scenario())
