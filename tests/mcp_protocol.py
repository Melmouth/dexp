"""Exercise initialized stateful MCP instead of bypassing its session handshake."""
import json


def rpc_result(response):
    assert response.status_code == 200, response.text
    if response.headers.get('content-type', '').startswith('text/event-stream'):
        messages = [json.loads(line[5:].strip()) for line in response.text.splitlines()
                    if line.startswith('data:')]
        return next(message['result'] for message in messages if 'result' in message)
    return response.json()['result']


def initialize(client, headers):
    if 'mcp-session-id' in client.headers:
        return
    response = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 'initialize', 'method': 'initialize',
        'params': {'protocolVersion': '2025-11-25', 'capabilities': {},
                   'clientInfo': {'name': 'local-protocol-tests', 'version': '1'}}}, headers=headers)
    rpc_result(response)
    client.headers['mcp-session-id'] = response.headers['mcp-session-id']
    client.headers['mcp-protocol-version'] = '2025-11-25'
    ready = client.post('/mcp', json={'jsonrpc': '2.0', 'method': 'notifications/initialized'}, headers=headers)
    assert ready.status_code == 202


def complete_result(result, call_tool):
    """Restore an audited result only through its initialized MCP reader.

    This verifies complete model access after compact or progressive delivery;
    the original capability is never called again to fill an omitted section.
    """
    delivery=result.get('delivery') or {}
    if not delivery:
        return result
    from harness.core.store import digest
    reference=delivery['result_id']
    fingerprint=delivery['view_sha256']

    def section(path):
        offset=0
        restored=None
        while offset is not None:
            response=call_tool('harness_read_result',{'result_id':reference,'path':path,
                'offset':offset,'limit':16384,'view_sha256':fingerprint})
            assert response['ok'],response
            page=response['data']
            assert page['view_sha256']==fingerprint
            assert page['source_reexecuted'] is False and page['freshness_rechecked'] is False
            kind=page['section']['kind']
            if restored is None:
                restored={} if kind=='object' else [] if kind=='array' else '' if kind=='string' else None
            if page.get('content_deferred'):
                for child in page['children']:
                    value=section(child['path'])
                    if kind=='object':
                        key=child['path'].rsplit('/',1)[1].replace('~1','/').replace('~0','~')
                        restored[key]=value
                    elif kind=='array':
                        restored.append(value)
                    else:
                        raise AssertionError('Only containers can defer a child value')
            elif kind=='object':
                restored.update(page['content'])
            elif kind=='array':
                restored.extend(page['content'])
            elif kind=='string':
                restored+=page['content']
            else:
                return page['content']
            following=page['next_offset']
            assert following is None or following>offset
            offset=following
        return restored

    restored=section('')
    assert digest(restored)==fingerprint
    return restored

