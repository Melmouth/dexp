"""A result reference never bypasses custom transport business authority."""
import asyncio

import pytest

from harness.core import Capability,Registry,Runtime,StoreError
from harness.transports.mcp import make_server
from harness.context import TokenCounter


def test_common_instructions_are_transmitted_once_and_named_contracts_keep_their_identity(tmp_path):
    from mcp.shared.memory import create_connected_server_and_client_session
    registry=Registry()
    registry.register(Capability('source.describe','Describe the selected source object.',lambda args,ctx:{}))
    runtime=Runtime(registry,tmp_path/'journal.db')
    async def exercise():
        async with create_connected_server_and_client_session(make_server(runtime)) as client:
            initialized=await client.initialize()
            assert 'stable runtime_context.idempotency_key' in initialized.instructions
            assert 'harness_read_result' in initialized.instructions
            tools=(await client.list_tools()).tools
            assert all('Use runtime_context.run_id to continue an execution run.' not in tool.description for tool in tools)
            named=next(tool for tool in tools if tool.name=='source_describe')
            assert named.description.startswith('Describe the selected source object.')
            assert named.meta['harness/capability']=='source.describe'
            assert named.annotations.readOnlyHint is True
    try:asyncio.run(exercise())
    finally:runtime.store.close()


@pytest.mark.parametrize('revocation',['authority','permission','branch_permission'])
def test_reader_rechecks_business_authority_and_never_reexecutes_handler(tmp_path,revocation):
    from mcp.shared.memory import create_connected_server_and_client_session
    revoked=False;calls=[];checks=[]
    registry=Registry()
    registry.register(Capability('source.read','Read protected fixture',
        lambda arguments,context:calls.append(arguments) or {'secret_business_result':'prior authorized value'},
        action_permissions=lambda arguments:('source.special',)))
    runtime=Runtime(registry,tmp_path/'journal.db',grants={'read','source.special'})
    def authorize(name,arguments):
        checks.append(name)
        if name=='source.read' and revoked:raise StoreError('business_scope_revoked','Business scope revoked')
    server=make_server(runtime,validate_authority=authorize)
    async def exercise():
        nonlocal revoked
        async with create_connected_server_and_client_session(server) as client:
            original=(await client.call_tool('source_read',{})).structuredContent
            assert original['ok'] and original['data']['secret_business_result']=='prior authorized value'
            if revocation=='authority':revoked=True
            else:runtime.grants=frozenset({'runtime.inspect','source.special'} if revocation=='permission' else {'read','runtime.inspect'})
            received=await client.call_tool('harness_read_result',{'result_id':original['call_id'],'path':'/data'})
            assert received.isError is True
            result=received.structuredContent
            assert not result['ok'] and result['data'] is None
            assert result['error']['code']==('business_scope_revoked' if revocation=='authority' else 'permission_denied')
            assert 'prior authorized value' not in str(received)
            assert calls==[{}]
    try:asyncio.run(exercise())
    finally:runtime.store.close()


def test_wildcard_runtime_grant_remains_compatible_with_reader(tmp_path):
    from mcp.shared.memory import create_connected_server_and_client_session
    registry=Registry();calls=[]
    registry.register(Capability('source.read','Read fixture',lambda arguments,context:calls.append(1) or {'value':42}))
    runtime=Runtime(registry,tmp_path/'journal.db',grants={'*'})
    server=make_server(runtime)
    async def exercise():
        async with create_connected_server_and_client_session(server) as client:
            original=(await client.call_tool('source_read',{})).structuredContent
            result=(await client.call_tool('harness_read_result',{'result_id':original['call_id'],'path':'/data'})).structuredContent
            assert result['ok'] and result['data']['content']=={'value':42}
            assert calls==[1]
    try:asyncio.run(exercise())
    finally:runtime.store.close()


def test_named_reader_admits_optional_observation_evidence_but_no_extra_arguments(tmp_path):
    from mcp.shared.memory import create_connected_server_and_client_session
    captured=[];runtime=Runtime(Registry(),tmp_path/'journal.db')
    def read(arguments,context):
        captured.append(arguments)
        return {'result_id':arguments['result_id'], 'evidence_id':arguments['evidence_id'],
                'source_reexecuted':False}
    runtime.read_result=read
    server=make_server(runtime)
    async def exercise():
        async with create_connected_server_and_client_session(server) as client:
            tool=next(tool for tool in (await client.list_tools()).tools if tool.name=='harness_read_result')
            assert tool.annotations.readOnlyHint and tool.inputSchema['additionalProperties'] is False
            assert tool.inputSchema['properties']['evidence_id']['maxLength']==32
            arguments={'result_id':'a'*32,'evidence_id':'b'*32,'path':'/snapshot','limit':3}
            accepted=await client.call_tool('harness_read_result',arguments)
            assert not accepted.isError and accepted.structuredContent['data']['evidence_id']=='b'*32
            assert accepted.structuredContent['data']['result_id']=='a'*32
            assert accepted.structuredContent['data']['source_reexecuted'] is False
            denied=await client.call_tool('harness_read_result',{**arguments,'raw_sql':'SELECT private_data'})
            assert denied.isError and denied.structuredContent['error']['code']=='invalid_arguments'
            assert captured==[arguments]
    try:asyncio.run(exercise())
    finally:runtime.store.close()


@pytest.mark.parametrize('reader',[False,True])
def test_authority_revoked_during_serialization_cannot_deliver_old_source_body(tmp_path,reader):
    from mcp.shared.memory import create_connected_server_and_client_session
    state={'armed':False,'revoked':False};calls=[]
    registry=Registry()
    registry.register(Capability('source.read','Read fixture',lambda args,ctx:calls.append(1) or
        {'value':'PRIVATE SOURCE BEFORE REVOCATION'}))
    runtime=Runtime(registry,tmp_path/'journal.db')
    def authorize(name,args):
        if name=='source.read' and state['revoked']:
            raise StoreError('source_scope_revoked','Current source scope revoked')
    server=make_server(runtime,validate_authority=authorize)
    original_counter=TokenCounter()
    class RacingCounter:
        def count(self,value):
            counted=original_counter.count(value)
            if state['armed']:state['revoked']=True
            return counted
    runtime.result_delivery.counter=RacingCounter()
    async def exercise():
        async with create_connected_server_and_client_session(server) as client:
            if reader:
                initial=(await client.call_tool('source_read',{})).structuredContent
                assert initial['ok']
                state['armed']=True
                received=await client.call_tool('harness_read_result',{'result_id':initial['call_id'],'path':'/data'})
            else:
                state['armed']=True
                received=await client.call_tool('source_read',{})
            assert received.isError and received.structuredContent['error']['code']=='source_scope_revoked'
            assert 'PRIVATE SOURCE BEFORE REVOCATION' not in str(received)
            assert received.structuredContent['call_id']
            assert received.structuredContent['delivery']['receipt_available']
            assert calls==[1]
    try:asyncio.run(exercise())
    finally:runtime.store.close()
