"""Product row security, installed only by the explicit state migration.

Policies reflect existing memberships and frozen conversation scopes. They do
not grant a connection, source or native account. Source database privileges
remain separate from the product's relational state.
"""
from __future__ import annotations

import re


def install_product_policies(connection):
    from harness.persistence.connection import _MIGRATING
    if not _MIGRATING.get():
        raise ValueError('Product policies require an explicit migration')
    schema = connection.target.schema
    if not re.fullmatch(r'h_[a-f0-9]{40}', schema):
        raise ValueError('Invalid product authority')
    prefix = '"' + schema + '".'
    # SECURITY DEFINER functions expose booleans/aggregate capacity only. Their
    # local lookup flag permits reading ACL rows without recursive RLS; it is
    # restored automatically on function return and never admits a write.
    options = (f'LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path="{schema}",pg_catalog '
               "SET harness.policy_lookup='true'")
    functions = {
        'harness_workspace_allowed(target text, action text DEFAULT \'read\')': f'''
        DECLARE actor text := current_setting('harness.actor_id',true); member_role text;
        BEGIN
          IF actor IS NULL OR actor='' THEN RETURN false; END IF;
          IF COALESCE(current_setting('harness.workspace_id',true),'') NOT IN ('',target) THEN RETURN false; END IF;
          IF NOT EXISTS(SELECT 1 FROM collab_workspaces WHERE id=target) THEN RETURN true; END IF;
          SELECT role INTO member_role FROM collab_memberships
            WHERE workspace_id=target AND user_id=actor AND status='active';
          RETURN COALESCE(CASE action WHEN 'manage' THEN member_role='owner'
            WHEN 'execute' THEN member_role IN ('analyst','curator','owner')
            ELSE member_role IN ('viewer','analyst','curator','owner') END,false);
        END''',
        'harness_allowed_sources(target text)': '''
        DECLARE result jsonb;
        BEGIN
          SELECT COALESCE(jsonb_agg(value),'[]'::jsonb) INTO result
          FROM jsonb_array_elements_text(COALESCE((SELECT sources_json::jsonb FROM collab_workspaces WHERE id=target),'[]'::jsonb)) s(value)
          WHERE value IN (SELECT jsonb_array_elements_text(sources_json::jsonb) FROM collab_memberships
            WHERE workspace_id=target AND user_id=current_setting('harness.actor_id',true) AND status='active');
          RETURN COALESCE(result,'[]'::jsonb);
        END''',
        'harness_session_header(target text)': '''
        DECLARE owner_id text; ws text;
        BEGIN
          SELECT user_id,workspace_id INTO owner_id,ws FROM sessions WHERE id=target;
          RETURN COALESCE(owner_id=current_setting('harness.actor_id',true)
            AND harness_workspace_allowed(ws,'execute'),false);
        END''',
        'harness_new_session_visible(target text, owner_id text, ws text)': '''
        BEGIN
          RETURN owner_id=current_setting('harness.actor_id',true)
            AND harness_workspace_allowed(ws,'execute')
            AND NOT EXISTS(SELECT 1 FROM sessions WHERE id=target);
        END''',
        'harness_new_scope_visible(target text)': '''
        BEGIN
          RETURN harness_session_header(target)
            AND NOT EXISTS(SELECT 1 FROM collab_session_scopes WHERE session_id=target);
        END''',
        'harness_recipient_workspace(target text)': '''
        DECLARE result text;
        BEGIN
          SELECT s.workspace_id INTO result FROM sessions s
            JOIN collab_session_shares sharing ON sharing.session_id=s.id
            WHERE s.id=target AND s.status='active'
              AND s.user_id<>current_setting('harness.actor_id',true)
              AND sharing.user_id=current_setting('harness.actor_id',true)
              AND harness_workspace_allowed(s.workspace_id);
          RETURN result;
        END''',
        'harness_session_allowed(target text, editing boolean DEFAULT false, depth integer DEFAULT 0)': '''
        DECLARE actor text := current_setting('harness.actor_id',true); item record;
          ws record; membership record; sharing text; sources jsonb; parent text;
        BEGIN
          IF actor IS NULL OR actor='' OR depth<0 OR depth>=8 THEN RETURN false; END IF;
          SELECT * INTO item FROM sessions WHERE id=target;
          IF NOT FOUND THEN RETURN false; END IF;
          IF NOT harness_workspace_allowed(item.workspace_id,CASE WHEN editing THEN 'execute' ELSE 'read' END) THEN RETURN false; END IF;
          SELECT p.id INTO parent FROM sessions p JOIN tasks pt ON pt.session_id=p.id
            JOIN delegations d ON d.parent_task_id=pt.id JOIN tasks ct ON ct.id=d.child_task_id
            WHERE ct.session_id=target LIMIT 1;
          IF parent IS NOT NULL AND (NOT EXISTS(SELECT 1 FROM sessions WHERE id=parent AND status='active')
              OR NOT harness_session_allowed(parent,true,depth+1)) THEN RETURN false; END IF;
          SELECT * INTO ws FROM collab_workspaces WHERE id=item.workspace_id;
          IF NOT FOUND THEN RETURN item.user_id=actor; END IF;
          IF item.user_id<>actor THEN
            SELECT role INTO sharing FROM collab_session_shares
              WHERE session_id=target AND user_id=actor AND status='active';
            IF sharing IS NULL OR editing AND sharing<>'contributor' THEN RETURN false; END IF;
          END IF;
          SELECT COALESCE((SELECT sources_json::jsonb FROM collab_session_scopes WHERE session_id=target),ws.sources_json::jsonb) INTO sources;
          RETURN sources <@ harness_allowed_sources(item.workspace_id);
        END''',
        'harness_binding_allowed(target text, native_only boolean DEFAULT false)': '''
        DECLARE item record;
        BEGIN
          SELECT * INTO item FROM bindings WHERE id=target;
          IF NOT FOUND THEN RETURN false; END IF;
          RETURN harness_session_allowed(item.session_id) AND
            (NOT native_only OR item.content::jsonb->>'user_id'=current_setting('harness.actor_id',true));
        END''',
        'harness_dispatch_lease_valid(target text, lease_owner text, lease_generation bigint, observed_at double precision)': '''
        BEGIN
          RETURN EXISTS(SELECT 1 FROM task_dispatch d
            JOIN tasks t ON t.id=d.task_id JOIN sessions s ON s.id=t.session_id
            JOIN bindings b ON b.id=t.binding_id
            WHERE d.task_id=target AND d.session_id=t.session_id
              AND d.owner=lease_owner AND d.generation=lease_generation
              AND d.status='running' AND d.expires_at>observed_at AND d.cancel_requested=0
              AND t.user_id=current_setting('harness.actor_id',true)
              AND b.content::jsonb->>'user_id'=current_setting('harness.actor_id',true)
              AND b.session_id=t.session_id AND t.binding_id=s.binding_id
              AND s.status='active' AND t.status IN ('queued','running','waiting','finalizing')
              AND harness_session_allowed(t.session_id,true));
        END''',
        'harness_active_tasks(target_actor text)': '''
        DECLARE result bigint;
        BEGIN
          IF COALESCE(current_setting('harness.service_scope',true),'false')<>'true'
            AND (COALESCE(current_setting('harness.actor_id',true),'')=''
              OR target_actor IS NOT NULL AND target_actor<>current_setting('harness.actor_id',true))
            THEN RETURN 0; END IF;
          SELECT count(*) INTO result FROM tasks WHERE status IN ('queued','running','waiting','finalizing')
            AND (target_actor IS NULL OR user_id=target_actor);
          RETURN result;
        END''',
    }
    returns = {'harness_allowed_sources': 'jsonb', 'harness_active_tasks': 'bigint',
               'harness_recipient_workspace': 'text'}
    with connection._raw.cursor() as cursor:
        for declaration, body in functions.items():
            name = declaration.split('(')[0]
            cursor.execute(f'CREATE OR REPLACE FUNCTION {prefix}{declaration} RETURNS '
                           f'{returns.get(name,"boolean")} {options} AS $policy$ {body} $policy$')
        cursor.execute('SELECT tablename FROM pg_tables WHERE schemaname=%s', (schema,))
        tables = {row[0] for row in cursor.fetchall()}
        service = "COALESCE(current_setting('harness.service_scope',true),'false')='true'"
        lookup = "COALESCE(current_setting('harness.policy_lookup',true),'false')='true'"
        actor = "current_setting('harness.actor_id',true)"
        native_login_owner = (f'user_id={actor} AND '
            "COALESCE(current_setting('harness.workspace_id',true),'') IN ('',workspace_id)")
        read_session = 'harness_session_allowed(session_id)'
        edit_session = 'harness_session_allowed(session_id,true)'
        # A recipient may leave after losing a source grant. They can publish
        # only that exact metadata notification, never content or a tool result.
        leave_event = (f"events.type='session.sharing.updated' AND events.task_id IS NULL AND EXISTS("
            f"SELECT 1 FROM collab_session_shares s WHERE s.session_id=events.session_id "
            f"AND s.user_id={actor} AND s.status='revoked' "
            "AND events.payload::jsonb=jsonb_build_object('revision',s.revision))")
        # Submission may enqueue its own task atomically, but never read a
        # coordinator's principal/checkpoint or modify a claimed lease.
        dispatch_insert = (
            f"task_dispatch.status='queued' AND task_dispatch.owner IS NULL "
            "AND task_dispatch.generation=0 AND task_dispatch.expires_at=0 "
            "AND task_dispatch.checkpoint IS NULL AND task_dispatch.cancel_requested=0 "
            f"AND task_dispatch.context::jsonb->'principal'->>'user_id'={actor} "
            "AND EXISTS(SELECT 1 FROM tasks t JOIN sessions s ON s.id=t.session_id "
            "JOIN bindings b ON b.id=t.binding_id "
            "WHERE t.id=task_dispatch.task_id AND t.session_id=task_dispatch.session_id "
            f"AND t.user_id={actor} AND t.status='queued' AND s.status='active' "
            "AND t.binding_id=s.binding_id "
            f"AND b.content::jsonb->>'user_id'={actor} "
            "AND b.session_id=t.session_id AND harness_session_allowed(t.session_id,true))")
        policies = {
            # STABLE ACL lookups cannot see a tuple created by this very
            # INSERT..RETURNING. The bounded fresh-row branch does not apply
            # to existing/historical rows, including owners with revoked scope.
            'sessions': ('harness_session_allowed(id) OR harness_new_session_visible(id,user_id,workspace_id)',
                         f"(user_id={actor} AND harness_workspace_allowed(workspace_id,'execute')) OR harness_session_allowed(id,true)"),
            'collab_workspaces': ('harness_workspace_allowed(id)', "harness_workspace_allowed(id,'manage')"),
            'collab_memberships': ('harness_workspace_allowed(workspace_id)', "harness_workspace_allowed(workspace_id,'manage')"),
            'collab_workspace_policies': ('harness_workspace_allowed(workspace_id)', "harness_workspace_allowed(workspace_id,'manage')"),
            'collab_session_scopes': (read_session + ' OR (harness_new_scope_visible(session_id) AND sources_json::jsonb <@ harness_allowed_sources(workspace_id))',
                                      'harness_session_header(session_id) AND sources_json::jsonb <@ harness_allowed_sources(workspace_id)'),
            'collab_session_shares': (f'{read_session} OR user_id={actor}',
                                    f"harness_session_header(session_id) OR (user_id={actor} AND status='revoked')"),
            'collab_source_activations': (f'user_id={actor} AND harness_workspace_allowed(workspace_id)',
                                         f'user_id={actor} AND harness_workspace_allowed(workspace_id,\'execute\')'),
            'collab_audit_events': ('harness_workspace_allowed(workspace_id)', f'actor_user_id={actor} AND harness_workspace_allowed(workspace_id)'),
            'bindings': (read_session, f"content::jsonb->>'user_id'={actor} AND {edit_session}"),
            'tasks': (read_session, f'user_id={actor} AND {edit_session}'),
            'task_dispatch': ('false', dispatch_insert),
            'events': (read_session, f'({edit_session}) OR ({leave_event})'),
            'decisions': (f'user_id={actor} AND {read_session}', f'user_id={actor} AND {edit_session}'),
            'conversation_titles': (read_session, 'harness_session_header(session_id)'),
            'frontend_commands': (f'user_id={actor} AND {read_session}', f'user_id={actor} AND harness_session_header(session_id)'),
            'frontend_usage_samples': (f'user_id={actor} AND {read_session}', f'user_id={actor} AND {edit_session}'),
            'presentation_items': (read_session, read_session), 'presentation_index': (read_session, read_session),
            'private_artifacts': (read_session, edit_session),
            'provider_logins': (f'user_id={actor}', f'user_id={actor}'),
            'native_login_dispatch': (native_login_owner,
                                      f'({native_login_owner}) AND cancel_requested=1'),
            'native_session_state': ('harness_binding_allowed(binding_id,true)', 'harness_binding_allowed(binding_id,true)'),
            'revoked_users': (f'user_id={actor}', 'false'),
            'meta': ("key='schema_version' OR (key LIKE 'presentation_index_sequence:%' AND harness_session_allowed(substr(key,29)))",
                     "key LIKE 'presentation_index_sequence:%' AND harness_session_allowed(substr(key,29))"),
            'collab_users': (f'user_id={actor} OR EXISTS(SELECT 1 FROM collab_memberships m WHERE m.user_id=collab_users.user_id AND harness_workspace_allowed(m.workspace_id))',
                             f'user_id={actor}'),
        }
        # Cross-session relationships inherit both sides' visibility.
        policies['delegations'] = (
            'EXISTS(SELECT 1 FROM tasks t WHERE t.id=parent_task_id AND harness_session_allowed(t.session_id)) '
            'AND EXISTS(SELECT 1 FROM tasks t WHERE t.id=child_task_id AND harness_session_allowed(t.session_id))',
            'EXISTS(SELECT 1 FROM tasks t WHERE t.id=parent_task_id AND harness_session_allowed(t.session_id,true))')
        for table in sorted(tables - {'harness_state_migrations', 'harness_schema_contracts', 'alembic_version'}):
            quoted = '"' + table.replace('"', '""') + '"'
            selector, check = policies.get(table, ('false', 'false'))
            cursor.execute(f'ALTER TABLE {prefix}{quoted} ENABLE ROW LEVEL SECURITY')
            cursor.execute(f'ALTER TABLE {prefix}{quoted} FORCE ROW LEVEL SECURITY')
            cursor.execute(f'DROP POLICY IF EXISTS harness_actor ON {prefix}{quoted}')
            cursor.execute(f'CREATE POLICY harness_actor ON {prefix}{quoted} AS RESTRICTIVE '
                           f'USING ({service} OR {lookup} OR ({selector})) WITH CHECK ({service} OR ({check}))')
            # WITH CHECK does not restrict DELETE, and SELECT visibility must
            # not accidentally become permission to mutate a shared row.
            update_check = ('harness_session_allowed(id,true)' if table == 'sessions' else check)
            if table in {'events', 'collab_audit_events', 'frontend_usage_samples', 'task_dispatch'}:
                update_check = 'false'
            for command in ('UPDATE', 'DELETE'):
                policy = 'harness_actor_' + command.lower()
                command_check = update_check
                if table == 'collab_session_shares' and command == 'UPDATE':
                    # OLD may still be active; WITH CHECK above constrains the
                    # NEW recipient row to revoked. Requiring OLD revoked would
                    # silently filter the user's first self-withdrawal.
                    command_check = f'harness_session_header(session_id) OR user_id={actor}'
                if table == 'native_login_dispatch':
                    command_check = native_login_owner if command == 'UPDATE' else 'false'
                cursor.execute(f'DROP POLICY IF EXISTS {policy} ON {prefix}{quoted}')
                cursor.execute(f'CREATE POLICY {policy} ON {prefix}{quoted} AS RESTRICTIVE FOR {command} '
                               f'USING ({service} OR ({command_check}))')
        # Identity/provenance is not a mutable collaboration permission. These
        # constraints also hold for trusted runtime jobs using the application
        # identity; only the separate table-owning operator may repair history.
        cursor.execute(f'''CREATE OR REPLACE FUNCTION {prefix}harness_guard_identity()
            RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
            SET search_path="{schema}",pg_catalog SET harness.policy_lookup='true' AS $guard$
            DECLARE operator_identity boolean; actual_workspace text; historical boolean; conservative jsonb;
            BEGIN
              SELECT pg_has_role(session_user,c.relowner,'MEMBER') INTO operator_identity
                FROM pg_class c WHERE c.oid=TG_RELID;
              IF operator_identity THEN
                IF TG_OP='DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
              END IF;
              IF TG_TABLE_NAME='sessions' THEN
                IF (NEW.id,NEW.user_id,NEW.workspace_id,NEW.created_at)
                    IS DISTINCT FROM (OLD.id,OLD.user_id,OLD.workspace_id,OLD.created_at) THEN
                  RAISE EXCEPTION 'Conversation identity is immutable' USING ERRCODE='23514';
                END IF;
              ELSIF TG_TABLE_NAME='collab_session_scopes' THEN
                IF TG_OP='DELETE' THEN
                  RAISE EXCEPTION 'Frozen source scope cannot be removed' USING ERRCODE='23514';
                END IF;
                IF TG_OP='UPDATE' AND (NEW.session_id,NEW.workspace_id,NEW.created_at)
                    IS DISTINCT FROM (OLD.session_id,OLD.workspace_id,OLD.created_at) THEN
                  RAISE EXCEPTION 'Source scope identity is immutable' USING ERRCODE='23514';
                END IF;
                SELECT workspace_id INTO actual_workspace FROM sessions WHERE id=NEW.session_id;
                IF actual_workspace IS NULL OR actual_workspace<>NEW.workspace_id THEN
                  RAISE EXCEPTION 'Source scope belongs to another conversation' USING ERRCODE='23514';
                END IF;
                SELECT EXISTS(SELECT 1 FROM events WHERE session_id=NEW.session_id)
                    OR EXISTS(SELECT 1 FROM tasks WHERE session_id=NEW.session_id)
                    OR EXISTS(SELECT 1 FROM bindings WHERE session_id=NEW.session_id) INTO historical;
                IF TG_OP='UPDATE' AND historical AND NEW IS DISTINCT FROM OLD THEN
                  RAISE EXCEPTION 'Historical source scope is immutable' USING ERRCODE='23514';
                END IF;
                IF TG_OP='INSERT' AND historical THEN
                  SELECT sources_json::jsonb INTO conservative FROM collab_workspaces WHERE id=actual_workspace;
                  IF conservative IS NULL OR NEW.sources_json::jsonb<>conservative THEN
                    RAISE EXCEPTION 'Historical scope requires complete workspace provenance' USING ERRCODE='23514';
                  END IF;
                END IF;
              ELSIF TG_TABLE_NAME='native_login_dispatch'
                  AND COALESCE(current_setting('harness.service_scope',true),'false')<>'true' THEN
                IF TG_OP<>'UPDATE' OR NEW.cancel_requested<>1
                    OR NEW.status<>(CASE WHEN OLD.status='queued' THEN 'cancelled' ELSE OLD.status END)
                    OR (to_jsonb(NEW)-ARRAY['cancel_requested','status','updated_at'])
                       IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['cancel_requested','status','updated_at']) THEN
                  RAISE EXCEPTION 'Native authentication accepts cancellation only' USING ERRCODE='23514';
                END IF;
              END IF;
              RETURN NEW;
            END $guard$''')
        cursor.execute(f'REVOKE ALL ON FUNCTION {prefix}harness_guard_identity() FROM PUBLIC')
        for table, operations in (('sessions','UPDATE'),('collab_session_scopes','INSERT OR UPDATE OR DELETE'),
                                  ('native_login_dispatch','INSERT OR UPDATE OR DELETE')):
            cursor.execute(f'DROP TRIGGER IF EXISTS harness_immutable_identity ON {prefix}"{table}"')
            cursor.execute(f'CREATE TRIGGER harness_immutable_identity BEFORE {operations} ON {prefix}"{table}" '
                           f'FOR EACH ROW EXECUTE FUNCTION {prefix}harness_guard_identity()')
        role = connection.target.settings.application_role
        for declaration in functions:
            types = {'harness_workspace_allowed': 'text,text', 'harness_allowed_sources': 'text',
                     'harness_session_header': 'text', 'harness_session_allowed': 'text,boolean,integer',
                     'harness_new_session_visible': 'text,text,text', 'harness_new_scope_visible': 'text',
                     'harness_recipient_workspace': 'text',
                     'harness_dispatch_lease_valid': 'text,text,bigint,double precision',
                     'harness_binding_allowed': 'text,boolean', 'harness_active_tasks': 'text'}
            name = declaration.split('(')[0]
            identity = prefix + name + '(' + types[name] + ')'
            cursor.execute(f'REVOKE ALL ON FUNCTION {identity} FROM PUBLIC')
            if role:
                quoted_role = '"' + role.replace('"', '""') + '"'
                cursor.execute(f'GRANT EXECUTE ON FUNCTION {identity} TO {quoted_role}')
