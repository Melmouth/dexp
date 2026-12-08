"""Explicit, source-offline state migrations and verified relational imports."""
from contextlib import closing
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from . import PersistenceSettings, connect, connect_local_state, migration_context


def migrate_workspace(config,*,connector_registry=None):
    """Install every retained state schema without discovery or a model call."""
    from harness.app import create_app
    from harness.data import catalog_index as column_index
    from harness.analysis import settings as quality_registry
    from harness.telemetry import cost_registry, evidence_ledger
    from harness.knowledge import join_store as knowledge_manager, annotation_store
    from harness.persistence import etl_snapshot_schema as etl_snapshot
    if config.persistence.mode not in ('postgres','sqlite'):
        raise ValueError('An explicit relational workspace is required')
    with migration_context():
        runtime=create_app(config,connector_registry=connector_registry)
        runtime.store.close()
        # Hook receipts are client-local even when the workspace authority is
        # remote. Their historical schema has its own explicit adoption step.
        hooks = config.state/'clients/hooks.sqlite3'
        if hooks.exists():
            with closing(connect_local_state(hooks, logical_name='clients/hooks.sqlite3')):
                pass
        if config.compatibility:
            (config.state/'legacy').mkdir(parents=True,exist_ok=True,mode=0o700)
            catalog=str(config.state/'data/catalog.sqlite3')
            # Retained constructors can seed a historical domain pack from an
            # inherited shell variable. A product migration installs schemas
            # only and never adopts that implicit business context.
            import threading
            knowledge=knowledge_manager.JoinCatalog.__new__(knowledge_manager.JoinCatalog)
            knowledge.db_path=catalog;knowledge._local=threading.local()
            knowledge._migrate_schema();knowledge._connect().close()
            annotation_store.AnnotationStore(catalog)
            column_index.ColumnIndex(catalog)
            for path,sql in ((catalog,quality_registry._SCHEMA_SQL),
                             (config.state/'legacy/costs.sqlite3',cost_registry._SCHEMA_SQL)):
                with closing(connect(path)) as db,db:db.executescript(sql)
            ledger=evidence_ledger._connect(str(config.state/'legacy/evidence.sqlite3'))
            ledger.close()
            # The retained ledger caches connections for its process lifetime.
            evidence_ledger._local.conn=None
            with closing(connect(config.state/'legacy/etl.sqlite3')) as db:
                etl_snapshot._init_schema(db)
    return {'status':'migrated','mode':config.persistence.mode,'namespace':config.persistence.namespace,
            'sources_contacted':False,'models_contacted':False}


def migrate_local(source, logical_name):
    """Explicit adoption for a known local authority outside a registered root."""
    path=Path(source)
    if not path.is_file() or path.is_symlink():
        raise ValueError('Local migration requires an existing regular state file')
    from .revisions import baseline_for
    if baseline_for(logical_name)[1] is None:
        raise ValueError('Unknown local state authority')
    with migration_context(), closing(connect_local_state(path, logical_name=logical_name)):
        pass
    return {'status':'migrated','mode':'sqlite','logical_name':logical_name,
            'sources_contacted':False,'models_contacted':False}


def _workspace_authority_is_pristine(base, settings):
    """Prove absence before migration; never adopt existing unsealed schemas."""
    if settings is None or settings.mode == 'sqlite':
        return not base.state.exists() or not any(
            path.is_file() or path.is_symlink() for path in base.state.rglob('*'))
    import os
    import psycopg2
    reference = settings.migration_dsn_env or settings.dsn_env
    dsn = os.environ.get(reference or '')
    if not dsn:
        raise ValueError('PostgreSQL state connection reference is unavailable')
    logical_names = ('runtime.db', 'data/catalog.sqlite3', 'legacy/costs.sqlite3',
                     'legacy/etl.sqlite3', 'legacy/evidence.sqlite3')
    schemas = [settings.database(name).schema for name in logical_names]
    # A raw state connection is intentional: connect(runtime.db) would create
    # that authority under migration_context before its absence was proven.
    try:
        with closing(psycopg2.connect(dsn)) as db, db.cursor() as cursor:
            cursor.execute('SELECT 1 FROM pg_namespace WHERE nspname=ANY(%s) LIMIT 1', (schemas,))
            return cursor.fetchone() is None
    except psycopg2.Error:
        raise ConnectionError('PostgreSQL state authority inspection is unavailable') from None


def migrate_product(config,*,connector_registry=None):
    from harness.config import Config
    from harness.product.store import ProductStore
    from harness.product.presentation_history import PresentationHistory
    from harness.product.runtime_bridge import RuntimeBridge
    from harness.product.store import ProductError
    settings=config.persistence
    workspaces=[]
    admissions=[]
    with migration_context():
        store=ProductStore(config.state,persistence=settings.scoped(config.tenant_id) if settings else None)
        try:
            PresentationHistory(store)
            from harness.product.admin_service import resolve_persisted_workspace
            declared={workspace.id:workspace for workspace in config.workspaces}
            with store.read_db() as db:
                for row in db.execute('SELECT * FROM authz_workspaces ORDER BY id'):
                    workspace=resolve_persisted_workspace(config,dict(row,status='active'),connector_registry=connector_registry)
                    if workspace is None:raise ValueError('A persisted workspace lacks its operator materialization')
                    declared[workspace.id]=workspace
            bridge=RuntimeBridge(config,store,connector_registry=connector_registry)
            for workspace in declared.values():
                base=Config.load(workspace.config_path,connector_registry=connector_registry) if workspace.config_path else Config(config.state,config.state/'workspaces'/workspace.id)
                scoped=settings.scoped(config.tenant_id+'/'+workspace.id) if settings else None
                state_key='postgres:'+scoped.namespace if scoped and scoped.mode=='postgres' else base.state
                known=store.runtime_scope(state_key)
                admission={'workspace_id':workspace.id,'status':'schema_only'}
                if workspace.config_path is not None or known is not None:
                    try:
                        _,_,scope,_=bridge.inspect_scope(workspace)
                    except ProductError as error:
                        # Existing ownership must never be bypassed by schema
                        # migration, even when the new policy is inadmissible.
                        if known is not None:
                            raise
                        admission.update(status='not_admitted',reason=error.code)
                    else:
                        pristine=False if known is not None else _workspace_authority_is_pristine(base,scoped)
                        if known is not None or pristine:
                            store.claim_runtime_scope(workspace.id,state_key,scope,state_is_empty=pristine)
                            bridge.state_owners[base.state]=workspace.id
                            admission['status']='admitted'
                        else:
                            admission.update(status='not_admitted',reason='workspace_state_scope_unverified')
                admissions.append(admission)
                workspaces.append(migrate_workspace(replace(base,persistence=scoped),connector_registry=connector_registry))
        finally:store.close()
    return {'status':'migrated','schema_version':1,'workspaces':len(workspaces),
            'admissions':admissions,'runtime_admission_complete':all(item['status']=='admitted' for item in admissions),
            'sources_contacted':False,'models_contacted':False}


def _digest(rows):
    def value(item):
        if isinstance(item,(bytes,memoryview)):return {'binary':bytes(item).hex()}
        if isinstance(item,float):return {'float':item.hex()}
        return item
    rendered=[json.dumps([value(item) for item in row],ensure_ascii=False,separators=(',',':')) for row in rows]
    return hashlib.sha256('\n'.join(sorted(rendered)).encode()).hexdigest()


def _source_identity(source):
    files=[]
    for suffix in ('','-wal'):
        path=Path(str(source)+suffix)
        if not path.exists():continue
        digest=hashlib.sha256()
        with path.open('rb') as stream:
            while chunk:=stream.read(1024*1024):digest.update(chunk)
        files.append({'file':'main' if not suffix else 'wal','sha256':digest.hexdigest(),'bytes':path.stat().st_size})
    return hashlib.sha256(json.dumps(files,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def import_sqlite(source,target,*,actor_mapping=None,dry_run=False,object_backend=None):
    """Copy typed rows to a separately migrated, empty authority and compare.

    Imports are one PostgreSQL transaction. Source files are opened read-only;
    identities, evidence hashes, revisions and timestamps are preserved. FTS
    projections are derived and rebuilt by normal relational triggers.
    """
    from psycopg2 import sql
    source=Path(source).resolve()
    if not source.is_file() or target.settings.mode!='postgres':raise ValueError('Explicit source and target required')
    plan=plan_sqlite_import(source,target,actor_mapping=actor_mapping)
    if dry_run:return plan
    if plan['unmapped_actors']:raise ValueError('Explicit actor mapping is required before importing private historical state')
    actor_mapping=actor_mapping or {}
    if not isinstance(actor_mapping,dict) or len(set(actor_mapping.values()))!=len(actor_mapping):
        raise ValueError('Actor mapping must be explicit and injective; merged private identities require a separate reviewed migration')
    receipt=[]
    import_id=uuid4().hex
    quarantined={'local_auth_tokens','private_auth_state','provider_logins','native_account_leases','native_session_state','native_login_dispatch','task_dispatch','runtime_scopes','provider_accounts'}
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as old,migration_context(),closing(connect(target)) as new:
        # Exact SQLite engine metadata, never broad name heuristics: a client
        # table called customer_data is authoritative, not an FTS shadow.
        from .revisions import INFRASTRUCTURE
        tables=[row[1] for row in old.execute('PRAGMA table_list')
                if row[0]=='main' and row[2]=='table' and not row[1].startswith('sqlite_')
                and row[1] not in INFRASTRUCTURE]
        # Foreign keys are dependency sorted; preserved triggers must not
        # manufacture additional imported historical rows.
        pending=set(tables);ordered=[]
        while pending:
            ready=sorted(table for table in pending if not ({row[2] for row in old.execute('PRAGMA foreign_key_list("'+table+'")')} & pending - {table}))
            if not ready:raise ValueError('Cyclic state schema requires an explicit import migration')
            ordered.extend(ready);pending.difference_update(ready)
        with new:
            new.execute('BEGIN IMMEDIATE')
            old.execute('BEGIN')
            reference_tables={'meta','graph_meta','relation_meta','registry_meta','abbreviations',
                              'model_pricing','model_alias','model_rse','carbon_intensity','_meta'}
            from .revisions import INFRASTRUCTURE
            infrastructure=set(INFRASTRUCTURE)
            with new._raw.cursor() as cursor:
                cursor.execute("SELECT relname FROM pg_class WHERE relnamespace=current_schema()::regnamespace AND relkind='r'")
                existing_tables=[row[0] for row in cursor.fetchall()]
            pristine=True
            for table in existing_tables:
                if table in reference_tables|infrastructure:continue
                if new.execute('SELECT 1 FROM "'+table+'" LIMIT 1').fetchone():pristine=False;break
            for table in ordered:
                columns=[row[1] for row in old.execute('PRAGMA table_xinfo("'+table+'")') if len(row)<7 or row[6]==0]
                available={column[0] for column in new._columns(table)}
                if not set(columns)<=available:raise ValueError('Target schema is missing an imported column')
                quoted=','.join('"'+name+'"' for name in columns)
                before=new.execute('SELECT count(*) FROM "'+table+'"').fetchone()[0]
                original=old.execute('SELECT '+quoted+' FROM "'+table+'"').fetchall()
                rows=original
                if table=='private_artifacts' and rows:
                    if object_backend is None:raise ValueError('Private artifact bytes must be verified through an explicit object backend before import')
                    for row in rows:
                        item=dict(zip(columns,row))
                        value=object_backend.get(item['object_key'],item['bytes'])
                        if len(value)!=item['bytes'] or hashlib.sha256(value).hexdigest()!=item['sha256']:
                            raise ValueError('Imported artifact bytes do not match their immutable metadata')
                if table in quarantined:
                    if table not in {'private_auth_state','local_auth_tokens'}:
                        for ordinal,row in enumerate(rows):
                            new.execute('INSERT INTO state_import_quarantine VALUES(?,?,?,?,?)',
                                (import_id,table,ordinal,'Requires explicit readmission; never resumed by import',json.dumps(dict(zip(columns,row)),sort_keys=True)))
                    receipt.append({'table':table,'rows':len(rows),'sha256':_digest(rows),'quarantined':True})
                    continue
                transformed=[]
                for row in rows:
                    item=dict(zip(columns,row))
                    actor_columns=() if table in {'collab_audit_events','provider_registry_audit'} else ('user_id','actor_user_id','owner_user_id')
                    for column in actor_columns:
                        if column in item and item[column] in actor_mapping:item[column]=actor_mapping[item[column]]
                    if table=='tasks' and item.get('status') in ('queued','running','waiting','finalizing'):
                        item.update(status='interrupted',error_code='import_requires_reconciliation',updated_at=time.time())
                    if table=='decisions' and item.get('status')=='pending':item.update(status='superseded',decided_at=time.time())
                    if table=='action_authorizations' and item.get('revoked_at') is None:item['revoked_at']=time.time()
                    if table=='runs' and item.get('status')=='running':item.update(status='interrupted',updated_at=time.time())
                    if table=='calls' and item.get('status') in ('running','pending'):item['status']='interrupted'
                    if table=='idempotency' and item.get('status')!='completed':item['status']='uncertain'
                    if table=='collab_source_activations':item.update(status='revoked',expires_at=0)
                    transformed.append(tuple(item[column] for column in columns))
                rows=transformed
                if before:
                    existing=new.execute('SELECT '+quoted+' FROM "'+table+'"').fetchall()
                    if table not in reference_tables:
                        raise ValueError('Import target must be empty: '+table)
                    if _digest(existing)==_digest(rows):
                        receipt.append({'table':table,'rows':len(rows),'sha256':_digest(rows),'existing_identical_reference':True})
                        continue
                    if not pristine:raise ValueError('Reference bootstrap replacement requires a pristine target authority')
                    new.execute('DELETE FROM "'+table+'"')
                # Disable only user projection triggers, never FK constraints.
                with new._raw.cursor() as cursor:
                    cursor.execute(sql.SQL('ALTER TABLE {} DISABLE TRIGGER USER').format(sql.Identifier(table)))
                try:
                    new.executemany('INSERT INTO "'+table+'"('+quoted+') VALUES('+','.join('?' for _ in columns)+')',rows)
                finally:
                    with new._raw.cursor() as cursor:
                        cursor.execute(sql.SQL('ALTER TABLE {} ENABLE TRIGGER USER').format(sql.Identifier(table)))
                actual=new.execute('SELECT '+quoted+' FROM "'+table+'"').fetchall()
                if _digest(rows)!=_digest(actual):raise ValueError('Imported state verification failed: '+table)
                receipt.append({'table':table,'rows':len(rows),'source_sha256':_digest(original),'sha256':_digest(rows),'identity_projection_changed':rows!=original})
            new.execute('INSERT INTO state_import_provenance VALUES(?,?,?,?)',
                        (import_id,plan['source_sha256'],json.dumps({'actor_mapping':actor_mapping,'tables':receipt,'historical_payloads_rewritten':False},sort_keys=True),time.time()))
            for table in ordered:
                sqlite_highwater = 0
                if old.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'").fetchone():
                    sequence_row = old.execute('SELECT seq FROM sqlite_sequence WHERE name=?', (table,)).fetchone()
                    if sequence_row is not None:
                        sqlite_highwater = int(sequence_row[0])
                for name,_type,_notnull,_default,_generated,identity,_primary in new._columns(table):
                    if identity:
                        with new._raw.cursor() as cursor:
                            cursor.execute('SELECT pg_get_serial_sequence(%s,%s)',(table,name));sequence=cursor.fetchone()[0]
                            cursor.execute(sql.SQL('SELECT coalesce(max({}),0) FROM {}').format(sql.Identifier(name),sql.Identifier(table)))
                            highest=max(cursor.fetchone()[0],sqlite_highwater)
                            cursor.execute('SELECT setval(%s,%s,%s)',(sequence,max(highest,1),highest>0))
            # Derived projections are recreated from imported canonical rows.
            if 'resources' in ordered:new.execute('UPDATE resources SET id=id')
            if 'data_annotations' in ordered:new.execute('UPDATE data_annotations SET content=content')
            if 'column_metadata' in ordered:new.execute('UPDATE column_metadata SET column_name=column_name')
            if _source_identity(source)!=plan['source_sha256']:
                raise ValueError('The SQLite source changed during import; stop all source writers before retrying')
    return {'status':'imported','tables':receipt,'import_id':import_id,'requires_explicit_readmission':True,'historical_payloads_rewritten':False,'secrets_exported':False}


def plan_sqlite_import(source,target,*,actor_mapping=None):
    source=Path(source).resolve()
    if not source.is_file() or target.settings.mode!='postgres':raise ValueError('Explicit read-only source and PostgreSQL target required')
    mapping=actor_mapping or {}
    if not isinstance(mapping,dict) or any(not isinstance(k,str) or not isinstance(v,str) or not k or not v for k,v in mapping.items()):
        raise ValueError('Actor mapping must map explicit identity strings')
    actors=set();inventory=[];objects=0
    from .revisions import INFRASTRUCTURE
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as db:
        identity_tables={row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('product_identities','authz_users')")}
        has_identity_authority=any(db.execute('SELECT 1 FROM "'+table+'" LIMIT 1').fetchone()
                                   for table in identity_tables)
        if has_identity_authority and any(previous!=current for previous,current in mapping.items()):
            raise ValueError('Persisted product identities must retain their user_id during import; '
                             'use explicit OIDC identity links to change the login provider')
        for schema,table,kind,*_ in db.execute('PRAGMA table_list'):
            if schema!='main' or kind!='table' or table.startswith('sqlite_') or table in INFRASTRUCTURE:continue
            columns={row[1] for row in db.execute('PRAGMA table_xinfo("'+table+'")')}
            count=db.execute('SELECT count(*) FROM "'+table+'"').fetchone()[0]
            inventory.append({'table':table,'rows':count})
            if table=='authz_users':
                actors.update(row[0] for row in db.execute('SELECT id FROM authz_users'))
            for column in {'user_id','actor_user_id','owner_user_id'} & columns:
                if table not in {'collab_audit_events','provider_registry_audit'}:
                    actors.update(row[0] for row in db.execute('SELECT DISTINCT "'+column+'" FROM "'+table+'" WHERE "'+column+'" IS NOT NULL') if row[0])
            if table=='private_artifacts':objects=count
    return {'status':'planned','source_sha256':_source_identity(source),
            'target_schema':target.schema,'tables':sorted(inventory,key=lambda row:row['table']),
            'actors':sorted(actors),'unmapped_actors':sorted(actors-set(mapping)),
            'private_objects_requiring_verification':objects,'writes_performed':False,
            'requires_explicit_readmission':True,'historical_payloads_rewritten':False}
