"""Frozen additive contracts for paged graphs and recoverable UI projection."""
REVISION = '0006_module_synergy'

CATALOG_SQL = ("""CREATE TABLE IF NOT EXISTS graph_snapshot_pages(
    connector TEXT NOT NULL,snapshot_id TEXT NOT NULL,
    page_index INTEGER NOT NULL CHECK(page_index>=0),
    digest TEXT NOT NULL CHECK(length(digest)=64),payload_json TEXT NOT NULL,
    PRIMARY KEY(connector,snapshot_id,page_index),
    FOREIGN KEY(connector,snapshot_id) REFERENCES graph_snapshots(connector,snapshot_id))""",
    "CREATE INDEX IF NOT EXISTS methodology_resource_name ON resources(name,namespace,kind,source)",)
RUNTIME_SQL = ("""CREATE TABLE IF NOT EXISTS runtime_event_consumers(
    consumer_id TEXT NOT NULL,run_id TEXT NOT NULL REFERENCES runs(id),
    last_sequence INTEGER NOT NULL DEFAULT 0 CHECK(last_sequence>=0),
    PRIMARY KEY(consumer_id,run_id))""",)
PRODUCT_SQL = ("""CREATE TABLE IF NOT EXISTS product_projection_receipts(
    id TEXT PRIMARY KEY,session_id TEXT NOT NULL REFERENCES sessions(id),
    task_id TEXT REFERENCES tasks(id),actor_id TEXT NOT NULL,
    consumer_id TEXT NOT NULL,runtime_run_id TEXT NOT NULL,
    runtime_sequence INTEGER NOT NULL CHECK(runtime_sequence>0),
    frame_index INTEGER NOT NULL CHECK(frame_index>=0),
    payload_hash TEXT NOT NULL CHECK(length(payload_hash)=64),
    event_sequence INTEGER NOT NULL REFERENCES events(sequence),created_at REAL NOT NULL)""",)


NATIVE_DISPATCH_POLICY_SQL = r'''CREATE OR REPLACE FUNCTION "{schema}".harness_dispatch_lease_valid(
    target text,lease_owner text,lease_generation bigint,observed_at double precision)
    RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path="{schema}",pg_catalog,pg_temp SET harness.policy_lookup='true' AS $$
    BEGIN
      RETURN EXISTS(SELECT 1 FROM "{schema}".task_dispatch d
        JOIN "{schema}".tasks t ON t.id=d.task_id
        JOIN "{schema}".sessions s ON s.id=t.session_id
        JOIN "{schema}".bindings b ON b.id=t.binding_id
        WHERE d.task_id=target AND d.session_id=t.session_id
          AND d.owner=lease_owner AND d.generation=lease_generation
          AND d.status='running' AND d.expires_at>observed_at AND d.cancel_requested=0
          AND t.user_id=current_setting('harness.actor_id',true)
          AND b.content::jsonb->>'user_id'=current_setting('harness.actor_id',true)
          AND b.session_id=t.session_id AND t.binding_id=s.binding_id
          AND s.status='active' AND t.status IN ('queued','running','waiting','finalizing')
          AND "{schema}".harness_session_allowed(t.session_id,true)
          
AND (d.account_scope IS NULL OR (
  NOT EXISTS(SELECT 1 FROM "{schema}"."native_account_quarantine" q
    WHERE q.scope=d.account_scope AND q.cleared_at IS NULL)
  AND (
    (NOT EXISTS(SELECT 1 FROM "{schema}"."delegations" g WHERE g.child_task_id=d.task_id)
      AND NOT (d.context::jsonb ? '_native_family_lease')
      AND EXISTS(SELECT 1 FROM "{schema}"."native_account_leases" a WHERE a.scope=d.account_scope
        AND a.task_id=d.task_id AND a.owner=d.owner AND a.generation=d.generation
        AND a.expires_at>observed_at))
    OR CASE WHEN jsonb_typeof(d.context::jsonb->'_native_family_lease')='object' THEN (
      (d.context::jsonb->'_native_family_lease') ?&
        ARRAY['parent_task_id','parent_generation','parent_owner','host_id','account_scope']
      AND ((d.context::jsonb->'_native_family_lease') -
        ARRAY['parent_task_id','parent_generation','parent_owner','host_id','account_scope'])='{}'::jsonb
      AND jsonb_typeof(d.context::jsonb->'_native_family_lease'->'parent_generation')='number'
      AND (SELECT count(*) FROM "{schema}"."delegations" g WHERE g.child_task_id=d.task_id)=1
      AND EXISTS(SELECT 1 FROM "{schema}"."delegations" g
        JOIN "{schema}"."task_dispatch" p ON p.task_id=g.parent_task_id
        JOIN "{schema}"."tasks" pt ON pt.id=p.task_id
        JOIN "{schema}"."sessions" ps ON ps.id=pt.session_id AND ps.binding_id=pt.binding_id
        JOIN "{schema}"."bindings" pb ON pb.id=pt.binding_id AND pb.session_id=pt.session_id
        JOIN "{schema}"."native_account_leases" a ON a.scope=p.account_scope
        LEFT JOIN "{schema}"."collab_session_scopes" pss ON pss.session_id=pt.session_id
        LEFT JOIN "{schema}"."collab_session_scopes" css ON css.session_id=t.session_id
        WHERE g.child_task_id=d.task_id AND p.session_id=pt.session_id
          AND p.task_id=d.context::jsonb->'_native_family_lease'->>'parent_task_id'
          AND p.generation::text=d.context::jsonb->'_native_family_lease'->>'parent_generation'
          AND p.owner=d.owner AND p.owner=d.context::jsonb->'_native_family_lease'->>'parent_owner'
          AND d.host_id IS NOT NULL AND p.host_id=d.host_id
          AND p.host_id=d.context::jsonb->'_native_family_lease'->>'host_id'
          AND p.account_scope=d.account_scope
          AND p.account_scope=d.context::jsonb->'_native_family_lease'->>'account_scope'
          AND p.status='running' AND p.cancel_requested=0 AND p.expires_at>observed_at
          AND pt.status IN ('queued','running','waiting','finalizing') AND ps.status='active'
          AND NOT EXISTS(SELECT 1 FROM "{schema}"."delegations" ancestor WHERE ancestor.child_task_id=p.task_id)
          AND a.task_id=p.task_id AND a.owner=p.owner AND a.generation=p.generation
          AND a.expires_at>observed_at
          AND pt.user_id=t.user_id AND ps.workspace_id=s.workspace_id
          AND COALESCE(pb.content::jsonb->>'role','main')='main'
          AND b.content::jsonb->>'role'='subagent'
          AND b.content::jsonb->>'parent_task_id'=p.task_id
          AND pb.content::jsonb->>'user_id' IS NOT DISTINCT FROM b.content::jsonb->>'user_id'
          AND pb.content::jsonb->>'workspace_id' IS NOT DISTINCT FROM b.content::jsonb->>'workspace_id'
          AND pb.content::jsonb->>'provider' IS NOT DISTINCT FROM b.content::jsonb->>'provider'
          AND pb.content::jsonb->>'account_id' IS NOT DISTINCT FROM b.content::jsonb->>'account_id'
          AND pb.content::jsonb->>'policy_version' IS NOT DISTINCT FROM b.content::jsonb->>'policy_version'
          AND pb.content::jsonb->>'connection_id' IS NOT DISTINCT FROM b.content::jsonb->>'connection_id'
          AND COALESCE(pss.sources_json::jsonb,'null'::jsonb)=COALESCE(css.sources_json::jsonb,'null'::jsonb)
      )
    ) ELSE false END
  )
))
);
    END $$'''

def _policies(adapter, canonical):
    schema = adapter.target.schema
    role = adapter.target.settings.application_role
    namespace = f"current_setting('harness.namespace',true)='{schema}'"
    service = "COALESCE(current_setting('harness.service_scope',true),'false')='true'"
    if canonical == 'product.sqlite3':
        actor = "current_setting('harness.actor_id',true)"
        # Product scope uses actor_id, as installed by the shared connection.
        own = f"actor_id={actor}"
        visible = f"({service}) OR ({own} AND harness_session_allowed(session_id))"
        binding = 'harness_projection_binding_0006(runtime_run_id,session_id,task_id,actor_id)'
        writable = f"({service}) OR ({own} AND harness_session_allowed(session_id,true) AND ({binding}))"
        table = 'product_projection_receipts'
    elif canonical == 'data/catalog.sqlite3':
        table = 'graph_snapshot_pages'
        visible = writable = 'true'
    elif canonical in ('runtime.db','legacy/bridge-runtime.sqlite3'):
        table = 'runtime_event_consumers'
        visible = writable = 'true'
    else:
        return
    with adapter._raw.cursor() as cursor:
        if canonical == 'product.sqlite3':
            cursor.execute(NATIVE_DISPATCH_POLICY_SQL.replace('{schema}',schema))
            # The run registry is technical state and stays invisible to raw
            # actor SELECTs. Expose only this ownership boolean, using the same
            # non-recursive ACL lookup convention as the retained policies.
            cursor.execute(f'''CREATE FUNCTION "{schema}".harness_projection_binding_0006(
                target_run text,target_session text,target_task text,target_actor text)
                RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
                SET search_path="{schema}",pg_catalog,pg_temp SET harness.policy_lookup='true' AS $$
                SELECT target_actor=current_setting('harness.actor_id',true) AND EXISTS(
                    SELECT 1 FROM "{schema}".product_runtime_runs pr JOIN "{schema}".tasks pt ON pt.id=pr.task_id
                    WHERE pr.run_id=target_run AND pr.session_id=target_session
                        AND pr.task_id=target_task AND pr.actor_user_id=target_actor
                        AND pt.session_id=pr.session_id AND pt.user_id=pr.actor_user_id)
                $$''')
            identity=f'"{schema}".harness_projection_binding_0006(text,text,text,text)'
            cursor.execute(f'REVOKE ALL ON FUNCTION {identity} FROM PUBLIC')
            if role:
                cursor.execute(f'GRANT EXECUTE ON FUNCTION {identity} TO "{role}"')
        qualified = f'"{schema}"."{table}"'
        cursor.execute(f'ALTER TABLE {qualified} ENABLE ROW LEVEL SECURITY')
        cursor.execute(f'ALTER TABLE {qualified} FORCE ROW LEVEL SECURITY')
        cursor.execute(f'CREATE POLICY harness_0006 ON {qualified} '
                       f'USING (({namespace}) AND ({visible})) '
                       f'WITH CHECK (({namespace}) AND ({writable}))')
        if role:
            cursor.execute(f'GRANT SELECT,INSERT,UPDATE,DELETE ON {qualified} TO "{role}"')


def upgrade(adapter):
    from harness.persistence.connection import migration_context
    from harness.persistence.revisions import baseline_for, contract_for
    from .fence_0006 import replace_fence
    canonical, _ = baseline_for(adapter.target.logical_name)
    statements = (CATALOG_SQL if canonical == 'data/catalog.sqlite3' else
                  PRODUCT_SQL if canonical == 'product.sqlite3' else
                  RUNTIME_SQL if canonical in ('runtime.db','legacy/bridge-runtime.sqlite3') else ())
    guard = getattr(adapter, 'schema_guard', None)
    if hasattr(adapter, 'schema_guard'):
        adapter.schema_guard = None
    postgres = getattr(adapter, 'is_postgres', False)
    try:
        with migration_context():
            if postgres:
                with adapter._raw.cursor() as cursor:
                    for statement in statements:
                        cursor.execute(statement.replace(' INTEGER',' BIGINT').replace(' REAL',' DOUBLE PRECISION'))
                _policies(adapter, canonical)
                # Retained SECURITY DEFINER functions predate this revision.
                # Put pg_temp explicitly last: PostgreSQL otherwise searches
                # temporary relations before the declared trusted path.
                from psycopg2 import sql
                with adapter._raw.cursor() as cursor:
                    cursor.execute('''SELECT p.proname,pg_get_function_identity_arguments(p.oid)
                        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                        WHERE n.nspname=%s AND p.prosecdef''', (adapter.target.schema,))
                    for name,arguments in cursor.fetchall():
                        cursor.execute(sql.SQL('ALTER FUNCTION {}.{}({}) SET search_path TO {},pg_catalog,pg_temp').format(
                            sql.Identifier(adapter.target.schema),sql.Identifier(name),sql.SQL(arguments),
                            sql.Identifier(adapter.target.schema)))
                adapter._primary.clear()
                adapter._generated.clear()
            else:
                for statement in statements:
                    adapter.core.exec_driver_sql(statement)
            # Install after the DDL so the new tables are fenced as well.
            replace_fence(adapter)
            values = contract_for(adapter.target)
            if postgres:
                with adapter._raw.cursor() as cursor:
                    cursor.execute('UPDATE harness_schema_contracts SET baseline_sha256=%s,revision=%s WHERE id=1',
                                   (values[2],REVISION))
            else:
                adapter.core.exec_driver_sql('UPDATE harness_schema_contracts SET baseline_sha256=?,revision=? WHERE id=1',
                                            (values[2],REVISION))
    finally:
        if hasattr(adapter, 'schema_guard'):
            adapter.schema_guard = guard
