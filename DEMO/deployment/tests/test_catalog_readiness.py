"""Admission reads real fixture authorities; it never probes sources or edits clocks."""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from harness.data.catalog_freshness import policy_identity
from harness.product import config as product_config, runtime_bridge

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('demo_catalog_gate', ROOT/'DEMO/deployment/catalog_readiness.py')
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
manager = gate.deployment


@dataclass(frozen=True)
class Policy:
    workspace_id: str
    connector: str
    delivery_contract: str
    interval_seconds: int = 600
    max_age_seconds: int = 900
    delivery_location: str | None = None


def edit(path, statement, args=()):
    db = sqlite3.connect(path)
    try:
        db.execute(statement, args)
        db.commit()
    finally:
        db.close()


@pytest.fixture
def authority(tmp_path, monkeypatch):
    product = tmp_path/'product';business = tmp_path/'business'
    product.mkdir();(business/'data').mkdir(parents=True)
    primary=product/'product.sqlite3';catalog=business/'data/catalog.sqlite3'
    artifact=tmp_path/'metadata.bundle.json';artifact.write_text('{}')
    policies=[Policy('atelier-achats',name,'current_delivery' if name=='etl' else 'live_observation',
                    delivery_location=str(artifact) if name=='etl' else None)
              for name in gate.SOURCES]
    workspace=SimpleNamespace(id='atelier-achats',sources=gate.SOURCES)
    config=SimpleNamespace(state=product,persistence=None,execution_role='combined',
        catalog_refresh=SimpleNamespace(interval_seconds=60,policies=policies),workspace=lambda _:workspace)
    instance=SimpleNamespace(root=tmp_path,server_path=lambda:tmp_path/'server.json')
    monkeypatch.setattr(manager,'DemoInstallation',lambda _:instance)
    monkeypatch.setattr(gate,'backend_confirmed',lambda _:True)
    monkeypatch.setattr(product_config.ProductConfig,'load',lambda *a,**k:config)
    base=SimpleNamespace(state=business,workspace=tmp_path,protected_sources={},sources={name:{'driver':
        'composite' if name=='etl' else 'postgres'} for name in gate.SOURCES})
    signature=gate.expected_configuration(base)
    monkeypatch.setattr(runtime_bridge,'RuntimeBridge',lambda _:SimpleNamespace(
        inspect_scope=lambda workspace:(base,tmp_path,'a'*64,'b'*64),
        connector_registry=SimpleNamespace(create=lambda *a:SimpleNamespace(identity_contract={'interpretation_revision':2}))))
    edit(primary,'CREATE TABLE runtime_scopes(workspace_id,state_path,scope_hash)')
    edit(primary,'INSERT INTO runtime_scopes VALUES(?,?,?)',('atelier-achats',str(business),'a'*64))
    edit(primary,'CREATE TABLE catalog_refresh_jobs(workspace_id,connector,generation,status,error_code,'
         'last_attempt_at,last_success_at,policy_hash)')
    edit(catalog,'CREATE TABLE catalog_runtime_state(key,value)')
    edit(catalog,'CREATE TABLE graph_snapshots(connector,snapshot_id,observed_at,applied_at,receipt_json,complete)')
    edit(catalog,'INSERT INTO catalog_runtime_state VALUES(?,?)',('configuration',signature))
    stamp=datetime.fromtimestamp(2450,timezone.utc).isoformat()
    for policy in policies:
        digest=policy_identity(policy);name=policy.connector
        edit(primary,'INSERT INTO catalog_refresh_jobs VALUES(?,?,?,?,?,?,?,?)',
             ('atelier-achats',name,2,'idle',None,2400,2450,digest))
        clock={'configuration_version':signature,'max_age_seconds':900,'content_version':'content-'+name,
            'authoritative_checked_at':stamp,'source_observed_at':stamp,
            'delivery_contract':policy.delivery_contract,'delivery_origin_verified':name=='etl',
            'maintenance_receipt':{'generation':2,'policy_hash':digest,'workspace_id':'atelier-achats',
                'connector':name,'content_version':'content-'+name},'published_snapshot_id':'snapshot-'+name}
        if name=='etl':clock['delivery_expires_at']=datetime.fromtimestamp(3350,timezone.utc).isoformat()
        edit(catalog,'INSERT INTO catalog_runtime_state VALUES(?,?)',('source-clock:'+name,json.dumps(clock)))
        receipt={'materialization':{'revision':2,'snapshot_id':'snapshot-'+name,
                    'artifact_sha256':hashlib.sha256(artifact.read_bytes()).hexdigest()}} if name=='etl' else {}
        edit(catalog,'INSERT INTO graph_snapshots VALUES(?,?,?,?,?,?)',(name,'snapshot-'+name,stamp,stamp,json.dumps(receipt),1))
    return SimpleNamespace(root=tmp_path,primary=primary,catalog=catalog,base=base,artifact=artifact)


def test_four_fresh_current_receipts_are_admitted_without_database_mutation(authority):
    before=[hashlib.sha256(p.read_bytes()).hexdigest() for p in [authority.primary,authority.catalog]]
    result=gate.read_status(authority.root,now=2500)
    assert result['ready'] and result['fresh_sources']==4 and all(result['sources'].values())
    assert before==[hashlib.sha256(p.read_bytes()).hexdigest() for p in [authority.primary,authority.catalog]]


def test_identical_restart_reuses_receipts_still_inside_ttl(authority,monkeypatch):
    assert gate.read_status(authority.root,now=2500)['ready']
    # Reconfirm the new owned PID; its birth does not invalidate the exact
    # same configuration, publication and still-current authoritative check.
    monkeypatch.setattr(gate,'backend_confirmed',lambda _:True)
    assert gate.read_status(authority.root,now=2501)['ready']


def test_expected_signature_matches_core_orchestrator_formula(authority):
    from contextlib import contextmanager
    from harness.data.orchestration import CatalogOrchestrator

    @contextmanager
    def connection():
        db=sqlite3.connect(authority.catalog)
        try:yield db
        finally:db.close()

    service=SimpleNamespace(access_policy=SimpleNamespace(protected_sources=authority.base.protected_sources),
                            _connect=connection)
    assert CatalogOrchestrator(service,authority.base.sources).signature==gate.expected_configuration(authority.base)


@pytest.mark.parametrize('change',['protected_sources','sources','old_materialization','new_artifact','same_wrong_db_config','incomplete_snapshot'])
def test_current_expected_configuration_and_interpretation_are_required(authority,change):
    if change=='protected_sources':authority.base.protected_sources['gold']={'mode':'protected'}
    elif change=='sources':authority.base.sources['gold']['schema']='different'
    elif change=='old_materialization':edit(authority.catalog,"UPDATE graph_snapshots SET receipt_json=? WHERE connector='etl'",(json.dumps({'materialization':{'revision':1}}),))
    elif change=='new_artifact':authority.artifact.write_text('{"changed":true}')
    elif change=='incomplete_snapshot':edit(authority.catalog,"UPDATE graph_snapshots SET complete=0 WHERE connector='gold'")
    else:
        edit(authority.catalog,"UPDATE catalog_runtime_state SET value=? WHERE key='configuration'",('same-old-value',))
        db=sqlite3.connect(authority.catalog)
        try:rows=db.execute("SELECT key,value FROM catalog_runtime_state WHERE key LIKE 'source-clock:%'").fetchall()
        finally:db.close()
        for key,raw in rows:
            clock=json.loads(raw);clock['configuration_version']='same-old-value'
            edit(authority.catalog,'UPDATE catalog_runtime_state SET value=? WHERE key=?',(json.dumps(clock),key))
    assert not gate.read_status(authority.root,now=2500)['ready']


@pytest.mark.parametrize('change',['old_job','failed','running','scope','policy','configuration',
    'snapshot','stale','maximum_age','missing_receipt','missing_source','origin','expiry'])
def test_old_failed_or_incoherent_evidence_never_admits_catalogue(authority,change):
    if change=='old_job':edit(authority.primary,'UPDATE catalog_refresh_jobs SET last_attempt_at=900,last_success_at=950 WHERE connector=?',('gold',))
    elif change in {'failed','running'}:edit(authority.primary,'UPDATE catalog_refresh_jobs SET status=? WHERE connector=?',(change,'gold'))
    elif change=='scope':edit(authority.primary,'UPDATE runtime_scopes SET scope_hash=?',('c'*64,))
    elif change=='missing_source':edit(authority.primary,'DELETE FROM catalog_refresh_jobs WHERE connector=?',('gold',))
    else:
        name='etl' if change in {'origin','expiry'} else 'gold'
        db=sqlite3.connect(authority.catalog)
        try:clock=json.loads(db.execute('SELECT value FROM catalog_runtime_state WHERE key=?',('source-clock:'+name,)).fetchone()[0])
        finally:db.close()
        if change=='policy':clock['maintenance_receipt']['policy_hash']='wrong-policy'
        elif change=='configuration':clock['configuration_version']='old-config'
        elif change=='snapshot':clock['published_snapshot_id']='old-snapshot'
        elif change=='stale':clock['authoritative_checked_at']=datetime.fromtimestamp(1000,timezone.utc).isoformat()
        elif change=='maximum_age':clock['max_age_seconds']=3600
        elif change=='missing_receipt':clock.pop('maintenance_receipt')
        elif change=='origin':clock['delivery_origin_verified']=False
        elif change=='expiry':clock.pop('delivery_expires_at')
        edit(authority.catalog,'UPDATE catalog_runtime_state SET value=? WHERE key=?',(json.dumps(clock),'source-clock:'+name))
    result=gate.read_status(authority.root,now=2500)
    assert not result['ready'] and result['fresh_sources']<4


def demo(tmp_path):
    payload=tmp_path/'payload';payload.mkdir()
    return manager.create_instance(tmp_path/'installed',payload,['docker'],manager.VERSION,manager.free_port())


def test_http_and_pipeline_ready_with_unknown_catalogue_is_not_ready(tmp_path,monkeypatch):
    instance=demo(tmp_path)
    monkeypatch.setattr(manager,'health',lambda *a:True)
    monkeypatch.setattr(instance,'operator',lambda *a:{'cycle':20,'status':'ready'})
    monkeypatch.setattr(instance,'verify_pipeline_head',lambda _:True)
    monkeypatch.setattr(instance,'catalog_status',lambda **k:gate.pending('no_receipt'))
    result=instance.status()
    assert result['product_ready'] and result['pipeline_ready'] and not result['catalog_ready']
    assert result['status']=='initializing_catalog'
    monkeypatch.setattr(manager,'DemoInstallation',lambda _:instance)
    monkeypatch.setattr(manager,'instance_lock',lambda _:pytest.fail('Read-only health tried to lock installer'))
    assert manager.main(['health','--root',str(instance.root)])==1


def test_idempotent_owned_pid_waits_for_four_fresh_without_restart(tmp_path,monkeypatch,capsys):
    instance=demo(tmp_path);manager.atomic_json(instance.root/'backend-process.json',{'pid':12345,'identity':'owned'})
    monkeypatch.setattr(manager,'process_identity',lambda _: 'owned')
    monkeypatch.setattr(manager,'health',lambda *a:True)
    results=iter([gate.pending('awaiting'),{'ready':True,'fresh_sources':4,'total_sources':4}])
    monkeypatch.setattr(instance,'catalog_status',lambda **k:next(results))
    monkeypatch.setattr(manager.subprocess,'Popen',lambda *a,**k:pytest.fail('Restarted owned PID'))
    monkeypatch.setattr(manager,'time',SimpleNamespace(monotonic=lambda:0,sleep=lambda _:None))
    before=(instance.root/'backend-process.json').read_bytes();instance.start_product()
    assert (instance.root/'backend-process.json').read_bytes()==before
    progress=capsys.readouterr().err;assert '0/4' in progress and '4/4' in progress


def test_catalogue_deadline_is_bounded_and_preserves_backend(tmp_path,monkeypatch):
    instance=demo(tmp_path);calls=[];clock=iter([0,0,901,901])
    monkeypatch.setattr(manager,'time',SimpleNamespace(monotonic=lambda:next(clock),sleep=lambda _:None))
    monkeypatch.setattr(instance,'catalog_status',lambda **k:(calls.append(k['timeout']) or gate.pending('awaiting')))
    monkeypatch.setattr(instance,'stop_product',lambda:pytest.fail('Catalogue timeout stopped backend'))
    with pytest.raises(manager.DeploymentError,match='timed out'):instance.wait_catalog_ready()
    assert calls==[10]
    with pytest.raises(manager.DeploymentError,match='within900'):instance.wait_catalog_ready(timeout=901)


@pytest.mark.parametrize('current_catalog',[False,True])
def test_startup_preserves_fresh_receipts_and_bootstraps_only_when_required(tmp_path,monkeypatch,current_catalog):
    instance=demo(tmp_path);instance.state['cycles_initialized']=True
    calls=[]
    monkeypatch.setattr(instance,'compose',lambda *a,**k:None)
    monkeypatch.setattr(instance,'operator',lambda *a:{'cycle':20,'status':'ready'})
    monkeypatch.setattr(instance,'verify_pipeline_head',lambda _:True)
    monkeypatch.setattr(instance,'configure_product',lambda:None)
    monkeypatch.setattr(instance,'product_environment',lambda:{})
    monkeypatch.setattr(instance,'python',lambda:'/fixture/python')
    monkeypatch.setattr(instance,'server_path',lambda:instance.root/'server.json')
    monkeypatch.setattr(instance,'catalog_status',lambda **k:{'ready':current_catalog})
    monkeypatch.setattr(instance,'start_product',lambda:calls.append(['start_product']))
    monkeypatch.setattr(manager,'run',lambda command,**k:calls.append([str(x) for x in command]))
    assert instance.start()['status']=='running'
    bootstrap=[command for command in calls if any('initialize_catalog' in argument for argument in command)]
    assert len(bootstrap)==int(not current_catalog)
    assert calls[-1]==['start_product']


def test_prestart_catalogue_check_never_admits_a_missing_backend_as_health(authority,monkeypatch):
    monkeypatch.setattr(gate,'backend_confirmed',lambda _:False)
    assert not gate.read_status(authority.root,now=2500)['ready']
    assert gate.read_status(authority.root,now=2500,require_backend=False)['ready']
