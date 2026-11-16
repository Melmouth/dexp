"""Additive service maintenance and KM assistance schema, owned by revision 0004."""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

REVISION='0004_catalog_maintenance'
CATALOG_SQL=(
    '''CREATE TABLE IF NOT EXISTS knowledge_identity_index(
        tenant_id TEXT NOT NULL,workspace_id TEXT NOT NULL,
        object_id TEXT NOT NULL REFERENCES knowledge_objects(id),actor_id TEXT NOT NULL,
        kind TEXT NOT NULL,identity_version INTEGER NOT NULL,identity_hash TEXT NOT NULL,scope_hash TEXT NOT NULL,
        version_id TEXT NOT NULL REFERENCES knowledge_versions(id),updated_at TEXT NOT NULL,
        PRIMARY KEY(tenant_id,workspace_id,object_id,version_id))''',
    '''CREATE INDEX IF NOT EXISTS knowledge_identity_lookup ON knowledge_identity_index
        (tenant_id,workspace_id,kind,identity_version,identity_hash)''',
    '''CREATE INDEX IF NOT EXISTS knowledge_identity_scope ON knowledge_identity_index
        (tenant_id,workspace_id,kind,scope_hash)''',
    '''CREATE TABLE IF NOT EXISTS knowledge_assistance(
        id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,workspace_id TEXT NOT NULL,actor_id TEXT NOT NULL,
        session_id TEXT NOT NULL,task_id TEXT NOT NULL,call_id TEXT NOT NULL,kind TEXT NOT NULL,
        definition_json TEXT NOT NULL,validation_json TEXT NOT NULL,source_state_json TEXT NOT NULL,
        sources_json TEXT NOT NULL,payload_hash TEXT NOT NULL,created_at TEXT NOT NULL,expires_at TEXT NOT NULL,
        UNIQUE(tenant_id,workspace_id,actor_id,call_id))''',
    '''CREATE INDEX IF NOT EXISTS knowledge_assistance_scope ON knowledge_assistance
        (tenant_id,workspace_id,actor_id,expires_at)''',
)
PRODUCT_SQL=(
    '''CREATE TABLE IF NOT EXISTS catalog_refresh_jobs(
        workspace_id TEXT NOT NULL,connector TEXT NOT NULL,policy_hash TEXT NOT NULL,
        generation INTEGER NOT NULL DEFAULT 0,owner TEXT,lease_expires REAL NOT NULL DEFAULT 0,
        next_due REAL NOT NULL DEFAULT 0,status TEXT NOT NULL DEFAULT 'idle'
        CHECK(status IN ('idle','running','failed')),
        last_attempt_at REAL,last_success_at REAL,error_code TEXT,result_json TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL,updated_at REAL NOT NULL,PRIMARY KEY(workspace_id,connector))''',
    'CREATE INDEX IF NOT EXISTS catalog_refresh_due ON catalog_refresh_jobs(next_due,status)',
)


_FILES=('maintenance_0004.py','fence_0004.py','versions/0004_catalog_maintenance.py')


def _signature():
    return tuple((name,stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)
        for name in _FILES for stat in [(Path(__file__).parent/name).stat()])


@lru_cache(maxsize=8)
def _contract(signature):
    hashes={name:hashlib.sha256((Path(__file__).parent/name).read_bytes()).hexdigest() for name in _FILES}
    if _signature()!=signature:raise ValueError('Migration files changed during contract admission')
    return hashlib.sha256(json.dumps(hashes,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def contract_extension(target):
    return _contract(_signature())


def install_catalog_schema(connection):
    """Explicit additive installer for migration and isolated raw domain tests."""
    for statement in CATALOG_SQL:connection.execute(statement)
    if not getattr(connection,'is_postgres',False):
        from harness.persistence.security import current_state_scope
        connection.create_function('harness_service_scope',0,lambda:int(current_state_scope().service))
        for action in ('UPDATE','DELETE'):
            connection.execute(f'''CREATE TRIGGER IF NOT EXISTS knowledge_assistance_no_{action.lower()}
                BEFORE {action} ON knowledge_assistance
                {'WHEN harness_service_scope()=0' if action=='DELETE' else ''}
                BEGIN SELECT RAISE(ABORT,'Knowledge assistance is immutable'); END''')


def _policies(adapter,catalog):
    schema=adapter.target.schema
    role=adapter.target.settings.application_role
    service="COALESCE(current_setting('harness.service_scope',true),'false')='true'"
    namespace=f"current_setting('harness.namespace',true)='{schema}'"
    if catalog:
        actor="current_setting('harness.km_actor',true)"
        own=f"harness_km_scope(tenant_id,workspace_id) AND actor_id={actor}"
        assistance=f'''({own}
                AND session_id=current_setting('harness.km_session',true)
                AND sources_json::jsonb <@ COALESCE(NULLIF(current_setting('harness.km_sources',true),''),'[]')::jsonb
                AND expires_at::timestamptz>CURRENT_TIMESTAMP)'''
        identity=f"({service}) OR ({own} AND harness_km_read(object_id,version_id))"
        policies={
            'knowledge_identity_index':(identity,identity),
            'knowledge_assistance':(f'({service}) OR {assistance}',
                f"({service}) OR ({assistance} AND current_setting('harness.km_caller',true)='model' AND harness_km_permission('knowledge.propose'))"),
        }
    else:policies={'catalog_refresh_jobs':(service,service)}
    with adapter._raw.cursor() as cursor:
        for table,(visible,writable) in policies.items():
            qualified=f'"{schema}"."{table}"'
            cursor.execute(f'ALTER TABLE {qualified} ENABLE ROW LEVEL SECURITY')
            cursor.execute(f'ALTER TABLE {qualified} FORCE ROW LEVEL SECURITY')
            cursor.execute(f'CREATE POLICY harness_0004 ON {qualified} USING(({namespace}) AND ({visible})) '
                           f'WITH CHECK(({namespace}) AND ({writable}))')
            if role:cursor.execute(f'GRANT SELECT,INSERT,UPDATE,DELETE ON {qualified} TO "{role}"')
        if catalog:
            # 0003's receipt SELECT requires a real object/version. A comparison
            # preflight deliberately has neither; INSERT ... RETURNING must only
            # see this technical receipt under its original actor/session/sources.
            # Keep the frozen 0003 policy intact in its revision and replace this
            # single restrictive predicate through the additive 0004 migration.
            lookup="COALESCE(current_setting('harness.km_lookup',true),'false')='true'"
            operator="harness_km_permission('knowledge.migrate') AND current_setting('harness.km_caller',true)='operator'"
            original=f'''({lookup}) OR ({own} AND ((operation='legacy_import' AND ({operator}))
                OR (operation='workspace_policy' AND harness_km_permission('knowledge.policy.manage'))
                OR harness_km_read(result_json::jsonb->>'id',result_json::jsonb->>'version_id')))'''
            binding="result_json::jsonb->'_harness_comparison_receipt'"
            preflight=f'''({namespace}) AND ({own}) AND operation='propose'
                AND current_setting('harness.km_caller',true)='model' AND harness_km_permission('knowledge.propose')
                AND result_json::jsonb->>'outcome'='comparison_required'
                AND NOT (result_json::jsonb ? 'id') AND NOT (result_json::jsonb ? 'version_id')
                AND COALESCE(current_setting('harness.km_session',true),'')<>''
                AND ({binding})->>'session_id'=current_setting('harness.km_session',true)
                AND jsonb_typeof(({binding})->'sources')='array' AND ({binding})->'sources'<>'[]'::jsonb
                AND ({binding})->'sources' <@ COALESCE(NULLIF(current_setting('harness.km_sources',true),''),'[]')::jsonb'''
            cursor.execute(f'DROP POLICY harness_km_select ON "{schema}".knowledge_receipts')
            cursor.execute(f'''CREATE POLICY harness_km_select ON "{schema}".knowledge_receipts
                AS RESTRICTIVE FOR SELECT USING (({original}) OR ({preflight}))''')
            cursor.execute(f'''CREATE FUNCTION "{schema}".harness_assistance_immutable_0004() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN
                IF TG_OP='DELETE' AND {service} THEN RETURN OLD; END IF;
                RAISE EXCEPTION 'Knowledge assistance is immutable' USING ERRCODE='23514'; END $$''')
            cursor.execute(f'''CREATE TRIGGER knowledge_assistance_immutable BEFORE UPDATE OR DELETE
                ON "{schema}".knowledge_assistance FOR EACH ROW EXECUTE FUNCTION "{schema}".harness_assistance_immutable_0004()''')


def upgrade(adapter):
    from harness.persistence.connection import migration_context
    from harness.persistence.revisions import baseline_for,contract_for
    from .fence_0004 import install
    canonical,_=baseline_for(adapter.target.logical_name)
    catalog=canonical in ('catalog.sqlite3','data/catalog.sqlite3')
    product=canonical=='product.sqlite3'
    guard=getattr(adapter,'schema_guard',None)
    if hasattr(adapter,'schema_guard'):adapter.schema_guard=None
    try:
        with migration_context():
            if getattr(adapter,'is_postgres',False):
                with adapter._raw.cursor() as cursor:
                    for statement in CATALOG_SQL if catalog else PRODUCT_SQL if product else ():
                        cursor.execute(statement.replace(' REAL',' DOUBLE PRECISION').replace(' INTEGER',' BIGINT'))
                if catalog or product:_policies(adapter,catalog)
                adapter._primary.clear();adapter._generated.clear()
            elif catalog:
                install_catalog_schema(adapter)
            elif product:
                for statement in PRODUCT_SQL:adapter.core.exec_driver_sql(statement)
            install(adapter)
            values=contract_for(adapter.target)
            if getattr(adapter,'is_postgres',False):
                with adapter._raw.cursor() as cursor:
                    cursor.execute('UPDATE harness_schema_contracts SET baseline_sha256=%s,revision=%s WHERE id=1',
                                   (values[2],REVISION))
            else:adapter.core.exec_driver_sql('UPDATE harness_schema_contracts SET baseline_sha256=?,revision=? WHERE id=1',
                                            (values[2],REVISION))
    finally:
        if hasattr(adapter,'schema_guard'):adapter.schema_guard=guard
