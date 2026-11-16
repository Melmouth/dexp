"""Critical exact tool routes precede optional contracts in bounded native views."""
from contextlib import closing
from copy import deepcopy
import json
import sqlite3

import pytest

from harness.clients.discovery import observe_catalog
from harness.clients.hooks import handle_event
from harness.context.results import _excerpt, _section, install_result_delivery
from harness.core import Capability, Registry, Runtime
from harness.transports.controls import install_controls
from harness.transports.tool_names import CATALOG_METADATA_FIELDS


NAMES=('describe_schema','search_columns','execute_sql','doc_lookup','etl_lineage','etl_get_sql',
       'profile_table','check_duplicates','find_columns','doc_search','km_lookup')


@pytest.fixture
def routing(tmp_path):
    registry=Registry()
    huge={'type':'object','properties':{'optional':{'type':'string','enum':[
        'table_'+str(index)+'_'+'x'*120 for index in range(1000)]}},'additionalProperties':False}
    for name in NAMES:
        registry.register(Capability('legacy.'+name,'Read fixture',lambda a,c:{},input_schema=huge))
    runtime=Runtime(registry,tmp_path/'runtime.db',max_stored_result_bytes=32*1024*1024)
    install_controls(runtime)
    delivery=install_result_delivery(runtime,budget=lambda:4096)
    yield runtime,delivery
    runtime.store.close()


@pytest.mark.parametrize('client',['codex','claude'])
@pytest.mark.parametrize('mode',['selected_contracts','index_page'])
def test_real_four_k_budget_directly_admits_only_exact_eight_routes(routing,tmp_path,client,mode):
    runtime,delivery=routing
    names=sorted(NAMES)[:8]
    args=({'names':names,'details':True} if mode=='selected_contracts' else {'offset':0,'limit':8})
    raw=runtime.call('harness.capabilities',args)
    view=delivery.project('harness.capabilities',args,raw)
    routes=view.delivery.get('catalog_routes')
    if routes is None:
        from harness.clients.discovery import _items
        records=_items(view.to_dict())
        rows=[[item[field] for field in CATALOG_METADATA_FIELDS] for item in records]
    else:
        assert routes['fields']==list(CATALOG_METADATA_FIELDS)
        rows=routes['items']
    assert len(rows)==8
    assert delivery._wire_count(delivery._stamp(view,'a'*32).to_dict()).value<=4096
    def hook(kind,name,arguments,**extra):
        return handle_event(tmp_path,client,kind,{'session_id':'inline-routes',
            'tool_name':'mcp__harness__'+name,'tool_input':arguments,**extra})
    hook('PostToolUse','harness_capabilities',args,tool_response=view.to_dict())
    allowed={row[1] for row in rows}
    for name in NAMES:
        decision=hook('PreToolUse',name,{})
        assert (decision.get('hookSpecificOutput',{}).get('permissionDecision')!='deny') is (name in allowed)
    with closing(sqlite3.connect(tmp_path/'.harness/clients/hooks.sqlite3')) as db:
        state=json.loads(db.execute('SELECT state FROM sessions').fetchone()[0])
    assert len(state['capabilities'])==8 and not state['capability_catalog_complete']
    if mode=='selected_contracts':
        assert 'capability_catalog_pending' not in state
    runtime.grants=frozenset({'runtime.inspect'})
    denied=runtime.call('legacy.'+next(iter(allowed)),{})
    assert not denied.ok and denied.error.code=='permission_denied'


@pytest.mark.parametrize('change',['version','fields','row','offset','reference','readonly','name'])
def test_inline_routes_reject_inconsistent_binding_and_malformed_metadata(routing,change):
    runtime,delivery=routing
    args={'names':['describe_schema'],'details':True}
    value=delivery.project('harness.capabilities',args,runtime.call('harness.capabilities',args)).to_dict()
    route=value['delivery']['catalog_routes']
    if change=='version':route['catalog_version']='0'*64
    elif change=='fields':route['fields'].reverse()
    elif change=='row':route['items'][0].pop()
    elif change=='offset':route['offset']=1
    elif change=='reference':value['delivery']['result_id']='0'*32
    elif change=='readonly':route['items'][0][3]='true'
    else:route['items'][0][0]='legacy.search_columns';route['items'][0][1]='search_columns'
    state={}
    assert observe_catalog(state,value,args)=='invalid'
    assert not state.get('capabilities')


def test_route_delivery_does_not_rewrite_original_contracts(routing):
    runtime,delivery=routing
    args={'names':['describe_schema'],'details':True}
    raw=runtime.call('harness.capabilities',args)
    before=deepcopy(runtime.store.get_call(raw.call_id))
    view=delivery.project('harness.capabilities',args,raw)
    assert 'input_schema' not in json.dumps(view.delivery['catalog_routes'])
    page=delivery.read({'result_id':raw.call_id,'path':'/data/items/0/input_schema/properties/optional/enum/999',
                        'view_sha256':view.delivery['view_sha256']})
    assert page['content']=='table_999_'+'x'*120
    assert runtime.store.get_call(raw.call_id)==before


def test_deferred_object_descriptors_offer_observed_bounded_keys_without_values():
    value={'wrapper':{'etl':{'record':{'sql_nodes':[{'statement':'BUSINESS_VALUE_SENTINEL'}],
                          'not_available':False,'actual_expressions':[]}}}}
    excerpt=_excerpt(value,'/data',width=8)
    section=excerpt['wrapper']['etl']['record']['section']
    assert section['available_fields']==['actual_expressions','not_available','sql_nodes']
    assert section['available_fields_complete'] is True
    assert 'BUSINESS_VALUE_SENTINEL' not in json.dumps(section)
    large=_section({str(index):'SECRET_VALUE' for index in range(30)},'/data/profile')
    assert len(large['available_fields'])<=8
    assert large['available_fields_complete'] is False
    assert 'field_paths' not in large and 'SECRET_VALUE' not in json.dumps(large)


def test_selected_page_offset_is_distinct_from_original_result_item_index(routing):
    from harness.clients.discovery import guidance
    runtime,delivery=routing
    names=sorted(NAMES)
    args={'names':names,'details':True,'offset':8,'limit':8}
    raw=runtime.call('harness.capabilities',args)
    view=delivery.project('harness.capabilities',args,raw)
    routes=view.delivery['catalog_routes']
    assert routes['offset']==8 and len(routes['items'])==3
    state={}
    assert observe_catalog(state,view.to_dict(),args)=='pending'
    assert sorted(state['capability_catalog_pending']['entries'])==['10','8','9']
    assert set(state['capabilities'])=={'legacy.'+name for name in names[8:]}
    first=delivery.read({'result_id':raw.call_id,'path':'/data/items/0/mcp_tool_name',
                        'view_sha256':view.delivery['view_sha256']})
    assert first['content']==names[8]
    assert '"offset":0' in guidance(state)
    args={**args,'offset':0,'version':view.data['catalog_version']}
    raw=runtime.call('harness.capabilities',args)
    assert raw.data['format']=='stored_result'
    view=delivery.project('harness.capabilities',args,raw)
    assert observe_catalog(state,view.to_dict(),args)=='accepted'
    assert set(state['capabilities'])=={'legacy.'+name for name in names}
    assert state['capability_catalog_complete'] is False


def test_budget_limited_route_prefix_never_admits_unseen_selection(tmp_path):
    from harness.clients.discovery import guidance
    registry=Registry()
    names=['capability_'+str(index)+'_'+'x'*48 for index in range(8)]
    schema={'type':'object','properties':{},'additionalProperties':False}
    for name in names:
        registry.register(Capability('legacy.'+name,'Read only',lambda a,c:{},input_schema=schema))
    runtime=Runtime(registry,tmp_path/'runtime.db')
    install_controls(runtime)
    delivery=install_result_delivery(runtime,budget=lambda:4096)
    try:
        args={'names':names,'details':True}
        raw=runtime.call('harness.capabilities',args)
        assert raw.ok, raw.to_dict()
        view=delivery.project('harness.capabilities',args,raw)
        routes=view.delivery['catalog_routes']
        assert routes['truncated'] is True
        assert 0<len(routes['items'])<8
        state={}
        assert observe_catalog(state,view.to_dict(),args)=='pending'
        assert len(state['capabilities'])==len(routes['items'])
        assert not state['capability_catalog_complete']
        assert f'"offset":{len(routes["items"])}' in guidance(state)
        assert delivery._wire_count(view.to_dict()).value<=4096
    finally:
        runtime.store.close()
