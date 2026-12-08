"""Durable memberships, explicit conversation sharing and actor-scoped source grants.

Workspace creation is an operator/configuration action, never first-user wins.
The mixin uses the ProductStore transaction adapter and works with local SQLite
and the product PostgreSQL store. A shared conversation requires access to its
whole frozen source scope; filtering only future tools cannot redact old prose.
"""
from __future__ import annotations

from dataclasses import replace
import json
from uuid import uuid4

from .permissions import ROLES, SHARE_ROLES, SessionAccess, allows, capability_allowed


def _error(code, message, status=403):
    from .store import ProductError
    return ProductError(code, message, status)


def _identifier(value):
    if (not isinstance(value, str) or not value or len(value) > 256
            or any(ord(character) < 32 for character in value)):
        raise _error('invalid_identifier', 'Identifiant invalide.', 400)
    return value


def _names(values):
    if not isinstance(values, (tuple, list, set, frozenset)) or len(values) > 1024:
        raise _error('invalid_scope', 'Le périmètre doit être une liste explicite.', 400)
    return tuple(sorted({_identifier(value) for value in values}))


def _revision(value):
    if type(value) is not int or value < 0:
        raise _error('invalid_revision', 'Révision invalide.', 400)
    return value


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


class CollaborationMixin:
    def _collaboration_init(self, db):
        for statement in (
            '''CREATE TABLE IF NOT EXISTS collab_users(
                user_id TEXT PRIMARY KEY,display_name TEXT NOT NULL,last_seen REAL NOT NULL)''',
            '''CREATE TABLE IF NOT EXISTS collab_workspaces(
                id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,revision INTEGER NOT NULL,
                sources_json TEXT NOT NULL,connections_json TEXT NOT NULL,created_at REAL NOT NULL,
                policy_version TEXT NOT NULL DEFAULT '1',UNIQUE(tenant_id,id))''',
            '''CREATE TABLE IF NOT EXISTS collab_memberships(
                workspace_id TEXT NOT NULL REFERENCES collab_workspaces(id),user_id TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('viewer','analyst','curator','owner')),
                sources_json TEXT NOT NULL,connections_json TEXT NOT NULL,
                revision INTEGER NOT NULL,status TEXT NOT NULL CHECK(status IN ('active','revoked')),
                updated_at REAL NOT NULL,PRIMARY KEY(workspace_id,user_id))''',
            '''CREATE TABLE IF NOT EXISTS collab_workspace_policies(
                workspace_id TEXT NOT NULL REFERENCES collab_workspaces(id),policy_version TEXT NOT NULL,
                sources_json TEXT NOT NULL,connections_json TEXT NOT NULL,created_at REAL NOT NULL,
                PRIMARY KEY(workspace_id,policy_version))''',
            '''CREATE TABLE IF NOT EXISTS collab_session_scopes(
                session_id TEXT PRIMARY KEY REFERENCES sessions(id),workspace_id TEXT NOT NULL,
                sources_json TEXT NOT NULL,revision INTEGER NOT NULL,created_at REAL NOT NULL)''',
            '''CREATE TABLE IF NOT EXISTS collab_session_shares(
                session_id TEXT NOT NULL REFERENCES sessions(id),user_id TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('reader','contributor')),
                revision INTEGER NOT NULL,status TEXT NOT NULL CHECK(status IN ('active','revoked')),
                updated_at REAL NOT NULL,PRIMARY KEY(session_id,user_id))''',
            '''CREATE TABLE IF NOT EXISTS collab_source_activations(
                workspace_id TEXT NOT NULL,user_id TEXT NOT NULL,session_id TEXT NOT NULL DEFAULT '',source_id TEXT NOT NULL,
                revision INTEGER NOT NULL,membership_revision INTEGER NOT NULL,
                expires_at REAL NOT NULL,status TEXT NOT NULL CHECK(status IN ('active','revoked')),
                PRIMARY KEY(workspace_id,user_id,session_id,source_id),
                FOREIGN KEY(workspace_id,user_id) REFERENCES collab_memberships(workspace_id,user_id))''',
            '''CREATE TABLE IF NOT EXISTS collab_audit_events(
                id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,actor_user_id TEXT NOT NULL,
                operation TEXT NOT NULL,resource_id TEXT NOT NULL,revision INTEGER NOT NULL,
                created_at REAL NOT NULL)''',
            'CREATE INDEX IF NOT EXISTS collab_member_user ON collab_memberships(user_id,status)',
            'CREATE INDEX IF NOT EXISTS collab_share_user ON collab_session_shares(user_id,status)',
            'CREATE INDEX IF NOT EXISTS collab_tasks_session ON tasks(session_id)',
        ):
            db.execute(statement)

    @staticmethod
    def _workspace_row(db, workspace_id):
        if getattr(db, '_write_scope', None) == 'product':
            db.lock_resources([('workspace', workspace_id)], shared=True)
        return db.execute('SELECT * FROM collab_workspaces WHERE id=?', (workspace_id,)).fetchone()

    @staticmethod
    def _member_row(db, workspace_id, user_id):
        if getattr(db, '_write_scope', None) == 'product':
            db.lock_resources([('workspace', workspace_id)], shared=True)
        return db.execute('SELECT * FROM collab_memberships WHERE workspace_id=? AND user_id=?',
                          (workspace_id, user_id)).fetchone()

    @staticmethod
    def _lock_workspace(db, workspace_id, *, exclusive=True):
        # A row mark also requires UPDATE RLS and would hide ACL rows from an
        # ordinary member. Shared/exclusive advisory locks serialize membership
        # changes without treating a read as permission to mutate the workspace.
        if getattr(db, 'is_postgres', False):
            db.lock_resources([('workspace', workspace_id)], shared=not exclusive)
            if db.execute('SELECT id FROM collab_workspaces WHERE id=?', (workspace_id,)).fetchone() is None:
                raise _error('workspace_not_managed', 'Cet espace doit être initialisé par un administrateur.', 409)
            return
        # SQLite retains BEGIN IMMEDIATE and its original single writer.
        cursor = db.execute('UPDATE collab_workspaces SET revision=revision WHERE id=?', (workspace_id,))
        if cursor.rowcount != 1:
            raise _error('workspace_not_managed', 'Cet espace doit être initialisé par un administrateur.', 409)

    def _collab_audit(self, db, workspace_id, actor, operation, resource, revision):
        db.execute('INSERT INTO collab_audit_events VALUES(?,?,?,?,?,?,?)',
                   (uuid4().hex, workspace_id, actor, operation, resource, revision, self.clock()))

    def collaboration_enabled(self, workspace_id):
        with self.read_db() as db:
            return self._workspace_row(db, workspace_id) is not None

    def observe_identity(self, principal):
        """Trusted identity display data, never a grant or a model assertion."""
        user_id = _identifier(principal.user_id)
        name = principal.display_name
        if not isinstance(name, str) or not name.strip() or len(name) > 256 or any(ord(c) < 32 for c in name):
            raise _error('invalid_identity_name', 'Nom d’affichage de l’identité invalide.', 400)
        observed=self.clock()
        with self.read_db() as db:
            existing=db.execute('SELECT display_name,last_seen FROM collab_users WHERE user_id=?',(user_id,)).fetchone()
        if existing and existing['display_name']==name.strip() and observed-existing['last_seen']<60:
            return
        with self.db() as db:
            db.execute('INSERT INTO collab_users VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE '
                       'SET display_name=excluded.display_name,last_seen=excluded.last_seen',
                       (user_id, name.strip(), observed))

    @staticmethod
    def _display_name(db, user_id):
        row = db.execute('SELECT display_name FROM collab_users WHERE user_id=?', (user_id,)).fetchone()
        return row['display_name'] if row else None

    def ensure_workspace(self, workspace_id, tenant_id, owner_user_id, *, sources=None, connections=None,
                         policy_version='1'):
        """Trusted bootstrap. Repeating it never reinstates a revoked member."""
        workspace_id, tenant_id, owner_user_id = map(_identifier, (workspace_id, tenant_id, owner_user_id))
        configured_sources, configured_connections = sources is not None, connections is not None
        sources, connections = _names(sources or ()), _names(connections or ())
        policy_version = _identifier(policy_version)
        with self.db() as db:
            previous = self._workspace_row(db, workspace_id)
            if previous:
                if previous['tenant_id'] != tenant_id:
                    raise _error('workspace_tenant_conflict', 'L’identité entreprise de cet espace est différente.', 409)
                next_sources = _json(sources) if configured_sources else previous['sources_json']
                next_connections = _json(connections) if configured_connections else previous['connections_json']
                if ((next_sources, next_connections, policy_version)
                        != (previous['sources_json'], previous['connections_json'], previous['policy_version'])):
                    raise _error('workspace_configuration_conflict',
                                 'La configuration diffère de la version enregistrée ; une réconciliation administrateur est nécessaire.', 409)
                return dict(previous) | {'created': False}
            inserted = db.execute('INSERT INTO collab_workspaces VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING',
                                  (workspace_id, tenant_id, 1, _json(sources), _json(connections), self.clock(), policy_version))
            if inserted.rowcount != 1:
                previous = self._workspace_row(db, workspace_id)
                if previous['tenant_id'] != tenant_id:
                    raise _error('workspace_tenant_conflict', 'L’identité entreprise de cet espace est différente.', 409)
                if ((previous['sources_json'], previous['connections_json'], previous['policy_version'])
                        != (_json(sources), _json(connections), policy_version)):
                    raise _error('workspace_configuration_conflict', 'Une autre configuration a initialisé cet espace.', 409)
                return dict(previous) | {'created': False}
            db.execute('INSERT INTO collab_memberships VALUES(?,?,?,?,?,?,?,?)',
                       (workspace_id, owner_user_id, 'owner', _json(sources), _json(connections), 1, 'active', self.clock()))
            db.execute('INSERT INTO collab_workspace_policies VALUES(?,?,?,?,?)',
                       (workspace_id, policy_version, _json(sources), _json(connections), self.clock()))
            self._collab_audit(db, workspace_id, owner_user_id, 'workspace.bootstrap', workspace_id, 1)
            return dict(self._workspace_row(db, workspace_id)) | {'created': True}

    def reconcile_workspace_configuration(self, workspace_id, tenant_id, actor_user_id, *, sources,
                                           connections, policy_version, expected_revision):
        """Explicit operator/configuration CAS. Never mounted as a chat tool.

        Bootstrap and running replicas cannot replace a persisted declaration.
        A changed declaration requires a new policy version and invalidates all
        temporary activations without expanding any existing member grant.
        """
        sources, connections = _names(sources), _names(connections)
        policy_version, expected_revision = _identifier(policy_version), _revision(expected_revision)
        with self.db() as db:
            self._lock_workspace(db, workspace_id)
            workspace, _ = self._authorize_workspace(db, workspace_id, actor_user_id, 'workspace.manage')
            if workspace['tenant_id'] != tenant_id:
                raise _error('workspace_tenant_conflict', 'Cet espace appartient à une autre entreprise.', 409)
            if workspace['revision'] != expected_revision:
                raise _error('workspace_revision_conflict', 'La configuration de cet espace a changé.', 409)
            next_sources, next_connections = _json(sources), _json(connections)
            known = db.execute('SELECT sources_json,connections_json FROM collab_workspace_policies '
                               'WHERE workspace_id=? AND policy_version=?', (workspace_id, policy_version)).fetchone()
            if known and (known['sources_json'], known['connections_json']) != (next_sources, next_connections):
                raise _error('workspace_policy_version_immutable', 'Cette version de politique décrit déjà un autre périmètre.', 409)
            changed = (next_sources, next_connections) != (workspace['sources_json'], workspace['connections_json'])
            if changed and policy_version == workspace['policy_version']:
                raise _error('workspace_policy_version_required', 'Une modification de périmètre exige une nouvelle version de politique.', 409)
            if not changed and policy_version == workspace['policy_version']:
                return dict(workspace)
            revision = expected_revision + 1
            if known is None:
                db.execute('INSERT INTO collab_workspace_policies VALUES(?,?,?,?,?)',
                           (workspace_id, policy_version, next_sources, next_connections, self.clock()))
            db.execute('UPDATE collab_workspaces SET sources_json=?,connections_json=?,policy_version=?,revision=? WHERE id=? AND revision=?',
                       (next_sources, next_connections, policy_version, revision, workspace_id, expected_revision))
            db.execute("UPDATE collab_source_activations SET status='revoked' WHERE workspace_id=?", (workspace_id,))
            self._collab_audit(db, workspace_id, actor_user_id, 'workspace.configuration', workspace_id, revision)
            return dict(self._workspace_row(db, workspace_id))

    def _authorize_workspace(self, db, workspace_id, user_id, action):
        workspace = self._workspace_row(db, workspace_id)
        member = self._member_row(db, workspace_id, user_id)
        if workspace is None or member is None or member['status'] != 'active' or not allows(member['role'], action):
            raise _error('workspace_permission_denied', 'Vous n’avez pas les droits nécessaires dans cet espace.')
        return workspace, member

    def authorize_workspace(self, workspace_id, user_id, action='workspace.read'):
        with self.read_db() as db:
            workspace, member = self._authorize_workspace(db, workspace_id, user_id, action)
            result = {'tenant_id': workspace['tenant_id'], 'workspace_id': workspace_id,
                      'user_id': user_id, 'role': member['role'], 'revision': member['revision'],
                      'workspace_revision': workspace['revision'], 'policy_version': workspace['policy_version']}
            if member['role'] == 'owner':
                result.update(configured_sources=json.loads(workspace['sources_json']),
                              configured_connections=json.loads(workspace['connections_json']))
            return result

    def source_scope(self, workspace_id, user_id):
        with self.read_db() as db:
            workspace, member = self._authorize_workspace(db, workspace_id, user_id, 'workspace.read')
            return tuple(sorted(set(json.loads(workspace['sources_json'])) & set(json.loads(member['sources_json']))))

    def effective_workspace(self, workspace, user):
        """The static configuration remains the upper permission/source bound."""
        if not getattr(workspace, 'managed', False):
            return workspace
        user_id = user.user_id if hasattr(user, 'user_id') else _identifier(user)
        with self.read_db() as db:
            managed, member = self._authorize_workspace(db, workspace.id, user_id, 'workspace.read')
            configured_tenant = getattr(workspace, 'tenant_id', managed['tenant_id'])
            if managed['tenant_id'] != configured_tenant:
                raise _error('workspace_tenant_conflict', 'Cet espace n’appartient pas à l’entreprise attendue.', 409)
            if workspace.policy_version != managed['policy_version']:
                raise _error('workspace_configuration_conflict', 'Ce serveur utilise une ancienne politique de l’espace.', 409)
            sources = tuple(sorted(set(workspace.sources) & set(json.loads(member['sources_json']))
                                   & set(json.loads(managed['sources_json']))))
            capabilities = tuple(cap for cap in workspace.capabilities
                                 if member['role'] != 'viewer' or cap in {'read', 'legacy'})
            return replace(workspace, sources=sources, capabilities=capabilities)

    def members(self, workspace_id, actor_user_id):
        with self.db() as db:
            workspace, actor = self._authorize_workspace(db, workspace_id, actor_user_id, 'conversation.share')
            rows = db.execute('SELECT * FROM collab_memberships WHERE workspace_id=? ORDER BY user_id',
                              (workspace_id,)).fetchall()
            if actor['role'] == 'owner':
                return [self._member_public(row) | {'display_name': self._display_name(db, row['user_id'])} for row in rows]
            allowed = set(json.loads(actor['sources_json'])) & set(json.loads(workspace['sources_json']))
            return [self._member_public(row) | {
                'sources': sorted(set(json.loads(row['sources_json'])) & allowed), 'connections': [],
                'display_name': self._display_name(db, row['user_id'])}
                for row in rows if row['status'] == 'active']

    @staticmethod
    def _member_public(row):
        return {key: row[key] for key in ('workspace_id', 'user_id', 'role', 'revision', 'status')} | {
            'sources': json.loads(row['sources_json']), 'connections': json.loads(row['connections_json'])}

    def set_member(self, workspace_id, actor_user_id, user_id, role, *, sources, connections=(),
                   expected_revision=0, active=True):
        user_id = _identifier(user_id)
        if not isinstance(role, str) or role not in ROLES or type(active) is not bool:
            raise _error('invalid_membership', 'Rôle ou état de membre invalide.', 400)
        expected_revision = _revision(expected_revision)
        sources, connections = _names(sources), _names(connections)
        with self.db() as db:
            self._lock_workspace(db, workspace_id)
            workspace, _ = self._authorize_workspace(db, workspace_id, actor_user_id, 'workspace.manage')
            if not set(sources) <= set(json.loads(workspace['sources_json'])) or not set(connections) <= set(json.loads(workspace['connections_json'])):
                raise _error('membership_scope_denied', 'Le périmètre demandé dépasse celui de l’espace.')
            current = self._member_row(db, workspace_id, user_id)
            revision = current['revision'] if current else 0
            if revision != expected_revision:
                raise _error('membership_revision_conflict', 'Les droits ont changé ; actualisez avant de réessayer.', 409)
            if current and current['status'] == 'active' and current['role'] == 'owner' and (not active or role != 'owner'):
                owners = db.execute("SELECT count(*) FROM collab_memberships WHERE workspace_id=? AND role='owner' AND status='active'",
                                    (workspace_id,)).fetchone()[0]
                if owners <= 1:
                    raise _error('last_workspace_owner', 'Un espace doit conserver au moins un propriétaire.', 409)
            revision += 1
            status = 'active' if active else 'revoked'
            if current:
                db.execute('UPDATE collab_memberships SET role=?,sources_json=?,connections_json=?,revision=?,status=?,updated_at=? '
                           'WHERE workspace_id=? AND user_id=? AND revision=?',
                           (role, _json(sources), _json(connections), revision, status, self.clock(), workspace_id, user_id, expected_revision))
            else:
                db.execute('INSERT INTO collab_memberships VALUES(?,?,?,?,?,?,?,?)',
                           (workspace_id, user_id, role, _json(sources), _json(connections), revision, status, self.clock()))
            db.execute("UPDATE collab_source_activations SET status='revoked' WHERE workspace_id=? AND user_id=?", (workspace_id, user_id))
            db.execute('UPDATE collab_workspaces SET revision=revision+1 WHERE id=?', (workspace_id,))
            self._collab_audit(db, workspace_id, actor_user_id, 'membership.update', user_id, revision)
            return self._member_public(self._member_row(db, workspace_id, user_id)) | {
                'display_name': self._display_name(db, user_id)}

    def authorize_capability(self, workspace_id, user_id, capability, arguments=None, *, source_scope=None,
                             configured_sources=None, configured_policy_version=None):
        industrial=None
        if hasattr(self,'admin'):
            industrial=self.admin.require(user_id,workspace_id,'conversation.execute')
            self.admin.require(user_id,workspace_id,'connection.use')
            if capability.name.removeprefix('legacy.') in ('access.activate','access.deactivate','preprod_activate','preprod_deactivate'):
                self.admin.require(user_id,workspace_id,'source.activate')
            elif not capability.read_only and capability.permission!='knowledge.propose' and capability.mutation_class!='artifact':
                self.admin.require(user_id,workspace_id,'workspace.manage')
        with self.db() as db:
            if self._workspace_row(db, workspace_id) is None:
                if industrial is None:return True
                configured=set(industrial['workspace'].sources)
                allowed=configured & set(industrial['sources'])
                policy_version=industrial['workspace'].policy_version
            else:
                workspace, member = self._authorize_workspace(db, workspace_id, user_id, 'conversation.execute')
                if not capability_allowed(member['role'], capability):
                    raise _error('capability_role_denied', 'Votre rôle ne permet pas cette action.')
                configured = set(json.loads(workspace['sources_json']))
                allowed = configured & set(json.loads(member['sources_json']))
                if industrial is not None:allowed &= set(industrial['sources'])
                policy_version=workspace['policy_version']
            if configured_policy_version is not None and configured_policy_version != policy_version:
                raise _error('workspace_configuration_conflict', 'Ce serveur utilise une ancienne politique de l’espace.', 409)
            if configured_sources is not None:
                # A rolling worker may still have a wider catalog/runtime than
                # the latest declaration. Its source surface is also a bound.
                runtime_sources = set(_names(configured_sources))
                configured |= runtime_sources
                allowed &= runtime_sources
            if source_scope is not None:
                allowed &= set(_names(source_scope))
            if configured - allowed:
                # Catalogs, relationship paths, annotation enrichment, evidence
                # and raw connector graphs share a workspace store. A parameter
                # named db is not proof that their whole result is source-scoped.
                # Until an isolated read view is available, only direct SQL on
                # one explicit connector and actor-scoped access controls are
                # admitted. This rule applies to every registered tool by default.
                name = capability.name.removeprefix('legacy.')
                arguments = arguments or {}
                if name in {'access.status', 'access.activate', 'access.deactivate',
                            'preprod_status', 'preprod_activate', 'preprod_deactivate'}:
                    return True
                key = 'source' if name == 'data.query' else 'db' if name == 'execute_sql' else None
                if key is None or not isinstance(arguments.get(key), str) or arguments[key] not in allowed:
                    raise _error('capability_source_scope_denied',
                                 'Cet outil consulte un périmètre plus large que vos sources autorisées.')
            return True

    def can_use_connection(self, user_id, workspace_id, connection_id):
        if hasattr(self,'admin'):
            effective=self.admin.require(user_id,workspace_id,'connection.use')
            if connection_id not in effective['connections']:
                raise _error('connection_scope_denied','Cette connexion n’est pas autorisée dans votre périmètre.')
        with self.db() as db:
            return self._connection_scope_in_db(db,user_id,workspace_id,connection_id)

    def _connection_scope_in_db(self,db,user_id,workspace_id,connection_id):
        """Preserve collaboration ceilings on the caller's existing transaction."""
        workspace = self._workspace_row(db, workspace_id)
        if workspace is None:
            return True
        workspace, member = self._authorize_workspace(db, workspace_id, user_id, 'connection.use')
        if (connection_id not in json.loads(workspace['connections_json'])
                or connection_id not in json.loads(member['connections_json'])):
            raise _error('connection_scope_denied', 'Cette connexion n’est pas autorisée dans votre périmètre.')
        return True

    def _record_session_scope(self, db, session_id, workspace_id, actor_user_id):
        managed = self._workspace_row(db, workspace_id)
        if managed is None:
            if hasattr(self,'admin'):
                effective=self.admin.require(actor_user_id,workspace_id,'conversation.execute')
                db.execute('INSERT INTO collab_session_scopes VALUES(?,?,?,?,?)',
                    (session_id,workspace_id,_json(effective['sources']),1,self.clock()))
            return
        _, member = self._authorize_workspace(db, workspace_id, actor_user_id, 'conversation.create')
        sources = sorted(set(json.loads(member['sources_json'])) & set(json.loads(managed['sources_json'])))
        db.execute('INSERT INTO collab_session_scopes VALUES(?,?,?,?,?)',
                   (session_id, workspace_id, _json(sources), 1, self.clock()))

    def _session_access(self, db, row, user_id, *, write=False, _ancestors=(), iam_in_transaction=None):
        if row['id'] in _ancestors or len(_ancestors) >= 8:
            raise _error('delegation_scope_invalid', 'La portée de cette délégation est invalide.', 409)
        parent = db.execute('''SELECT p.* FROM sessions p JOIN tasks pt ON pt.session_id=p.id
            JOIN delegations d ON d.parent_task_id=pt.id JOIN tasks ct ON ct.id=d.child_task_id
            WHERE ct.session_id=?''', (row['id'],)).fetchone()
        if parent is not None:
            # Losing access to the parent also revokes a delegated reader's
            # access to its files and observations. Owning the internal child
            # session is not a new independent sharing permission.
            if parent['status'] != 'active':
                raise _error('not_found', 'Conversation introuvable.', 404)
            self._session_access(db, parent, user_id, write=True, _ancestors=(*_ancestors, row['id']),
                                 iam_in_transaction=iam_in_transaction)
        workspace = self._workspace_row(db, row['workspace_id'])
        industrial=((iam_in_transaction(db,user_id,row['workspace_id'],'conversation.execute' if write else 'conversation.read')
                     if iam_in_transaction is not None else
                     self.admin.require(user_id,row['workspace_id'],'conversation.execute' if write else 'conversation.read'))
                    if hasattr(self,'admin') else None)
        owner = row['user_id'] == user_id
        if workspace is None:
            if not owner:
                raise _error('not_found', 'Conversation introuvable.', 404)
            binding = db.execute('SELECT content FROM bindings WHERE id=?', (row['binding_id'],)).fetchone()
            bound_actor = json.loads(binding['content']).get('user_id') if binding else None
            sources=()
            if industrial:
                scope=db.execute('SELECT sources_json FROM collab_session_scopes WHERE session_id=?',(row['id'],)).fetchone()
                sources=tuple(json.loads(scope['sources_json'])) if scope else tuple(industrial['workspace'].sources)
                if not set(sources)<=set(industrial['sources']):
                    raise _error('session_source_scope_denied','Vos droits actuels ne couvrent pas les sources de cette conversation.')
            return SessionAccess(row['workspace_id'], row['user_id'], user_id, 'owner', sources, 0, bound_actor != user_id)
        _, member = self._authorize_workspace(db, row['workspace_id'], user_id,
                                               'conversation.execute' if write else 'workspace.read')
        share = None if owner else db.execute("SELECT * FROM collab_session_shares WHERE session_id=? AND user_id=? AND status='active'",
                                             (row['id'], user_id)).fetchone()
        if not owner and (share is None or write and share['role'] != 'contributor'):
            raise _error('not_found', 'Conversation introuvable.', 404)
        scope = db.execute('SELECT sources_json FROM collab_session_scopes WHERE session_id=?', (row['id'],)).fetchone()
        # Historical conversations lack exact item-level ACL metadata. Require
        # the full workspace scope rather than pretending to redact old prose.
        sources = set(json.loads(scope['sources_json'] if scope else workspace['sources_json']))
        allowed = set(json.loads(member['sources_json'])) & set(json.loads(workspace['sources_json']))
        if industrial:
            allowed &= set(industrial['sources'])
        if not sources <= allowed:
            raise _error('session_source_scope_denied', 'Vos droits actuels ne couvrent pas les sources de cette conversation.')
        binding = db.execute('SELECT content FROM bindings WHERE id=?', (row['binding_id'],)).fetchone()
        bound_actor = json.loads(binding['content']).get('user_id') if binding else None
        return SessionAccess(row['workspace_id'], row['user_id'], user_id,
                             'owner' if owner else share['role'], tuple(sorted(sources)), member['revision'],
                             bound_actor != user_id, share['revision'] if share else 0, member['role'])

    def _visible_session_row(self, db, session_id, user_id, *, include_deleted=False, iam_in_transaction=None):
        row = db.execute('SELECT * FROM sessions WHERE id=?', (session_id,)).fetchone()
        if row is None or row['status'] != 'active' and not include_deleted:
            raise _error('not_found', 'Conversation introuvable.', 404)
        self._session_access(db, row, user_id, iam_in_transaction=iam_in_transaction)
        return row

    def _visible_sessions_rows(self, db, user_id, workspace_ids):
        rows = db.execute('''SELECT s.* FROM sessions s WHERE s.status='active' AND NOT EXISTS(
            SELECT 1 FROM tasks c JOIN delegations d ON d.child_task_id=c.id WHERE c.session_id=s.id)
            AND (s.user_id=? OR EXISTS(SELECT 1 FROM collab_session_shares h
                WHERE h.session_id=s.id AND h.user_id=? AND h.status='active')) ORDER BY s.created_at DESC''',
                          (user_id, user_id)).fetchall()
        result = []
        for row in rows:
            if row['workspace_id'] not in workspace_ids:
                continue
            try:
                self._session_access(db, row, user_id)
            except Exception as error:
                from .store import ProductError
                if isinstance(error, ProductError):
                    continue
                raise
            result.append(row)
        return result

    def authorize_session(self, session_id, user_id, *, write=False):
        with self.read_db() as db:
            row = db.execute("SELECT * FROM sessions WHERE id=? AND status='active'", (session_id,)).fetchone()
            if row is None:
                raise _error('not_found', 'Conversation introuvable.', 404)
            return self._session_access(db, row, user_id, write=write).to_dict()

    def file_session_scope(self, session_id, user_id):
        """An internal delegated reader sees its authorized parent's files."""
        with self.read_db() as db:
            row = self._visible_session_row(db, session_id, user_id)
            seen = set()
            while True:
                if row['id'] in seen or len(seen) >= 8:
                    raise _error('delegation_scope_invalid', 'La portée de cette délégation est invalide.', 409)
                seen.add(row['id'])
                parent = db.execute('''SELECT p.* FROM sessions p JOIN tasks pt ON pt.session_id=p.id
                    JOIN delegations d ON d.parent_task_id=pt.id JOIN tasks ct ON ct.id=d.child_task_id
                    WHERE ct.session_id=?''', (row['id'],)).fetchone()
                if parent is None:
                    return row['id']
                self._session_access(db, parent, user_id, write=True)
                row = parent

    def require_actor_binding(self, session_id, actor_user_id, *, db=None):
        if db is None:
            with self.db() as connection:
                return self.require_actor_binding(session_id, actor_user_id, db=connection)
        row = db.execute("SELECT * FROM sessions WHERE id=? AND status='active'", (session_id,)).fetchone()
        if row is None:
            raise _error('not_found', 'Conversation introuvable.', 404)
        access = self._session_access(db, row, actor_user_id, write=True)
        binding = db.execute('SELECT content FROM bindings WHERE id=?', (row['binding_id'],)).fetchone()
        if not binding or json.loads(binding['content']).get('user_id') != actor_user_id or access.requires_own_binding:
            raise _error('actor_binding_required', 'Choisissez votre propre connexion avant de poursuivre cette conversation.', 409)
        return access.to_dict()

    def share_session(self, session_id, actor_user_id, user_id, role, *, expected_revision=0, active=True):
        user_id = _identifier(user_id)
        if not isinstance(role, str) or role not in SHARE_ROLES or type(active) is not bool:
            raise _error('invalid_share', 'Droit de partage invalide.', 400)
        if hasattr(self,'admin'):
            with self.read_db() as scope_db:
                scoped=scope_db.execute('SELECT workspace_id FROM sessions WHERE id=?',(session_id,)).fetchone()
            if scoped:
                self.admin.require(actor_user_id,scoped['workspace_id'],'conversation.share')
            if active and hasattr(self,'knowledge_authority'):
                self.knowledge_authority.authorize_share(session_id,actor_user_id,user_id,role=role)
        expected_revision = _revision(expected_revision)
        with self.db() as db:
            row = db.execute("SELECT * FROM sessions WHERE id=? AND status='active'", (session_id,)).fetchone()
            if row is None or row['user_id'] != actor_user_id or user_id == actor_user_id:
                raise _error('conversation_share_denied', 'Seul le créateur peut gérer le partage de sa conversation.')
            self._lock_workspace(db, row['workspace_id'], exclusive=False)
            workspace, _ = self._authorize_workspace(db, row['workspace_id'], actor_user_id, 'conversation.share')
            self._session_access(db, row, actor_user_id)
            target = self._member_row(db, row['workspace_id'], user_id)
            if active and (target is None or target['status'] != 'active'):
                raise _error('share_member_unavailable', 'Le destinataire doit être un membre actif de cet espace.')
            scope = db.execute('SELECT sources_json FROM collab_session_scopes WHERE session_id=?', (session_id,)).fetchone()
            if scope is None:
                sources = json.loads(workspace['sources_json'])
                db.execute('INSERT INTO collab_session_scopes VALUES(?,?,?,?,?)',
                           (session_id, row['workspace_id'], _json(sources), 1, self.clock()))
            else:
                sources = json.loads(scope['sources_json'])
            if active and not set(sources) <= set(json.loads(target['sources_json'])):
                raise _error('share_source_scope_denied', 'Le destinataire n’a pas accès à toutes les sources de cette conversation.')
            if active and role == 'contributor' and not allows(target['role'], 'conversation.execute'):
                raise _error('share_role_denied', 'Le rôle de ce membre ne permet pas de contribuer.')
            current = db.execute('SELECT * FROM collab_session_shares WHERE session_id=? AND user_id=?',
                                 (session_id, user_id)).fetchone()
            if (current['revision'] if current else 0) != expected_revision:
                raise _error('share_revision_conflict', 'Le partage a changé ; actualisez avant de réessayer.', 409)
            revision = expected_revision + 1
            status = 'active' if active else 'revoked'
            if current:
                db.execute('UPDATE collab_session_shares SET role=?,revision=?,status=?,updated_at=? WHERE session_id=? AND user_id=? AND revision=?',
                           (role, revision, status, self.clock(), session_id, user_id, expected_revision))
            else:
                db.execute('INSERT INTO collab_session_shares VALUES(?,?,?,?,?,?)',
                           (session_id, user_id, role, revision, status, self.clock()))
            self._collab_audit(db, row['workspace_id'], actor_user_id, 'conversation.share', session_id, revision)
            self._event(db, session_id, 'session.sharing.updated', {'revision': revision})
            return {'session_id': session_id, 'user_id': user_id, 'role': role, 'revision': revision,
                    'status': status, 'display_name': self._display_name(db, user_id)}

    def session_shares(self, session_id, actor_user_id):
        with self.db() as db:
            row = self._visible_session_row(db, session_id, actor_user_id)
            if row['user_id'] != actor_user_id:
                raise _error('conversation_share_denied', 'Seul le créateur peut consulter les droits de partage.')
            return [dict(row) | {'display_name': self._display_name(db, row['user_id'])}
                    for row in db.execute('SELECT session_id,user_id,role,revision,status FROM collab_session_shares WHERE session_id=? ORDER BY user_id', (session_id,)).fetchall()]

    def leave_session(self, session_id, user_id, *, expected_revision):
        """A recipient revokes their own share without deleting the conversation."""
        expected_revision = _revision(expected_revision)
        with self.db() as db:
            if self.is_postgres:
                # The recipient may have lost a source grant. Resolve only the
                # workspace of their own share; never read hidden history/title.
                header = db.execute('SELECT harness_recipient_workspace(?)', (session_id,)).fetchone()
                workspace_id = header[0] if header else None
                if workspace_id is None:
                    raise _error('not_found', 'Partage introuvable.', 404)
            else:
                session = db.execute("SELECT * FROM sessions WHERE id=? AND status='active'", (session_id,)).fetchone()
                if session is None or session['user_id'] == user_id:
                    raise _error('not_found', 'Partage introuvable.', 404)
                workspace_id = session['workspace_id']
            self._lock_workspace(db, workspace_id, exclusive=False)
            self._authorize_workspace(db, workspace_id, user_id, 'workspace.read')
            share = db.execute('SELECT * FROM collab_session_shares WHERE session_id=? AND user_id=?',
                               (session_id, user_id)).fetchone()
            if share is None:
                raise _error('not_found', 'Partage introuvable.', 404)
            if share['revision'] != expected_revision:
                raise _error('share_revision_conflict', 'Le partage a changé ; actualisez avant de réessayer.', 409)
            if share['status'] == 'revoked':
                return {'session_id': session_id, 'user_id': user_id, 'role': share['role'],
                        'status': 'revoked', 'revision': share['revision']}
            revision = expected_revision + 1
            changed = db.execute("UPDATE collab_session_shares SET status='revoked',revision=?,updated_at=? "
                       'WHERE session_id=? AND user_id=? AND revision=?',
                       (revision, self.clock(), session_id, user_id, expected_revision))
            if changed.rowcount != 1:
                raise _error('share_revision_conflict', 'Le partage a changé ; actualisez avant de réessayer.', 409)
            self._collab_audit(db, workspace_id, user_id, 'conversation.leave', session_id, revision)
            self._event(db, session_id, 'session.sharing.updated', {'revision': revision})
            return {'session_id': session_id, 'user_id': user_id, 'role': share['role'],
                    'status': 'revoked', 'revision': revision}

    def _activation_actor(self, db, workspace_id, user_id, session_id):
        workspace, member = self._authorize_workspace(db, workspace_id, user_id, 'source.activate')
        if session_id:
            _identifier(session_id)
            row = self._visible_session_row(db, session_id, user_id)
            if row['workspace_id'] != workspace_id:
                raise _error('source_activation_scope_denied', 'Cette conversation appartient à un autre espace.')
            self.require_actor_binding(session_id, user_id, db=db)
        return workspace, member

    def activate_source(self, workspace_id, user_id, source_id, *, ttl_seconds=300, expected_revision=0, session_id=''):
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 3600:
            raise _error('source_activation_ttl_invalid', 'La durée doit être comprise entre 1 et 3600 secondes.', 400)
        source_id, expected_revision = _identifier(source_id), _revision(expected_revision)
        with self.db() as db:
            self._lock_workspace(db, workspace_id)
            workspace, member = self._activation_actor(db, workspace_id, user_id, session_id)
            if source_id not in set(json.loads(workspace['sources_json'])) & set(json.loads(member['sources_json'])):
                raise _error('source_scope_denied', 'Cette source n’appartient pas à votre périmètre.')
            current = db.execute('SELECT * FROM collab_source_activations WHERE workspace_id=? AND user_id=? AND session_id=? AND source_id=?',
                                 (workspace_id, user_id, session_id, source_id)).fetchone()
            if (current['revision'] if current else 0) != expected_revision:
                raise _error('source_activation_revision_conflict', 'L’autorisation temporaire a changé.', 409)
            revision, expiry = expected_revision + 1, self.clock() + ttl_seconds
            if current:
                db.execute("UPDATE collab_source_activations SET revision=?,membership_revision=?,expires_at=?,status='active' WHERE workspace_id=? AND user_id=? AND session_id=? AND source_id=?",
                           (revision, member['revision'], expiry, workspace_id, user_id, session_id, source_id))
            else:
                db.execute('INSERT INTO collab_source_activations VALUES(?,?,?,?,?,?,?,?)',
                           (workspace_id, user_id, session_id, source_id, revision, member['revision'], expiry, 'active'))
            self._collab_audit(db, workspace_id, user_id, 'source.activate', source_id, revision)
            return {'source_id': source_id, 'revision': revision, 'expires_at': expiry, 'active': True}

    def set_source_activations(self, workspace_id, user_id, sources, *, active, ttl_seconds=300, session_id=''):
        """Atomic legacy gate, retaining separate per-actor/source revisions.

        A model-facing activation still uses runtime idempotence and consent.
        This method is the trusted server effect, not another model tool.
        """
        sources = _names(sources)
        if type(active) is not bool or type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 3600:
            raise _error('source_activation_ttl_invalid', 'Durée ou état d’activation invalide.', 400)
        with self.db() as db:
            self._lock_workspace(db, workspace_id)
            workspace, member = self._activation_actor(db, workspace_id, user_id, session_id)
            allowed = set(json.loads(workspace['sources_json'])) & set(json.loads(member['sources_json']))
            if not set(sources) <= allowed:
                raise _error('source_scope_denied', 'Cette source n’appartient pas à votre périmètre.')
            for source_id in sources:
                current = db.execute('SELECT revision FROM collab_source_activations '
                                     'WHERE workspace_id=? AND user_id=? AND session_id=? AND source_id=?',
                                     (workspace_id, user_id, session_id, source_id)).fetchone()
                revision = current['revision'] + 1 if current else 1
                expiry = self.clock() + ttl_seconds if active else self.clock()
                status = 'active' if active else 'revoked'
                if current:
                    db.execute('UPDATE collab_source_activations SET revision=?,membership_revision=?,expires_at=?,status=? '
                               'WHERE workspace_id=? AND user_id=? AND session_id=? AND source_id=?',
                               (revision, member['revision'], expiry, status, workspace_id, user_id, session_id, source_id))
                else:
                    db.execute('INSERT INTO collab_source_activations VALUES(?,?,?,?,?,?,?,?)',
                               (workspace_id, user_id, session_id, source_id, revision, member['revision'], expiry, status))
                self._collab_audit(db, workspace_id, user_id,
                                   'source.activate' if active else 'source.deactivate', source_id, revision)

    def source_activation(self, workspace_id, user_id, source_id, *, session_id=''):
        with self.read_db() as db:
            workspace, member = self._activation_actor(db, workspace_id, user_id, session_id)
            row = db.execute('SELECT * FROM collab_source_activations WHERE workspace_id=? AND user_id=? AND session_id=? AND source_id=?',
                             (workspace_id, user_id, session_id, source_id)).fetchone()
            allowed = set(json.loads(workspace['sources_json'])) & set(json.loads(member['sources_json']))
            return {'source_id': source_id, 'revision': row['revision'] if row else 0,
                    'expires_at': row['expires_at'] if row else None,
                    'active': bool(row and row['status'] == 'active' and row['expires_at'] > self.clock()
                                   and row['membership_revision'] == member['revision'] and source_id in allowed)}

    def deactivate_source(self, workspace_id, user_id, source_id, *, expected_revision, session_id=''):
        expected_revision = _revision(expected_revision)
        with self.db() as db:
            self._lock_workspace(db, workspace_id)
            self._activation_actor(db, workspace_id, user_id, session_id)
            cursor = db.execute("UPDATE collab_source_activations SET status='revoked',revision=revision+1 WHERE workspace_id=? AND user_id=? AND session_id=? AND source_id=? AND revision=?",
                                (workspace_id, user_id, session_id, source_id, expected_revision))
            if cursor.rowcount != 1:
                raise _error('source_activation_revision_conflict', 'L’autorisation temporaire a changé.', 409)
            self._collab_audit(db, workspace_id, user_id, 'source.deactivate', source_id, expected_revision + 1)
            return {'source_id': source_id, 'revision': expected_revision + 1, 'active': False}
