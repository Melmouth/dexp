"""Fenced catalogue maintenance, owned by the service and independent of chat."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import replace
import json
import multiprocessing
import sqlite3
import tempfile
import time
from uuid import uuid4

from harness.persistence import connect,register_tree
from harness.persistence.security import state_scope
from harness.data.catalog_freshness import clock_freshness,policy_identity
from .store import ProductError,fingerprint


class CatalogMaintenanceRepository:
    def __init__(self,path,settings,*,clock=time.time):
        self.path,self.settings,self.clock=path,settings,clock
        register_tree(path.parent,settings)

    @contextmanager
    def transaction(self,workspace_id='',source=''):
        with state_scope(service=True):
            db=connect(self.path,timeout=10,isolation_level=None)
            try:
                db.row_factory=sqlite3.Row
                if getattr(db,'is_postgres',False):
                    db.begin_product()
                    if workspace_id:db.lock_resources([('catalog_refresh',workspace_id,source)])
                else:db.execute('BEGIN IMMEDIATE')
                yield db
                db.commit()
            except BaseException:
                db.rollback();raise
            finally:db.close()

    def claim(self,policy,owner):
        now=self.clock();identity=policy_identity(policy)
        with self.transaction(policy.workspace_id,policy.connector) as db:
            row=db.execute('SELECT * FROM catalog_refresh_jobs WHERE workspace_id=? AND connector=?',
                           (policy.workspace_id,policy.connector)).fetchone()
            if row is None:
                db.execute('''INSERT INTO catalog_refresh_jobs
                    (workspace_id,connector,policy_hash,created_at,updated_at) VALUES(?,?,?,?,?)''',
                    (policy.workspace_id,policy.connector,identity,now,now))
                row=db.execute('SELECT * FROM catalog_refresh_jobs WHERE workspace_id=? AND connector=?',
                               (policy.workspace_id,policy.connector)).fetchone()
            if row['policy_hash']==identity and (row['status']=='running' and row['lease_expires']>now
                    or row['status']!='running' and row['next_due']>now):
                return None
            generation=row['generation']+1
            db.execute('''UPDATE catalog_refresh_jobs SET policy_hash=?,generation=?,owner=?,lease_expires=?,
                next_due=?,status='running',last_attempt_at=?,error_code=NULL,updated_at=?
                WHERE workspace_id=? AND connector=?''',
                (identity,generation,owner,now+policy.max_duration_seconds+10,
                 now+policy.interval_seconds,now,now,policy.workspace_id,policy.connector))
            return {'workspace_id':policy.workspace_id,'connector':policy.connector,'owner':owner,
                    'generation':generation,'policy_hash':identity,'deadline':now+policy.max_duration_seconds,
                    'previous_generation':row['generation'],
                    'reconcile_required':row['status'] in ('failed','running') and row['policy_hash']==identity}

    def _assert(self,db,job):
        row=db.execute('SELECT * FROM catalog_refresh_jobs WHERE workspace_id=? AND connector=?',
                       (job['workspace_id'],job['connector'])).fetchone()
        if (row is None or row['owner']!=job['owner'] or row['generation']!=job['generation']
                or row['policy_hash']!=job['policy_hash'] or row['status']!='running'
                or row['lease_expires']<=self.clock() or job['deadline']<=self.clock()):
            raise ProductError('catalog_maintenance_fence_lost','La maintenance a perdu son autorisation de publication.',409)
        return row

    @contextmanager
    def publication_guard(self,job):
        # Product lease first, then catalogue publication: a replacement owner
        # cannot acquire the generation while this bounded transaction commits.
        with self.transaction(job['workspace_id'],job['connector']) as db:
            self._assert(db,job)
            yield lambda:self._assert(db,job)

    def finish(self,job,result):
        now=self.clock();ok=result.get('ok') is True
        code=(result.get('error') or {}).get('code')
        with self.transaction(job['workspace_id'],job['connector']) as db:
            cursor=db.execute('''UPDATE catalog_refresh_jobs SET status=?,owner=NULL,lease_expires=0,
                last_success_at=CASE WHEN ?=1 THEN ? ELSE last_success_at END,error_code=?,
                result_json=CASE WHEN ?=1 THEN ? ELSE result_json END,updated_at=?
                WHERE workspace_id=? AND connector=? AND generation=? AND owner=? AND status='running' ''',
                ('idle' if ok else 'failed',int(ok),now,code,int(ok),json.dumps(result,sort_keys=True),now,
                 job['workspace_id'],job['connector'],job['generation'],job['owner']))
            return bool(cursor.rowcount)

    def status(self,workspace_id):
        with self.transaction() as db:
            return [dict(row) for row in db.execute('SELECT * FROM catalog_refresh_jobs WHERE workspace_id=? ORDER BY connector',
                                                   (workspace_id,))]


def _run_refresh(policy,job,base,public_root,product_path,product_settings,collector_factory,channel):
    """Spawned trusted source worker: it owns no model account or conversation."""
    runtime=None
    try:
        from harness.app import create_app
        from harness.core import Registry,Runtime
        from harness.core.authorization import AuthorizationPolicy
        from harness.data.orchestration import CatalogOrchestrator
        from harness.data.file_delivery import delivery_sources
        registry=collector_factory()
        runtime=create_app(replace(base,grants=('data.write',),bootstrap_catalog=False,
            sources=delivery_sources(base.sources,policy,connector_registry=registry)),
            public_workspace=public_root,connector_registry=registry)
        orchestrator=CatalogOrchestrator(runtime.data_service,base.sources)
        repository=CatalogMaintenanceRepository(product_path,product_settings)
        original=runtime.registry.get('catalog.refresh')
        registry=Registry()
        registry.register(replace(original,handler=lambda args,context:orchestrator.refresh(context,
            sources=(policy.connector,),policy=policy,publication_guard=lambda:repository.publication_guard(job),
            maintenance_receipt=job,delivery_directory=job.get('delivery_directory'))))
        runner=Runtime(registry,runtime.store,grants=('data.write',),cache_namespace=runtime.cache_namespace,
            authorization=AuthorizationPolicy(mode='required',technical_capabilities=('catalog.refresh',)))
        run=runner.create_run('Service catalogue maintenance',timeout=policy.max_duration_seconds)
        try:
            result=runner.call('catalog.refresh',{},run_id=run,
                idempotency_key='catalog-maintenance:'+fingerprint([job['workspace_id'],job['connector'],job['generation']]))
            channel.send({'ok':result.ok,'data':result.data,
                'error':None if result.ok else {'code':result.error.code}})
        finally:runner.complete(run)
    except Exception:
        # Exception text may contain a source connection string. Public state
        # records a bounded error category, never source credentials.
        channel.send({'ok':False,'error':{'code':'catalog_maintenance_failed'}})
    finally:
        channel.close()
        if runtime is not None:runtime.store.close()


class CatalogMaintenance:
    def __init__(self,config,store,bridge,*,process_factory=None):
        self.config,self.store,self.bridge=config,store,bridge
        self.collector_factory=None
        if self.enabled:
            registry=getattr(bridge,'connector_registry',None)
            factory=getattr(registry,'collector_factory',None)
            if factory is None:
                raise ValueError('Scheduled catalog maintenance requires an explicit trusted collector registry factory')
            # Verify a function reference before creating a job or source worker.
            # This is trusted code identity, never a module selected by config.
            import sys
            from types import FunctionType
            if (not isinstance(factory,FunctionType) or factory.__qualname__!=factory.__name__
                    or factory.__closure__ or getattr(sys.modules.get(factory.__module__),factory.__name__,None) is not factory):
                raise ValueError('Collector registry factory must be an importable top-level trusted function')
            from harness.connectors import ConnectorRegistry
            reconstructed=factory()
            if not isinstance(reconstructed,ConnectorRegistry) or reconstructed.kinds()!=registry.kinds():
                raise ValueError('Collector registry factory must reconstruct the configured connector kinds')
            self.collector_factory=factory
        self.repository=CatalogMaintenanceRepository(store.path,store.persistence,clock=store.clock)
        self.owner='catalog-worker:'+uuid4().hex
        self.process_factory=process_factory or multiprocessing.get_context('spawn')
        self.active=set()
        self.closed=False
        self.last_error=None
        self.semaphore=asyncio.Semaphore(2)

    @property
    def enabled(self):
        return self.config.execution_role in ('combined','worker') and self.config.catalog_refresh.interval_seconds>0

    async def run_once(self,policy):
        if not self.enabled or self.closed:return None
        async with self.semaphore:
            job=await asyncio.to_thread(self.repository.claim,policy,self.owner)
            if job is None:return None
            monotonic_deadline=time.monotonic()+policy.max_duration_seconds
            process=None;receiver=None;sender=None;started=False;scratch=None
            try:
                workspace=self.config.workspace(policy.workspace_id)
                if workspace is None:raise ValueError('Unknown maintenance workspace')
                base,public_root,_scope,_current=self.bridge.inspect_scope(workspace)
                if policy.connector not in base.sources:raise ValueError('Unknown maintenance source')
                settings=self.config.persistence
                if settings is not None:base=replace(base,persistence=settings.scoped(self.config.tenant_id+'/'+workspace.id))
                scratch=tempfile.TemporaryDirectory(prefix='harness-catalog-worker-')
                job=dict(job,delivery_directory=scratch.name)
                receiver,sender=self.process_factory.Pipe(duplex=False)
                process=self.process_factory.Process(target=_run_refresh,
                    args=(policy,job,base,public_root,self.store.path,self.store.persistence,self.collector_factory,sender),daemon=True)
                self.active.add(process);process.start();started=True;sender.close()
                while not receiver.poll():
                    if self.closed:raise asyncio.CancelledError()
                    if self.store.clock()>=job['deadline'] or time.monotonic()>=monotonic_deadline:
                        result={'ok':False,'error':{'code':'catalog_maintenance_timeout'}}
                        break
                    if not process.is_alive():
                        result={'ok':False,'error':{'code':'catalog_maintenance_worker_lost'}}
                        break
                    await asyncio.sleep(.05)
                else:
                    remaining=min(monotonic_deadline-time.monotonic(),job['deadline']-self.store.clock())
                    if remaining<=0:raise TimeoutError()
                    result=await asyncio.wait_for(asyncio.to_thread(receiver.recv),timeout=remaining)
            except TimeoutError:
                result={'ok':False,'error':{'code':'catalog_maintenance_timeout'}}
            except asyncio.CancelledError:
                result={'ok':False,'error':{'code':'catalog_maintenance_interrupted'}}
                await asyncio.to_thread(self.repository.finish,job,result)
                raise
            except Exception:
                result={'ok':False,'error':{'code':'catalog_maintenance_failed'}}
            finally:
                if sender is not None:sender.close()
                if process is not None:
                    if started:
                        await asyncio.to_thread(process.join,.2)
                        if process.is_alive():process.terminate();await asyncio.to_thread(process.join,1)
                        if process.is_alive():process.kill();await asyncio.to_thread(process.join,1)
                    self.active.discard(process)
                if receiver is not None:receiver.close()
                if scratch is not None:await asyncio.to_thread(scratch.cleanup)
            try:await asyncio.to_thread(self.repository.finish,job,result)
            except Exception:
                result={'ok':False,'error':{'code':'catalog_job_outcome_uncertain'},'data':{'reconciliation_required':True}}
            return result

    async def run(self,stopping):
        if not self.enabled:return
        while not stopping.is_set() and not self.closed:
            results=await asyncio.gather(*(self.run_once(policy) for policy in self.config.catalog_refresh.policies),return_exceptions=True)
            self.last_error='catalog_maintenance_state_unavailable' if any(isinstance(result,Exception) for result in results) else None
            try:await asyncio.wait_for(stopping.wait(),timeout=self.config.catalog_refresh.interval_seconds)
            except TimeoutError:pass

    async def close(self):
        self.closed=True
        for process in tuple(self.active):
            if process.is_alive():process.terminate()

    def status(self,workspace_id,*,sources=None):
        rows=self.repository.status(workspace_id)
        visible=[]
        for row in rows:
            previous=json.loads(row['result_json'])
            source_clock=next((item for item in (previous.get('data') or {}).get('catalog',{}).get('source_clocks',[])
                               if item.get('source')==row['connector']),None)
            scope=set((source_clock or {}).get('scope_sources') or (row['connector'],))
            if sources is not None and not scope<=set(sources):continue
            entry={key:row[key] for key in ('connector','status','last_attempt_at','last_success_at','next_due','error_code')}
            entry['reconciliation_required']=row['status']=='failed' and row['error_code'] in (
                'catalog_publication_outcome_uncertain','catalog_maintenance_timeout','catalog_maintenance_worker_lost',
                'catalog_maintenance_interrupted','catalog_job_outcome_uncertain') or (
                row['status']=='running' and row['lease_expires']<=self.store.clock())
            entry['last_confirmed_at']=row['last_success_at']
            if source_clock:
                freshness,_=clock_freshness(source_clock,self.store.clock())
                policy=next((policy for policy in self.config.catalog_refresh.policies
                    if policy.workspace_id==workspace_id and policy.connector==row['connector']),None)
                if (not self.config.catalog_refresh.interval_seconds or policy is None
                        or source_clock.get('maintenance_receipt',{}).get('policy_hash')!=policy_identity(policy)):
                    freshness='unknown'
                source_clock=dict(source_clock,freshness=freshness)
                entry['source_clock']=source_clock
            visible.append(entry)
        return {'enabled':bool(self.config.catalog_refresh.interval_seconds),'executes_here':self.enabled,
                'worker_error_code':self.last_error,'scheduler_interval_seconds':self.config.catalog_refresh.interval_seconds,
                'jobs':visible,'scope':'Service metadata refresh; no conversation or model execution.'}
