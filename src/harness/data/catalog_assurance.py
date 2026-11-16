"""Pure classification of server-recorded metadata head evidence at call time."""
from __future__ import annotations

from datetime import datetime,timezone
import json
import math
import re


_METADATA=frozenset({'describe_schema','find_columns','search_columns','search_columns_batch','column_index_stats',
    'etl_search','etl_lineage','etl_impact','etl_inspect_flow','etl_inspect_processor','etl_get_sql',
    'etl_search_sql','etl_trace_column','etl_trace_data','etl_trace','etl_flow_status','etl_snapshot_info','data_lineage'})
_MEASURES=frozenset({'execute_sql','execute_sql_batch','profile_table','profile_column','value_distribution',
    'smart_sample','audit_table','check_freshness','check_duplicates','check_nulls','check_scd2_consistency',
    'check_cardinality','check_orphans','find_join_columns','validate_join','quality_score','quality_overview'})
_SOURCE_KEYS=frozenset({'db','source','connector','sources_used','scope_sources'})
_SOURCE_NAME=re.compile(r'[A-Za-z0-9_-]{1,128}\Z')
_DATASET_MARKERS=frozenset({'db','schema','schema_name','table','table_name','resource','namespace'})
_SKIP=frozenset({'rows','content','sql','text','definition_json','path','location','delivery_location',
    'delivery_run_results','delivery_receipt','machine_paths'})


def catalog_context_required(capability):
    name=capability.removeprefix('legacy.')
    return name in _METADATA|_MEASURES or capability in {'catalog.status','catalog.search','catalog.refresh',
        'data.query','data.profile','data.investigate','data.graph','data.lineage','data.search','data.snapshots'}


def catalog_source_scope(*values,allowed_sources=None):
    """Collect typed data resources and declared aliases, never prose or edge IDs.

    Structural traversal remains bounded. Non-reference scalar annotations do
    not consume its reference budget or make ordinary deep provenance appear
    truncated. An unvisited container can still hide a source and fails closed.
    """
    from .sources import parse_resource
    found=set();remaining=2048;complete=True
    def visit(value,depth=0,key='',*,alias=False,root=False):
        nonlocal remaining,complete
        source=None
        if isinstance(value,str):
            if value.startswith('data://'):
                try:source=parse_resource(value)[0]
                except ValueError:pass
            elif alias and _SOURCE_NAME.fullmatch(value):source=value
            if source is None:return
        elif not isinstance(value,(dict,list)):
            return
        remaining-=1
        if remaining<0 or depth>7 and isinstance(value,(dict,list)):
            complete=False
            return
        if isinstance(value,str):
            found.add(source)
        elif isinstance(value,dict):
            dataset=root or bool(_DATASET_MARKERS&value.keys()) or value.get('kind') in {
                'dataset','table','column','schema','source','connection'}
            for child_key,child in value.items():
                if isinstance(child_key,str) and child_key.casefold() not in _SKIP and not child_key.casefold().endswith('_path'):
                    source_alias=child_key in _SOURCE_KEYS and (child_key!='source' or dataset)
                    visit(child,depth+1,child_key,alias=source_alias)
        elif isinstance(value,list):
            for child in value:visit(child,depth+1,key,alias=alias)
    for value in values:visit(value,root=True)
    if allowed_sources is not None:
        allowed=set(allowed_sources)
        # Privacy filtering is not evidence that an observed foreign reference
        # has ceased to exist. Keep its name private without certifying coverage.
        complete=complete and found<=allowed
        found&=allowed
    return {'sources':sorted(found),'complete':complete}


def catalog_sources(*values,allowed_sources=None):
    return catalog_source_scope(*values,allowed_sources=allowed_sources)['sources']


def _point(value):
    if type(value) in (int,float):return float(value) if math.isfinite(value) and 0<=value<=253402300799 else None
    if not isinstance(value,str) or len(value)>64:return None
    try:
        parsed=datetime.fromisoformat(value)
        return parsed.timestamp() if parsed.tzinfo is not None else None
    except (ValueError,OverflowError):return None


def _classification(state='unknown',reason='catalog_clock_missing',sources=(),checked=None,at=None,*,relevant=True):
    return {'state':state,'reason':reason,'sources_used':sorted(sources),'relevant':relevant,
        'oldest_checked_at':datetime.fromtimestamp(checked,timezone.utc).isoformat() if checked is not None else None,
        'age_seconds':at-checked if checked is not None and at is not None else None,'data_freshness':'not_measured'}


def classify_catalog_freshness(proof,*,sources=None,at=None,snapshots=None):
    """Never reread current clocks to improve historical work or inspect business rows."""
    if not isinstance(proof,dict) or type(proof.get('schema_version')) is not int or proof['schema_version']!=1:
        return _classification()
    if proof.get('source_scope_complete') is False:
        return _classification(reason='catalog_source_scope_incomplete')
    declared=proof.get('sources_used');entries=proof.get('sources')
    if (not isinstance(declared,list) or not 1<=len(declared)<=1000
            or any(not isinstance(source,str) or not source or len(source)>256 for source in declared)
            or len(set(declared))!=len(declared) or not isinstance(entries,list) or len(entries)!=len(declared)):
        return _classification(reason='catalog_scope_unconfirmed')
    scope=set(declared);expected=set(sources) if sources is not None else scope
    domain=proof.get('source_scope')=='connection_domain_conservative'
    if not expected or (not expected<=scope if domain else expected!=scope):
        return _classification(reason='catalog_scope_mismatch',sources=scope)
    point=_point(at if at is not None else proof.get('evaluated_at'))
    evaluated=_point(proof.get('evaluated_at'))
    if point is None or evaluated is None or evaluated>point:
        return _classification(reason='catalog_call_clock_unconfirmed',sources=scope)
    if proof.get('maintenance_enabled') is not True:
        return _classification(reason='maintenance_disabled',sources=scope)
    seen=set();states=[];checked=[]
    for entry in entries:
        if not isinstance(entry,dict) or entry.get('source') not in scope or entry['source'] in seen:
            return _classification(reason='catalog_scope_mismatch',sources=scope)
        source=entry['source'];seen.add(source);observations=entry.get('observations')
        if not isinstance(observations,list) or not 1<=len(observations)<=100:
            states.append('unknown');continue
        ids=set()
        for observation in observations:
            if not isinstance(observation,dict):states.append('unknown');continue
            stamp=_point(observation.get('authoritative_checked_at'));maximum=observation.get('max_age_seconds')
            expiry=_point(observation.get('delivery_expires_at')) if observation.get('delivery_expires_at') is not None else None
            if (stamp is None or stamp>evaluated or type(maximum) is not int or maximum<=0
                    or observation.get('delivery_contract') not in ('live_observation','current_delivery')
                    or not re.fullmatch(r'[a-f0-9]{64}',str(observation.get('content_version','')))):
                states.append('unknown');continue
            checked.append(stamp)
            snapshot=observation.get('snapshot_id')
            if isinstance(snapshot,str) and snapshot and len(snapshot)<=4096:ids.add(snapshot)
            if point-stamp>maximum or observation.get('delivery_expires_at') is not None and (
                    expiry is None or expiry<=point):states.append('stale')
            else:states.append('verified' if observation.get('state')=='verified' and entry.get('state')=='verified' else
                'stale' if observation.get('state')=='stale' or entry.get('state')=='stale' else 'unknown')
        if snapshots and source in snapshots and not set(snapshots[source])<=ids:
            states.append('unknown')
    if seen!=scope:return _classification(reason='catalog_scope_mismatch',sources=scope)
    state='stale' if 'stale' in states else 'unknown' if not states or 'unknown' in states else 'verified'
    if proof.get('state')!='verified' and state=='verified':state='unknown'
    return _classification(state,'catalog_head_verified_at_call' if state=='verified' else
        'catalog_head_expired_at_call' if state=='stale' else 'catalog_head_unconfirmed_at_call',scope,
        min(checked) if checked else None,point)


def classify_catalog_call(call):
    """Bind trusted Result.methodology to the actual recorded result scope/version."""
    capability=call.get('capability','')
    if not catalog_context_required(capability):return _classification(reason='not_applicable',relevant=False)
    def decode(value):
        try:return json.loads(value) if isinstance(value,str) else value
        except (ValueError,TypeError):return None
    result=decode(call.get('result'));arguments=decode(call.get('arguments'))
    if call.get('status')!='completed' or not isinstance(result,dict) or result.get('ok') is not True:
        return _classification(reason='catalog_call_not_completed')
    data=result.get('data');methodology=result.get('methodology')
    proof=methodology.get('catalog_freshness') if isinstance(methodology,dict) else None
    if not catalog_source_scope(arguments,data)['complete']:
        return _classification(reason='catalog_source_scope_incomplete')
    # Result scope is stronger than a historical argument default such as dwh.
    sources=catalog_sources(data) or catalog_sources(arguments)
    if not sources and not (isinstance(proof,dict) and proof.get('source_scope')=='connection_domain_conservative'):
        return _classification(reason='catalog_scope_unconfirmed')
    versions={};unsupported=False
    records=data.get('tables',[]) if isinstance(data,dict) else []
    if isinstance(data,dict) and 'schema_status' in data:records=[*records,data]
    for record in records if isinstance(records,list) else ():
        if not isinstance(record,dict):continue
        if record.get('schema_status') in ('unknown','unsupported','conflicting','not_applicable','historical','missing'):
            unsupported=True
        source=record.get('db')
        for observation in record.get('observations',[]) if isinstance(record.get('observations'),list) else ():
            snapshot=observation.get('snapshot_id') if isinstance(observation,dict) else None
            if (isinstance(source,str) and isinstance(observation,dict) and observation.get('status')=='active'
                    and isinstance(snapshot,str) and snapshot and len(snapshot)<=4096):
                versions.setdefault(source,set()).add(snapshot)
    classified=classify_catalog_freshness(proof,sources=sources or None,at=call.get('finished_at'),snapshots=versions)
    if unsupported and classified['state']=='verified':
        return _classification(reason='catalog_schema_unsupported',sources=classified['sources_used'])
    if (result.get('cached') is True or result.get('replayed') is True) and classified['state']=='verified':
        return _classification(reason='historical_cached_or_replayed_context',sources=classified['sources_used'])
    return classified
