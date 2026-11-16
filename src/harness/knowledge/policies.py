"""PostgreSQL defence in depth for the canonical catalogue authority."""
from __future__ import annotations

import re


def install_policies(connection):
    """Explicit migration only; no dependency on another authority's schema.

    The backend installs transaction-local KM context from its authenticated
    authority before every access. An absent context is a denial, not a service
    identity. Lookup functions return booleans and restore their local bypass.
    """
    if not getattr(connection, 'is_postgres', False):
        return
    from harness.persistence.connection import _MIGRATING
    if not _MIGRATING.get():
        raise ValueError('Knowledge policies require explicit migration')
    schema = connection.target.schema
    if not re.fullmatch(r'h_[a-f0-9]{40}', schema):
        raise ValueError('Invalid catalogue authority')
    prefix = '"' + schema + '".'
    options = (f'LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path="{schema}",pg_catalog '
               "SET harness.km_lookup='true'")
    functions = {
        'harness_km_permission(wanted text)': '''
            BEGIN RETURN COALESCE(current_setting('harness.km_permissions',true),'[]')::jsonb ? wanted;
            END''',
        'harness_km_scope(tenant text,workspace text)': '''
            BEGIN RETURN COALESCE(current_setting('harness.km_actor',true),'')<>''
              AND tenant=current_setting('harness.km_tenant',true)
              AND workspace=current_setting('harness.km_workspace',true); END''',
        'harness_km_read(target text,version text DEFAULT NULL)': '''
            DECLARE o knowledge_objects%ROWTYPE; v knowledge_versions%ROWTYPE;
              s knowledge_version_states%ROWTYPE; p jsonb; actor text:=current_setting('harness.km_actor',true);
            BEGIN
              SELECT * INTO o FROM knowledge_objects WHERE id=target;
              IF NOT FOUND OR NOT harness_km_scope(o.tenant_id,o.workspace_id) THEN RETURN false; END IF;
              IF harness_km_permission('knowledge.migrate') AND current_setting('harness.km_caller',true)='operator'
                THEN RETURN true; END IF;
              FOR v IN SELECT * FROM knowledge_versions WHERE object_id=target AND (version IS NULL OR id=version) LOOP
                IF NOT v.sources_json::jsonb <@ COALESCE(current_setting('harness.km_sources',true),'[]')::jsonb
                  THEN CONTINUE; END IF;
                SELECT * INTO s FROM knowledge_version_states WHERE version_id=v.id;
                IF o.requester_id=actor AND (harness_km_permission('knowledge.consult')
                   OR s.acceptance IN ('proposed','refused') AND (harness_km_permission('knowledge.propose')
                   OR harness_km_permission('knowledge.accept'))) THEN RETURN true; END IF;
                IF s.acceptance='accepted' AND harness_km_permission('knowledge.review') THEN RETURN true; END IF;
                IF v.provenance_json::jsonb ? 'legacy_import' THEN
                  IF harness_km_permission('knowledge.review') THEN RETURN true; END IF;
                  IF harness_km_permission('knowledge.consult') THEN
                    SELECT policy_json::jsonb INTO p FROM knowledge_policies WHERE object_id=o.id AND revision=o.policy_revision;
                    IF (p->'consult') ? '*' OR (p->'consult') ? actor THEN RETURN true; END IF;
                  END IF;
                END IF;
                IF s.certification='certified'
                   AND harness_km_permission('knowledge.consult') THEN
                  SELECT policy_json::jsonb INTO p FROM knowledge_policies WHERE object_id=o.id AND revision=o.policy_revision;
                  IF (p->'consult') ? '*' OR (p->'consult') ? actor THEN RETURN true; END IF;
                END IF;
              END LOOP;
              RETURN false;
            END''',
        'harness_km_owned(target text)': '''
            DECLARE o knowledge_objects%ROWTYPE;
            BEGIN SELECT * INTO o FROM knowledge_objects WHERE id=target;
              RETURN FOUND AND harness_km_scope(o.tenant_id,o.workspace_id)
                AND o.requester_id=current_setting('harness.km_actor',true); END''',
        'harness_km_unstated(target text)': '''
            BEGIN RETURN NOT EXISTS(SELECT 1 FROM knowledge_version_states WHERE version_id=target); END''',
    }
    with connection._raw.cursor() as cursor:
        for declaration, body in functions.items():
            cursor.execute(f'CREATE OR REPLACE FUNCTION {prefix}{declaration} RETURNS boolean {options} AS $km$ {body} $km$')
        lookup = "COALESCE(current_setting('harness.km_lookup',true),'false')='true'"
        operator = "(harness_km_permission('knowledge.migrate') AND current_setting('harness.km_caller',true)='operator')"
        model = "current_setting('harness.km_caller',true)='model'"
        human = "current_setting('harness.km_caller',true)='human'"
        actor = "current_setting('harness.km_actor',true)"
        manage = f"({human} AND (harness_km_permission('knowledge.certify') OR harness_km_permission('knowledge.policy.manage') OR harness_km_permission('knowledge.withdraw')) AND harness_km_permission('knowledge.review'))"
        object_write = f"({operator} OR ({model} AND harness_km_permission('knowledge.propose') AND requester_id={actor}) OR ({human} AND requester_id={actor} AND (harness_km_permission('knowledge.accept') OR harness_km_permission('knowledge.archive') OR harness_km_permission('knowledge.withdraw'))) OR {manage})"
        policies = {
            'knowledge_objects': (f"harness_km_scope(tenant_id,workspace_id) AND (harness_km_read(id) OR (latest_version_id='' AND requester_id={actor} AND {model} AND harness_km_permission('knowledge.propose')))",
                f'harness_km_scope(tenant_id,workspace_id) AND {object_write}'),
            'knowledge_versions': (f"harness_km_read(object_id,id) OR ({model} AND harness_km_permission('knowledge.propose') AND harness_km_owned(object_id) AND created_by={actor} AND harness_km_unstated(id) AND sources_json::jsonb <@ COALESCE(NULLIF(current_setting('harness.km_sources',true),''),'[]')::jsonb)",
                f"{operator} OR ({model} AND harness_km_permission('knowledge.propose') AND harness_km_owned(object_id) AND created_by={actor})"),
            'knowledge_version_states': ('EXISTS(SELECT 1 FROM knowledge_versions v WHERE v.id=version_id AND harness_km_read(v.object_id,v.id))',
                f"{operator} OR EXISTS(SELECT 1 FROM knowledge_versions v WHERE v.id=version_id AND (({model} AND harness_km_permission('knowledge.propose') AND harness_km_owned(v.object_id) AND acceptance='proposed' AND certification='none') OR ({human} AND harness_km_permission('knowledge.accept') AND harness_km_owned(v.object_id) AND acceptance IN ('accepted','refused') AND certification IN ('pending','none')) OR ({manage} AND harness_km_read(v.object_id,v.id) AND acceptance='accepted')))"),
            'knowledge_policies': ('harness_km_read(object_id)',
                f"{operator} OR ({model} AND harness_km_permission('knowledge.propose') AND harness_km_owned(object_id) AND revision=1) OR ({human} AND harness_km_permission('knowledge.policy.manage') AND harness_km_read(object_id))"),
            'knowledge_workspace_policies': ("harness_km_scope(tenant_id,workspace_id) AND (harness_km_permission('knowledge.propose') OR harness_km_permission('knowledge.policy.manage'))",
                f"harness_km_scope(tenant_id,workspace_id) AND ({operator} OR ({human} AND harness_km_permission('knowledge.policy.manage')))"),
            'knowledge_events': (f"harness_km_scope(tenant_id,workspace_id) AND (harness_km_read(object_id,version_id) OR (operation='workspace_policy_changed' AND actor_id={actor} AND harness_km_permission('knowledge.policy.manage')))",
                f'harness_km_scope(tenant_id,workspace_id) AND actor_id={actor}'),
            'knowledge_receipts': (f"harness_km_scope(tenant_id,workspace_id) AND actor_id={actor} AND ((operation='legacy_import' AND {operator}) OR (operation='workspace_policy' AND harness_km_permission('knowledge.policy.manage')) OR harness_km_read(result_json::jsonb->>'id',result_json::jsonb->>'version_id'))",
                f'harness_km_scope(tenant_id,workspace_id) AND actor_id={actor}'),
            'knowledge_outbox': (f"harness_km_scope(tenant_id,workspace_id) AND (harness_km_permission('knowledge.outbox.read') OR (payload_json::jsonb->>'actor_id'={actor} AND harness_km_read(object_id)) OR (topic='knowledge.workspace_policy_changed' AND payload_json::jsonb->>'actor_id'={actor} AND harness_km_permission('knowledge.policy.manage')))",
                "harness_km_scope(tenant_id,workspace_id) AND (harness_km_permission('knowledge.outbox.read') OR harness_km_read(object_id) OR (harness_km_permission('knowledge.policy.manage') AND topic='knowledge.workspace_policy_changed' AND object_id='workspace:' || current_setting('harness.km_workspace',true)))"),
            'knowledge_legacy_map': ('harness_km_read(object_id)', operator),
            'knowledge_validations': ('harness_km_read(object_id,version_id)',
                f"{operator} OR (harness_km_read(object_id,version_id) AND (harness_km_permission('knowledge.exploit.personal') OR harness_km_permission('knowledge.exploit.certified')))"),
        }
        for table, (read, write) in policies.items():
            quoted = prefix + '"' + table + '"'
            cursor.execute(f'ALTER TABLE {quoted} ENABLE ROW LEVEL SECURITY')
            cursor.execute(f'ALTER TABLE {quoted} FORCE ROW LEVEL SECURITY')
            for command in ('SELECT', 'INSERT', 'UPDATE', 'DELETE'):
                name = 'harness_km_' + command.lower()
                cursor.execute(f'DROP POLICY IF EXISTS {name} ON {quoted}')
                if command == 'SELECT':
                    rule = f'USING ({lookup} OR ({read}))'
                elif command == 'INSERT':
                    rule = f'WITH CHECK ({write})'
                elif command == 'UPDATE':
                    before = write
                    if table == 'knowledge_version_states':
                        before = (f"{operator} OR EXISTS(SELECT 1 FROM knowledge_versions v WHERE v.id=version_id AND "
                            f"(({human} AND harness_km_permission('knowledge.accept') AND harness_km_owned(v.object_id)) "
                            f"OR ({manage} AND harness_km_read(v.object_id,v.id) AND acceptance='accepted')))")
                    rule = f'USING ({before}) WITH CHECK ({write})'
                else:
                    rule = f'USING ({operator})'
                cursor.execute(f'CREATE POLICY {name} ON {quoted} AS RESTRICTIVE FOR {command} {rule}')
        cursor.execute(f'''CREATE OR REPLACE FUNCTION {prefix}harness_km_guard_object()
            RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path="{schema}",pg_catalog
            SET harness.km_lookup='true' AS $km$
            DECLARE v knowledge_versions%ROWTYPE; s knowledge_version_states%ROWTYPE;
              actor text:=current_setting('harness.km_actor',true);
              caller text:=current_setting('harness.km_caller',true);
            BEGIN
              IF NEW.id<>OLD.id OR NEW.tenant_id<>OLD.tenant_id OR NEW.workspace_id<>OLD.workspace_id
                OR NEW.kind<>OLD.kind OR NEW.requester_id<>OLD.requester_id OR NEW.session_id<>OLD.session_id
                OR NEW.task_id<>OLD.task_id OR NEW.created_at<>OLD.created_at THEN
                RAISE EXCEPTION 'Knowledge identity is immutable' USING ERRCODE='23514'; END IF;
              IF caller='operator' AND harness_km_permission('knowledge.migrate') THEN RETURN NEW; END IF;
              IF NEW.latest_version_id IS DISTINCT FROM OLD.latest_version_id THEN
                IF caller<>'model' OR NOT harness_km_permission('knowledge.propose') OR NEW.requester_id<>actor THEN
                  RAISE EXCEPTION 'Only the requester model may propose a version' USING ERRCODE='42501'; END IF;
                SELECT * INTO v FROM knowledge_versions WHERE id=NEW.latest_version_id AND object_id=NEW.id;
                IF NOT FOUND THEN RAISE EXCEPTION 'Invalid knowledge version head' USING ERRCODE='23514'; END IF;
              END IF;
              IF NEW.personal_version_id IS DISTINCT FROM OLD.personal_version_id AND NEW.personal_version_id IS NOT NULL THEN
                IF caller<>'human' OR NOT harness_km_permission('knowledge.accept') OR NEW.requester_id<>actor THEN
                  RAISE EXCEPTION 'Only the requester may accept a version' USING ERRCODE='42501'; END IF;
                SELECT st.* INTO s FROM knowledge_version_states st JOIN knowledge_versions ver ON ver.id=st.version_id
                  WHERE st.version_id=NEW.personal_version_id AND ver.object_id=NEW.id;
                IF NOT FOUND OR s.acceptance<>'accepted' OR s.accepted_by<>actor THEN
                  RAISE EXCEPTION 'Exact acceptance is required' USING ERRCODE='23514'; END IF;
              END IF;
              IF NEW.published_version_id IS DISTINCT FROM OLD.published_version_id THEN
                IF caller<>'human' OR NOT harness_km_permission('knowledge.review') OR
                  NOT harness_km_permission(CASE WHEN NEW.published_version_id IS NULL THEN 'knowledge.withdraw' ELSE 'knowledge.certify' END) THEN
                  RAISE EXCEPTION 'Only a steward may publish or withdraw' USING ERRCODE='42501'; END IF;
                IF NEW.published_version_id IS NOT NULL THEN
                  SELECT st.* INTO s FROM knowledge_version_states st JOIN knowledge_versions ver ON ver.id=st.version_id
                    WHERE st.version_id=NEW.published_version_id AND ver.object_id=NEW.id;
                  IF NOT FOUND OR s.acceptance<>'accepted' OR s.certification<>'certified' OR s.certified_by<>actor THEN
                    RAISE EXCEPTION 'Exact certification is required' USING ERRCODE='23514'; END IF;
                END IF;
              END IF;
              IF NEW.policy_revision<>OLD.policy_revision AND
                 (caller<>'human' OR NOT harness_km_permission('knowledge.policy.manage')) THEN
                RAISE EXCEPTION 'Policy permission is required' USING ERRCODE='42501'; END IF;
              IF NEW.lifecycle<>OLD.lifecycle AND (caller<>'human' OR NOT harness_km_permission(
                 CASE WHEN NEW.lifecycle='archived' THEN 'knowledge.archive' ELSE 'knowledge.withdraw' END)) THEN
                RAISE EXCEPTION 'Lifecycle permission is required' USING ERRCODE='42501'; END IF;
              RETURN NEW;
            END $km$''')
        cursor.execute(f'DROP TRIGGER IF EXISTS knowledge_guard_object ON {prefix}knowledge_objects')
        cursor.execute(f'''CREATE TRIGGER knowledge_guard_object BEFORE UPDATE ON {prefix}knowledge_objects
            FOR EACH ROW EXECUTE FUNCTION {prefix}harness_km_guard_object()''')
        cursor.execute(f'''CREATE OR REPLACE FUNCTION {prefix}harness_km_guard_decision()
            RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path="{schema}",pg_catalog
            SET harness.km_lookup='true' AS $km$
            DECLARE requester text; actor text:=current_setting('harness.km_actor',true);
            BEGIN
              IF NEW.version_id<>OLD.version_id THEN RAISE EXCEPTION 'Decision identity is immutable' USING ERRCODE='23514'; END IF;
              IF current_setting('harness.km_caller',true)='operator' AND harness_km_permission('knowledge.migrate') THEN RETURN NEW; END IF;
              SELECT o.requester_id INTO requester FROM knowledge_objects o JOIN knowledge_versions v ON v.object_id=o.id
                WHERE v.id=NEW.version_id;
              IF NEW.acceptance<>OLD.acceptance THEN
                IF OLD.acceptance<>'proposed' OR NEW.acceptance NOT IN ('accepted','refused') OR requester<>actor
                  OR current_setting('harness.km_caller',true)<>'human' OR NOT harness_km_permission('knowledge.accept') THEN
                  RAISE EXCEPTION 'Only exact requester acceptance is allowed' USING ERRCODE='42501'; END IF;
                IF NEW.acceptance='accepted' AND (NEW.accepted_by IS DISTINCT FROM actor OR NEW.certification<>'pending') THEN
                  RAISE EXCEPTION 'Invalid acceptance provenance' USING ERRCODE='23514'; END IF;
              ELSIF NEW.accepted_by IS DISTINCT FROM OLD.accepted_by OR NEW.accepted_at IS DISTINCT FROM OLD.accepted_at THEN
                RAISE EXCEPTION 'Acceptance provenance is immutable' USING ERRCODE='23514';
              END IF;
              IF NEW.certification IS DISTINCT FROM OLD.certification AND NEW.certification NOT IN ('pending','none') THEN
                IF NEW.acceptance<>'accepted' OR NOT harness_km_permission('knowledge.review')
                  OR current_setting('harness.km_caller',true)<>'human'
                  OR NOT harness_km_permission(CASE WHEN NEW.certification='withdrawn' THEN 'knowledge.withdraw' ELSE 'knowledge.certify' END)
                  OR NEW.certified_by IS DISTINCT FROM actor THEN
                  RAISE EXCEPTION 'Only exact steward certification is allowed' USING ERRCODE='42501'; END IF;
              ELSIF NEW.certification IS DISTINCT FROM OLD.certification AND NEW.acceptance=OLD.acceptance THEN
                RAISE EXCEPTION 'A knowledge decision cannot reset certification' USING ERRCODE='42501';
              END IF;
              RETURN NEW;
            END $km$''')
        cursor.execute(f'DROP TRIGGER IF EXISTS knowledge_guard_decision ON {prefix}knowledge_version_states')
        cursor.execute(f'''CREATE TRIGGER knowledge_guard_decision BEFORE UPDATE ON {prefix}knowledge_version_states
            FOR EACH ROW EXECUTE FUNCTION {prefix}harness_km_guard_decision()''')
