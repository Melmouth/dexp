"""Read complete authorized model results through the existing MCP reader."""
import json
from copy import deepcopy


async def restore_result(client,received):
    """Read the complete authorized result over MCP, without replaying analysis."""
    value=received.structuredContent or json.loads(received.content[0].text)
    delivery=value.get('delivery') or {}
    if delivery.get('complete') is False:
        reference=delivery.get('read_arguments') or {'result_id':delivery['result_id']}
        async def read(path):
            offset=0;restored=None
            while offset is not None:
                received=await client.call_tool('harness_read_result',{
                    **reference,'path':path,'offset':offset,'limit':16384})
                result=received.structuredContent or json.loads(received.content[0].text)
                assert result['ok'],result
                page=result['data'];kind=page['section']['kind']
                assert page['source_reexecuted'] is False
                if restored is None:
                    restored={} if kind=='object' else [] if kind=='array' else '' if kind=='string' else None
                if page.get('content_deferred'):
                    for child in page['children']:
                        part=await read(child['path'])
                        if kind=='object':
                            key=child['path'].rsplit('/',1)[1].replace('~1','/').replace('~0','~')
                            restored[key]=part
                        else:restored.append(part)
                elif kind=='object':restored.update(page['content'])
                elif kind=='array':restored.extend(page['content'])
                elif kind=='string':restored+=page['content']
                else:return page['content']
                assert page['next_offset'] is None or page['next_offset']>offset
                offset=page['next_offset']
            return restored
        restored=await read('')
        for key in ('cached','replayed'):restored[key]=value[key]
        return restored
    if delivery.get('encoding')=='json-row-tables-v1':
        restored=deepcopy(value)
        for pointer in sorted(delivery['table_paths'],key=lambda path:path.count('/'),reverse=True):
            parts=[part.replace('~1','/').replace('~0','~') for part in pointer.split('/')[1:]]
            parent=restored
            for part in parts[:-1]:parent=parent[int(part)] if isinstance(parent,list) else parent[part]
            key=int(parts[-1]) if isinstance(parent,list) else parts[-1]
            table=parent[key]
            parent[key]=[{**table.get('constants',{}),**dict(zip(table['columns'],row,strict=True))}
                for row in table['rows']]
        return restored
    return value

