"""Add a narrow RLS path for actor-bound, non-creating KM decisions.

The boolean lookup reveals no private content. Application service checks still
bind the exact canonical definitions, source observation and current authority.
"""
REVISION = '0007_knowledge_retention'


def _policy(adapter):
    from psycopg2 import sql
    schema = adapter.target.schema
    role = adapter.target.settings.application_role
    with adapter._raw.cursor() as cursor:
        cursor.execute(sql.SQL('''CREATE FUNCTION {}.harness_retention_binding_0007(
            tenant text,workspace text,actor text,operation text,payload jsonb)
            RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path={},pg_catalog,pg_temp SET harness.km_lookup='true' AS $$
            SELECT current_setting('harness.namespace',true)=current_schema()
              AND harness_km_scope(tenant,workspace)
              AND actor=current_setting('harness.km_actor',true)
              AND current_setting('harness.km_caller',true)='model'
              AND harness_km_permission('knowledge.propose')
              AND operation='retain_existing'
              AND payload->'schema_version'='1'::jsonb
              AND payload->>'kind'='capitalization_decision'
              AND payload->>'outcome'='retained_existing'
              AND payload->>'status'='retained_existing'
              AND payload->>'scope'='capitalization_only_no_new_business_proof'
              AND payload->'created'='false'::jsonb AND payload->'new_version'='false'::jsonb
              AND payload->'equivalence_established'='false'::jsonb
              AND payload->'business_acceptance'='false'::jsonb AND payload->'exploitable'='false'::jsonb
              AND payload->'human_decisions_unchanged'='true'::jsonb
              AND NOT payload ?| ARRAY['id','version_id','dependency','knowledge_dependencies']
              AND COALESCE(current_setting('harness.km_session',true),'')<>''
              AND COALESCE(current_setting('harness.km_task',true),'')<>''
              AND EXISTS(SELECT 1 FROM knowledge_assistance a JOIN knowledge_objects o
                  ON o.id=payload->'retained'->>'id'
                JOIN knowledge_versions v ON v.object_id=o.id AND v.id=payload->'retained'->>'version_id'
                WHERE a.id=payload->>'assistance_id' AND a.tenant_id=tenant AND a.workspace_id=workspace
                  AND a.actor_id=actor AND a.session_id=current_setting('harness.km_session',true)
                  AND a.task_id=current_setting('harness.km_task',true)
                  AND a.kind='relation' AND a.call_id=payload->>'validation_call_id'
                  AND a.expires_at::timestamptz>CURRENT_TIMESTAMP
                  AND a.definition_json::jsonb=payload->'definition'
                  AND a.validation_json::jsonb->>'relation_revision'=payload->>'definition_revision'
                  AND jsonb_typeof(a.sources_json::jsonb)='array' AND a.sources_json::jsonb<>'[]'::jsonb
                  AND a.sources_json::jsonb <@ COALESCE(NULLIF(current_setting('harness.km_sources',true),''),'[]')::jsonb
                  AND o.tenant_id=tenant AND o.workspace_id=workspace AND o.kind='relation' AND o.lifecycle='active'
                  AND v.id IN (o.latest_version_id,o.personal_version_id,o.published_version_id)
                  AND v.sources_json::jsonb <@ COALESCE(NULLIF(current_setting('harness.km_sources',true),''),'[]')::jsonb
                  AND harness_km_read(o.id,v.id)
                  AND v.content_json::jsonb=payload->'retained_definition')
            $$''').format(sql.Identifier(schema), sql.Identifier(schema)))
        function = sql.SQL('{}.harness_retention_binding_0007(text,text,text,text,jsonb)').format(sql.Identifier(schema))
        cursor.execute(sql.SQL('REVOKE ALL ON FUNCTION {} FROM PUBLIC').format(function))
        if role:
            cursor.execute(sql.SQL('GRANT EXECUTE ON FUNCTION {} TO {}').format(function, sql.Identifier(role)))
        cursor.execute("SELECT qual,permissive FROM pg_policies WHERE schemaname=%s "
                       "AND tablename='knowledge_receipts' AND policyname='harness_km_select' AND cmd='SELECT'", (schema,))
        previous = cursor.fetchone()
        if previous is None or previous[1] != 'RESTRICTIVE' or not previous[0]:
            raise RuntimeError('The retained restrictive KM receipt policy is required')
        # Preserve the complete prior policy verbatim; admit only this separate
        # receipt type through an independently authorized boolean lookup.
        cursor.execute(sql.SQL('ALTER POLICY harness_km_select ON {}.knowledge_receipts '
            'USING (({}) OR ({}.harness_retention_binding_0007('
            'tenant_id,workspace_id,actor_id,operation,result_json::jsonb)))').format(
                sql.Identifier(schema), sql.SQL(previous[0]), sql.Identifier(schema)))


def upgrade(adapter):
    from harness.persistence.connection import migration_context
    from harness.persistence.revisions import baseline_for, contract_for
    from .fence_0007 import replace_fence
    canonical, _ = baseline_for(adapter.target.logical_name)
    previous = getattr(adapter, 'schema_guard', None)
    if hasattr(adapter, 'schema_guard'):
        adapter.schema_guard = None
    try:
        with migration_context():
            postgres = getattr(adapter, 'is_postgres', False)
            if postgres and canonical == 'data/catalog.sqlite3':
                _policy(adapter)
            replace_fence(adapter)
            values = contract_for(adapter.target)
            if postgres:
                with adapter._raw.cursor() as cursor:
                    cursor.execute('UPDATE harness_schema_contracts SET baseline_sha256=%s,revision=%s WHERE id=1',
                                   (values[2], REVISION))
            else:
                adapter.core.exec_driver_sql('UPDATE harness_schema_contracts SET baseline_sha256=?,revision=? WHERE id=1',
                                            (values[2], REVISION))
    finally:
        if hasattr(adapter, 'schema_guard'):
            adapter.schema_guard = previous
