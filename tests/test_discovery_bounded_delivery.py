"""Real bounded catalogue pages are navigation, never implicit revocation."""
from copy import deepcopy
import json
import sqlite3
from contextlib import closing

import pytest

from harness.clients.hooks import handle_event
from harness.clients.discovery import METADATA_FIELDS, observe_catalog, observe_catalog_page
from harness.context.results import install_result_delivery
from harness.core import Capability, Registry, Runtime
from harness.transports.controls import install_controls


@pytest.mark.parametrize('client',['codex','claude'])
def test_real_deferred_catalogue_and_partial_projection_keep_known_tools(tmp_path,client):
    registry=Registry()
    schema={'type':'object','properties':{},'additionalProperties':False}
    huge={'type':'object','properties':{'table':{'type':'string','enum':[
        'client_table_'+str(i)+'_'+('x'*140) for i in range(4000)]}},'additionalProperties':False}
    for name,value in [('execute_sql',schema),('describe_schema',huge),('search_columns',schema)]:
        registry.register(Capability('legacy.'+name,'fixture',lambda a,c:{},input_schema=value))
    runtime=Runtime(registry,tmp_path/'runtime.db')
    install_controls(runtime)
    delivery=install_result_delivery(runtime,budget=lambda:4096)
    def hook(kind,name,args,value=None):
        payload={'session_id':'bounded-catalogue','tool_name':'mcp__harness__'+name,'tool_input':args}
        if value is not None:payload['tool_response']=value
        return handle_event(tmp_path,client,kind,payload)
    def decision(name):
        return hook('PreToolUse',name,{}).get('hookSpecificOutput',{}).get('permissionDecision')
    try:
        initial_args={'names':['execute_sql']}
        initial=runtime.call('harness.capabilities',initial_args)
        hook('PostToolUse','harness_capabilities',initial_args,initial.to_dict())
        assert decision('execute_sql')!='deny'
        args={'names':['describe_schema'],'details':True}
        raw=runtime.call('harness.capabilities',args)
        projected=delivery.project('harness.capabilities',args,raw)
        assert projected.delivery['complete'] is False
        # Historical progressive receipts have no inline routing header.
        historical=projected.to_dict()
        historical['delivery'].pop('catalog_routes',None)
        hook('PostToolUse','harness_capabilities',args,historical)
        reader={'result_id':raw.call_id,'path':'/data/items','limit':1,
                'view_sha256':projected.delivery['view_sha256']}
        deferred=delivery.read(reader)
        assert deferred['content_deferred'] and deferred['content'] is None
        result={'ok':True,'data':deferred}
        hook('PostToolUse','harness_read_result',reader,result)
        assert decision('execute_sql')!='deny'
        assert decision('describe_schema')=='deny'
        assert decision('search_columns')=='deny'
        narrow={**reader,'fields':['name']}
        page=delivery.read(narrow)
        hook('PostToolUse','harness_read_result',narrow,{'ok':True,'data':page})
        assert decision('execute_sql')!='deny'
        assert decision('describe_schema')=='deny'
        metadata={**reader,'fields':list(METADATA_FIELDS)}
        page=delivery.read(metadata)
        assert not page.get('content_deferred'), page
        hook('PostToolUse','harness_read_result',metadata,{'ok':True,'data':page})
        assert decision('describe_schema')!='deny'
        assert decision('search_columns')=='deny'
        with closing(sqlite3.connect(tmp_path/'.harness/clients/hooks.sqlite3')) as db:
            state=json.loads(db.execute('SELECT state FROM sessions').fetchone()[0])
        assert set(state['capabilities'])=={'legacy.execute_sql','legacy.describe_schema'}
    finally:
        runtime.store.close()


def test_deferred_navigation_does_not_hide_wrong_immutable_view_or_forged_metadata():
    from test_catalog_discovery_client import partial_result,page,ITEMS,METADATA_FIELDS
    state={}
    observe_catalog(state,partial_result())
    valid=page(ITEMS[:1],0)
    valid['data'].update(content=None,content_deferred=True,complete=False)
    assert observe_catalog_page(state,valid)=='pending'
    assert not state['capabilities']
    forged=deepcopy(valid)
    forged['data']['view_sha256']='0'*64
    assert observe_catalog_page(state,forged)=='invalid'
    forged=page(ITEMS[:1],0)
    forged['data']['fields']=list(METADATA_FIELDS)
    forged['data']['content'][0]['mcp_tool_name']='data_query'
    assert observe_catalog_page(state,forged)=='invalid'
    assert not state['capabilities']
