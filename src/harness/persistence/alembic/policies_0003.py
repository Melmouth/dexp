"""Frozen 0003 PostgreSQL policies; no runtime service schema imports."""

admin_tables = ('authz_meta', 'authz_profiles', 'authz_users', 'authz_assignments', 'authz_workspaces', 'authz_verification_profiles', 'authz_operations', 'authz_audit_events')
document_tables = {'conversation_documents': 'session_id', 'document_segments': 'session_id'}
reference_tables = {'object_references': 'session_id'}
background_tables = {'product_task_context': 'session_id', 'knowledge_verifications': 'session_id', 'knowledge_dependencies': 'session_id', 'product_event_audiences': None, 'knowledge_verification_keys': None}


def install_product_policies(connection):
    schema=connection.target.schema
    prefix='"'+schema+'".'
    actor="current_setting('harness.actor_id',true)"
    service="COALESCE(current_setting('harness.service_scope',true),'false')='true'"
    lookup="COALESCE(current_setting('harness.policy_lookup',true),'false')='true'"
    with connection._raw.cursor() as cursor:
        cursor.execute(f'''CREATE OR REPLACE FUNCTION {prefix}harness_workspace_allowed(target text, action text DEFAULT 'read')
          RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path="{schema}",pg_catalog
          SET harness.policy_lookup='true' AS $scope$
          DECLARE actor text:=current_setting('harness.actor_id',true); member_role text; required_permission text;
          BEGIN
            IF actor IS NULL OR actor='' OR COALESCE(current_setting('harness.workspace_id',true),'') NOT IN ('',target) THEN RETURN false; END IF;
            IF EXISTS(SELECT 1 FROM authz_workspaces WHERE id=target) THEN
              required_permission:=CASE action WHEN 'execute' THEN 'conversation.execute' WHEN 'manage' THEN 'workspace.manage' ELSE 'conversation.read' END;
              IF NOT EXISTS(SELECT 1 FROM authz_assignments a JOIN authz_users u ON u.id=a.user_id
                JOIN authz_workspaces w ON w.id=a.workspace_id JOIN authz_profiles p ON a.profile_ids::jsonb ? p.id
                WHERE a.user_id=actor AND a.workspace_id=target AND a.status='active' AND u.status='active'
                  AND w.status='active' AND p.permissions::jsonb ? required_permission) THEN RETURN false; END IF;
            END IF;
            IF NOT EXISTS(SELECT 1 FROM collab_workspaces WHERE id=target) THEN RETURN true; END IF;
            SELECT role INTO member_role FROM collab_memberships WHERE workspace_id=target AND user_id=actor AND status='active';
            RETURN COALESCE(CASE action WHEN 'manage' THEN member_role='owner' WHEN 'execute' THEN member_role IN ('analyst','curator','owner')
              ELSE member_role IN ('viewer','analyst','curator','owner') END,false);
          END $scope$''')
        cursor.execute(f'''CREATE OR REPLACE FUNCTION {prefix}harness_allowed_sources(target text)
          RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path="{schema}",pg_catalog
          SET harness.policy_lookup='true' AS $sources$
          DECLARE result jsonb; governed jsonb;
          BEGIN
            SELECT COALESCE(jsonb_agg(value),'[]'::jsonb) INTO result
            FROM jsonb_array_elements_text(COALESCE((SELECT sources_json::jsonb FROM collab_workspaces WHERE id=target),'[]'::jsonb)) s(value)
            WHERE value IN(SELECT jsonb_array_elements_text(sources_json::jsonb) FROM collab_memberships
              WHERE workspace_id=target AND user_id=current_setting('harness.actor_id',true) AND status='active');
            IF EXISTS(SELECT 1 FROM authz_workspaces WHERE id=target) THEN
              SELECT COALESCE(jsonb_agg(value),'[]'::jsonb) INTO governed FROM jsonb_array_elements_text(
                COALESCE((SELECT sources::jsonb FROM authz_workspaces WHERE id=target AND status='active'),'[]'::jsonb)) s(value)
                WHERE value IN(SELECT jsonb_array_elements_text(a.sources::jsonb) FROM authz_assignments a JOIN authz_users u ON u.id=a.user_id
                  WHERE a.workspace_id=target AND a.user_id=current_setting('harness.actor_id',true) AND a.status='active' AND u.status='active');
              IF NOT EXISTS(SELECT 1 FROM collab_workspaces WHERE id=target) THEN RETURN governed; END IF;
              SELECT COALESCE(jsonb_agg(value),'[]'::jsonb) INTO result FROM jsonb_array_elements_text(result) s(value)
                WHERE governed ? value;
            END IF;
            RETURN COALESCE(result,'[]'::jsonb);
          END $sources$''')
        cursor.execute(f'''CREATE OR REPLACE FUNCTION {prefix}harness_session_allowed(target text, editing boolean DEFAULT false, depth integer DEFAULT 0)
          RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path="{schema}",pg_catalog
          SET harness.policy_lookup='true' AS $session$
          DECLARE actor text:=current_setting('harness.actor_id',true); item record; ws record; sharing text; sources jsonb; parent text;
          BEGIN
            IF actor IS NULL OR actor='' OR depth<0 OR depth>=8 THEN RETURN false; END IF;
            SELECT * INTO item FROM sessions WHERE id=target;
            IF NOT FOUND THEN RETURN false; END IF;
            IF NOT harness_workspace_allowed(item.workspace_id,CASE WHEN editing THEN 'execute' ELSE 'read' END) THEN RETURN false; END IF;
            SELECT p.id INTO parent FROM sessions p JOIN tasks pt ON pt.session_id=p.id
              JOIN delegations d ON d.parent_task_id=pt.id JOIN tasks ct ON ct.id=d.child_task_id WHERE ct.session_id=target LIMIT 1;
            IF parent IS NOT NULL AND (NOT EXISTS(SELECT 1 FROM sessions WHERE id=parent AND status='active') OR NOT harness_session_allowed(parent,true,depth+1)) THEN RETURN false; END IF;
            SELECT * INTO ws FROM collab_workspaces WHERE id=item.workspace_id;
            IF NOT FOUND THEN
              IF NOT EXISTS(SELECT 1 FROM authz_workspaces WHERE id=item.workspace_id) THEN RETURN item.user_id=actor; END IF;
              SELECT sources_json::jsonb INTO sources FROM collab_session_scopes WHERE session_id=target;
              RETURN item.user_id=actor AND sources IS NOT NULL AND sources <@ harness_allowed_sources(item.workspace_id);
            END IF;
            IF item.user_id<>actor THEN
              SELECT role INTO sharing FROM collab_session_shares WHERE session_id=target AND user_id=actor AND status='active';
              IF sharing IS NULL OR editing AND sharing<>'contributor' THEN RETURN false; END IF;
            END IF;
            SELECT COALESCE((SELECT sources_json::jsonb FROM collab_session_scopes WHERE session_id=target),ws.sources_json::jsonb) INTO sources;
            RETURN sources <@ harness_allowed_sources(item.workspace_id);
          END $session$''')
        cursor.execute(f'''CREATE OR REPLACE FUNCTION {prefix}harness_product_admin() RETURNS boolean
          LANGUAGE sql STABLE SECURITY DEFINER SET search_path="{schema}",pg_catalog
          SET harness.policy_lookup='true' AS $admin$
          SELECT EXISTS(SELECT 1 FROM authz_assignments a JOIN authz_users u ON u.id=a.user_id
            JOIN authz_workspaces w ON w.id=a.workspace_id
            JOIN authz_profiles p ON a.profile_ids::jsonb ? p.id
            WHERE a.user_id=current_setting('harness.actor_id',true) AND u.status='active' AND a.status='active' AND w.status='active'
              AND p.permissions::jsonb ? 'product.admin') $admin$''')
        cursor.execute(f'REVOKE ALL ON FUNCTION {prefix}harness_product_admin() FROM PUBLIC')
        role=connection.target.settings.application_role
        if role:
            from psycopg2 import sql
            cursor.execute(sql.SQL('GRANT EXECUTE ON FUNCTION {}.harness_product_admin() TO {}').format(
                sql.Identifier(schema),sql.Identifier(role)))
        table_scopes={**dict.fromkeys(admin_tables),**document_tables,**reference_tables,**background_tables}
        for table,session_column in table_scopes.items():
            quoted='"'+table+'"'
            if table in admin_tables:
                own=(f'id={actor}' if table=='authz_users' else f'user_id={actor}' if table=='authz_assignments'
                    else f'actor_id={actor}' if table in ('authz_operations','authz_audit_events') else 'false')
                read=own
                write='false'
                if table=='authz_profiles':
                    read=f"EXISTS(SELECT 1 FROM authz_assignments a WHERE a.user_id={actor} AND a.status='active' AND a.profile_ids::jsonb ? authz_profiles.id)"
                elif table in ('authz_workspaces','authz_verification_profiles'):
                    column='id' if table=='authz_workspaces' else 'workspace_id'
                    read=f"EXISTS(SELECT 1 FROM authz_assignments a WHERE a.user_id={actor} AND a.status='active' AND a.workspace_id={table}.{column})"
                elif table=='authz_meta':
                    read=f"EXISTS(SELECT 1 FROM authz_users u WHERE u.id={actor} AND u.status='active')"
            elif table=='product_event_audiences':
                read=f'actor_id={actor}'
                write=f"actor_id={actor} AND EXISTS(SELECT 1 FROM events e JOIN tasks t ON t.id=e.task_id WHERE e.sequence=product_event_audiences.sequence AND t.user_id={actor})"
            elif table=='product_task_context':
                read=f'actor_id={actor} AND harness_session_allowed(session_id)'
                write=f'actor_id={actor} AND harness_session_allowed(session_id,true) AND EXISTS(SELECT 1 FROM tasks t WHERE t.id=product_task_context.task_id AND t.user_id={actor})'
            elif table=='knowledge_verification_keys':
                read=f'actor_id={actor}'
                write=f'actor_id={actor} AND EXISTS(SELECT 1 FROM knowledge_verifications v WHERE v.id=verification_id AND v.actor_id={actor})'
            elif session_column:
                read=f'harness_session_allowed({session_column})'
                write=f'harness_session_allowed({session_column},true)'
            else:read=write='false'
            for command in ('SELECT','INSERT','UPDATE','DELETE'):
                name='industrial_actor_'+command.lower()
                cursor.execute(f'DROP POLICY IF EXISTS {name} ON {prefix}{quoted}')
                allowed=read if command=='SELECT' else write
                if table in ('product_event_audiences','product_task_context','knowledge_dependencies','knowledge_verifications','knowledge_verification_keys') and command in ('UPDATE','DELETE'):
                    allowed='false'
                clause=f'{service} OR {lookup} OR ({allowed})'
                definition=f'CREATE POLICY {name} ON {prefix}{quoted} AS RESTRICTIVE FOR {command} '
                if command=='INSERT':definition+=f'WITH CHECK ({clause})'
                elif command=='SELECT' or command=='DELETE':definition+=f'USING ({clause})'
                else:definition+=f'USING ({clause}) WITH CHECK ({clause})'
                cursor.execute(definition)
        # Publication of private transport payloads is not session-sharing.
        cursor.execute(f'''CREATE OR REPLACE FUNCTION {prefix}harness_event_visible(event_sequence bigint)
          RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path="{schema}",pg_catalog
          SET harness.policy_lookup='true' AS $event$
          SELECT NOT EXISTS(SELECT 1 FROM product_event_audiences WHERE sequence=event_sequence)
           OR EXISTS(SELECT 1 FROM product_event_audiences WHERE sequence=event_sequence
                     AND actor_id=current_setting('harness.actor_id',true)) $event$''')
        cursor.execute(f'REVOKE ALL ON FUNCTION {prefix}harness_event_visible(bigint) FROM PUBLIC')
        if role:
            from psycopg2 import sql
            cursor.execute(sql.SQL('GRANT EXECUTE ON FUNCTION {}.harness_event_visible(bigint) TO {}').format(
                sql.Identifier(schema),sql.Identifier(role)))
        # Extraction jobs have their own capacity and never occupy a model
        # conversation turn merely because their parsing is still running.
        cursor.execute(f'''CREATE OR REPLACE FUNCTION {prefix}harness_active_tasks(target_actor text)
          RETURNS bigint LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path="{schema}",pg_catalog
          SET harness.policy_lookup='true' AS $tasks$
          BEGIN
            IF COALESCE(current_setting('harness.service_scope',true),'false')<>'true'
              AND (COALESCE(current_setting('harness.actor_id',true),'')=''
                OR target_actor IS NOT NULL AND target_actor<>current_setting('harness.actor_id',true))
              THEN RETURN 0; END IF;
            RETURN (SELECT count(*) FROM tasks t WHERE t.status IN ('queued','running','waiting','finalizing')
              AND (target_actor IS NULL OR t.user_id=target_actor)
              AND NOT EXISTS(SELECT 1 FROM product_task_context j WHERE j.task_id=t.id AND j.kind<>'model'));
          END $tasks$''')
        cursor.execute(f'DROP POLICY IF EXISTS industrial_event_visibility ON {prefix}events')
        cursor.execute(f'CREATE POLICY industrial_event_visibility ON {prefix}events AS RESTRICTIVE FOR SELECT '
                       f'USING ({service} OR {lookup} OR harness_event_visible(sequence))')
        for table,column in (('presentation_items','first_sequence'),('presentation_index','sequence')):
            cursor.execute(f'DROP POLICY IF EXISTS industrial_event_visibility ON {prefix}{table}')
            cursor.execute(f'CREATE POLICY industrial_event_visibility ON {prefix}{table} AS RESTRICTIVE FOR SELECT '
                f'USING ({service} OR {lookup} OR harness_event_visible({column}))')
        # A conversation can retain knowledge whose ACL changes afterwards.
        # Check the current canonical version, not a cached classification or
        # the steward's broader review authority. This also protects raw SQL
        # reads through the non-owner application role.
        cursor.execute(f'''CREATE OR REPLACE FUNCTION {prefix}harness_knowledge_session_allowed(target text)
          RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path="{schema}",pg_catalog
          SET harness.policy_lookup='true' SET harness.km_lookup='true' SET harness.namespace='{schema}' AS $knowledge$
          DECLARE d record; k record; actor text:=current_setting('harness.actor_id',true); grants jsonb; allowed jsonb;
          BEGIN
            IF actor IS NULL OR actor='' THEN RETURN false; END IF;
            FOR d IN SELECT * FROM knowledge_dependencies WHERE session_id=target LOOP
              IF d.catalog_schema !~ '^h_[a-f0-9]{{40}}$' OR d.tenant_id='' THEN RETURN false; END IF;
              SELECT COALESCE(jsonb_agg(DISTINCT permission),'[]'::jsonb) INTO grants
                FROM authz_assignments a JOIN authz_users u ON u.id=a.user_id
                JOIN authz_workspaces w ON w.id=a.workspace_id JOIN authz_profiles p ON a.profile_ids::jsonb ? p.id
                CROSS JOIN LATERAL jsonb_array_elements_text(p.permissions::jsonb) AS granted(permission)
                WHERE a.workspace_id=d.workspace_id AND a.user_id=actor AND a.status='active' AND u.status='active' AND w.status='active';
              allowed:=harness_allowed_sources(d.workspace_id);
              PERFORM set_config('harness.namespace',d.catalog_schema,true);
              EXECUTE format('SELECT o.requester_id,o.tenant_id,o.workspace_id,v.sources_json,s.acceptance,s.certification,p.policy_json
                FROM %I.knowledge_objects o JOIN %I.knowledge_versions v ON v.object_id=o.id
                JOIN %I.knowledge_version_states s ON s.version_id=v.id
                JOIN %I.knowledge_policies p ON p.object_id=o.id AND p.revision=o.policy_revision
                WHERE o.id=$1 AND v.id=$2',d.catalog_schema,d.catalog_schema,d.catalog_schema,d.catalog_schema)
                INTO k USING d.object_id,d.version_id;
              PERFORM set_config('harness.namespace','{schema}',true);
              IF k IS NULL OR k.tenant_id<>d.tenant_id OR k.workspace_id<>d.workspace_id
                OR NOT k.sources_json::jsonb <@ allowed THEN RETURN false; END IF;
              IF k.requester_id=actor AND k.acceptance='accepted' AND grants ? 'knowledge.consult' THEN CONTINUE; END IF;
              IF k.certification='certified' AND grants ? 'knowledge.consult'
                AND ((k.policy_json::jsonb->'consult') ? '*' OR (k.policy_json::jsonb->'consult') ? actor) THEN CONTINUE; END IF;
              RETURN false;
            END LOOP;
            RETURN true;
          EXCEPTION WHEN undefined_table OR invalid_schema_name OR insufficient_privilege THEN RETURN false;
          END $knowledge$''')
        cursor.execute(f'REVOKE ALL ON FUNCTION {prefix}harness_knowledge_session_allowed(text) FROM PUBLIC')
        if role:
            from psycopg2 import sql
            cursor.execute(sql.SQL('GRANT EXECUTE ON FUNCTION {}.harness_knowledge_session_allowed(text) TO {}').format(
                sql.Identifier(schema),sql.Identifier(role)))
        guarded={'sessions':'id','events':'session_id','bindings':'session_id','tasks':'session_id',
            'presentation_items':'session_id','presentation_index':'session_id','private_artifacts':'session_id',
            'frontend_usage_samples':'session_id',**{key:value for key,value in table_scopes.items() if value}}
        for table,column in guarded.items():
            cursor.execute(f'DROP POLICY IF EXISTS industrial_knowledge_visibility ON {prefix}"{table}"')
            cursor.execute(f'CREATE POLICY industrial_knowledge_visibility ON {prefix}"{table}" AS RESTRICTIVE FOR SELECT '
                f'USING ({service} OR {lookup} OR harness_knowledge_session_allowed({column}))')
