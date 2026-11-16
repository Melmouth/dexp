"""Operator delivery files remain isolated from logical/model source settings."""
import asyncio
from dataclasses import replace
import hashlib
import json
import sqlite3
from datetime import datetime,timedelta,timezone

import pytest

from harness.data.catalog_freshness import catalog_freshness
from harness.data.file_delivery import delivery_sources
from harness.data.orchestration import CatalogOrchestrator
from harness.product.catalog_maintenance import CatalogMaintenance
from harness.product.config import CatalogRefreshConfig
from harness.graph import GraphSnapshot,Node,Provenance

from test_catalog_maintenance import _environment


MAPPINGS=[{'database':'warehouse','schema':'mart','source':'business'}]


def manifest():
    return {'metadata':{'dbt_schema_version':'https://schemas.getdbt.com/dbt/manifest/v12.json',
        'generated_at':'2026-01-01T00:00:00Z','project_name':'fixture','invocation_id':'one'},
        'nodes':{'model.fixture.orders':{'unique_id':'model.fixture.orders','resource_type':'model',
            'name':'orders','alias':'orders','database':'warehouse','schema':'mart',
            'config':{'materialized':'table'},'depends_on':{'nodes':[]}}},'sources':{}}


def run_results():
    return {'metadata':{'dbt_schema_version':'https://schemas.getdbt.com/dbt/run-results/v6.json',
        'generated_at':'2026-01-01T00:01:00Z','invocation_id':'one'},'results':[]}


def _snapshot(path,name='business'):
    value=GraphSnapshot(name,'published','2020-01-01T00:00:00Z',
        (Node('data://business/main/orders','dataset','orders','main',
            provenance=Provenance('fixture','declared')),),())
    path.write_text(json.dumps(value.to_dict()))


@pytest.mark.parametrize('driver',['dbt','snapshot'])
def test_worker_reads_authoritative_files_without_changing_base_source_identity(tmp_path,driver):
    config,store,bridge,policy,base=_environment(tmp_path)
    current=tmp_path/'producer-current.json'
    cache=tmp_path/'copied-cache.json'
    missing_cache_results=tmp_path/'missing-cache-results.json'
    if driver=='dbt':
        current.write_text(json.dumps(manifest()))
        settings={'driver':'dbt','location':str(cache),'run_results':str(missing_cache_results),'mappings':MAPPINGS}
    else:
        _snapshot(current)
        settings={'driver':'snapshot','location':str(cache)}
    base=replace(base,sources={'business':settings},bootstrap_catalog=True)
    bridge.inspect_scope=lambda workspace:(base,base.workspace,'logical-scope','fingerprint')
    policy=replace(policy,delivery_contract='current_delivery',delivery_location=current)
    config=replace(config,catalog_refresh=CatalogRefreshConfig(interval_seconds=1,policies=(policy,)))
    worker=CatalogMaintenance(config,store,bridge)
    try:
        result=asyncio.run(worker.run_once(policy))
        assert result['ok'],result
        assert result['data']['published'] is True
        assert base.sources=={'business':settings} and base.sources['business']['location']==str(cache)
        assert not cache.exists() and not missing_cache_results.exists()
        source_clock=result['data']['catalog']['source_clocks'][0]
        expected=hashlib.sha256(json.dumps({'sources':base.sources,'protected_sources':{}},sort_keys=True).encode()).hexdigest()
        assert source_clock['configuration_version']==expected
        assert source_clock['source_observed_at'].startswith('2020-' if driver=='snapshot' else '2026-01-01')
        assert source_clock['delivery_origin_verified'] is True and source_clock['freshness']=='fresh'
        assert str(current) not in json.dumps(result)
        # A mirror's immutable private copies must preserve logical provenance
        # and the exact content identity of direct delivery, for both drivers.
        receipt=tmp_path/'receipt.json';checked=datetime.now(timezone.utc)
        receipt.write_text(json.dumps({'schema_version':1,'head_checked_at':checked.isoformat(),
            'expires_at':(checked+timedelta(seconds=900)).isoformat(),
            'artifacts':{current.name:hashlib.sha256(current.read_bytes()).hexdigest()}}))
        policy=replace(policy,delivery_receipt=receipt)
        worker.config=replace(config,catalog_refresh=CatalogRefreshConfig(interval_seconds=1,policies=(policy,)))
        repeated=asyncio.run(worker.run_once(policy))
        assert repeated['ok'] and repeated['data']['published'] is False
        after=repeated['data']['catalog']['source_clocks'][0]
        for key in ('content_version','source_observed_at','published_at'):
            assert after[key]==source_clock[key]
        assert 'harness-catalog-delivery-' not in json.dumps(repeated)
        # The API/client configuration still points at its admitted cached path.
        from harness.app import create_app
        runtime=create_app(base)
        try:
            view=catalog_freshness(runtime.data_service,sources=['business'],policies=(policy,),maintenance_enabled=True)
            assert view['state']=='verified'
            assert CatalogOrchestrator(runtime.data_service,base.sources).status()['initialized']
        finally:runtime.store.close()
        with store.read_db() as db:
            assert db.execute('SELECT count(*) FROM sessions').fetchone()[0]==0
            assert db.execute('SELECT count(*) FROM tasks').fetchone()[0]==0
    finally:
        asyncio.run(worker.close());store.close()


def test_invalid_delivery_paths_and_mismatched_dbt_invocation_preserve_published_catalog(tmp_path):
    config,store,bridge,policy,base=_environment(tmp_path)
    current=tmp_path/'manifest-current.json';current.write_text(json.dumps(manifest()))
    results=tmp_path/'results-current.json';results.write_text(json.dumps(run_results()))
    base=replace(base,sources={'business':{'driver':'dbt','location':str(tmp_path/'old-cache.json'),'mappings':MAPPINGS}})
    bridge.inspect_scope=lambda workspace:(base,base.workspace,'logical-scope','fingerprint')
    policy=replace(policy,delivery_contract='current_delivery',delivery_location=current,delivery_run_results=results)
    config=replace(config,catalog_refresh=CatalogRefreshConfig(interval_seconds=1,policies=(policy,)))
    worker=CatalogMaintenance(config,store,bridge)
    def projection():
        with sqlite3.connect(base.state/'data/catalog.sqlite3') as db:
            return {name:list(db.execute('SELECT * FROM '+name)) for name in
                ('graph_snapshots','resources','graph_nodes','graph_edges','catalog_runtime_state')}
    try:
        assert asyncio.run(worker.run_once(policy))['ok']
        before=projection()
        absent=replace(policy,delivery_location=tmp_path/'not-published.json')
        failed=asyncio.run(worker.run_once(absent))
        assert not failed['ok'] and projection()==before
        mismatched=run_results();mismatched['metadata']['invocation_id']='another-producer-invocation'
        other=tmp_path/'other-results.json';other.write_text(json.dumps(mismatched))
        invalid=replace(policy,delivery_run_results=other)
        failed=asyncio.run(worker.run_once(invalid))
        assert not failed['ok'] and failed['error']['code']=='catalog_discovery_failed'
        assert projection()==before
    finally:
        asyncio.run(worker.close());store.close()


def test_delivery_paths_reject_sql_drivers_and_snapshot_run_results_without_mutating_sources(tmp_path):
    current=tmp_path/'current.json';_snapshot(current)
    from harness.product.config import CatalogRefreshPolicy
    policy=CatalogRefreshPolicy('space','business',delivery_contract='current_delivery',delivery_location=current)
    sql={'business':{'driver':'postgres','location':'NO_REAL_CONNECTION'}}
    with pytest.raises(ValueError,match='Connector factory does not declare delivery configuration'):delivery_sources(sql,policy)
    assert sql=={'business':{'driver':'postgres','location':'NO_REAL_CONNECTION'}}
    snapshot={'business':{'driver':'snapshot','location':'old-cache.json'}}
    with pytest.raises(ValueError,match='This artifact connector does not accept run results'):
        delivery_sources(snapshot,replace(policy,delivery_run_results=tmp_path/'run-results.json'))
    assert snapshot['business']['location']=='old-cache.json'


def test_current_delivery_does_not_open_a_closed_protected_source(tmp_path):
    config,store,bridge,policy,base=_environment(tmp_path)
    current=tmp_path/'current.json';_snapshot(current)
    base=replace(base,sources={'business':{'driver':'snapshot','location':'old-cache.json'},
        'production':base.sources['business']},protected_sources={'business':'production'})
    bridge.inspect_scope=lambda workspace:(base,base.workspace,'logical-scope','fingerprint')
    policy=replace(policy,delivery_contract='current_delivery',delivery_location=current)
    config=replace(config,catalog_refresh=CatalogRefreshConfig(interval_seconds=1,policies=(policy,)))
    worker=CatalogMaintenance(config,store,bridge)
    try:
        failed=asyncio.run(worker.run_once(policy))
        assert not failed['ok']
        with sqlite3.connect(base.state/'data/catalog.sqlite3') as db:
            assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0]==0
    finally:
        asyncio.run(worker.close());store.close()


def test_committed_delivery_receipt_reconciles_even_if_the_current_file_is_temporarily_absent(tmp_path,monkeypatch):
    config,store,bridge,policy,base=_environment(tmp_path)
    current=tmp_path/'current.json';_snapshot(current)
    base=replace(base,sources={'business':{'driver':'snapshot','location':'copied-cache.json'}})
    bridge.inspect_scope=lambda workspace:(base,base.workspace,'logical-scope','fingerprint')
    policy=replace(policy,delivery_contract='current_delivery',delivery_location=current)
    config=replace(config,catalog_refresh=CatalogRefreshConfig(interval_seconds=1,policies=(policy,)))
    worker=CatalogMaintenance(config,store,bridge)
    now=store.clock()
    try:
        def unavailable(*args):raise ConnectionError('Product receipt commit failed')
        monkeypatch.setattr(worker.repository,'finish',unavailable)
        first=asyncio.run(worker.run_once(policy))
        assert first['error']['code']=='catalog_job_outcome_uncertain'
        current.unlink()  # Only the disposable fixture producer file.
        store.clock=lambda:now+22
        recovered=asyncio.run(CatalogMaintenance(config,store,bridge).run_once(policy))
        assert recovered['ok'] and recovered['data']['reconciliation_only'] is True
        with sqlite3.connect(base.state/'data/catalog.sqlite3') as db:
            assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0]==1
    finally:
        asyncio.run(worker.close());store.close()


def test_delivery_on_a_sql_connector_preserves_the_last_published_catalog(tmp_path):
    config,store,bridge,policy,base=_environment(tmp_path)
    current=tmp_path/'current.json';_snapshot(current)
    worker=CatalogMaintenance(config,store,bridge)
    try:
        assert asyncio.run(worker.run_once(policy))['ok']
        with sqlite3.connect(base.state/'data/catalog.sqlite3') as db:
            before=list(db.execute('SELECT * FROM graph_snapshots'))
        invalid=replace(policy,delivery_contract='current_delivery',delivery_location=current)
        worker.config=replace(config,catalog_refresh=CatalogRefreshConfig(interval_seconds=1,policies=(invalid,)))
        failed=asyncio.run(worker.run_once(invalid))
        assert not failed['ok']
        with sqlite3.connect(base.state/'data/catalog.sqlite3') as db:
            assert list(db.execute('SELECT * FROM graph_snapshots'))==before
        assert worker.status('space')['jobs'][0]['source_clock']['freshness']=='unknown'
    finally:
        asyncio.run(worker.close());store.close()
