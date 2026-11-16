"""Delivered tools are admitted precisely; partial discovery is never full coverage."""
from copy import deepcopy
import json

import pytest

from harness.clients.discovery import METADATA_FIELDS,capability_map,guidance,observe_catalog,observe_catalog_page
from harness.clients.hooks import handle_event
from harness.transports.controls import CONTROL_NAMES
from harness.transports.tool_names import named_input_schema


VERSION='1'*64
OTHER_VERSION='2'*64
REFERENCE='a'*32
VIEW='b'*64
ITEMS=[{'name':'legacy.execute_sql','mcp_tool_name':'execute_sql','permission':'legacy',
        'read_only':True,'runtime_context_field':'runtime_context'},
       {'name':'legacy.doc_add','mcp_tool_name':'doc_add','permission':'legacy',
        'read_only':False,'runtime_context_field':'runtime_context'},
       *[{'name':internal,'mcp_tool_name':public,'permission':'runtime.inspect',
          'read_only':True,'runtime_context_field':'runtime_context'}
         for public,internal in CONTROL_NAMES.items()]]


def response(items=None,**data):
    selected=deepcopy(ITEMS if items is None else items)
    return {'ok':True,'call_id':REFERENCE,'run_id':'c'*32,'evidence_ids':['d'*32],
        'data':{'schema_version':1,'catalog_version':VERSION,'total':len(ITEMS),
            'selected_total':len(ITEMS),'items':selected,'next_offset':None,'unchanged':False,**data}}


def contracts(items):
    return [{**item,'input_schema':named_input_schema({'type':'object',
        'properties':{'query':{'type':'string'}},'additionalProperties':False})} for item in deepcopy(items)]


def test_complete_result_index_and_reserved_controls_preserve_exact_mapping():
    state={}
    assert observe_catalog(state,response())=='accepted'
    assert state['connected'] is True and state['capability_catalog_version']==VERSION
    assert state['capabilities']['harness.read_result']=={'mcp_tool_name':'harness_read_result','read_only':True}
    assert state['capabilities']['legacy.doc_add']['read_only'] is False


def test_legacy_list_remains_supported_without_guessed_provider_aliases():
    state={}
    assert observe_catalog(state,deepcopy(ITEMS))=='accepted'
    assert state['capabilities']==capability_map(ITEMS)
    assert capability_map([{'name':'legacy.execute_sql','mcp_tool_name':'data_query','read_only':True}]) is None


def test_reversible_complete_index_decodes_only_with_explicit_encoding():
    value=response()
    columns=list(ITEMS[0])
    value['data']['items']={'columns':columns,'rows':[[item[key] for key in columns] for item in ITEMS]}
    value['delivery']={'complete':True,'encoding':'json-row-tables-v1','table_paths':['/data/items']}
    state={}
    assert observe_catalog(state,value)=='accepted'
    assert state['capabilities']==capability_map(ITEMS)
    value['delivery']['table_paths']=[]
    assert observe_catalog({},value)=='invalid'


def test_constant_columns_are_declared_once_and_never_inferred():
    value=response()
    columns=[key for key in ITEMS[0] if key!='runtime_context_field']
    value['data']['items']={'columns':columns,'rows':[[item[key] for key in columns] for item in ITEMS],
        'constants':{'runtime_context_field':'runtime_context'}}
    value['delivery']={'complete':True,'encoding':'json-row-tables-v1','table_paths':['/data/items']}
    state={}
    assert observe_catalog(state,value)=='accepted'
    assert state['capabilities']==capability_map(ITEMS)
    value['data']['items']['constants']['name']='cannot_override_row'
    assert observe_catalog({},value)=='invalid'


def test_named_contract_and_unchanged_do_not_erase_previously_complete_index():
    state={}
    assert observe_catalog(state,response())=='accepted'
    before=deepcopy(state['capabilities'])
    assert observe_catalog(state,response(contracts(ITEMS[:1]),selected_total=1),{'names':['execute_sql'],'details':True})=='accepted'
    assert state['capabilities']==before
    assert observe_catalog(state,response([],unchanged=True))=='accepted'
    assert state['capabilities']==before
    unknown={}
    assert observe_catalog(unknown,response([],unchanged=True))=='pending'
    assert not unknown['connected']


def test_changed_partial_contract_cannot_retain_old_permissions():
    state={}
    observe_catalog(state,response())
    assert observe_catalog(state,response(ITEMS[:1],catalog_version=OTHER_VERSION,selected_total=1),{'names':['execute_sql']})=='accepted'
    assert state['connected'] and state['capabilities']==capability_map(ITEMS[:1])
    assert not state['capability_catalog_complete']


def test_explicit_catalog_pages_admit_only_delivered_tools_and_track_complete_coverage():
    state={}
    assert observe_catalog(state,response(ITEMS[2:],next_offset=None),{'offset':2,'limit':2})=='pending'
    assert state['connected'] and not state['capability_catalog_complete']
    assert state['capabilities']==capability_map(ITEMS[2:])
    assert observe_catalog(state,response(ITEMS[:2],next_offset=2),{'offset':0,'limit':2})=='accepted'
    assert state['capabilities']==capability_map(ITEMS)
    assert state['capability_catalog_complete']


def partial_result():
    value=response([])
    value['delivery']={'complete':False,'result_id':REFERENCE,'view_sha256':VIEW}
    return value


def page(items,offset):
    return {'ok':True,'data':{'result_id':REFERENCE,'view_sha256':VIEW,
        'section':{'path':'/data/items','kind':'array','size':len(ITEMS)},
        'offset':offset,'returned':len(items),'selection_size':len(ITEMS),'fields':None,
        'content':deepcopy(items),'next_offset':offset+len(items) if offset+len(items)<len(ITEMS) else None}}


def test_progressive_index_recovers_completely_from_original_result_pages():
    state={}
    assert observe_catalog(state,partial_result())=='pending'
    assert not state['connected']
    assert observe_catalog_page(state,page(ITEMS[:2],0))=='pending'
    assert observe_catalog_page(state,page(ITEMS[2:],2))=='accepted'
    assert state['connected'] and state['capabilities']==capability_map(ITEMS)


@pytest.mark.parametrize('change',[
    {'view_sha256':'c'*64},{'fields':['name','read_only']},{'content_deferred':True},
    {'selection_size':100},{'returned':100},{'offset':-1},{'next_offset':999}])
def test_progressive_catalog_rejects_mixed_or_partial_pages(change):
    state={}
    observe_catalog(state,partial_result())
    value=page(ITEMS[:2],0);value['data'].update(change)
    assert observe_catalog_page(state,value)==('pending' if 'fields' in change else 'invalid')
    assert not state['connected']


@pytest.mark.parametrize('client',['codex','claude'])
def test_hook_allows_server_reader_before_complete_discovery_and_preserves_write_guards(tmp_path,client):
    def event(kind,tool,**payload):
        return handle_event(tmp_path,client,kind,{'session_id':'catalog-pages',
            'tool_name':'mcp__harness__'+tool,**payload})
    guidance=event('PostToolUse','harness_capabilities',tool_response=partial_result())
    assert 'harness_read_result' in guidance['hookSpecificOutput']['additionalContext']
    assert event('PreToolUse','harness_read_result',tool_input={
        'result_id':REFERENCE,'path':'/data/items','offset':0,'limit':2})=={}
    for items,offset in ((ITEMS[:2],0),(ITEMS[2:],2)):
        observed=event('PostToolUse','harness_read_result',tool_response=page(items,offset))
        assert 'permissionDecision' not in observed.get('hookSpecificOutput',{})
    admitted=event('PreToolUse','execute_sql',tool_input={'db':'business','sql':'SELECT 1'})
    assert admitted.get('hookSpecificOutput',{}).get('permissionDecision')!='deny'
    denied=event('PreToolUse','doc_add',tool_input={'content':'a conclusion'})
    assert denied['hookSpecificOutput']['permissionDecision']=='deny'
    assert 'SELECT 1' not in json.dumps([path.read_text() for path in (tmp_path/'.harness').rglob('*.json')])


NAMED=contracts([{'name':'legacy.'+name,'mcp_tool_name':name,'permission':'legacy',
    'read_only':name!='doc_add','runtime_context_field':'runtime_context'}
    for name in ('describe_schema','doc_add','doc_search','search_columns')])
NAMES=[item['mcp_tool_name'] for item in NAMED]


def named_response(offset=0,limit=2,*,version=VERSION,progressive=False):
    items=NAMED[offset:offset+limit]
    value=response(items,catalog_version=version,total=79,selected_total=len(NAMED),
        next_offset=offset+len(items) if offset+len(items)<len(NAMED) else None)
    if progressive:
        value['data']['items']={'section':{'path':'/data/items','kind':'array','size':len(items)},'complete':False}
        value['delivery']={'complete':False,'result_id':REFERENCE,'view_sha256':VIEW}
    arguments={'names':NAMES,'details':True,'offset':offset,'limit':limit}
    return value,arguments


@pytest.mark.parametrize('offsets',[(0,2),(2,0)])
def test_named_contract_pages_admit_exact_tools_without_loading_global_index(offsets):
    state={}
    for number,offset in enumerate(offsets):
        value,arguments=named_response(offset)
        assert observe_catalog(state,value,arguments)==('pending' if number==0 else 'accepted')
        expected=NAMED[offset:offset+2] if number==0 else NAMED
        assert state['capabilities']==capability_map(expected)
        assert state['connected'] and not state['capability_catalog_complete']
    assert len(state['capabilities'])==4 and state['capability_catalog_total']==79


def test_named_contracts_accept_exact_row_encoding():
    value,arguments=named_response()
    items=value['data']['items']
    constants={key:items[0][key] for key in ('read_only','runtime_context_field','input_schema')
               if all(item[key]==items[0][key] for item in items)}
    columns=[key for key in items[0] if key not in constants]
    value['data']['items']={'columns':columns,'rows':[[item[key] for key in columns] for item in items],
        'constants':constants}
    value['delivery']={'complete':True,'encoding':'json-row-tables-v1','table_paths':['/data/items']}
    state={}
    assert observe_catalog(state,value,arguments)=='pending'
    assert state['capabilities']==capability_map(items)


@pytest.mark.parametrize('change',[
    {'name':'legacy.execute_sql','mcp_tool_name':'execute_sql'},
    {'mcp_tool_name':'execute_sql'},{'read_only':'true'},{'input_schema':None},
    {'input_schema':{'type':'object','properties':{}}},
    {'input_schema':{'type':'string'}},{'runtime_context_field':'other'}])
def test_named_discovery_rejects_unrequested_forged_or_missing_contracts(change):
    value,arguments=named_response()
    value['data']['items'][0].update(change)
    state={}
    assert observe_catalog(state,value,arguments)=='invalid'
    assert not state.get('capabilities')


@pytest.mark.parametrize('change',[{'schema_version':True},{'catalog_version':OTHER_VERSION},
    {'selected_total':3},{'total':True},{'next_offset':3}])
def test_named_discovery_rejects_mismatched_selection_and_requested_version(change):
    value,arguments=named_response()
    arguments['version']=VERSION
    value['data'].update(change)
    assert observe_catalog({},value,arguments)=='invalid'


def test_same_version_cannot_change_permission_or_drop_another_discovered_tool():
    state={}
    value,arguments=named_response()
    assert observe_catalog(state,value,arguments)=='pending'
    before=deepcopy(state['capabilities'])
    value['data']['items'][0]['read_only']=False
    assert observe_catalog(state,value,arguments)=='invalid'
    assert state['capabilities']==before
    value,arguments=named_response(offset=2,version=OTHER_VERSION)
    assert observe_catalog(state,value,arguments)=='pending'
    assert state['capabilities']==capability_map(NAMED[2:])
    assert state['capability_catalog_version']==OTHER_VERSION


def named_reader_page(items,offset=0,*,size=2):
    value=page(items,offset)
    value['data']['section']['size']=size
    value['data']['selection_size']=size
    value['data']['next_offset']=offset+len(items) if offset+len(items)<size else None
    return value


def test_progressive_named_contracts_separate_result_page_offsets_from_selection_and_total():
    state={}
    value,arguments=named_response(offset=2,progressive=True)
    assert observe_catalog(state,value,arguments)=='pending'
    assert not state['capabilities']
    # This result has two rows; its selection has four tools, the global index 79.
    assert observe_catalog_page(state,named_reader_page(NAMED[3:],1))=='pending'
    assert state['capabilities']==capability_map(NAMED[3:])
    assert observe_catalog_page(state,named_reader_page(NAMED[2:3]))=='pending'
    assert state['capabilities']==capability_map(NAMED[2:])
    value,arguments=named_response(offset=0)
    assert observe_catalog(state,value,arguments)=='accepted'
    assert state['capabilities']==capability_map(NAMED)
    assert not state['capability_catalog_complete']


@pytest.mark.parametrize('offsets',[(0,2),(2,0)])
def test_progressive_named_metadata_admits_exact_tools_and_guides_to_next_catalog_page(offsets):
    state={}
    for index,offset in enumerate(offsets):
        value,arguments=named_response(offset=offset,progressive=True)
        assert observe_catalog(state,value,arguments)=='pending'
        instructions=guidance(state)
        assert 'harness_read_result {' in instructions and '"fields":' in instructions
        metadata=[{key:item[key] for key in METADATA_FIELDS} for item in NAMED[offset:offset+2]]
        reader=named_reader_page(metadata)
        reader['data']['fields']=list(METADATA_FIELDS)
        assert observe_catalog_page(state,reader)==('pending' if index==0 else 'accepted')
        instructions=guidance(state)
        if index==0:
            # Reading the current Result is done; return to the other catalogue
            # selection page rather than looping over the immutable result.
            assert 'harness_read_result {' not in instructions
            assert f'"offset":{offsets[1]}' in instructions
        assert state['capabilities']==capability_map(NAMED[offset:offset+2] if index==0 else NAMED)
    assert not state['capability_catalog_complete']


@pytest.mark.parametrize('change',[{'runtime_context_field':'other'},{'mcp_tool_name':'execute_sql'},
    {'name':'legacy.execute_sql'},{'read_only':'true'}])
def test_progressive_metadata_rejects_forged_routing_without_granting_tools(change):
    state={}
    value,arguments=named_response(progressive=True)
    observe_catalog(state,value,arguments)
    items=[{key:item[key] for key in METADATA_FIELDS} for item in NAMED[:2]]
    items[0].update(change)
    reader=named_reader_page(items)
    reader['data']['fields']=list(METADATA_FIELDS)
    assert observe_catalog_page(state,reader)=='invalid'
    assert not state['capabilities']


def test_progressive_reader_cannot_report_empty_progress_on_an_unread_page():
    state={}
    value,arguments=named_response(progressive=True)
    observe_catalog(state,value,arguments)
    assert observe_catalog_page(state,named_reader_page([]))=='invalid'
    assert not state['capabilities']


@pytest.mark.parametrize('change',[{'view_sha256':'c'*64},{'fields':['name']},
    {'selection_size':79},{'content_deferred':True},{'returned':True},{'next_offset':7}])
def test_progressive_named_contracts_reject_wrong_view_or_partial_rows(change):
    state={}
    value,arguments=named_response(offset=2,progressive=True)
    observe_catalog(state,value,arguments)
    reader=named_reader_page(NAMED[2:3])
    reader['data'].update(change)
    assert observe_catalog_page(state,reader)==('pending' if 'fields' in change else 'invalid')
    assert not state['capabilities']


@pytest.mark.parametrize('client',['codex','claude'])
def test_hooks_allow_named_discovery_first_and_keep_unseen_tools_mutations_closed(tmp_path,client):
    def event(kind,tool,**payload):
        return handle_event(tmp_path,client,kind,{'session_id':'named-only',
            'tool_name':'mcp__harness__'+tool,**payload})
    # The real failing path asked for named contracts before any complete index.
    value,arguments=named_response(offset=2)
    event('PostToolUse','harness_capabilities',tool_input=arguments,tool_response=value)
    for tool in ('doc_search','search_columns'):
        admitted=event('PreToolUse',tool,tool_input={'query':'buyers'})
        assert admitted.get('hookSpecificOutput',{}).get('permissionDecision')!='deny'
    denied=event('PreToolUse','execute_sql',tool_input={'sql':'SELECT 1'})
    assert denied['hookSpecificOutput']['permissionDecision']=='deny'
    assert 'details=true' in denied['hookSpecificOutput']['permissionDecisionReason']
    value,arguments=named_response(offset=0)
    event('PostToolUse','harness_capabilities',tool_input=arguments,tool_response=value)
    denied=event('PreToolUse','doc_add',tool_input={'content':'a conclusion'})
    assert denied['hookSpecificOutput']['permissionDecision']=='deny'
    assert 'idempotency_key' in denied['hookSpecificOutput']['permissionDecisionReason']
    event('PostToolUse','harness_capabilities',tool_input={},tool_response={'ok':False})
    denied=event('PreToolUse','search_columns',tool_input={'query':'buyers'})
    assert denied['hookSpecificOutput']['permissionDecision']=='deny'
