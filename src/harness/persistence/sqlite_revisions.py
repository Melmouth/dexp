"""SQLite adoption and DDL admission through the shared Alembic history.

This applies only to registered state roots. Source databases and stand-alone
legacy file utilities continue using their native read/write contracts.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace

from .revisions import HEAD, baseline_for, contract_for


def _error(message):
    from .connection import MigrationRequired
    return MigrationRequired(message)


def _objects(connection):
    return {row[0]: (row[1], row[2]) for row in connection.core.exec_driver_sql(
        "SELECT name,type,sql FROM sqlite_master WHERE NOT name LIKE 'sqlite_%'").fetchall()}


def _admission_metadata(connection):
    # Normal connection admission only needs these names. Full DDL inspection
    # remains in migration/schema validation, without copying all schema SQL on
    # every stream fragment and permission read.
    return {row[0] for row in connection.core.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE name IN ('alembic_version','harness_schema_contracts')").fetchall()}


@lru_cache(maxsize=512)
def _columns(statement, table):
    # SQLite itself supplies authoritative syntax/column metadata, not a
    # regex approximation of a CREATE TABLE declaration.
    with sqlite3.connect(':memory:') as temporary:
        temporary.execute(statement)
        return tuple(temporary.execute('PRAGMA table_xinfo("' + table.replace('"', '""') + '")'))


def _validate_columns(connection, name, statement):
    expected = _columns(statement, name)
    actual = {row[1]: row for row in connection.core.exec_driver_sql(
        'PRAGMA table_xinfo("' + name.replace('"', '""') + '")').fetchall()}
    for row in expected:
        item = actual.get(row[1])
        if (item is None or row[2].upper() != item[2].upper()
                or row[3] and not item[3] or row[5] != item[5]
                or len(row) > 6 and row[6] != item[6]):
            raise _error('The SQLite state column contract requires an explicit reviewed migration')


def verify(connection):
    objects = _admission_metadata(connection)
    if 'alembic_version' not in objects or 'harness_schema_contracts' not in objects:
        raise _error('The SQLite authority requires its explicit Alembic migration')
    rows = connection.core.exec_driver_sql('SELECT version_num FROM alembic_version').fetchall()
    if [tuple(row) for row in rows] != [(HEAD,)]:
        raise _error('SQLite state revision is not the reviewed application head')
    row = connection.core.exec_driver_sql('SELECT namespace_hash,logical_name,baseline_sha256,revision '
                                        'FROM harness_schema_contracts WHERE id=1').fetchone()
    if row is None or tuple(row) != (*contract_for(connection.target), HEAD):
        raise _error('SQLite state baseline differs from its reviewed contract')


def admit(connection, logical_name, settings, *, existed_before, read_only=False):
    """Fresh local state bootstraps; historical adoption requires the operator."""
    from .connection import _MIGRATING
    connection.target = SimpleNamespace(settings=settings, logical_name=logical_name, schema=None)
    objects = _admission_metadata(connection)
    if 'alembic_version' in objects:
        if _MIGRATING.get():
            migrate(connection)
        else:
            verify(connection)
    elif _MIGRATING.get() or connection.core.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1").fetchone() is None:
        if read_only:
            raise _error('Read-only state inspection cannot install a migration')
        migrate(connection)
    else:
        raise _error('Historical SQLite state must be migrated explicitly before reuse')
    connection.schema_guard = lambda statement: schema_guard(connection, statement)
    # Pure admission reads must not manufacture a transaction for a caller
    # which expects BEGIN IMMEDIATE to be its first operation.
    if not connection.in_transaction:
        connection.core.commit()
    return connection


def migrate(connection):
    from alembic import command
    from alembic.config import Config
    from .connection import migration_context
    if not connection.in_transaction:
        connection.core.exec_driver_sql('BEGIN IMMEDIATE')
    configuration = Config()
    configuration.set_main_option('script_location', str(Path(__file__).with_name('alembic')))
    configuration.attributes.update(connection=connection.core, adapter=connection)
    try:
        from alembic.script import ScriptDirectory
        directory = ScriptDirectory.from_config(configuration)
        has_version = connection.core.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE name='alembic_version'").fetchone()
        current = (connection.core.exec_driver_sql('SELECT version_num FROM alembic_version').scalar()
                   if has_version else None)
        # Frozen earlier revisions install their own writer fence before
        # transforming data. The explicit migration connection must identify
        # the revision it is applying, rather than pretending every step is HEAD.
        # Each real Alembic step shares this single outer atomic transaction.
        with migration_context():
            for step in reversed(list(directory.iterate_revisions(HEAD,current or 'base'))):
                connection.create_function('harness_writer_revision',0,lambda version=step.revision:version)
                command.upgrade(configuration, step.revision)
        connection.create_function('harness_writer_revision',0,lambda:HEAD)
        connection.commit()
        verify(connection)
        connection.core.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.create_function('harness_writer_revision',0,lambda:HEAD)


def create_baseline(connection):
    from .revisions import INFRASTRUCTURE
    _, objects = baseline_for(connection.target.logical_name)
    existing = _objects(connection)
    if existing and 'harness_schema_contracts' not in existing:
        expected_names = {item['name'] for item in objects or ()}
        unexpected = set(existing) - expected_names - set(INFRASTRUCTURE)
        # FTS shadow objects belong to the exact virtual table discovered by
        # SQLite, not to broad suffix/name guesses.
        shadows = {row[1] for row in connection.core.exec_driver_sql('PRAGMA table_list').fetchall()
                   if row[2] == 'shadow'}
        if unexpected - shadows:
            raise _error('Unknown SQLite state objects require explicit operator inspection')
    for item in objects or ():
        name, kind, statement = item['name'], item['type'], item['sql']
        if name in existing:
            if existing[name][0] != kind:
                raise _error('SQLite state object kind differs from the reviewed baseline')
            if kind == 'table':
                _validate_columns(connection, name, statement)
                _validate_definition(existing[name][1], statement)
            continue
        connection.core.exec_driver_sql(statement)


def _validate_definition(actual, expected):
    """Compare constraint/generated/FTS syntax without depending on spacing.

    Runtime constructors may declare an old subset; adoption instead compares
    the complete installed baseline and never stamps missing CHECK/FK clauses.
    """
    from sqlglot.dialects import Dialect
    from sqlglot.tokens import TokenType

    def tokens(value):
        result=[]
        source=Dialect.get_or_raise('sqlite').tokenize(value)
        index=0
        while index<len(source):
            if tuple(token.text.upper() for token in source[index:index+3])==('IF','NOT','EXISTS'):
                index+=3
                continue
            token=source[index]
            text=token.text if token.token_type==TokenType.STRING else token.text.lower()
            kind=('identifier' if token.token_type in (TokenType.VAR,TokenType.IDENTIFIER)
                  else token.token_type.name)
            result.append((kind,text));index+=1
        return result
    if tokens(actual) != tokens(expected):
        raise _error('Historical SQLite constraints differ from the reviewed baseline')


def install_contract(connection):
    from alembic import op
    import sqlalchemy as sa
    op.create_table('harness_schema_contracts',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('namespace_hash', sa.Text(), nullable=False),
        sa.Column('logical_name', sa.Text(), nullable=False),
        sa.Column('baseline_sha256', sa.Text(), nullable=False),
        sa.Column('revision', sa.Text(), nullable=False))
    values = contract_for(connection.target)
    table = sa.table('harness_schema_contracts', sa.column('id'), sa.column('namespace_hash'),
                     sa.column('logical_name'), sa.column('baseline_sha256'), sa.column('revision'))
    connection.core.execute(sa.insert(table), dict(id=1, namespace_hash=values[0],
        logical_name=values[1], baseline_sha256=values[2], revision=HEAD))


def schema_guard(connection, statement):
    """Runtime constructors inspect frozen DDL; only Alembic changes it."""
    if not isinstance(statement, str):
        from sqlalchemy.sql.ddl import DDLElement
        if isinstance(statement, DDLElement):
            raise _error('State schema changes belong to an explicit Alembic revision')
        return False
    if not re.match(r'\s*(CREATE|ALTER|DROP)\b', statement, re.I):
        return False
    match = re.match(r'\s*CREATE\s+(?:UNIQUE\s+)?(?:VIRTUAL\s+)?(TABLE|VIEW|INDEX|TRIGGER)\s+'
                     r'(?:IF NOT EXISTS\s+)?["\[]?([\w]+)', statement, re.I)
    existing = _objects(connection)
    if match:
        kind, name = match.groups()
        actual = existing.get(name)
        if actual is None or actual[0] != kind.lower():
            raise _error('SQLite state schema requires an explicit Alembic migration')
        if kind.upper() == 'TABLE':
            _validate_columns(connection, name, statement)
        return True
    dropped = re.match(r'\s*DROP\s+(VIEW|TRIGGER)\s+IF\s+EXISTS\s+["\[]?([\w]+)', statement, re.I)
    if dropped:
        # Old read-view constructors pair DROP IF EXISTS/CREATE. The reviewed
        # view is already present; neither operation changes schema at runtime.
        _, baseline = baseline_for(connection.target.logical_name)
        if any(item['name'] == dropped[2] for item in baseline or ()):
            return True
    raise _error('SQLite state schema changes belong to an explicit Alembic revision')
