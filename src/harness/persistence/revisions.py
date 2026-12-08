"""Actual Alembic migration/admission of the existing relational state.

The baseline is frozen from the installed 0.6.1 product, not inferred from a
customer database. Adoption preserves all rows and logical namespace identities.
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
from pathlib import Path


HEAD = '0008_product_identity'
INFRASTRUCTURE = frozenset({'harness_state_migrations', 'alembic_version',
    'harness_schema_contracts', 'state_import_provenance', 'state_import_quarantine'})


@lru_cache(maxsize=1)
def baseline_inventory():
    value = json.loads((Path(__file__).with_name('alembic') / 'baselines.json').read_text())
    if (value['schema_version'] != 1 or value['source_version'] != '0.6.1'
            or value['row_data_included'] is not False or value['seed_rows_excluded'] is not True):
        raise ValueError('Invalid reviewed relational baseline')
    return value


def baseline_for(logical_name):
    inventory = baseline_inventory()
    canonical = inventory['aliases'].get(logical_name, logical_name)
    return canonical, inventory['schemas'].get(canonical)


@lru_cache(maxsize=1)
def postgres_baseline_inventory():
    value = json.loads((Path(__file__).with_name('alembic') / 'postgres_baselines.json').read_text())
    if value.get('schema_version') != 1 or value.get('row_data_included') is not False:
        raise ValueError('Invalid frozen PostgreSQL baseline')
    return value['schemas']


def contract_for(target):
    canonical, objects = baseline_for(target.logical_name)
    content = {'canonical_authority': canonical, 'objects': objects,
               'operator_extension': objects is None}
    if target.settings.mode == 'postgres':
        from .alembic.functions_0001 import _FUNCTIONS
        content['postgres_objects'] = postgres_baseline_inventory().get(canonical)
        content['functions_sha256'] = hashlib.sha256(_FUNCTIONS.encode()).hexdigest()
        if canonical == 'product.sqlite3':
            content['policies_sha256'] = hashlib.sha256(
                (Path(__file__).with_name('alembic') / 'policies_0002.py').read_bytes()).hexdigest()
    from .industrialization import contract_extension
    content['industrialization'] = contract_extension(target)
    from .alembic.maintenance_0004 import contract_extension as maintenance_extension
    content['catalog_maintenance'] = maintenance_extension(target)
    migration_root = Path(__file__).with_name('alembic')
    content['conversation_artifacts'] = [
        hashlib.sha256((migration_root / name).read_bytes()).hexdigest()
        for name in ('versions/0005_conversation_artifacts.py', 'fence_0005.py')
    ]
    content['module_synergy'] = [
        hashlib.sha256((migration_root / name).read_bytes()).hexdigest()
        for name in ('versions/0006_module_synergy.py', 'synergy_0006.py', 'fence_0006.py')
    ]
    content['knowledge_retention'] = [
        hashlib.sha256((migration_root / name).read_bytes()).hexdigest()
        for name in ('versions/0007_knowledge_retention.py', 'retention_0007.py', 'fence_0007.py')
    ]
    content['product_identity'] = [
        hashlib.sha256((migration_root / name).read_bytes()).hexdigest()
        for name in ('versions/0008_product_identity.py', 'identity_0008.py', 'fence_0008.py')
    ]
    return (hashlib.sha256(target.settings.namespace.encode()).hexdigest(),
            target.logical_name,
            hashlib.sha256(json.dumps(content, sort_keys=True, separators=(',', ':')).encode()).hexdigest())


def _identity(adapter, *, allow_empty=False):
    from .connection import MigrationRequired
    with adapter._raw.cursor() as cursor:
        cursor.execute('SELECT to_regclass(%s)', (adapter._schema + '.harness_state_migrations',))
        if cursor.fetchone()[0]:
            cursor.execute('SELECT version,namespace_hash,logical_name FROM harness_state_migrations')
            rows = cursor.fetchall()
            expected = (1, hashlib.sha256(adapter.target.settings.namespace.encode()).hexdigest(),
                        adapter.target.logical_name)
            if rows != [expected]:
                raise MigrationRequired('The retained authority identity does not match its explicit target')
        elif allow_empty:
            cursor.execute("SELECT 1 FROM pg_class WHERE relnamespace=%s::regnamespace AND relkind IN('r','v') LIMIT 1",
                           (adapter._schema,))
            if cursor.fetchone():
                raise MigrationRequired('An unknown historical authority requires explicit operator inspection')
        else:
            raise MigrationRequired('The relational authority has no reviewed identity')


def migrate(adapter):
    """Run real, packaged revision scripts on one admitted Core transaction."""
    from alembic import command
    from alembic.config import Config
    from .connection import _MIGRATING, MigrationRequired
    if not _MIGRATING.get() and not adapter.target.settings.auto_migrate:
        raise MigrationRequired('State revision changes require an explicit migration')
    _identity(adapter, allow_empty=True)
    configuration = Config()
    configuration.set_main_option('script_location', str(Path(__file__).with_name('alembic')))
    configuration.attributes.update(connection=adapter.core, adapter=adapter)
    try:
        from .connection import migration_context
        adapter._revision_running = True
        with migration_context():
            command.upgrade(configuration, HEAD)
    except Exception:
        adapter.rollback()
        raise
    finally:
        adapter._revision_running = False
    adapter.commit()
    verify(adapter)


def create_baseline(adapter):
    """The revision, rather than runtime constructors, owns all baseline DDL."""
    from psycopg2 import sql
    from .alembic.functions_0001 import _FUNCTIONS
    canonical, objects = baseline_for(adapter.target.logical_name)
    frozen = {item['name']: item for item in postgres_baseline_inventory().get(canonical, ())}
    with adapter._raw.cursor() as cursor:
        cursor.execute(_FUNCTIONS)
        cursor.execute('''CREATE OR REPLACE VIEW sqlite_master AS
            SELECT CASE relkind WHEN 'v' THEN 'view' WHEN 'i' THEN 'index' ELSE 'table' END AS type,
            relname::text AS name,relname::text AS tbl_name,NULL::text AS sql
            FROM pg_class WHERE relnamespace=current_schema()::regnamespace
            UNION ALL SELECT 'trigger',tgname::text,NULL::text,NULL::text FROM pg_trigger
            WHERE tgrelid IN(SELECT oid FROM pg_class WHERE relnamespace=current_schema()::regnamespace)''')
        cursor.execute('CREATE TABLE IF NOT EXISTS harness_state_migrations(version integer PRIMARY KEY, namespace_hash text NOT NULL, logical_name text NOT NULL)')
        cursor.execute('INSERT INTO harness_state_migrations VALUES(1,%s,%s) ON CONFLICT DO NOTHING',
                       (hashlib.sha256(adapter.target.settings.namespace.encode()).hexdigest(), adapter.target.logical_name))
        cursor.execute('''CREATE TABLE IF NOT EXISTS state_import_provenance(
            id text PRIMARY KEY,source_sha256 text NOT NULL,receipt_json text NOT NULL,created_at double precision NOT NULL)''')
        cursor.execute('''CREATE TABLE IF NOT EXISTS state_import_quarantine(
            import_id text NOT NULL,table_name text NOT NULL,ordinal bigint NOT NULL,
            reason text NOT NULL,record_json text NOT NULL,PRIMARY KEY(import_id,table_name,ordinal))''')
    # Empty unknown authorities are operator-owned extension namespaces. They
    # retain their exact logical name; no basename guess adopts another state.
    for item in objects or ():
        statement = item['sql']
        native = frozen[item['name']]['postgres_sql']
        if item['type'] == 'table' and adapter._relation(item['name']):
            validate_existing_table(adapter, item['name'], statement, native=native)
            continue
        if item['type'] == 'index' and adapter._relation(item['name']):
            continue
        if item['type'] == 'view' and adapter._relation(item['name']):
            import re
            native = re.sub(r'^CREATE\s+VIEW\s+', 'CREATE OR REPLACE VIEW ', native, count=1, flags=re.I)
        # Revision SQL is frozen: future runtime compiler changes cannot
        # silently change the meaning of an already published migration.
        adapter.core.exec_driver_sql(native, execution_options={'no_parameters': True})
        adapter._after_statement(statement)
    for table in ('harness_state_migrations', 'state_import_provenance', 'state_import_quarantine', 'alembic_version'):
        adapter._after_statement('CREATE TABLE IF NOT EXISTS ' + table + '(placeholder TEXT)')
    role = adapter.target.settings.application_role
    if role:
        with adapter._raw.cursor() as cursor:
            cursor.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(adapter._schema), sql.Identifier(role)))
            cursor.execute(sql.SQL('GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}').format(sql.Identifier(adapter._schema), sql.Identifier(role)))
            cursor.execute(sql.SQL('GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA {} TO {}').format(sql.Identifier(adapter._schema), sql.Identifier(role)))
            for table in ('harness_state_migrations', 'alembic_version', 'state_import_provenance', 'state_import_quarantine'):
                cursor.execute(sql.SQL('REVOKE INSERT,UPDATE,DELETE ON {} FROM {}').format(sql.Identifier(table), sql.Identifier(role)))


def validate_existing_table(adapter, name, statement, *, native=None):
    """Compare native PostgreSQL structural metadata, including CHECK/FKs.

    A temporary empty table gives PostgreSQL itself the expected constraints,
    generated expressions and defaults. Its name/sequence names are not an
    authority; no retained row or object is altered during this inspection.
    """
    from uuid import uuid4
    from sqlglot import exp, parse_one
    from .connection import MigrationRequired
    values = ()
    if native is None:
        native, values, _ = adapter.prepare(statement, ())
    if native is None or values:
        raise MigrationRequired('A retained table has no explicit structural migration contract')
    desired = parse_one(native, read='postgres')
    temporary = '__harness_expected_' + uuid4().hex
    desired.this.this.set('this', exp.to_identifier(temporary, quoted=True))
    desired.set('exists', False)
    desired.set('properties', exp.Properties(expressions=[exp.TemporaryProperty()]))
    # PostgreSQL TEMP tables cannot reference permanent tables. Foreign keys
    # are compared separately through SQLAlchemy's PostgreSQL inspector below.
    for foreign in list(desired.find_all(exp.ForeignKey)):
        parent=foreign.parent
        parent.pop() if isinstance(parent,exp.Constraint) else foreign.pop()
    for reference in list(desired.find_all(exp.Reference)):
        parent=reference.parent
        parent.pop() if isinstance(parent,exp.ColumnConstraint) else reference.pop()
    expected_sql = desired.sql(dialect='postgres')
    created = False
    with adapter._raw.cursor() as cursor:
        try:
            cursor.execute(expected_sql)
            created = True

            def signature(table):
                cursor.execute('''SELECT a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
                    pg_get_expr(d.adbin,d.adrelid),a.attgenerated,a.attidentity
                    FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
                    WHERE a.attrelid=to_regclass(%s) AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum''',(table,))
                observed=cursor.fetchall()
                # The old bridge appended its private rowid before later
                # additive migrations. Its physical position is not a public
                # column-order contract; all retained visible columns are.
                columns=([column for column in observed if column[0]!='rowid'],
                         [column for column in observed if column[0]=='rowid'])
                cursor.execute('''SELECT contype,pg_get_constraintdef(oid,true) FROM pg_constraint
                    WHERE conrelid=to_regclass(%s) AND contype IN('p','u','c')
                    ORDER BY contype,pg_get_constraintdef(oid,true)''',(table,))
                return columns,cursor.fetchall()

            if signature(adapter._schema+'.'+name) != signature(temporary):
                raise MigrationRequired('Historical state constraints differ from the reviewed relational baseline')
            from sqlalchemy import inspect
            canonical,_=baseline_for(adapter.target.logical_name)
            metadata=baseline_inventory()['table_metadata'][canonical][name]
            grouped={}
            for key in metadata.get('foreign_keys',()):
                grouped.setdefault(key['id'],[]).append(key)
            expected_keys=[]
            for group in grouped.values():
                group=sorted(group,key=lambda item:item['seq']);first=group[0]
                expected_keys.append((tuple(item['from'] for item in group),adapter._schema,first['table'],
                    tuple(item['to'] for item in group),first['ondelete'] if 'ondelete' in first else first['on_delete'],
                    first['onupdate'] if 'onupdate' in first else first['on_update']))
            actual_keys=[]
            inspector=inspect(adapter.core)
            for key in inspector.get_foreign_keys(name,schema=adapter._schema,postgresql_ignore_search_path=True):
                options=key.get('options',{})
                actual_keys.append((tuple(key['constrained_columns']),key.get('referred_schema') or adapter._schema,
                    key['referred_table'],tuple(key['referred_columns']),options.get('ondelete','NO ACTION'),
                    options.get('onupdate','NO ACTION')))
            if sorted(expected_keys)!=sorted(actual_keys):
                raise MigrationRequired('Historical state foreign-key constraints differ from the reviewed baseline')
        finally:
            if created:
                from psycopg2 import sql
                cursor.execute(sql.SQL('DROP TABLE {}').format(sql.Identifier(temporary)))


def install_contract(adapter):
    from alembic import op
    import sqlalchemy as sa
    from psycopg2 import sql
    op.create_table('harness_schema_contracts',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('namespace_hash', sa.Text(), nullable=False),
        sa.Column('logical_name', sa.Text(), nullable=False),
        sa.Column('baseline_sha256', sa.Text(), nullable=False),
        sa.Column('revision', sa.Text(), nullable=False), schema=adapter._schema)
    values = contract_for(adapter.target)
    table = sa.table('harness_schema_contracts', sa.column('id'), sa.column('namespace_hash'),
                     sa.column('logical_name'), sa.column('baseline_sha256'), sa.column('revision'),
                     schema=adapter._schema)
    adapter.core.execute(sa.insert(table), dict(id=1, namespace_hash=values[0],
        logical_name=values[1], baseline_sha256=values[2], revision=HEAD))
    adapter._after_statement('CREATE TABLE IF NOT EXISTS harness_schema_contracts(placeholder TEXT)')
    role = adapter.target.settings.application_role
    if role:
        with adapter._raw.cursor() as cursor:
            cursor.execute(sql.SQL('REVOKE INSERT,UPDATE,DELETE ON harness_schema_contracts FROM {}').format(sql.Identifier(role)))
    canonical, _ = baseline_for(adapter.target.logical_name)
    if canonical == 'product.sqlite3':
        from .alembic.policies_0002 import install_product_policies
        install_product_policies(adapter)


def verify(adapter):
    from .connection import MigrationRequired
    _identity(adapter)
    with adapter._raw.cursor() as cursor:
        cursor.execute('SELECT to_regclass(%s),to_regclass(%s)',
                       (adapter._schema+'.alembic_version', adapter._schema+'.harness_schema_contracts'))
        if not all(cursor.fetchone()):
            raise MigrationRequired('The authority requires its explicit Alembic migration')
        cursor.execute('SELECT version_num FROM alembic_version')
        if cursor.fetchall() != [(HEAD,)]:
            raise MigrationRequired('The authority revision is not the reviewed application head')
        cursor.execute('SELECT namespace_hash,logical_name,baseline_sha256,revision FROM harness_schema_contracts WHERE id=1')
        if cursor.fetchone() != (*contract_for(adapter.target), HEAD):
            raise MigrationRequired('The authority baseline does not match its reviewed contract')
