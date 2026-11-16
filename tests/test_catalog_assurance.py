"""Metadata assurance uses server proofs at each call, never content-generation age."""
from datetime import datetime,timezone
import json
import time

import pytest

from harness.core import Capability,Registry,Result,Runtime
from harness.data.catalog_freshness import (catalog_freshness,catalog_source_scope,catalog_sources,catalog_context_required,
    classify_catalog_freshness,classify_catalog_call)
from harness.plugins.evidence import register as register_evidence


NOW=datetime(2026,11,9,12,tzinfo=timezone.utc).timestamp()


def stamp(value):return datetime.fromtimestamp(value,timezone.utc).isoformat()


def proof(*sources):
    return {'schema_version':1,'state':'verified','sources_used':list(sources),'evaluated_at':stamp(NOW-1),
        'maintenance_enabled':True,'sources':[{'source':source,'state':'verified','observations':[
            {'connector':source,'state':'verified','content_version':'a'*64,'snapshot_id':source+'-version',
                'source_observed_at':'2020-01-01T00:00:00Z','delivery_contract':'current_delivery',
                'authoritative_checked_at':stamp(NOW-10),'delivery_expires_at':stamp(NOW+290),
                'max_age_seconds':900}]} for source in sources]}


def call(*,freshness=None,data=None,**changes):
    result={'ok':True,'data':data or {'tables':[{'db':'business','resource':'data://business/main/orders',
        'schema_status':'current','columns_observed_at':'2020-01-01T00:00:00Z',
        'observations':[{'snapshot_id':'business-version','status':'active'}]}]},
        'cached':False,'replayed':False,'methodology':{'catalog_freshness':freshness or proof('business')}}
    result.update(changes)
    return {'capability':'legacy.describe_schema','status':'completed','finished_at':NOW,
        'arguments':json.dumps({'db':'business','schema':'main'}),'result':json.dumps(result)}


def test_old_same_content_generation_with_verified_head_is_current_at_the_call():
    item=call()
    classified=classify_catalog_call(item)
    assert classified['state']=='verified' and classified['age_seconds']==10
    assert classified['data_freshness']=='not_measured'
    # Evaluation time is the recorded call time, independent of today's clock.
    assert classify_catalog_call(item)==classified


@pytest.mark.parametrize('fault',['expired','max_age','future','missing_version','missing_time','wrong_scope','wrong_version','unsupported','cached'])
def test_invalid_or_historical_catalog_context_never_gets_a_positive_assurance(fault):
    item=call();result=json.loads(item['result']);freshness=result['methodology']['catalog_freshness']
    observation=freshness['sources'][0]['observations'][0]
    if fault=='expired':observation['delivery_expires_at']=stamp(NOW-1)
    elif fault=='max_age':observation['authoritative_checked_at']=stamp(NOW-901)
    elif fault=='future':observation['authoritative_checked_at']=stamp(NOW+1)
    elif fault=='missing_version':observation.pop('content_version')
    elif fault=='missing_time':freshness.pop('evaluated_at')
    elif fault=='wrong_scope':freshness['sources_used']=['other']
    elif fault=='wrong_version':result['data']['tables'][0]['observations'][0]['snapshot_id']='old-version'
    elif fault=='unsupported':result['data']['tables'][0]['schema_status']='unsupported'
    elif fault=='cached':result['cached']=True
    item['result']=json.dumps(result)
    classified=classify_catalog_call(item)
    assert classified['state']==('stale' if fault in ('expired','max_age') else 'unknown')


def test_all_sources_in_a_conservative_connection_domain_must_be_current():
    value=proof('business','silver')
    assert classify_catalog_freshness(value,sources=['business'],at=NOW)['state']=='unknown'
    value['source_scope']='connection_domain_conservative'
    assert classify_catalog_freshness(value,sources=['business'],at=NOW)['state']=='verified'
    value['sources'][1]['observations'][0]['delivery_expires_at']=stamp(NOW-1)
    assert classify_catalog_freshness(value,sources=['business'],at=NOW)['state']=='stale'


def test_knowledge_rules_files_and_costs_do_not_become_fresh_data_by_catalog_assurance():
    for name in ('legacy.doc_lookup','legacy.km_lookup','legacy.usage_report','legacy.perf_report','legacy.file_read'):
        assert not catalog_context_required(name)
        item=call();item['capability']=name
        assert classify_catalog_call(item)['relevant'] is False
    assert catalog_sources({'db':'business','rows':[['data://secret/main/payments']],
        'content':'data://secret/main/payments','SQL':'data://secret/main/payments',
        'machine_paths':{'source':'secret'},'secret_path':'data://secret/main/payments'})==['business']


def test_real_same_snapshot_current_head_does_not_produce_a_false_old_catalog_warning(tmp_path):
    from harness.compat import LegacyBridge
    from harness.product.config import CatalogRefreshPolicy
    from test_catalog_refresh_clocks import _artifact
    from test_catalog_freshness import refresh
    service,catalog,_=_artifact(tmp_path);catalog.clock=time.time
    artifact=tmp_path/'snapshot.json'
    value=json.loads(artifact.read_text());value['nodes'][0]['properties']['columns']=[{'name':'id','type':'integer'}]
    artifact.write_text(json.dumps(value))
    policy=CatalogRefreshPolicy('space','archive',delivery_contract='current_delivery',delivery_location=artifact)
    assert refresh(catalog,policy).ok and refresh(catalog,policy,'same-content').ok
    current=catalog_freshness(service,sources=['archive'],policies=[policy],maintenance_enabled=True)
    bridge=LegacyBridge(tmp_path/'public',data_service=service,catalog_orchestrator=catalog)
    described=bridge.call('describe_schema',{'schema':'main','db':'archive'})
    assert described.ok
    registry=Registry()
    registry.register(Capability('legacy.describe_schema','Recorded metadata',lambda a,c:Result(
        data=described.data,methodology={'catalog_freshness':current})))
    register_evidence(registry,policy={'freshness':{'catalog_max_age_hours':24}})
    runtime=Runtime(registry)
    try:
        metadata=runtime.call('legacy.describe_schema',{})
        report=runtime.call('evidence.assess',{'run_id':metadata.run_id})
        check=next(item for item in report.data['assurance']['checks'] if item['name']=='metadata_freshness')
        assert check['outcome']=='pass' and check['reason']=='catalog_head_verified_at_call'
        assert metadata.data['tables'][0]['columns_observed_at'].startswith('2020-')
        with service._connect() as db:assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0]==1
    finally:runtime.store.close()


def test_missing_server_clock_is_unknown_without_reinterpreting_old_generation_as_current_head():
    item=call();result=json.loads(item['result']);result.pop('methodology');item['result']=json.dumps(result)
    assert classify_catalog_call(item)['state']=='unknown'


@pytest.mark.parametrize('bound',['depth','count'])
def test_source_extraction_limits_cannot_hide_an_unverified_source_and_leave_a_positive_proof(bound):
    hidden='data://silver/main/payments'
    if bound=='depth':
        for _ in range(9):hidden={'nested':hidden}
        data={'resources':['data://business/main/orders'],'deep':hidden}
    else:data={'resources':['data://business/main/orders']*2049+[hidden]}
    scope=catalog_source_scope(data)
    assert scope['complete'] is False and scope['sources']==['business']
    assert catalog_sources(data)==scope['sources']
    item=call(data=data)
    assert classify_catalog_call(item)['state']=='unknown'
    value=proof('business');value['source_scope_complete']=False
    assert classify_catalog_freshness(value,sources=['business'],at=NOW)['state']=='unknown'


def test_excluded_sql_and_business_rows_do_not_truncate_source_scope():
    scope=catalog_source_scope({'db':'business','rows':[['data://silver/main/payments']]*3000,
        'SQL':'SELECT arbitrary source text','machine_paths':{'resources':['data://silver/main/payments']*3000}})
    assert scope=={'sources':['business'],'complete':True}
