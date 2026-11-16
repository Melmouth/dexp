"""Freshness claims require successful, current service evidence for used sources."""
from dataclasses import replace
from datetime import datetime,timezone
import json
import hashlib
import pytest

from harness.core import Capability,Registry,Runtime
from harness.data.catalog_freshness import catalog_freshness,policy_identity
from harness.data.orchestration import CatalogOrchestrator
from harness.product.config import CatalogRefreshPolicy

from test_catalog_orchestration import prepared
from test_catalog_refresh_clocks import _artifact


def refresh(catalog,policy,key='refresh'):
    registry=Registry()
    receipt={'workspace_id':policy.workspace_id,'connector':policy.connector,
        'generation':1,'policy_hash':policy_identity(policy)}
    registry.register(Capability('catalog.refresh','Refresh',lambda args,ctx:catalog.refresh(ctx,
        sources=(policy.connector,),policy=policy,maintenance_receipt=receipt),
        read_only=False,permission='data.write',mutation_class='technical'))
    return Runtime(registry,grants=('data.write',)).call('catalog.refresh',{},idempotency_key=key)


def test_only_used_sources_with_current_policy_and_successful_checks_are_verified(tmp_path):
    service,catalog,_=prepared(tmp_path)
    now=[datetime.now(timezone.utc).timestamp()]
    catalog.clock=lambda:now[0]
    policy=CatalogRefreshPolicy('space','one')
    assert refresh(catalog,policy).ok
    view=catalog_freshness(service,sources=['one','one'],policies=(policy,),
        maintenance_enabled=True,clock=lambda:now[0])
    assert view['state']=='verified' and view['sources_used']==['one']
    assert len(view['sources'])==1 and view['sources'][0]['state']=='verified'
    assert view['data_freshness']=='not_measured'
    assert 'policy_hash' not in json.dumps(view)
    mixed=catalog_freshness(service,sources=['one','two'],policies=(policy,),maintenance_enabled=True,clock=lambda:now[0])
    assert mixed['state']=='unknown' and mixed['sources'][1]['reason']=='source_observation_missing'
    assert catalog_freshness(service,sources=[],policies=(policy,),maintenance_enabled=True)['state']=='unknown'
    changed=catalog_freshness(service,sources=['one'],policies=(replace(policy,max_age_seconds=1000),),
        maintenance_enabled=True,clock=lambda:now[0])
    assert changed['state']=='unknown'
    assert changed['sources'][0]['observations'][0]['reason']=='policy_not_yet_confirmed'
    CatalogOrchestrator(service,{'different':'source_configuration'})
    assert catalog_freshness(service,sources=['one'],policies=(policy,),
        maintenance_enabled=True,clock=lambda:now[0])['state']=='unknown'


def test_disabled_maintenance_and_later_attempts_do_not_create_a_freshness_guarantee(tmp_path):
    service,catalog,_=prepared(tmp_path)
    now=[datetime.now(timezone.utc).timestamp()];catalog.clock=lambda:now[0]
    policy=CatalogRefreshPolicy('space','one')
    assert refresh(catalog,policy).ok
    disabled=catalog_freshness(service,sources=['one'],policies=(policy,),clock=lambda:now[0])
    assert disabled['state']=='unknown' and not disabled['maintenance_enabled']
    assert disabled['sources'][0]['observations'][0]['max_age_seconds'] is None
    now[0]+=901
    with service._connect() as db:
        value=json.loads(db.execute("SELECT value FROM catalog_runtime_state WHERE key='source-clock:one'").fetchone()[0])
        value['last_attempt_at']=datetime.fromtimestamp(now[0],timezone.utc).isoformat()
        value['last_attempt_status']='failed'
        db.execute("UPDATE catalog_runtime_state SET value=? WHERE key='source-clock:one'",(json.dumps(value),))
    aged=catalog_freshness(service,sources=['one'],policies=(policy,),maintenance_enabled=True,clock=lambda:now[0])
    assert aged['state']=='stale'
    assert aged['sources'][0]['observations'][0]['reason']=='maximum_age_exceeded'


def test_current_authoritative_delivery_confirms_old_content_without_claiming_data_freshness(tmp_path):
    service,catalog,_=_artifact(tmp_path)
    policy=CatalogRefreshPolicy('space','archive',delivery_contract='current_delivery',
        delivery_location=tmp_path/'snapshot.json')
    assert refresh(catalog,policy).ok
    first=catalog.status()['source_clocks'][0]
    assert refresh(catalog,policy,'repeat').ok
    second=catalog.status()['source_clocks'][0]
    for key in ('content_version','source_observed_at','published_at'):
        assert second[key]==first[key]
    view=catalog_freshness(service,sources=['archive'],policies=(policy,),maintenance_enabled=True,clock=catalog.clock)
    assert view['state']=='verified'
    observation=view['sources'][0]['observations'][0]
    assert observation['source_observed_at'].startswith('2020-') and observation['data_freshness']=='not_measured'
    assert str(tmp_path) not in json.dumps(view)
    # A policy for a different delivery cannot lend its authority to this head.
    changed=replace(policy,delivery_location=tmp_path/'other-current.json')
    assert catalog_freshness(service,sources=['archive'],policies=(changed,),
        maintenance_enabled=True,clock=catalog.clock)['state']=='unknown'


def test_old_cached_snapshot_remains_stale_and_recent_cache_without_origin_remains_unknown(tmp_path):
    service,catalog,_=_artifact(tmp_path)
    policy=CatalogRefreshPolicy('space','archive')
    assert refresh(catalog,policy).ok
    assert catalog_freshness(service,sources=['archive'],policies=(policy,),
        maintenance_enabled=True,clock=catalog.clock)['state']=='stale'
    observed=datetime.fromisoformat(catalog.status()['source_clocks'][0]['source_observed_at']).timestamp()
    current_cache=catalog_freshness(service,sources=['archive'],policies=(policy,),
        maintenance_enabled=True,clock=lambda:observed+1)
    assert current_cache['state']=='unknown'
    assert current_cache['sources'][0]['observations'][0]['reason']=='historical_snapshot_without_current_delivery'


def delivery_receipt(path,artifact,now,*,checked_age=100,ttl=600):
    checked=datetime.fromtimestamp(now-checked_age,timezone.utc)
    from datetime import timedelta
    value={'schema_version':1,'head_checked_at':checked.isoformat(),
        'expires_at':(checked+timedelta(seconds=ttl)).isoformat(),
        'artifacts':{artifact.name:hashlib.sha256(artifact.read_bytes()).hexdigest()}}
    path.write_text(json.dumps(value))
    return value


def test_mirror_receipt_supplies_the_authoritative_clock_and_cannot_be_extended_by_rereading(tmp_path):
    service,catalog,_=_artifact(tmp_path)
    now=[catalog.clock()];catalog.clock=lambda:now[0]
    artifact=tmp_path/'snapshot.json';receipt=tmp_path/'receipt.json'
    payload=delivery_receipt(receipt,artifact,now[0])
    policy=CatalogRefreshPolicy('space','archive',delivery_contract='current_delivery',
        delivery_location=artifact,delivery_receipt=receipt)
    assert refresh(catalog,policy).ok
    first=catalog.status()['source_clocks'][0]
    assert datetime.fromisoformat(first['authoritative_checked_at'])==datetime.fromisoformat(payload['head_checked_at'])
    assert first['authoritative_checked_at']!=first['delivery_read_at']
    now[0]+=200
    assert refresh(catalog,policy,'reread-mirror').ok
    after=catalog.status()['source_clocks'][0]
    for key in ('content_version','source_observed_at','published_at','authoritative_checked_at','delivery_expires_at'):
        assert after[key]==first[key]
    assert after['delivery_read_at']!=first['delivery_read_at']
    now[0]+=301  # Receipt expires at original now+500, before max_age=900.
    assert not refresh(catalog,policy,'expired').ok
    assert catalog_freshness(service,sources=['archive'],policies=(policy,),
        maintenance_enabled=True,clock=catalog.clock)['state']=='stale'
    # A newly checked head may publish a new version, preserving the old history.
    snapshot=json.loads(artifact.read_text());snapshot['snapshot_id']='new'
    snapshot['observed_at']='2021-01-01T00:00:00Z'
    snapshot['nodes'][0]['properties']['description']='Updated metadata'
    artifact.write_text(json.dumps(snapshot))
    delivery_receipt(receipt,artifact,now[0],checked_age=0)
    assert refresh(catalog,policy,'new-successful-head').ok
    assert catalog_freshness(service,sources=['archive'],policies=(policy,),
        maintenance_enabled=True,clock=catalog.clock)['state']=='verified'
    with service._connect() as db:assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0]==2


@pytest.mark.parametrize('fault',['hash','expired','future','naive','ttl','missing','unknown','oversize','duplicate'])
def test_invalid_mirror_receipts_preserve_the_last_committed_version_and_clocks(tmp_path,fault):
    service,catalog,_=_artifact(tmp_path)
    artifact=tmp_path/'snapshot.json';receipt=tmp_path/'receipt.json'
    payload=delivery_receipt(receipt,artifact,catalog.clock())
    policy=CatalogRefreshPolicy('space','archive',delivery_contract='current_delivery',
        delivery_location=artifact,delivery_receipt=receipt)
    assert refresh(catalog,policy).ok
    with service._connect() as db:
        before=db.execute("SELECT value FROM catalog_runtime_state WHERE key='source-clock:archive'").fetchone()[0]
    if fault=='hash':payload['artifacts'][artifact.name]='0'*64
    elif fault=='expired':payload['expires_at']=payload['head_checked_at']
    elif fault=='future':
        payload['head_checked_at']=datetime.fromtimestamp(catalog.clock()+1,timezone.utc).isoformat()
    elif fault=='naive':payload['head_checked_at']='2026-01-01T00:00:00'
    elif fault=='ttl':payload['expires_at']=datetime.fromtimestamp(catalog.clock()+901,timezone.utc).isoformat()
    elif fault=='unknown':payload['execute']='not-allowed'
    receipt.write_text(json.dumps(payload))
    if fault=='missing':receipt.unlink()
    elif fault=='oversize':receipt.write_text(' '*65537)
    elif fault=='duplicate':receipt.write_text('{"schema_version":1,"schema_version":1}')
    failed=refresh(catalog,policy,'invalid-head')
    assert not failed.ok and failed.error.code=='catalog_discovery_failed'
    with service._connect() as db:
        assert db.execute("SELECT value FROM catalog_runtime_state WHERE key='source-clock:archive'").fetchone()[0]==before
        assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0]==1


def test_delivery_collection_parses_the_attested_bytes_even_if_origin_changes_and_changes_back(tmp_path,monkeypatch):
    from harness.connectors import MetadataSnapshotConnector
    service,catalog,_=_artifact(tmp_path)
    artifact=tmp_path/'snapshot.json';receipt=tmp_path/'receipt.json'
    attested=artifact.read_bytes();other=json.loads(attested)
    other['nodes'][0]['properties']['description']='Unattested content B'
    delivery_receipt(receipt,artifact,catalog.clock())
    policy=CatalogRefreshPolicy('space','archive',delivery_contract='current_delivery',
        delivery_location=artifact,delivery_receipt=receipt)
    original=MetadataSnapshotConnector.discover
    def replaced_during_collection(collector):
        artifact.write_text(json.dumps(other))
        try:return original(collector)
        finally:artifact.write_bytes(attested)
    monkeypatch.setattr(MetadataSnapshotConnector,'discover',replaced_during_collection)
    assert refresh(catalog,policy).ok
    first=catalog.status()['source_clocks'][0]
    assert refresh(catalog,policy,'same-head-new-private-copy').ok
    second=catalog.status()['source_clocks'][0]
    assert first['content_version']==second['content_version']
    assert first['source_observed_at']==second['source_observed_at']
    with service._connect() as db:
        snapshots=list(db.execute('SELECT payload_json FROM graph_snapshots'))
        assert len(snapshots)==1 and 'Unattested content B' not in snapshots[0][0]
        assert 'harness-catalog-delivery-' not in snapshots[0][0]
