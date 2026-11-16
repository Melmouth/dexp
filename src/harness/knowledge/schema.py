"""Explicit 0.8 catalogue schema; installation belongs to state migration."""
from __future__ import annotations


SCHEMA_SQL = (
    '''CREATE TABLE IF NOT EXISTS knowledge_objects(
        id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('annotation','relation')), requester_id TEXT NOT NULL,
        session_id TEXT NOT NULL, task_id TEXT NOT NULL, latest_version_id TEXT NOT NULL,
        personal_version_id TEXT, published_version_id TEXT, state_revision INTEGER NOT NULL,
        policy_revision INTEGER NOT NULL, lifecycle TEXT NOT NULL CHECK(lifecycle IN ('active','withdrawn','archived')),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS knowledge_versions(
        id TEXT PRIMARY KEY, object_id TEXT NOT NULL REFERENCES knowledge_objects(id),
        revision TEXT NOT NULL, parent_version_id TEXT, category TEXT NOT NULL,
        content_json TEXT NOT NULL, scope_json TEXT NOT NULL, sources_json TEXT NOT NULL,
        provenance_json TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
        UNIQUE(object_id,id))''',
    '''CREATE TABLE IF NOT EXISTS knowledge_version_states(
        version_id TEXT PRIMARY KEY REFERENCES knowledge_versions(id),
        acceptance TEXT NOT NULL CHECK(acceptance IN ('proposed','accepted','refused')),
        certification TEXT NOT NULL CHECK(certification IN ('none','pending','certified','rejected','withdrawn')),
        accepted_by TEXT, accepted_at TEXT, certified_by TEXT, certified_at TEXT, reason TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS knowledge_policies(
        object_id TEXT NOT NULL REFERENCES knowledge_objects(id), revision INTEGER NOT NULL,
        policy_json TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(object_id,revision))''',
    '''CREATE TABLE IF NOT EXISTS knowledge_workspace_policies(
        tenant_id TEXT NOT NULL,workspace_id TEXT NOT NULL,revision INTEGER NOT NULL,
        policy_json TEXT NOT NULL,created_by TEXT NOT NULL,created_at TEXT NOT NULL,
        PRIMARY KEY(tenant_id,workspace_id,revision))''',
    '''CREATE TABLE IF NOT EXISTS knowledge_events(
        id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,workspace_id TEXT NOT NULL,
        object_id TEXT NOT NULL,actor_id TEXT NOT NULL,operation TEXT NOT NULL,
        state_revision INTEGER NOT NULL,version_id TEXT NOT NULL,authz_revision TEXT NOT NULL,
        payload_json TEXT NOT NULL,created_at TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS knowledge_receipts(
        tenant_id TEXT NOT NULL,workspace_id TEXT NOT NULL,actor_id TEXT NOT NULL,
        idempotency_key TEXT NOT NULL,operation TEXT NOT NULL,fingerprint TEXT NOT NULL,
        result_json TEXT NOT NULL,created_at TEXT NOT NULL,
        PRIMARY KEY(tenant_id,workspace_id,actor_id,idempotency_key))''',
    '''CREATE TABLE IF NOT EXISTS knowledge_outbox(
        id TEXT PRIMARY KEY,event_id TEXT NOT NULL REFERENCES knowledge_events(id),
        tenant_id TEXT NOT NULL,workspace_id TEXT NOT NULL,object_id TEXT NOT NULL,
        topic TEXT NOT NULL,payload_json TEXT NOT NULL,created_at TEXT NOT NULL,
        delivered_at TEXT,UNIQUE(event_id))''',
    '''CREATE TABLE IF NOT EXISTS knowledge_legacy_map(
        legacy_kind TEXT NOT NULL,legacy_id TEXT NOT NULL,object_id TEXT NOT NULL REFERENCES knowledge_objects(id),
        PRIMARY KEY(legacy_kind,legacy_id))''',
    '''CREATE TABLE IF NOT EXISTS knowledge_validations(
        id TEXT PRIMARY KEY,object_id TEXT NOT NULL REFERENCES knowledge_objects(id),
        version_id TEXT NOT NULL REFERENCES knowledge_versions(id),report_json TEXT NOT NULL,
        scope_json TEXT NOT NULL,source_state_json TEXT NOT NULL,created_at TEXT NOT NULL)''',
    'CREATE INDEX IF NOT EXISTS knowledge_objects_scope ON knowledge_objects(tenant_id,workspace_id,requester_id)',
    'CREATE INDEX IF NOT EXISTS knowledge_objects_session ON knowledge_objects(session_id,requester_id)',
    'CREATE INDEX IF NOT EXISTS knowledge_versions_object ON knowledge_versions(object_id,created_at,id)',
    'CREATE INDEX IF NOT EXISTS knowledge_outbox_pending ON knowledge_outbox(delivered_at,created_at,id)',
)


def install_schema(connection):
    """Called by explicit migrations, or a raw local domain-test connection."""
    for statement in SCHEMA_SQL:
        connection.execute(statement)
    # The migration adapter translates these guards for PostgreSQL as it does
    # the existing immutable relation-revision guards.
    for table in ('knowledge_versions', 'knowledge_policies', 'knowledge_events', 'knowledge_validations'):
        for action in ('UPDATE', 'DELETE'):
            connection.execute(f'''CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()}
                BEFORE {action} ON {table}
                BEGIN SELECT RAISE(ABORT,'Knowledge history is immutable'); END''')
    connection.execute('''CREATE TRIGGER IF NOT EXISTS knowledge_object_identity_immutable
        BEFORE UPDATE ON knowledge_objects WHEN NEW.id<>OLD.id OR NEW.tenant_id<>OLD.tenant_id
          OR NEW.workspace_id<>OLD.workspace_id OR NEW.kind<>OLD.kind OR NEW.requester_id<>OLD.requester_id
          OR NEW.session_id<>OLD.session_id OR NEW.task_id<>OLD.task_id OR NEW.created_at<>OLD.created_at
        BEGIN SELECT RAISE(ABORT,'Knowledge identity is immutable'); END''')
