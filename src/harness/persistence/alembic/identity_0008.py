"""Frozen identity schema. Credentials are service-only, never model-owned data."""
REVISION = '0008_product_identity'
PRODUCT_SQL = (
    """CREATE TABLE identity_auth_config(tenant_id TEXT PRIMARY KEY,mode TEXT NOT NULL
        CHECK(mode IN ('local','oidc')),revision INTEGER NOT NULL)""",
    """CREATE TABLE product_identities(user_id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,
        display_name TEXT NOT NULL,status TEXT NOT NULL CHECK(status IN ('active','disabled')),
        credential_admin INTEGER NOT NULL DEFAULT 0 CHECK(credential_admin IN (0,1)),
        revision INTEGER NOT NULL,created_at REAL NOT NULL)""",
    """CREATE TABLE local_credentials(user_id TEXT PRIMARY KEY REFERENCES product_identities(user_id),
        tenant_id TEXT NOT NULL,username TEXT NOT NULL,normalized_username TEXT NOT NULL,
        password_hash TEXT NOT NULL,credential_version INTEGER NOT NULL,
        force_change INTEGER NOT NULL CHECK(force_change IN (0,1)),UNIQUE(tenant_id,normalized_username))""",
    """CREATE TABLE oidc_identity_links(tenant_id TEXT NOT NULL,issuer TEXT NOT NULL,subject TEXT NOT NULL,
        user_id TEXT NOT NULL REFERENCES product_identities(user_id),PRIMARY KEY(tenant_id,issuer,subject))""",
    """CREATE TABLE local_auth_tokens(token_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES product_identities(user_id),
        tenant_id TEXT NOT NULL,credential_version INTEGER NOT NULL,issued_at REAL NOT NULL,expires_at REAL NOT NULL)""",
    "CREATE INDEX local_auth_tokens_user ON local_auth_tokens(tenant_id,user_id)",
    """CREATE TABLE identity_login_limits(tenant_id TEXT NOT NULL,bucket TEXT NOT NULL,
        attempts INTEGER NOT NULL,expires_at REAL NOT NULL,PRIMARY KEY(tenant_id,bucket))""",
    """CREATE TABLE identity_operations(tenant_id TEXT NOT NULL,actor_id TEXT NOT NULL,key TEXT NOT NULL,
        input_hash TEXT NOT NULL,secret_hash TEXT,result TEXT NOT NULL,PRIMARY KEY(tenant_id,actor_id,key))""",
    """CREATE TABLE identity_audit(id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,actor_id TEXT NOT NULL,
        action TEXT NOT NULL,user_id TEXT NOT NULL,created_at REAL NOT NULL)""",
)
TABLES = ('identity_auth_config','product_identities','local_credentials','oidc_identity_links',
          'local_auth_tokens','identity_login_limits','identity_operations','identity_audit')


def upgrade(adapter):
    from harness.persistence.connection import migration_context
    from harness.persistence.revisions import baseline_for, contract_for
    from .fence_0008 import replace_fence
    canonical, _ = baseline_for(adapter.target.logical_name)
    previous = getattr(adapter, 'schema_guard', None)
    if hasattr(adapter, 'schema_guard'):
        adapter.schema_guard = None
    try:
        with migration_context():
            postgres = getattr(adapter, 'is_postgres', False)
            if canonical == 'product.sqlite3':
                if postgres:
                    schema = adapter.target.schema
                    role = adapter.target.settings.application_role
                    with adapter._raw.cursor() as cursor:
                        for statement in PRODUCT_SQL:
                            cursor.execute(statement.replace(' INTEGER',' BIGINT').replace(' REAL',' DOUBLE PRECISION'))
                        for table in TABLES:
                            qualified = f'"{schema}"."{table}"'
                            condition = (f"current_setting('harness.namespace',true)='{schema}' AND "
                                "COALESCE(current_setting('harness.service_scope',true),'false')='true'")
                            cursor.execute(f'ALTER TABLE {qualified} ENABLE ROW LEVEL SECURITY')
                            cursor.execute(f'ALTER TABLE {qualified} FORCE ROW LEVEL SECURITY')
                            cursor.execute(f'CREATE POLICY harness_identity ON {qualified} '
                                           f'USING ({condition}) WITH CHECK ({condition})')
                            if role:
                                cursor.execute(f'GRANT SELECT,INSERT,UPDATE,DELETE ON {qualified} TO "{role}"')
                    adapter._primary.clear()
                    adapter._generated.clear()
                else:
                    for statement in PRODUCT_SQL:
                        adapter.core.exec_driver_sql(statement)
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
