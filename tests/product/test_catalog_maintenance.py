"""Service maintenance uses durable leases and isolated, bounded source workers."""
import asyncio
from dataclasses import replace
import multiprocessing
import os
import struct
import sqlite3
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from harness.config import Config
from harness.connectors import MetadataSnapshotConnector,default_registry
from harness.connectors.contracts import file_delivery_settings,resolve_local_settings
from harness.persistence import migration_context,PersistenceSettings,connect
from harness.persistence.security import state_scope
from harness.product.catalog_maintenance import CatalogMaintenance,CatalogMaintenanceRepository
from harness.product.config import ProductConfig,Workspace,CatalogRefreshConfig,CatalogRefreshPolicy
from harness.product.store import ProductError,ProductStore

from test_knowledge_authority import system  # noqa: F401


def _custom_collector(name,settings,workspace):
    path=Path(settings['location'])
    return MetadataSnapshotConnector(name,path if path.is_absolute() else workspace/path)


def _custom_registry():
    """Importable trusted code, reconstructed in the actual spawn worker."""
    registry=default_registry()
    registry.register('custom_export',_custom_collector,delivery_settings=file_delivery_settings,
        resolve_settings=lambda settings,root:resolve_local_settings(settings,root,('location',)))
    registry.set_collector_factory(_custom_registry)
    return registry


def test_maintenance_is_explicit_typed_and_off_by_default(tmp_path):
    config=ProductConfig(state=tmp_path)
    assert config.catalog_refresh==CatalogRefreshConfig()
    assert ProductConfig(state=tmp_path,catalog_refresh=0).catalog_refresh.interval_seconds==0
    for value in (True,False,-1,300,{'interval_seconds':True},{'interval_seconds':1,'policies':[]}):
        with pytest.raises((ValueError,TypeError)):ProductConfig(state=tmp_path,catalog_refresh=value)
    policy=CatalogRefreshPolicy('space','business')
    assert (policy.interval_seconds,policy.max_age_seconds,policy.max_duration_seconds)==(300,900,60)
    with pytest.raises(ValueError):CatalogRefreshPolicy('space','business',max_duration_seconds=301)
    with pytest.raises(ValueError):CatalogRefreshPolicy('space','business',max_age_seconds=299)
    with pytest.raises(ValueError):ProductConfig(state=tmp_path,catalog_refresh={'interval_seconds':1,'policies':[policy]})
    with pytest.raises(ValueError,match='polling margin'):
        CatalogRefreshConfig(interval_seconds=300,policies=(replace(policy,max_duration_seconds=301-1,max_age_seconds=899),))
    CatalogRefreshConfig(interval_seconds=300,policies=(replace(policy,max_duration_seconds=300),))
    for path in ('relative.json','https://example.invalid/current.json','/tmp/invalid\npath'):
        with pytest.raises(ValueError,match='absolute local'):
            replace(policy,delivery_contract='current_delivery',delivery_location=path)
    with pytest.raises(ValueError,match='explicit authoritative'):
        replace(policy,delivery_contract='current_delivery')
    with pytest.raises(ValueError,match='Delivery paths'):
        replace(policy,delivery_run_results=tmp_path/'run_results.json')
    with pytest.raises(ValueError,match='distinct file basenames'):
        replace(policy,delivery_contract='current_delivery',delivery_location=tmp_path/'current.json',
            delivery_run_results=tmp_path/'another-folder/current.json')


def test_durable_claim_fencing_expiry_and_result_reconciliation(system):
    _,store,_,_=system
    clock=[store.clock()]
    repository=CatalogMaintenanceRepository(store.path,store.persistence,clock=lambda:clock[0])
    policy=CatalogRefreshPolicy('space','business',max_duration_seconds=1)
    first=repository.claim(policy,'first-owner')
    assert repository.claim(policy,'another-owner') is None
    clock[0]+=12
    replacement=repository.claim(policy,'another-owner')
    assert replacement['generation']==first['generation']+1
    with pytest.raises(ProductError,match='publication'):
        with repository.publication_guard(first):pytest.fail('Stale worker cannot enter publication')
    assert not repository.finish(first,{'ok':True,'data':{'old':True}})
    assert repository.finish(replacement,{'ok':False,'error':{'code':'catalog_maintenance_timeout'}})
    state=repository.status('space')[0]
    assert state['status']=='failed' and state['last_success_at'] is None
    assert state['error_code']=='catalog_maintenance_timeout'
    assert repository.claim(policy,'same-interval') is None


def test_service_claims_do_not_create_conversations_or_model_tasks(system):
    _,store,_,_=system
    with store.read_db() as db:
        before={table:db.execute('SELECT count(*) FROM '+table).fetchone()[0] for table in ('sessions','tasks','bindings','events')}
    repository=CatalogMaintenanceRepository(store.path,store.persistence)
    job=repository.claim(CatalogRefreshPolicy('space','business'),'service-owner')
    with repository.publication_guard(job) as check:check()
    assert repository.finish(job,{'ok':True,'data':{'published':True}})
    with store.read_db() as db:
        assert {table:db.execute('SELECT count(*) FROM '+table).fetchone()[0] for table in before}==before


def _environment(tmp_path,*,max_duration=10,persistence=None):
    workspace_root=tmp_path/'workspace';workspace_root.mkdir()
    source=workspace_root/'source.sqlite3'
    with sqlite3.connect(source) as db:db.execute('CREATE TABLE invoices(id INTEGER PRIMARY KEY)')
    base=Config(workspace_root,workspace_root/'.harness',sources={
        'business':{'driver':'sqlite','location':str(source)}})
    policy=CatalogRefreshPolicy('space','business',interval_seconds=1,max_age_seconds=900,max_duration_seconds=max_duration)
    config=ProductConfig(state=tmp_path/'product',workspaces=(Workspace('space'),),
        catalog_refresh=CatalogRefreshConfig(interval_seconds=1,policies=(policy,)),persistence=persistence,
        auth_state_key_env='HARNESS_TEST_UNUSED_KEY' if persistence else None)
    with migration_context():store=ProductStore(config.state,persistence=persistence.scoped(config.tenant_id) if persistence else None)
    if persistence:
        from harness.persistence.migrations import migrate_workspace
        migrate_workspace(replace(base,persistence=persistence.scoped(config.tenant_id+'/space')))
    bridge=SimpleNamespace(inspect_scope=lambda workspace:(base,workspace_root,'scope','fingerprint'),
                           connector_registry=default_registry())
    return config,store,bridge,policy,base


def test_custom_registry_spawns_from_trusted_code_and_keeps_artifact_clocks_honest(tmp_path):
    from harness.app import create_app
    from harness.data.catalog_freshness import catalog_freshness
    from harness.graph import GraphSnapshot,Node,Provenance
    config,store,bridge,policy,base=_environment(tmp_path)
    export=tmp_path/'current.json'
    export.write_text(GraphSnapshot('business','historical-v1','2020-01-01T00:00:00Z',(
        Node('data://business/main/records','dataset','records','main',
             provenance=Provenance('fixture:custom-export','declared')),),()).canonical_json())
    base=replace(base,sources={'business':{'driver':'custom_export','location':str(export)}})
    policy=replace(policy,delivery_contract='current_delivery',delivery_location=export)
    config=replace(config,catalog_refresh=CatalogRefreshConfig(interval_seconds=1,policies=(policy,)))
    registry=_custom_registry()
    bridge=SimpleNamespace(inspect_scope=lambda workspace:(base,base.workspace,'scope','fingerprint'),
                           connector_registry=registry)
    worker=CatalogMaintenance(config,store,bridge)
    try:
        report=asyncio.run(worker.run_once(policy))
        assert report['ok'] and report['data']['published'],report
        clock=worker.status('space',sources={'business'})['jobs'][0]['source_clock']
        assert clock['delivery_contract']=='current_delivery'
        assert clock['source_observed_at'].startswith('2020-01-01')
        assert clock['authoritative_checked_at'] and clock['freshness']=='fresh'
        runtime=create_app(base,connector_registry=registry)
        try:
            assert runtime.data_service.search('records')['matches']
            fresh=catalog_freshness(runtime.data_service,sources=['business'],policies=(policy,),maintenance_enabled=True)
            assert fresh['state']=='verified'
        finally:runtime.store.close()
        with store.read_db() as db:
            assert db.execute('SELECT count(*) FROM sessions').fetchone()[0]==0
            assert db.execute('SELECT count(*) FROM tasks').fetchone()[0]==0
    finally:
        asyncio.run(worker.close());store.close()


def test_new_extension_without_explicit_collector_recipe_fails_before_job_creation(tmp_path):
    config,store,bridge,_,_=_environment(tmp_path)
    registry=default_registry()
    assert registry.collector_factory is default_registry
    registry.register('custom_export',_custom_collector)
    bridge.connector_registry=registry
    try:
        with pytest.raises(ValueError,match='explicit trusted collector'):
            CatalogMaintenance(config,store,bridge)
        registry.set_collector_factory(default_registry)
        with pytest.raises(ValueError,match='reconstruct the configured'):
            CatalogMaintenance(config,store,bridge)
        with store.read_db() as db:
            assert db.execute('SELECT count(*) FROM catalog_refresh_jobs').fetchone()[0]==0
    finally:store.close()


@pytest.mark.parametrize('state_backend',['sqlite','postgres'])
def test_spawned_worker_refreshes_only_configured_metadata_without_model_or_session(tmp_path,state_backend):
    persistence=None
    if state_backend=='postgres':
        if not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'):pytest.skip('Explicit disposable state PostgreSQL required')
        persistence=PersistenceSettings(mode='postgres',dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
            migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
            application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'],namespace='catalog-maintenance-'+uuid4().hex)
    config,store,bridge,policy,base=_environment(tmp_path,persistence=persistence)
    worker=CatalogMaintenance(config,store,bridge)
    try:
        result=asyncio.run(worker.run_once(policy))
        assert result['ok'],result
        assert result['data']['published'] is True
        state=worker.status('space',sources={'business'})
        assert state['jobs'][0]['status']=='idle'
        assert state['jobs'][0]['source_clock']['delivery_contract']=='live_observation'
        assert worker.status('space',sources=set())['jobs']==[]
        from harness.app import create_app
        from harness.data.catalog_freshness import catalog_freshness
        settings=replace(base,persistence=persistence.scoped(config.tenant_id+'/space')) if persistence else base
        runtime=create_app(settings)
        try:
            freshness=catalog_freshness(runtime.data_service,sources=['business'],policies=(policy,),maintenance_enabled=True)
            assert freshness['state']=='verified'
        finally:runtime.store.close()
        with store.read_db() as db:
            assert db.execute('SELECT count(*) FROM tasks').fetchone()[0]==0
            assert db.execute('SELECT count(*) FROM sessions').fetchone()[0]==0
        with state_scope(service=True),connect(base.state/'data/catalog.sqlite3') as db:
            assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0]==1
            assert db.execute("SELECT count(*) FROM resources WHERE kind='dataset'").fetchone()[0]==1
    finally:
        asyncio.run(worker.close());store.close()
        if persistence:
            import psycopg2
            from psycopg2 import sql
            scopes=[(persistence.scoped(config.tenant_id),'product.sqlite3')]
            scopes.extend((persistence.scoped(config.tenant_id+'/space'),name) for name in ('runtime.db','data/catalog.sqlite3'))
            with psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN']) as db,db.cursor() as cursor:
                for settings,name in scopes:
                    cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(settings.database(name).schema)))


def test_lost_product_receipt_reconciles_committed_catalog_before_touching_source_again(tmp_path,monkeypatch):
    config,store,bridge,policy,base=_environment(tmp_path,max_duration=1)
    # Allow process startup headroom while the takeover still uses a short lease.
    policy=replace(policy,max_duration_seconds=10)
    config=replace(config,catalog_refresh=CatalogRefreshConfig(interval_seconds=1,policies=(policy,)))
    worker=CatalogMaintenance(config,store,bridge)
    now=store.clock()
    try:
        def unavailable(*args):raise ConnectionError('Product receipt commit failed')
        monkeypatch.setattr(worker.repository,'finish',unavailable)
        first=asyncio.run(worker.run_once(policy))
        assert first['error']['code']=='catalog_job_outcome_uncertain'
        with sqlite3.connect((base.state/'data/catalog.sqlite3').as_uri()+'?mode=ro',uri=True) as db:
            before=db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0]
        # Only this disposable fixture file is removed. A second source discovery
        # would fail, so success proves recovery used the committed state receipt.
        (base.workspace/'source.sqlite3').unlink()
        store.clock=lambda:now+22
        replacement=CatalogMaintenance(config,store,bridge)
        recovered=asyncio.run(replacement.run_once(policy))
        assert recovered['ok'] and recovered['data']['reconciliation_only'] is True
        assert replacement.status('space')['jobs'][0]['status']=='idle'
        with sqlite3.connect((base.state/'data/catalog.sqlite3').as_uri()+'?mode=ro',uri=True) as db:
            assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0]==before==1
    finally:
        asyncio.run(worker.close());store.close()


def _blocked_job(*arguments):
    time.sleep(60)


class _BlockingProcessFactory:
    def __init__(self):self.context=multiprocessing.get_context('spawn')
    def Pipe(self,**kwargs):return self.context.Pipe(**kwargs)
    def Process(self,**kwargs):return self.context.Process(target=_blocked_job,args=kwargs['args'],daemon=True)


def _partial_ipc_job(*arguments):
    channel=arguments[-1]
    os.write(channel.fileno(),struct.pack('!i',1000000))
    time.sleep(60)


class _PartialProcessFactory(_BlockingProcessFactory):
    def Process(self,**kwargs):return self.context.Process(target=_partial_ipc_job,args=kwargs['args'],daemon=True)


def test_hard_deadline_stops_a_stuck_worker_without_publication(tmp_path,monkeypatch):
    config,store,bridge,policy,base=_environment(tmp_path,max_duration=1)
    temporary=tempfile.TemporaryDirectory;directories=[]
    def scratch(*args,**kwargs):
        folder=temporary(*args,**kwargs)
        if kwargs.get('prefix')=='harness-catalog-worker-':
            directories.append(Path(folder.name))
            (Path(folder.name)/'private-artifact-fixture').write_text('Transient metadata')
        return folder
    monkeypatch.setattr(tempfile,'TemporaryDirectory',scratch)
    worker=CatalogMaintenance(config,store,bridge,process_factory=_BlockingProcessFactory())
    started=time.monotonic()
    try:
        result=asyncio.run(worker.run_once(policy))
        assert result['error']['code']=='catalog_maintenance_timeout'
        assert time.monotonic()-started<5
        assert worker.active==set()
        assert directories and not any(path.exists() for path in directories)
        assert worker.status('space')['jobs'][0]['status']=='failed'
        assert not (base.state/'data/catalog.sqlite3').exists()
    finally:
        asyncio.run(worker.close());store.close()


def test_partial_ipc_frame_cannot_block_the_event_loop_past_deadline(tmp_path):
    config,store,bridge,policy,_=_environment(tmp_path,max_duration=1)
    worker=CatalogMaintenance(config,store,bridge,process_factory=_PartialProcessFactory())
    async def run():
        task=asyncio.create_task(worker.run_once(policy))
        ticks=0
        while not task.done():
            await asyncio.sleep(.05);ticks+=1
        return await task,ticks
    started=time.monotonic()
    try:
        result,ticks=asyncio.run(run())
        assert result['error']['code']=='catalog_maintenance_timeout'
        assert ticks>=5 and time.monotonic()-started<5
        assert worker.active==set()
    finally:
        asyncio.run(worker.close());store.close()


def test_disabled_and_api_only_roles_never_spawn_source_workers(tmp_path):
    config,store,bridge,policy,_=_environment(tmp_path)
    try:
        for disabled in (replace(config,catalog_refresh=0),SimpleNamespace(
                execution_role='api',catalog_refresh=config.catalog_refresh)):
            worker=CatalogMaintenance(disabled,store,bridge,process_factory=SimpleNamespace())
            assert not worker.enabled
            assert asyncio.run(worker.run_once(policy)) is None
            assert worker.repository.status('space')==[]
    finally:store.close()
