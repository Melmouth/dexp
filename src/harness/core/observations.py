"""Pure result-side observations, distinct from advertised tool abilities.

The view normalizes trusted producer contracts only. It does not establish
provenance: assessment callers must still bind it to a concordant ledger record,
and methodology callers must use the committed capability result. Neither prose
nor tool arguments become measurements through this module.
"""
from __future__ import annotations

import re


def result_observation_view(data):
    """Return one read-only view of supported producer contracts, or ``None``.

    Nested payloads remain references to the original immutable receipt; this
    function never edits a receipt, creates evidence, or queries a source.
    """
    if not isinstance(data, dict):
        return None
    form = data.get('format')
    if form == 'product_usage':
        from harness.core.registry import ValidationError, validate
        from harness.results.product_usage import product_usage_schema
        try:
            schema=product_usage_schema(data.get('tool'))
            if schema is None:
                return None
            # Runtime fact references are appended after producer validation.
            validate({key:value for key,value in data.items()
                      if key not in ('assessment_facts','assessment_facts_truncated')},schema)
        except (ValidationError,ValueError,TypeError,KeyError,RecursionError):
            return None
        usage=data['usage']
        observed=usage['status'] in {'reported','partial'} and usage['observed_at'] is not None
        state={}
        if observed:
            from datetime import datetime,timezone
            try:
                state['observed_at']=datetime.fromtimestamp(usage['observed_at'],timezone.utc).isoformat()
            except (ValueError,OverflowError,OSError):
                return None
        truncated=data.get('truncated',False) or usage['status']=='partial'
        from urllib.parse import quote
        resource='urn:harness:usage:workspace:'+quote(data['scope']['workspace_id'],safe='')
        return {'format':form,'family':'usage',
            'status':'partial' if truncated else 'completed' if observed else 'unavailable',
            'executed':observed,'payload':{key:data[key] for key in ('usage','cost','quota','scope','period',
                'sessions','by_day','by_project','ranking_status','limits') if key in data},
            'blocks':[],'meta':{'claim_availability':{'schema_version':1,'claims':{
                'observation':observed,'amount':False,'quality':False,'freshness':False}}},
            'coverage':{'truncated':truncated,'receipt_truncated':False},'source_state':state,
            'resources':[resource], 'limitations':[
                *data.get('limits',[]),*data.get('limitations',[]),'server_telemetry_only_not_customer_data']}
    if form == 'tool_result':
        from harness.core.registry import ValidationError
        from harness.results.contracts import validate_tool_result
        try:
            validate_tool_result(data)
        except (ValidationError, ValueError, TypeError, KeyError, RecursionError):
            return None
        meta = data['meta']
        return {
            'format': form, 'family': data['family'], 'status': data['status'],
            'executed': meta.get('executed') is True, 'payload': data['data'],
            'blocks': data['blocks'], 'meta': meta,
            'coverage': meta.get('coverage', {}),
            'source_state': meta.get('source_state', {}),
            'resources': meta.get('resources', data['data'].get('resources', [])),
            'limitations': meta.get('limitations', []),
        }
    if form == 'connector_measurement' and type(data.get('schema_version')) is int and data['schema_version'] == 1:
        if (not isinstance(data.get('measurements'), dict) or not isinstance(data.get('blocks'), list)
                or not isinstance(data.get('source_state', {}), dict)
                or not isinstance(data.get('coverage', {}), dict)
                or not isinstance(data.get('resources', []), list)
                or any(not isinstance(value, str) for value in data.get('resources', []))):
            return None
        return {
            'format': form, 'family': 'quality', 'status': 'completed',
            'executed': bool(data['blocks']), 'payload': data['measurements'],
            'blocks': data['blocks'], 'meta': data,
            'coverage': data.get('coverage', {}), 'source_state': data.get('source_state', {}),
            'resources': data.get('resources', []), 'limitations': data.get('limitations', []),
        }
    if form == 'file_result':
        if (not isinstance(data.get('data'), dict) or not isinstance(data.get('meta'), dict)
                or not isinstance(data.get('source_files'), list)):
            return None
        sources = [item for item in data['source_files'] if isinstance(item, dict)
            and isinstance(item.get('sha256'), str) and re.fullmatch('[a-f0-9]{64}', item['sha256'])
            and item.get('resource') == 'urn:harness:file:sha256:' + item['sha256']]
        from harness.results.file_relations import relationship_observation
        relationship = relationship_observation(data)
        meta = data['meta']
        coverage = meta
        if relationship is not None:
            # Display pagination does not truncate the populations processed by
            # the worker. Keep these two independent completeness constraints.
            coverage = {**meta, 'truncated': False,
                        'receipt_truncated': meta.get('truncated') is True,
                        'full_input_processed': True}
        return {
            'format': form, 'family': 'document', 'status': 'completed',
            'executed': True, 'payload': data['data'], 'blocks': [], 'meta': data['meta'],
            'coverage': coverage, 'source_state': {},
            'resources': [item['resource'] for item in sources],
            'limitations': data['meta'].get('limitations', []),
        }
    return None


def claim_availability(data):
    """Only opted-in producer receipts narrow legacy claim handling."""
    if not isinstance(data, dict):
        return None
    if (data.get('format') == 'file_result' and isinstance(data.get('meta'), dict)
            and 'relationship_observation' in data['meta']):
        from harness.results.file_relations import relationship_observation
        observed = relationship_observation(data) is not None
        # File-join counts prove its effects. They do not establish a business
        # amount, a data grain, or counts of an ancestor before aggregation.
        return {'schema_version': 1, 'claims': {'observation': observed,
                'relation_effects': observed, 'count': False, 'amount': False}}
    if data.get('format') == 'connector_measurement':
        value = data.get('claim_availability')
        executed = None
    elif data.get('format') in {'tool_result','product_usage'}:
        view = result_observation_view(data)
        if view is None:
            return {'schema_version': 1, 'claims': {}}
        value = view['meta'].get('claim_availability')
        executed = view['executed']
    else:
        return None
    if (not isinstance(value,dict) or type(value.get('schema_version')) is not int
            or value['schema_version']!=1 or not isinstance(value.get('claims'),dict)
            or any(not isinstance(key,str) or type(flag) is not bool for key,flag in value['claims'].items())):
        return {'schema_version':1,'claims':{}}
    if executed is False:
        return {'schema_version': 1, 'claims': {key: False for key in value['claims']}}
    return value


def claim_available(data, claim):
    value = claim_availability(data)
    if value is None:
        return None
    if value['claims'].get('observation') is not True:
        return False
    if isinstance(data, dict) and data.get('format') == 'tool_result' and claim not in value['claims']:
        # Absence is not proof of support, nor an explicit prohibition. The
        # analytical review may still establish it from committed SQL facts.
        return None
    return value['claims'].get(claim) is True
