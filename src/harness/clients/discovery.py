"""Exact, versioned discovery of only the tool contracts actually delivered."""
from __future__ import annotations

import json
import re

from harness.transports.controls import CATALOG_PAGE_LIMIT, CONTROL_NAMES
from harness.transports.tool_names import CATALOG_METADATA_FIELDS, is_public_capability, tool_name


_IDENTIFIER = re.compile(r'[A-Za-z0-9_.:-]{1,128}\Z')
_HASH = re.compile(r'[a-f0-9]{64}\Z')
_ID = re.compile(r'[a-f0-9]{32}\Z')
_MAX_TOOLS = 4096
METADATA_FIELDS = CATALOG_METADATA_FIELDS


def capability_map(items):
    if not isinstance(items,list) or len(items)>_MAX_TOOLS:
        return None
    result,public_names={},set()
    controls={internal:public for public,internal in CONTROL_NAMES.items()}
    for item in items:
        if (not isinstance(item,dict) or not isinstance(item.get('name'),str)
                or not _IDENTIFIER.fullmatch(item['name']) or type(item.get('read_only')) is not bool
                or item['name'] in result):
            return None
        name=item['name'];public=controls.get(name)
        if public is not None:
            if item['read_only'] is not True:
                return None
        elif is_public_capability(name):
            try:public=tool_name(name)
            except ValueError:return None
        if public is not None:
            if public in public_names:return None
            public_names.add(public)
        if 'mcp_tool_name' in item and item['mcp_tool_name']!=public:
            return None
        if 'runtime_context_field' in item and item['runtime_context_field']!='runtime_context':
            return None
        result[name]={'read_only':item['read_only'],'mcp_tool_name':public}
    return result


def _items(value):
    data=value.get('data')
    if not isinstance(data,dict):return None
    items=data.get('items')
    if isinstance(items,list):return items
    delivery=value.get('delivery')
    if (not isinstance(delivery,dict) or delivery.get('complete') is not True
            or delivery.get('encoding')!='json-row-tables-v1'
            or not isinstance(delivery.get('table_paths'),list)
            or delivery['table_paths'].count('/data/items')!=1 or not isinstance(items,dict)):
        return None
    columns,rows,constants=items.get('columns'),items.get('rows'),items.get('constants',{})
    if (set(items)-{'columns','rows','constants'} or not {'columns','rows'}<=set(items)
            or not isinstance(columns,list)
            or len(columns)>32 or any(not isinstance(key,str) for key in columns)
            or len(columns)!=len(set(columns)) or not isinstance(rows,list) or len(rows)>_MAX_TOOLS
            or not isinstance(constants,dict) or len(constants)>32
            or any(not isinstance(key,str) for key in constants) or set(constants)&set(columns)
            or any(not isinstance(row,list) or len(row)!=len(columns) for row in rows)):
        return None
    return [{**constants,**dict(zip(columns,row,strict=True))} for row in rows]


def _pending(state,version,total,selected,arguments,*,reference=None,view_hash=None,size=None):
    if state.get('capability_catalog_version')!=version:
        state.update(connected=False,capabilities={},capability_catalog_version=version,
                     capability_catalog_total=total,capability_catalog_complete=False)
        state.pop('capability_catalog_pending',None)
    names=arguments.get('names')
    names=sorted(set(names)) if names else None
    selection={'catalog_version':version,'total':total,'selected_total':selected,
               'names':names,'details':arguments.get('details',False) is True}
    pending=state.get('capability_catalog_pending')
    if not isinstance(pending,dict) or any(pending.get(key)!=value for key,value in selection.items()):
        pending={**selection,'entries':{}}
    for key in ('result_id','view_sha256','result_size','result_offset'):
        pending.pop(key,None)
    if reference is not None:
        pending.update(result_id=reference,view_sha256=view_hash,result_size=size,
                       result_offset=arguments.get('offset',0))
    state['capability_catalog_pending']=pending
    return pending


def _complete_contract(item):
    # The runtime validates its schemas at registration. Here distinguish a
    # delivered named contract from an index row or a progressive excerpt.
    schema=item.get('input_schema')
    return (item.get('runtime_context_field')=='runtime_context'
            and isinstance(schema,dict) and schema.get('type')=='object'
            and isinstance(schema.get('properties'),dict)
            and isinstance(schema['properties'].get('runtime_context'),dict))


def _collect(state,pending,items,offset,*,metadata_only=False):
    mapped=capability_map(items)
    if mapped is None:return 'invalid'
    if type(offset) is not int or offset<0 or offset+len(items)>pending['selected_total']:
        return 'invalid'
    names=pending['names']
    if names is not None:
        if [item.get('mcp_tool_name') for item in items]!=names[offset:offset+len(items)]:
            return 'invalid'
        if pending['details'] and not metadata_only and any(not _complete_contract(item) for item in items):
            return 'invalid'
    # Store only the canonical capability map, never contracts or source data.
    records=[{'name':item['name'],**mapped[item['name']]} for item in items]
    entries=dict(pending['entries'])
    for index,item in enumerate(records,offset):
        key=str(index)
        if key in entries and entries[key]!=item:return 'invalid'
        entries[key]=item
    if capability_map(list(entries.values())) is None:return 'invalid'
    known=state.get('capabilities',{})
    if any(name in known and known[name]!=contract for name,contract in mapped.items()):
        return 'invalid'
    pending['entries']=entries
    # A complete contract for one tool is sufficient for that exact tool. It
    # grants no unobserved tool and does not pretend the full index was read.
    state.update(connected=True,capabilities={**known,**mapped})
    complete=len(entries)==pending['selected_total']
    if complete and names is None:
        state['capability_catalog_complete']=True
    if complete:
        state.pop('capability_catalog_pending',None)
    return 'accepted' if complete else 'pending'


def _selection(data,arguments,total):
    selected=data.get('selected_total')
    names=arguments.get('names')
    offset=arguments.get('offset',0)
    limit=arguments.get('limit',CATALOG_PAGE_LIMIT)
    if (type(selected) is not int or not 0<=selected<=total
            or type(offset) is not int or not 0<=offset<=selected
            or type(limit) is not int or not 1<=limit<=CATALOG_PAGE_LIMIT):
        return None
    if names is not None:
        if (not isinstance(names,list) or not 1<=len(names)<=16
                or any(not isinstance(name,str) or not _IDENTIFIER.fullmatch(name) for name in names)
                or selected!=len(set(names))):
            return None
    elif selected!=total:
        return None
    paged=names is not None or 'offset' in arguments or 'limit' in arguments
    size=min(limit,selected-offset) if paged else selected
    following=data.get('next_offset')
    if ((following is not None and type(following) is not int)
            or following!=(offset+size if offset+size<selected else None)):
        return None
    return selected,offset,size


def observe_catalog(state,value,arguments=None):
    """Admit exact delivered tools; track full-index coverage independently."""
    if isinstance(value,list):
        mapped=capability_map(value)
        if mapped is None:return 'invalid'
        state.update(connected=True,capabilities=mapped,capability_catalog_complete=True)
        state.pop('capability_catalog_version',None)
        state.pop('capability_catalog_total',None)
        state.pop('capability_catalog_pending',None)
        return 'accepted'
    if not isinstance(value,dict) or value.get('ok') is not True:return 'invalid'
    data=value.get('data')
    if (not isinstance(data,dict) or type(data.get('schema_version')) is not int
            or data['schema_version']!=1):return 'invalid'
    version,total=data.get('catalog_version'),data.get('total')
    if (not isinstance(version,str) or not _HASH.fullmatch(version)
            or type(total) is not int or not 0<=total<=_MAX_TOOLS):
        return 'invalid'
    arguments=arguments or {}
    if not isinstance(arguments,dict):return 'invalid'
    if (arguments.get('version') not in (None,version)
            or type(arguments.get('details',False)) is not bool):
        return 'invalid'
    if (state.get('capability_catalog_version')==version
            and state.get('capability_catalog_total',total)!=total):
        return 'invalid'
    if data.get('unchanged') is True:
        if state.get('connected') and state.get('capability_catalog_version')==version:
            return 'accepted'
        _pending(state,version,total,total,{})
        return 'pending'
    selection=_selection(data,arguments,total)
    if selection is None:return 'invalid'
    selected,offset,size=selection
    delivery=value.get('delivery')
    if isinstance(delivery,dict) and delivery.get('complete') is False:
        reference,view_hash=delivery.get('result_id'),delivery.get('view_sha256')
        if (not isinstance(reference,str) or not _ID.fullmatch(reference)
                or not isinstance(view_hash,str) or not _HASH.fullmatch(view_hash)):
            return 'invalid'
        routes=delivery.get('catalog_routes')
        if routes is not None:
            if (not isinstance(routes,dict) or routes.get('schema_version')!=1
                    or type(routes.get('schema_version')) is not int
                    or routes.get('source_path')!='/data/items'
                    # The version is already delivered in Result.data. A
                    # repeated optional version must agree with that binding.
                    or routes.get('catalog_version',version)!=version
                    or value.get('call_id')!=reference or routes.get('fields')!=list(METADATA_FIELDS)
                    or type(routes.get('offset')) is not int or routes['offset']!=offset
                    or not isinstance(routes.get('items'),list)
                    or not 0<=len(routes['items'])<=min(size,CATALOG_PAGE_LIMIT)
                    or type(routes.get('truncated')) is not bool
                    or routes['truncated']!=(len(routes['items'])<size)
                    or (size>0 and not routes['items'])
                    or any(not isinstance(item,list) or len(item)!=len(METADATA_FIELDS)
                           for item in routes['items'])):
                return 'invalid'
            records=[dict(zip(METADATA_FIELDS,item,strict=True)) for item in routes['items']]
            if (any(not isinstance(item['permission'],str) or not item['permission']
                    or len(item['permission'])>256 for item in records)
                    or capability_map(records) is None):
                return 'invalid'
            pending=_pending(state,version,total,selected,arguments,reference=reference,view_hash=view_hash,size=size)
            return _collect(state,pending,records,offset,metadata_only=True)
        _pending(state,version,total,selected,arguments,reference=reference,view_hash=view_hash,size=size)
        return 'pending'
    items=_items(value)
    if items is None or len(items)!=size or capability_map(items) is None:
        return 'invalid'
    pending=_pending(state,version,total,selected,arguments)
    return _collect(state,pending,items,offset)


def observe_catalog_page(state,value):
    """Collect exact pages of the pending catalogue's immutable Result.data.items."""
    pending=state.get('capability_catalog_pending')
    if not isinstance(pending,dict) or not pending.get('result_id'):
        return None
    if not isinstance(value,dict) or value.get('ok') is not True:return None
    page=value.get('data')
    if not isinstance(page,dict) or page.get('result_id')!=pending['result_id']:
        return None
    section=page.get('section')
    if (not isinstance(section,dict) or section.get('path')!='/data/items'
            or section.get('kind')!='array'):
        return None
    items=page.get('content')
    offset,returned=page.get('offset'),page.get('returned')
    fields=page.get('fields')
    # The same exact routing metadata as the compact index is sufficient for
    # admission. A huge input schema need not fit in a single reader response;
    # native MCP already advertises its argument contract, and sections remain
    # independently readable when needed. Arbitrary projections are not proofs.
    metadata_only=(isinstance(fields,list) and len(fields)==len(METADATA_FIELDS)
                   and all(isinstance(field,str) for field in fields)
                   and set(fields)==set(METADATA_FIELDS))
    if (page.get('view_sha256')!=pending['view_sha256'] or type(section.get('size')) is not int
            or section['size']!=pending['result_size']
            or type(page.get('selection_size')) is not int or page['selection_size']!=pending['result_size']
            or type(returned) is not int or returned<0 or type(offset) is not int
            or offset<0 or offset+returned>pending['result_size']
            or (offset<pending['result_size'] and returned==0)
            or (page.get('next_offset') is not None and type(page['next_offset']) is not int)
            or page.get('next_offset')!=(offset+returned if offset+returned<pending['result_size'] else None)):
        return 'invalid'
    if page.get('content_deferred') is True:
        # An intact, budget-deferred page is navigation, not a failed contract.
        # Keep previously admitted exact tools and request routing metadata via
        # guidance; nothing from this page is admitted or merged into entries.
        return 'pending' if items is None and page.get('complete') is False else 'invalid'
    if not isinstance(items,list) or returned!=len(items):
        return 'invalid'
    if fields is not None and not metadata_only:
        if not isinstance(fields,list) or any(not isinstance(field,str) for field in fields):
            return 'invalid'
        # A legal reader projection can intentionally omit admission fields.
        # Its contents establish no new permission; they also cannot revoke an
        # already delivered contract from this same immutable catalogue view.
        return 'pending'
    if metadata_only and any(not isinstance(item,dict) or set(item)!=set(METADATA_FIELDS) for item in items):
        return 'invalid'
    return _collect(state,pending,items,pending['result_offset']+offset,metadata_only=metadata_only)


def guidance(state):
    """Explain exact discovery progress without requiring unrelated contracts."""
    if state.get('capability_catalog_complete') is True and not state.get('capability_catalog_pending'):
        return ''
    text=('Only the exact tool contracts already delivered are admitted; they may be called now. '
          'An uninspected contract is not an unavailable capability; partial discovery cannot establish absence. '
          'The complete catalogue is not required. Confirm another tool name in the compact current index '
          '(harness_capabilities without arguments or its supplied continuation) before requesting its contract. Request '
          'harness_capabilities(names=[its MCP tool name], details=true), limit from 1 through 8.')
    pending=state.get('capability_catalog_pending')
    if not isinstance(pending,dict):return text
    missing=next((index for index in range(pending['selected_total'])
                  if str(index) not in pending['entries']),0)
    if pending.get('result_id'):
        unread=next((index for index in range(pending['result_offset'],pending['result_offset']+pending['result_size'])
                     if str(index) not in pending['entries']),None)
        if unread is not None:
            arguments={'result_id':pending['result_id'],'view_sha256':pending['view_sha256'],
                       'path':'/data/items','offset':unread-pending['result_offset'],'limit':CATALOG_PAGE_LIMIT,
                       'fields':list(METADATA_FIELDS)}
            return text+' This result is progressive; admit its exact tool metadata with harness_read_result '+json.dumps(arguments,separators=(',',':'))+'. The named MCP tool already advertises its argument schema; large contract sections remain readable separately when needed.'
    if pending.get('names'):
        arguments={'names':pending['names'],'details':pending['details'],'offset':missing,
                   'limit':CATALOG_PAGE_LIMIT,'version':pending['catalog_version']}
        return text+' Further requested contracts remain available with harness_capabilities '+json.dumps(arguments,separators=(',',':'))+'.'
    return text
