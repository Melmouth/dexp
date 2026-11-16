"""Registered SQLite state uses Core/pooling without changing native behavior."""
from __future__ import annotations

import sqlite3

import pytest
import sqlalchemy as sa
from sqlalchemy import event

from harness.persistence import PersistenceSettings
from harness.persistence.sqlite_core import SQLiteCoreConnection


def connection(path, **kwargs):
    return SQLiteCoreConnection(path, 'fixture.sqlite3', PersistenceSettings(), **kwargs)


def test_core_insert_uses_actual_sqlalchemy_and_preserves_lastrowid_and_sqlite_rows(tmp_path):
    db = connection(tmp_path / 'core.sqlite3')
    assert db.core.dialect.name == 'sqlite'
    statements = []
    event.listen(db.core, 'before_cursor_execute', lambda *args: statements.append(args[2]))
    try:
        db.execute('CREATE TABLE events(id INTEGER PRIMARY KEY,title TEXT NOT NULL)')
        table = sa.table('events', sa.column('title', sa.Text()))
        inserted = db.execute(sa.insert(table).inline(), {'title': 'Core entry'})
        assert inserted.lastrowid == 1 and db.in_transaction
        assert any(statement.startswith('INSERT INTO events') for statement in statements)
        db.commit()
        db.row_factory = sqlite3.Row
        row = db.execute('SELECT id,title FROM events').fetchone()
        assert isinstance(row, sqlite3.Row) and dict(row) == {'id': 1, 'title': 'Core entry'}
        db.row_factory = lambda cursor, row: {column[0]: value for column, value in zip(cursor.description, row)}
        assert db.execute('SELECT title FROM events').fetchone() == {'title': 'Core entry'}
    finally:
        db.close()


def script_scenario(db):
    events = []
    db.execute('CREATE TABLE items(id INTEGER PRIMARY KEY,value TEXT UNIQUE)')
    cursor = db.execute('INSERT INTO items(value) VALUES(?)', ('first',))
    events.append((cursor.lastrowid, cursor.rowcount, db.in_transaction))
    cursor.executescript("INSERT INTO items(value)VALUES('second'); SELECT * FROM items;")
    events.append((cursor.lastrowid, cursor.rowcount, cursor.description, cursor.fetchall(), db.in_transaction))
    cursor.execute('SELECT * FROM items ORDER BY id')
    cursor.executescript('')
    events.append((cursor.lastrowid, cursor.rowcount, cursor.description, cursor.fetchall()))
    cursor.execute('SELECT * FROM items')
    cursor.executemany('INSERT INTO items(value) VALUES(?)', [])
    events.append((cursor.lastrowid, cursor.rowcount, cursor.description, cursor.fetchall()))
    db.executescript("BEGIN;INSERT INTO items(value)VALUES('rolled-back');")
    events.append(db.in_transaction)
    db.rollback()
    with pytest.raises(sqlite3.OperationalError):
        db.executescript("INSERT INTO items(value)VALUES('kept-before-error'); INSERT INTO missing VALUES(1);")
    db.rollback()
    events.append(db.execute('SELECT value FROM items ORDER BY id').fetchall())
    return events


def test_native_implicit_transactions_scripts_empty_batches_and_errors_are_equivalent(tmp_path):
    old = sqlite3.connect(tmp_path / 'native.sqlite3')
    new = connection(tmp_path / 'core.sqlite3')
    try:
        assert script_scenario(new) == script_scenario(old)
    finally:
        old.close(); new.close()


@pytest.mark.parametrize('isolation_level', [None, '', 'DEFERRED', 'IMMEDIATE', 'EXCLUSIVE'])
def test_isolation_levels_and_context_rollback_match_native(tmp_path, isolation_level):
    old = sqlite3.connect(tmp_path / 'native.sqlite3', isolation_level=isolation_level)
    new = connection(tmp_path / 'core.sqlite3', isolation_level=isolation_level)
    def observe(db):
        db.execute('CREATE TABLE items(value TEXT)')
        try:
            with db:
                db.execute("INSERT INTO items VALUES('value')")
                active = db.in_transaction
                raise LookupError('fixture rollback')
        except LookupError:
            pass
        return active, db.in_transaction, db.execute('SELECT * FROM items').fetchall()
    try:
        assert observe(new) == observe(old)
    finally:
        old.close(); new.close()


def test_pool_reuse_never_leaks_row_factory_callbacks_transaction_or_lastrowid(tmp_path):
    path = tmp_path / 'pooled.sqlite3'
    first = connection(path)
    raw, engine = first._raw, first.core.engine
    first.execute('CREATE TABLE items(id INTEGER PRIMARY KEY,value TEXT)')
    first.execute("INSERT INTO items(value)VALUES('kept')");first.commit()
    assert first.total_changes == 1
    first.execute("INSERT INTO items(value)VALUES('must roll back')")
    first.row_factory = lambda _cursor, row: {'private': row}
    first.set_trace_callback(lambda _statement: (_ for _ in ()).throw(AssertionError('private trace leaked')))
    first.set_progress_handler(lambda: 1, 1)
    first.set_authorizer(lambda *_args: sqlite3.SQLITE_DENY)
    first.close()
    second = connection(path)
    try:
        assert second.core.engine is engine and second._raw is raw
        assert second.row_factory is None and second.total_changes == 0
        assert second.execute('SELECT * FROM items').fetchall() == [(1, 'kept')]
        assert second.execute('SELECT 1').lastrowid == 0
        inserted = second.execute("INSERT INTO items(value)VALUES('next')")
        assert inserted.lastrowid == 2
    finally:
        second.close()


def test_read_only_uri_is_a_distinct_pool_and_errors_remain_sqlite_errors(tmp_path):
    path = tmp_path / 'read-only.sqlite3'
    db = connection(path);db.execute('CREATE TABLE items(value TEXT)');db.close()
    read = connection(path.as_uri().replace('file://', 'file:')+'?mode=ro', uri=True)
    write = connection(path)
    try:
        assert read.core.engine is not write.core.engine
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            read.execute("INSERT INTO items VALUES('blocked')")
        with pytest.raises(sqlite3.ProgrammingError):
            write.execute('SELECT ?', ())
        with pytest.raises(sqlite3.ProgrammingError):
            write.executemany('SELECT 1', [])
    finally:
        read.close();write.close()


def test_schema_guard_blocks_driver_and_core_ddl_but_allows_core_insert(tmp_path):
    db = connection(tmp_path / 'guard.sqlite3')
    try:
        db.execute('CREATE TABLE items(value TEXT)')
        guarded = []
        def guard(statement):
            guarded.append(statement)
            return isinstance(statement, str) and statement.startswith('CREATE')
        db.schema_guard = guard
        assert db.execute('CREATE TABLE other(value TEXT)').fetchall() == []
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='other'").fetchall()
        table = sa.table('items', sa.column('value'))
        assert db.execute(sa.insert(table).inline(), {'value': 'kept'}).lastrowid == 1
        assert any(not isinstance(statement, str) for statement in guarded)
    finally:
        db.close()


def test_failed_deferred_commit_rolls_back_and_leaves_core_usable(tmp_path):
    db = connection(tmp_path / 'deferred.sqlite3')
    try:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('CREATE TABLE parents(id INTEGER PRIMARY KEY)')
        db.execute('CREATE TABLE children(parent_id INTEGER REFERENCES parents(id) DEFERRABLE INITIALLY DEFERRED)')
        with pytest.raises(sqlite3.IntegrityError):
            with db:
                db.execute('INSERT INTO children VALUES(99)')
        assert not db.in_transaction
        assert db.execute('SELECT * FROM children').fetchall() == []
        with db:
            db.execute('INSERT INTO parents VALUES(99)')
            db.execute('INSERT INTO children VALUES(99)')
        assert db.execute('SELECT * FROM children').fetchall() == [(99,)]
    finally:
        db.close()


def test_single_parameter_lists_and_batch_row_lists_preserve_dbapi_meaning(tmp_path):
    db = connection(tmp_path / 'lists.sqlite3')
    try:
        db.execute('CREATE TABLE items(value TEXT)')
        db.execute('INSERT INTO items VALUES(?)', ['first'])
        batch = db.executemany('INSERT INTO items VALUES(?)', [['second'], ['third']])
        assert batch.rowcount == 2
        assert db.execute('SELECT value FROM items WHERE value=?', ['second']).fetchone() == ('second',)
        assert db.execute('SELECT count(*) FROM items', []).fetchone() == (3,)
    finally:
        db.close()


def test_sqlite_backup_operator_path_keeps_schema_and_rows(tmp_path):
    db = connection(tmp_path / 'source.sqlite3')
    target = sqlite3.connect(tmp_path / 'backup.sqlite3')
    try:
        db.execute('CREATE TABLE items(value TEXT)')
        db.execute('INSERT INTO items VALUES(?)', ('saved',));db.commit()
        db.backup(target)
        assert target.execute('SELECT * FROM items').fetchall() == [('saved',)]
        assert any('INSERT INTO "items"' in item for item in db.iterdump())
    finally:
        target.close();db.close()


def test_pool_restores_pragmas_and_native_limits_after_read_only_scope(tmp_path):
    path = tmp_path / 'pragma.sqlite3'
    first = connection(path)
    baseline_limit = first.getlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH)
    first.execute('CREATE TABLE items(value TEXT)')
    first.execute('PRAGMA foreign_keys=ON')
    first.execute('PRAGMA query_only=ON')
    first.execute('PRAGMA busy_timeout=11')
    first.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 1)
    first.close()
    second = connection(path)
    try:
        assert second.getlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH) == baseline_limit
        assert second.execute('PRAGMA query_only').fetchone()[0] == 0
        assert second.execute('PRAGMA foreign_keys').fetchone()[0] == 0
        assert second.execute('PRAGMA busy_timeout').fetchone()[0] == 5000
        second.execute("INSERT INTO items VALUES('writable')")
    finally:
        second.close()
