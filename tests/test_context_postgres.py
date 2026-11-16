"""Opt-in context receipts and private MCP on a disposable PostgreSQL authority."""
from copy import deepcopy
import json
import os
from types import SimpleNamespace

import pytest

from harness.context.results import install_result_delivery
from harness.core import Capability,Registry,Runtime,Store
from harness.persistence import migration_context,register_tree
from harness.product.config import ProductConfig,Workspace
from harness.product.context_history import build_anchor
from harness.product.runtime_bridge import MCPBroker
from harness.product.store import ProductStore

from test_postgres_persistence import settings  # noqa: F401
from mcp_protocol import initialize,rpc_result


pytestmark=pytest.mark.skipif(not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'),
    reason='Explicit isolated PostgreSQL context qualification required')


def source_registry(calls):
    registry=Registry()
    def read(arguments,context):
        calls.append(deepcopy(arguments))
        return {'conditions':['same organization','valid at transaction date','not deleted'],
            'rows':[{'id':index,'description':'é漢字'*40} for index in range(80)]}
    registry.register(Capability('example.read','Read the local synthetic fixture',read))
    return registry


def test_postgres_get_call_and_progressive_reader_survive_reopen_without_reexecuting(tmp_path,settings):
    path=tmp_path/'journal.sqlite3'
    with migration_context():
        initial=Store(path,persistence=settings)
        initial.close()
    calls=[]
    registry=source_registry(calls)
    runtime=Runtime(registry,Store(path),grants=('read',))
    original=runtime.call('example.read',{'focus':'invoice-item'})
    assert original.ok
    before=runtime.store.get_call(original.call_id)
    assert before['arguments']=={'focus':'invoice-item'}
    assert before['result']==original.to_dict()
    assert before['status']=='completed' and before['capability']=='example.read'
    runtime.store.close()
    reopened=Runtime(registry,Store(path),grants=('read',))
    try:
        assert reopened.store.is_postgres and not path.exists()
        assert reopened.store.get_call(original.call_id)==before
        delivery=install_result_delivery(reopened)
        projected=delivery.project('example.read',before['arguments'],original)
        assert projected.delivery and projected.delivery['result_id']==original.call_id
        conditions=delivery.read({'result_id':original.call_id,'path':'/data/conditions'})
        assert conditions['content']==original.data['conditions']
        rows=delivery.read({'result_id':original.call_id,'path':'/data/rows','fields':['id'],'limit':3})
        assert rows['content']==[{'id':0},{'id':1},{'id':2}]
        assert not rows['source_reexecuted'] and not rows['freshness_rechecked']
        assert calls==[{'focus':'invoice-item'}]
        assert reopened.store.get_call(original.call_id)==before
    finally:
        reopened.store.close()


def test_postgres_private_mcp_reader_checks_authentication_and_revocation_without_source_replay(tmp_path,settings):
    from starlette.testclient import TestClient
    from harness.config import Config
    from harness.persistence.migrations import migrate_workspace
    register_tree(tmp_path,settings)
    root=tmp_path/'product'
    runtime_state=tmp_path/'workspace-state'
    # Use the operator migration path so every runtime authority, including
    # durable projection-consumer cursors, exists before a service opens it.
    migrated=migrate_workspace(Config(tmp_path,runtime_state,persistence=settings))
    assert migrated['sources_contacted'] is False and migrated['models_contacted'] is False
    with migration_context():
        product=ProductStore(root,persistence=settings)
        product.close()
    product=ProductStore(root,persistence=settings)
    calls=[]
    runtime=Runtime(source_registry(calls),Store(runtime_state/'runtime.db'),grants=('read',))
    runtime.data_service=SimpleNamespace(sources={},access_policy=None)
    workspace=Workspace('main',users=('alice',),capabilities=('read',))
    config=ProductConfig(state=root,workspaces=(workspace,))
    bridge=SimpleNamespace(admit=lambda binding:None,runtime=lambda selected:runtime)
    broker=MCPBroker(config,bridge,product)
    session=product.create_session('alice',workspace,'codex','personal','Context QA')
    now=product.clock()
    task,_=product.create_task(session,'Read observed conditions','context-qa',per_user=4,total=4,
        dispatch_context={'principal':{'user_id':'alice','issued_at':now-1,'expires_at':now+300},
            'connection_mode':'enterprise_api'})
    lease=product.claim_dispatch('context-qa-worker','context-qa-host',ttl=300)
    assert lease and lease['task']['id']==task['id']
    binding={**product.binding(task['binding_id']),'task_id':task['id'],'role':'main',
        'principal_issued_at':now-1,'principal_expires_at':now+300,
        'lease_owner':'context-qa-worker','lease_generation':lease['generation'],
        'model_context_limit':272000,'context_anchor':build_anchor([],'Read observed conditions')}
    prepared=broker._prepare_identity(binding,broker._key(binding))
    server,app,_,_,token=prepared
    headers={'Accept':'application/json, text/event-stream','Authorization':'Bearer '+token}
    try:
        with TestClient(app,base_url='http://127.0.0.1:'+str(config.port)) as client:
            unauthorized=client.post('/mcp',json={'jsonrpc':'2.0','id':1,'method':'tools/list','params':{}},
                headers={'Accept':headers['Accept'],'Authorization':'Bearer incorrect-context-qa-token'})
            assert unauthorized.status_code==401
            misdirected=client.post('/mcp',json={'jsonrpc':'2.0','id':1,'method':'tools/list','params':{}},
                headers={**headers,'Host':'127.0.0.1:8000'})
            assert misdirected.status_code==421
            initialize(client,headers)
            def call(name,arguments):
                envelope=rpc_result(client.post('/mcp',json={'jsonrpc':'2.0','id':2,
                    'method':'tools/call','params':{'name':name,'arguments':arguments}},headers=headers))
                return envelope.get('structuredContent') or json.loads(envelope['content'][0]['text'])
            tools=rpc_result(client.post('/mcp',json={'jsonrpc':'2.0','id':3,
                'method':'tools/list','params':{}},headers=headers))['tools']
            business=next(tool['name'] for tool in tools if tool.get('_meta',{}).get('harness/capability')=='example.read')
            observed=call(business,{'focus':'invoice-item'})
            assert observed['ok'] and observed.get('delivery')
            identifier=observed['call_id']
            original=runtime.store.get_call(identifier)
            page=call('harness_read_result',{'result_id':identifier,'path':'/data/conditions'})
            assert page['ok'] and page['data']['content']==original['result']['data']['conditions']
            assert not page['data']['source_reexecuted']
            product.revoke('alice')
            denied=call('harness_read_result',{'result_id':identifier,'path':'/data/conditions'})
            assert denied['ok'] is False and denied['error']['code']=='identity_expired'
            assert 'same organization' not in json.dumps(denied)
            assert calls==[{'focus':'invoice-item'}]
            assert runtime.store.get_call(identifier)==original
    finally:
        runtime.store.close()
        product.close()
