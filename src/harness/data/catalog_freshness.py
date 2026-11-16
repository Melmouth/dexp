"""Metadata freshness evidence, independent of model providers and SQL execution."""
from __future__ import annotations

from dataclasses import asdict,is_dataclass
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import time

from .catalog_assurance import catalog_source_scope,catalog_sources,catalog_context_required,classify_catalog_freshness,classify_catalog_call  # noqa: F401


def policy_identity(policy):
    payload=asdict(policy) if is_dataclass(policy) else dict(policy)
    payload={key:str(value) if isinstance(value,Path) else value for key,value in payload.items()}
    return hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':'),
        ensure_ascii=False,allow_nan=False).encode()).hexdigest()


def clock_freshness(value,now):
    """A successful check and a producer's content generation are different clocks."""
    if value.get('invalidated_at'):
        return 'stale',None
    contract=value.get('delivery_contract')
    anchor=value.get('authoritative_checked_at') if contract in ('live_observation','current_delivery') else None
    anchor=anchor or value.get('source_observed_at')
    try:
        parsed=datetime.fromisoformat(anchor)
        if parsed.tzinfo is None:raise ValueError('Timezone required')
        age=now-parsed.timestamp()
        maximum=value.get('max_age_seconds')
        if age<0 or type(maximum) is not int or maximum<=0:raise ValueError('Unconfirmed clock')
        if value.get('delivery_expires_at') is not None:
            expires=datetime.fromisoformat(value['delivery_expires_at'])
            if expires.tzinfo is None:raise ValueError('Timezone required')
            if now>=expires.timestamp():return 'stale',age
        return ('fresh' if age<=maximum else 'stale'),age
    except (ValueError,TypeError,OverflowError):return 'unknown',None


def catalog_freshness(service,*,sources,policies=(),maintenance_enabled=False,clock=time.time):
    """Describe only sources used by this result; never probe a source or promise data freshness.

    Policies are workspace-scoped dictionaries or dataclasses supplied by trusted
    application configuration. An off scheduler or missing successful receipt
    provides no maximum-age assurance, even when a cached timestamp is recent.
    """
    used=sorted({source for source in sources if isinstance(source,str) and source})
    configured={}
    for policy in policies:
        payload=asdict(policy) if is_dataclass(policy) else dict(policy)
        configured[payload['connector']]=(payload,policy_identity(policy))
    values=[]
    with service._connect() as db:
        exists=db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='catalog_runtime_state'").fetchone()
        if exists:
            for row in db.execute("""SELECT key,value,(SELECT snapshot_id FROM graph_snapshots
                    WHERE connector=substr(catalog_runtime_state.key,14) ORDER BY observed_at DESC,applied_at DESC,snapshot_id DESC LIMIT 1)
                    FROM catalog_runtime_state WHERE key LIKE 'source-clock:%'"""):
                try:value=json.loads(row[1])
                except (ValueError,TypeError):continue
                if isinstance(value,dict):values.append((row[0].removeprefix('source-clock:'),dict(value,snapshot_id=row[2])))
    now=clock();entries=[]
    for source in used:
        candidates=[(name,value) for name,value in values if (source==name or source in value.get('scope_sources',()))
                    and service.access_policy.allowed(name)]
        details=[]
        for connector,value in candidates:
            policy,identity=configured.get(connector,({},None))
            state,age=clock_freshness(value,now)
            reason='successful_authoritative_check'
            if not maintenance_enabled:state,reason='unknown','maintenance_disabled'
            elif not policy:state,reason='unknown','source_policy_missing'
            elif (value.get('configuration_version')!=getattr(service,'_catalog_configuration_version',None)
                    or not value.get('configuration_version')):
                state,reason='unknown','configuration_unconfirmed'
            elif value.get('maintenance_receipt',{}).get('policy_hash')!=identity:
                state,reason='unknown','policy_not_yet_confirmed'
            elif not value.get('published_snapshot_id') or value['published_snapshot_id']!=value.get('snapshot_id'):
                state,reason='unknown','catalog_published_version_mismatch'
            elif value.get('invalidated_at'):state,reason='stale','operator_invalidated'
            elif state=='stale':reason='maximum_age_exceeded'
            elif value.get('delivery_contract') not in ('live_observation','current_delivery'):
                state,reason='unknown','historical_snapshot_without_current_delivery'
            elif not value.get('authoritative_checked_at'):
                state,reason='unknown','successful_check_missing'
            elif value.get('delivery_contract')=='current_delivery' and (not policy.get('delivery_location')
                    or value.get('delivery_origin_verified') is not True):
                state,reason='unknown','authoritative_delivery_origin_unconfirmed'
            elif state=='fresh':state='verified'
            else:state,reason='unknown','successful_check_time_unconfirmed'
            details.append({'connector':connector,'state':state,'reason':reason,
                'content_version':value.get('content_version'),'snapshot_id':value.get('snapshot_id'),
                'delivery_contract':value.get('delivery_contract'),
                'source_observed_at':value.get('source_observed_at'),
                'authoritative_checked_at':value.get('authoritative_checked_at'),
                'delivery_read_at':value.get('delivery_read_at'),'delivery_expires_at':value.get('delivery_expires_at'),
                'published_at':value.get('published_at'),
                'last_attempt_at':value.get('last_attempt_at'),
                'max_age_seconds':policy.get('max_age_seconds') if maintenance_enabled else None,
                'successful_check_age_seconds':age if value.get('authoritative_checked_at') else None,
                'data_freshness':'not_measured'})
        # Multiple producers for one physical source must all be current before
        # describing that source's metadata as verified.
        states={item['state'] for item in details}
        state='stale' if 'stale' in states else 'unknown' if not states or 'unknown' in states else 'verified'
        entries.append({'source':source,'state':state,'observations':details,
                        'reason':None if details else 'source_observation_missing'})
    states={item['state'] for item in entries}
    state='stale' if 'stale' in states else 'unknown' if not states or 'unknown' in states else 'verified'
    return {'schema_version':1,'sources_used':used,'state':state,'sources':entries,
        'evaluated_at':datetime.fromtimestamp(now,timezone.utc).isoformat(),
        'maintenance_enabled':bool(maintenance_enabled),'data_freshness':'not_measured',
        'scope':'Configured metadata observation or authoritative delivery head; no source data freshness claim.'}
