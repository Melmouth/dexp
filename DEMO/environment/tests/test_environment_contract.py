from dataclasses import replace
import json

import pytest
from fastapi.testclient import TestClient

from demo_environment.api import create_app
from demo_environment.private.control import Control
from demo_environment.private.world import ensure_schedule
from demo_environment.settings import Settings, CYCLES


def settings(tmp_path):
    return Settings(tmp_path/"private",tmp_path/"exports",{},"source-private-test-token-000001",
                    "operator-private-test-token-0001","http://127.0.0.1:8787",42,3,0)


def test_calendar_is_fixed_and_entirely_in_the_past(tmp_path):
    config=settings(tmp_path)
    assert config.period(1)["period_start"]=="2025-03-01"
    assert config.period(20)["period_end"]=="2026-10-31"
    with pytest.raises(ValueError):config.period(21)


def test_schedule_and_actual_pages_are_exactly_repeatable_without_private_labels(tmp_path):
    first=settings(tmp_path/"first");second=settings(tmp_path/"second")
    results=[]
    for config in (first,second):
        control=Control(config);ensure_schedule(config,control,20)
        # Repeated bootstrap must not consume source sequence identities.
        ensure_schedule(config,control,20)
        with control.connect() as db:db.execute("UPDATE progress SET serving_cycle=20 WHERE singleton=1")
        client=TestClient(create_app(config));pages=[]
        for source in ("erp_a","erp_b","reference","contracts","finance"):
            cursor=0
            while True:
                response=client.get(f"/sources/{source}/records",params={"cursor":cursor,"limit":200},
                    headers={"Authorization":"Bearer "+config.source_token})
                assert response.status_code==200
                value=response.json();pages.append(value);cursor=value["cursor"]
                assert not any(word in json.dumps(value).lower() for word in ("simulation_id","sandbox_","generator","_truth","synthétique"))
                if not value["has_more"]:break
        results.append(pages)
    assert results[0]==results[1]


def test_private_control_and_sources_require_distinct_credentials(tmp_path):
    config=settings(tmp_path);client=TestClient(create_app(config))
    assert client.get("/sources/erp_a/records").status_code==401
    assert client.get("/operator/status",headers={"Authorization":"Bearer "+config.source_token}).status_code==401
    assert client.get("/sources/erp_a/records",headers={"Authorization":"Bearer "+config.operator_token}).status_code==401
    assert client.get("/operator/status",headers={"Authorization":"Bearer "+config.operator_token}).json()["cycle"]==0


def test_immutable_parameters_cannot_silently_reinterpret_a_persisted_world(tmp_path):
    config=settings(tmp_path);Control(config)
    with pytest.raises(ValueError,match="immutable"):
        Control(replace(config,seed=43))


def test_model_visible_term_scan_checks_private_terms_without_rejecting_business_return():
    from demo_environment.private.audit_visible import inspect_text
    assert inspect_text('return_returned return delivery returns')==[]
    assert inspect_text('simulation_id sandbox_job synthetic scenario_seed generator oracle turn _truth')==[
        '_truth','generator','oracle','sandbox','seed','simulation','synthetic','turn']


def test_queued_operator_request_resumes_to_its_target_once_after_restart(tmp_path,monkeypatch):
    import time
    from demo_environment import pipeline
    from demo_environment.settings import canonical
    config=settings(tmp_path);control=Control(config);calls=[]
    with control.connect() as db:
        db.execute("INSERT INTO operations VALUES(?,?,'queued',NULL)",('request-001',canonical({'count':2,'target_cycle':2})))
    monkeypatch.setattr(pipeline,'bootstrap',lambda config:None)
    def resume(config,target):
        calls.append(target)
        with control.connect() as db:db.execute("UPDATE progress SET cycle=?,serving_cycle=?,status='ready' WHERE singleton=1",(target,target))
        return {'cycle':target,'status':'ready'}
    monkeypatch.setattr(pipeline,'run',resume)
    headers={'Authorization':'Bearer '+config.operator_token,'Idempotency-Key':'request-001'}
    with TestClient(create_app(config,initialize=True)) as client:
        for _ in range(100):
            result=client.get('/operator/operations/request-001',headers=headers).json()
            if result['status']=='completed':break
            time.sleep(.005)
        assert result['status']=='completed'
        assert client.post('/operator/advance',headers=headers,json={'count':2}).status_code==200
        assert client.post('/operator/advance',headers=headers,json={'count':1}).status_code==409
        assert calls==[2]


def test_another_operator_request_is_refused_while_first_is_queued(tmp_path,monkeypatch):
    from threading import Event
    from demo_environment import pipeline
    config=settings(tmp_path);release=Event();calls=[]
    def run(config,target):
        calls.append(target);assert release.wait(3)
        return {'cycle':target}
    monkeypatch.setattr(pipeline,'run',run)
    auth={'Authorization':'Bearer '+config.operator_token}
    with TestClient(create_app(config)) as client:
        try:
            first=client.post('/operator/advance',headers={**auth,'Idempotency-Key':'first'},json={'count':1})
            assert first.status_code==202
            assert client.post('/operator/advance',headers={**auth,'Idempotency-Key':'second'},json={'count':1}).status_code==409
        finally:release.set()
    assert calls==[1]


def test_multi_order_case_keeps_unique_source_allocation_identities(tmp_path):
    from demo_environment.private.world import _cases, _public
    config=settings(tmp_path)
    events=[_public(config,row) for row in _cases(13)]
    allocations=[row for row in events if row['entity_type']=='invoice_order_allocation']
    assert len(allocations)==3
    assert len({row['event_id'] for row in allocations})==3
    by_invoice={};by_order={}
    for row in allocations:
        payload=row['payload']
        by_invoice.setdefault(payload['invoice_item_id'],set()).add(payload['purchase_order_item_id'])
        by_order.setdefault(payload['purchase_order_item_id'],set()).add(payload['invoice_item_id'])
    assert max(map(len,by_invoice.values()))==2
    assert max(map(len,by_order.values()))==2


def test_each_observed_copy_has_only_its_own_dependencies_and_exact_columns(tmp_path,monkeypatch):
    from copy import deepcopy
    from demo_environment import metadata
    config=settings(tmp_path)
    def dataset(settings,resource,provenance):
        parts=resource.removeprefix('data://').split('/')
        return {'id':resource,'kind':'dataset','name':parts[2],'namespace':parts[1],
            'properties':{'columns':[{'name':'id','type':'text','nullable':False},{'name':'amount','type':'numeric(20,6)','nullable':True}]},'provenance':provenance}
    monkeypatch.setattr(metadata,'_dataset',dataset)
    pairs=[('data://bronze/bronze/raw_api_record','data://silver/landing/raw_api_record'),
        ('data://silver/silver/invoice','data://gold/integration/invoice'),
        ('data://silver/silver/purchase_order','data://gold/integration/purchase_order'),
        ('data://gold/gold_build/f_invoice_item','data://gold/pbi_schema/f_invoice_item')]
    copies=[{'source':source,'target':target,'rows':3,'sha256':'c'*64,'transport_sha256':'d'*64,
        'started_at':'2026-11-12T10:00:00+00:00','finished_at':'2026-11-12T10:00:01+00:00'} for source,target in pairs]
    result={'cycle':20,'period':config.period(20),'publication_id':'a'*64,'transfers':copies[:3],'publications':copies[3:],
        'source_counts':{},'source_errors':{},'source_observations':{name:{'started_at':'2026-11-12T10:00:00+00:00','finished_at':'2026-11-12T10:00:01+00:00'} for name in ('erp_a','erp_b','reference','contracts','finance')},
        'started_at':'2026-11-12T10:00:00+00:00','finished_at':'2026-11-12T10:00:01+00:00'}
    history=[]
    for cycle in range(1,21):
        entry=deepcopy(result);entry.update(cycle=cycle,period=config.period(cycle),publication_id=str(cycle)*10);history.append(entry)
    result=history[-1];snapshot=metadata.transfer_snapshot(config,result,history)
    by_id={node['id']:node for node in snapshot['nodes']}
    operations=[node for node in snapshot['nodes'] if node['kind']=='operation' and node['properties'].get('transfer_method')]
    assert len(operations)==len(pairs)
    for operation in operations:
        reads=[edge for edge in snapshot['edges'] if edge['target']==operation['id'] and edge['kind']=='reads']
        writes=[edge for edge in snapshot['edges'] if edge['source']==operation['id'] and edge['kind']=='writes']
        assert len(reads)==len(writes)==1
        assert (reads[0]['source'],writes[0]['target']) in pairs
        assert len(operation['properties']['urn:harness:signal:1']['execution']['history'])==20
        assert len(operation['properties']['business_windows'])==20
        configuration={item['name']:item['value'] for item in operation['properties']['urn:harness:signal:1']['configuration']}
        assert len(configuration['business_windows'])==20
        assert configuration['execution_interval_scope']==operation['properties']['execution_interval_scope']
    # Grouping flow nodes carry no reads/writes and cannot create a Cartesian dependency.
    assert not any(by_id[edge['source']]['kind']=='pipeline' or by_id[edge['target']]['kind']=='pipeline'
        for edge in snapshot['edges'] if edge['kind'] in ('reads','writes','lineage'))
    for edge in [edge for edge in snapshot['edges'] if edge['kind']=='lineage']:
        left,right=by_id[edge['source']],by_id[edge['target']]
        assert left['kind']==right['kind']=='column' and left['name']==right['name']
        assert (left['properties']['dataset'],right['properties']['dataset']) in pairs
        assert edge['properties']['derivation']=='identity_copy'
    target='data://gold/integration/invoice';seen={target};pending=[target]
    while pending:
        node=pending.pop()
        for edge in snapshot['edges']:
            if edge['kind'] in ('reads','writes','lineage') and edge['target']==node and edge['source'] not in seen:
                seen.add(edge['source']);pending.append(edge['source'])
    assert 'data://silver/silver/invoice' in seen
    assert 'data://silver/silver/purchase_order' not in seen
