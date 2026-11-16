"""Versioned conversation outputs and their provenance."""
import json

from alembic import context

revision = '0005_conversation_artifacts'
down_revision = '0004_catalog_maintenance'
branch_labels = None
depends_on = None


def _add_artifact_schema(execute, integer):
    for column in (
        'task_id TEXT REFERENCES tasks(id)', 'path TEXT', 'media_type TEXT', 'path_version ' + integer,
        'source_document_id TEXT REFERENCES conversation_documents(id)',
        'source_artifact_id TEXT REFERENCES private_artifacts(id)', 'source_sha256 TEXT',
    ):
        execute('ALTER TABLE private_artifacts ADD COLUMN ' + column)
    execute('CREATE INDEX artifact_session_path ON private_artifacts(session_id,path,created_at,id)')
    execute('CREATE UNIQUE INDEX artifact_path_version ON private_artifacts(session_id,path,path_version)')


_SYSTEM_PROFILES = "SELECT id,permissions FROM authz_profiles WHERE system=1 AND id IN ('user','admin')"


def _grant_document_permissions(execute, rows, marker):
    # Built-in profiles are immutable. Custom profiles remain explicit.
    for profile, previous in rows:
        permissions = sorted(set(json.loads(previous)) | {'document.write', 'document.render'})
        execute(f'UPDATE authz_profiles SET permissions={marker} WHERE id={marker}',
                (json.dumps(permissions, separators=(',', ':')), profile))


def upgrade():
    from harness.persistence.connection import migration_context
    from harness.persistence.revisions import baseline_for, contract_for

    adapter = context.config.attributes['adapter']
    logical, _ = baseline_for(adapter.target.logical_name)
    postgres = getattr(adapter, 'is_postgres', False)
    previous = getattr(adapter, 'schema_guard', None)
    if hasattr(adapter, 'schema_guard'):
        adapter.schema_guard = None
    try:
        with migration_context():
            from harness.persistence.alembic.fence_0005 import replace_fence
            replace_fence(adapter)
            values = contract_for(adapter.target)
            if postgres:
                with adapter._raw.cursor() as cursor:
                    if logical == 'product.sqlite3':
                        _add_artifact_schema(cursor.execute, 'BIGINT')
                        cursor.execute(_SYSTEM_PROFILES)
                        _grant_document_permissions(cursor.execute, cursor.fetchall(), '%s')
                    cursor.execute('UPDATE harness_schema_contracts SET baseline_sha256=%s,revision=%s WHERE id=1',
                                   (values[2], revision))
                adapter._primary.clear()
                adapter._generated.clear()
            else:
                execute = adapter.core.exec_driver_sql
                if logical == 'product.sqlite3':
                    _add_artifact_schema(execute, 'INTEGER')
                    _grant_document_permissions(execute, execute(_SYSTEM_PROFILES).fetchall(), '?')
                execute('UPDATE harness_schema_contracts SET baseline_sha256=?,revision=? WHERE id=1',
                        (values[2], revision))
    finally:
        if hasattr(adapter, 'schema_guard'):
            adapter.schema_guard = previous


def downgrade():
    raise RuntimeError('Document provenance requires a verified forward migration')
