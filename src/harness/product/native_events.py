"""Interpret MCP envelopes without converting transport success into business success."""
from __future__ import annotations

import json
import hashlib
import re

_CATEGORIES = frozenset({'alias', 'correction', 'deprecation', 'rule', 'tip', 'warning'})
_ID = re.compile(r'[a-f0-9]{32}\Z')


def decode_mcp_result(result):
    if not isinstance(result, dict):
        return None
    structured = result.get('structuredContent')
    if isinstance(structured, (dict, list)):
        return structured
    for block in result.get('content', []):
        if not isinstance(block, dict) or block.get('type') != 'text':
            continue
        text = block.get('text')
        if isinstance(text, str) and len(text) <= 8*1024*1024:
            try:
                decoded = json.loads(text)
            except ValueError:
                continue
            if isinstance(decoded, (dict, list)):
                return decoded
    # A direct runtime Result is useful for the canonical broker projection.
    return result if isinstance(result.get('ok'), bool) else None


def result_failed(result, error=None):
    if error or isinstance(result, dict) and result.get('isError') is True:
        return True
    payload = decode_mcp_result(result)
    if not isinstance(payload, dict):
        return False
    for _ in range(4):
        if isinstance(payload.get('ok'), bool):
            # The runtime already determines the execution verdict. A business
            # datum named ok inside data cannot override that verdict.
            return payload['ok'] is False
        child = payload.get('result') if set(payload) == {'result'} else None
        if not isinstance(child, dict):
            return False
        payload = child
    return False



def transport_identity(value, default):
    # Provider identifiers are correlation hints, never an unbounded payload or
    # an opportunity to copy arbitrary provider text into the product journal.
    if not isinstance(value, str) or not value:
        return default
    if re.fullmatch(r'[A-Za-z0-9_.:/-]{1,256}', value):
        return value
    return 'sha256:' + hashlib.sha256(value.encode()).hexdigest()


def transport_result_reference(result, error=None):
    """Identify the complete received MCP envelope without mirroring its body.

    Canonical business receipts remain in the runtime journal. Direct controls
    can be correlated with the private provider trace by native call/session ID;
    this reference does not expose a path or claim a second artifact exists.
    Hash incrementally rather than retaining another serialization of a frame.
    """
    digest, size = hashlib.sha256(), 0
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
    for part in encoder.iterencode({'result': result, 'error': error}):
        chunk = part.encode()
        digest.update(chunk)
        size += len(chunk)
    return {'kind': 'mcp_completion', 'encoding': 'canonical-json-utf8',
            'sha256': digest.hexdigest(), 'bytes': size}


def project_mcp_result(server, name, result, *, error=None, arguments=None, canonical_runtime_events=False,
                       transport_metadata_only=False, native_call_id=None):
    payload = decode_mcp_result(result)
    failed = result_failed(result, error)
    events = []
    is_receipt = isinstance(payload, dict) and isinstance(payload.get('ok'), bool)
    admission=(payload.get('delivery') or {}) if is_receipt else {}
    if not isinstance(admission,dict):admission={}
    unallocated_refusal=(is_receipt and payload.get('ok') is False and not payload.get('call_id')
        and not payload.get('run_id') and admission.get('mode')=='admission_refused'
        and admission.get('handler_executed') is False and admission.get('call_allocated') is False)
    if not (canonical_runtime_events and is_receipt and not unallocated_refusal):
        if canonical_runtime_events or transport_metadata_only:
            # Transport completion is not a second business result. In
            # particular, detailed capability catalogues have no Result.ok and
            # used to bypass deduplication, overflowing the product event limit.
            completion = {'server': transport_identity(server, 'unknown'),
                          'name': transport_identity(name, 'unknown'),
                          'status': 'failed' if failed else 'completed', 'error': failed,
                          'native_item_type': 'mcpToolCall',
                          'result_reference': transport_result_reference(result, error)}
            if native_call_id is not None:
                completion['native_call_id'] = transport_identity(native_call_id, 'unknown')
            if unallocated_refusal:
                failure=payload.get('error') or {}
                code=failure.get('code')
                if isinstance(code,str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}',code):
                    completion['code']=code
                completion.update(status='failed',error=True,handler_executed=False,call_allocated=False,
                    admission_refused=True)
            events.append(('tool.completed', completion))
        else:
            events.append(('tool.completed', {'server':server, 'name':name, 'status':'failed' if failed else 'completed',
                                              'result':result, 'error':failed}))
    if server != 'harness' or canonical_runtime_events or not is_receipt:
        return events
    identifiers = []
    for key in ('run_id', 'call_id'):
        value = payload.get(key)
        if isinstance(value, str) and _ID.fullmatch(value):
            identifiers.append(value)
    if isinstance(payload.get('evidence_ids'), list):
        identifiers.extend(value for value in payload['evidence_ids'] if isinstance(value,str) and _ID.fullmatch(value))
    if identifiers:
        events.insert(0, ('internal_identifiers', {'values':sorted(set(identifiers))}))
    arguments = arguments if isinstance(arguments, dict) else {}
    if not failed and name == 'doc_add' and arguments.get('category') in _CATEGORIES:
        # This event describes a successful existing tool receipt. A text answer
        # or a proposed annotation never creates one.
        events.append(('annotation.recorded', {
            'status':'recorded', 'category':arguments['category'], 'content':arguments.get('content',''),
            'scope':arguments.get('scope'), 'source':arguments.get('db'), 'schema':arguments.get('schema_name'),
            'table':arguments.get('table_name'), 'column':arguments.get('column_name')}))
    elif not failed and name == 'doc_confirm':
        events.append(('annotation.recorded', {'status':'confirmed','annotation_id':arguments.get('annotation_id')}))
    return events
