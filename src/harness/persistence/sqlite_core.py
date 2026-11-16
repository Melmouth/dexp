"""SQLAlchemy Core access to explicitly registered SQLite state authorities.

Customer source databases and in-memory utility connections do not use this
adapter. It preserves SQLite transaction and row-factory behavior while owning
pool checkout, callback cleanup and migration admission as separate concerns.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import sqlite3
from threading import RLock
from urllib.parse import parse_qs, unquote, urlsplit
from weakref import WeakSet
from collections.abc import Mapping

from sqlalchemy import create_engine, event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import QueuePool


_ENGINES = {}
_LOCK = RLock()
_WORDS = re.compile(r"--[^\n]*(?:\n|$)|/\*.*?\*/|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`|\[(?:\]\]|[^\]])*\]|[()]|[A-Za-z_]+", re.S)


def _statement_kind(statement):
    if not isinstance(statement, str):
        return 'INSERT' if getattr(statement, 'is_insert', False) else ''
    depth = 0
    for match in _WORDS.finditer(statement):
        word = match.group()
        if word == '(':
            depth += 1
        elif word == ')':
            depth -= 1
        elif depth == 0 and word.upper() in {'INSERT', 'REPLACE', 'SELECT', 'UPDATE', 'DELETE', 'CREATE', 'DROP', 'ALTER', 'PRAGMA'}:
            return word.upper()
    return ''


def _dbapi(call, *args, **kwargs):
    try:
        return call(*args, **kwargs)
    except DBAPIError as error:
        if isinstance(error.orig, sqlite3.Error):
            raise error.orig from None
        raise


def _hashable(value):
    try:
        hash(value)
    except TypeError:
        return ('identity', id(value))
    return value


def _engine(database, args, options):
    # Keep URI modes and all sqlite connection options distinct. The public
    # Engine URL contains neither the private path nor connection arguments.
    key = (os.getpid(), database, tuple(_hashable(value) for value in args),
           tuple((name, _hashable(value)) for name, value in sorted(options.items())))
    with _LOCK:
        if key in _ENGINES:
            return _ENGINES[key]
        engine = create_engine('sqlite://', creator=lambda: sqlite3.connect(database, *args, **options),
            poolclass=QueuePool, pool_size=5, max_overflow=10, pool_timeout=15,
            pool_reset_on_return=None, echo=False, hide_parameters=True)

        @event.listens_for(engine, 'connect')
        def defaults(connection, record):
            record.info['state_pragmas'] = {name: connection.execute('PRAGMA ' + name).fetchone()[0]
                for name in ('query_only', 'foreign_keys', 'defer_foreign_keys', 'busy_timeout',
                             'recursive_triggers', 'read_uncommitted', 'synchronous', 'temp_store', 'locking_mode')}
            record.info['state_limits'] = {value: connection.getlimit(value) for name, value in vars(sqlite3).items()
                                           if name.startswith('SQLITE_LIMIT_')}

        @event.listens_for(engine, 'reset')
        def reset(connection, record, reset_state):
            if reset_state.terminate_only:
                return
            _clear_callbacks(connection)
            for limit, value in record.info['state_limits'].items():
                connection.setlimit(limit, value)
            if connection.in_transaction:
                connection.rollback()
            connection.row_factory = None
            connection.text_factory = str
            for name, value in record.info['state_pragmas'].items():
                encoded = str(value) if isinstance(value, int) else "'" + value.replace("'", "''") + "'"
                connection.execute('PRAGMA ' + name + '=' + encoded)
            for _, name, *_ in connection.execute('PRAGMA database_list').fetchall():
                if name not in ('main', 'temp'):
                    connection.execute('DETACH DATABASE "' + name.replace('"', '""') + '"')

        _ENGINES[key] = engine
        return engine


def _clear_callbacks(connection):
    connection.set_authorizer(None)
    connection.set_progress_handler(None, 0)
    connection.set_trace_callback(None)


def dispose_sqlite_engines():
    """Explicit process/test cleanup; never invoked by a single repository."""
    with _LOCK:
        engines = tuple(_ENGINES.values())
        _ENGINES.clear()
    for engine in engines:
        engine.dispose()


class SQLiteCoreConnection:
    dialect = 'sqlite'
    is_postgres = False

    def __init__(self, database, logical_name, settings, *sqliteargs, **kwargs):
        self.database = str(database)
        self.logical_name, self.settings = logical_name, settings
        self.resolved_database = str(Path(unquote(urlsplit(self.database).path)
            if kwargs.get('uri') and self.database.startswith('file:') else self.database).resolve())
        self.schema_guard = None
        self._closed = False
        self._cursors = WeakSet()
        args, options = list(sqliteargs), dict(kwargs)
        if len(args) >= 4:
            args[3] = False
        else:
            options['check_same_thread'] = False
        self._isolation_level = args[2] if len(args) >= 3 else options.get('isolation_level', '')
        self._functions, self._aggregates, self._collations, self._windows = set(), set(), set(), set()
        self.core = _dbapi(_engine(self.database, args, options).connect)
        self._raw = self.core.connection.dbapi_connection
        self._raw.row_factory = None
        self._raw.text_factory = str
        self._raw.isolation_level = self._isolation_level
        self._changes_start = self._raw.total_changes
        self._last_insert_id = 0
        mode = parse_qs(urlsplit(self.database).query).get('mode', ())
        self.read_only = bool(options.get('uri') and 'ro' in mode)
        from .revisions import HEAD
        self.create_function('harness_writer_revision',0,lambda:HEAD)
        from .security import current_state_scope
        self.create_function('harness_service_scope',0,lambda:int(current_state_scope().service))

    def _check(self):
        if self._closed:
            raise sqlite3.ProgrammingError('Cannot operate on a closed database.')

    @property
    def row_factory(self):
        self._check()
        return self._raw.row_factory

    @row_factory.setter
    def row_factory(self, value):
        self._check()
        self._raw.row_factory = value

    @property
    def text_factory(self):
        self._check()
        return self._raw.text_factory

    @text_factory.setter
    def text_factory(self, value):
        self._check()
        self._raw.text_factory = value

    @property
    def isolation_level(self):
        self._check()
        return self._raw.isolation_level

    @isolation_level.setter
    def isolation_level(self, value):
        self._check()
        self._raw.isolation_level = value

    @property
    def in_transaction(self):
        self._check()
        return self._raw.in_transaction

    @property
    def total_changes(self):
        self._check()
        return self._raw.total_changes - self._changes_start

    @property
    def lastrowid(self):
        self._check()
        return self._last_insert_id

    def cursor(self, factory=None):
        self._check()
        if factory is not None:
            raise ValueError('State cursors use the admitted Core cursor contract')
        cursor = SQLiteCoreCursor(self)
        self._cursors.add(cursor)
        return cursor

    def execute(self, statement, parameters=()):
        return self.cursor().execute(statement, parameters)

    def executemany(self, statement, parameters):
        return self.cursor().executemany(statement, parameters)

    def executescript(self, script):
        return self.cursor().executescript(script)

    def _execute(self, statement, parameters=(), *, many=False):
        self._check()
        if self.schema_guard is not None and self.schema_guard(statement):
            return _dbapi(self.core.exec_driver_sql, 'SELECT NULL WHERE FALSE')
        before = self._raw.total_changes
        if isinstance(statement, str):
            # DBAPI accepts a list for one positional parameter sequence;
            # Core reserves lists for executemany, so preserve that distinction.
            bound = ([row if isinstance(row, Mapping) else tuple(row) for row in parameters]
                     if many else tuple(parameters) if isinstance(parameters, list) else parameters)
            result = _dbapi(self.core.exec_driver_sql, statement, bound)
        else:
            result = _dbapi(self.core.execute, statement, parameters or None)
        if (_statement_kind(statement) in ('INSERT', 'REPLACE')
                and (self._raw.total_changes > before or result.returns_rows)):
            if many:
                cursor = self._raw.cursor()
                try:
                    cursor.row_factory = None
                    cursor.execute('SELECT last_insert_rowid()')
                    self._last_insert_id = cursor.fetchone()[0]
                finally:
                    cursor.close()
            elif result.lastrowid is not None:
                self._last_insert_id = result.lastrowid
        return result

    def commit(self):
        self._check()
        _dbapi(self.core.commit)
        if self._raw.in_transaction:
            self._raw.commit()

    def rollback(self):
        self._check()
        _dbapi(self.core.rollback)
        if self._raw.in_transaction:
            self._raw.rollback()

    def set_authorizer(self, callback):
        self._check()
        self._raw.set_authorizer(callback)

    def set_progress_handler(self, callback, instructions):
        self._check()
        self._raw.set_progress_handler(callback, instructions)

    def set_trace_callback(self, callback):
        self._check()
        self._raw.set_trace_callback(callback)

    def create_function(self, name, arguments, function, **kwargs):
        self._check()
        self._raw.create_function(name, arguments, function, **kwargs)
        self._functions.add((name, arguments))

    def create_aggregate(self, name, arguments, aggregate):
        self._check()
        self._raw.create_aggregate(name, arguments, aggregate)
        self._aggregates.add((name, arguments))

    def create_collation(self, name, collation):
        self._check()
        self._raw.create_collation(name, collation)
        self._collations.add(name)

    def create_window_function(self, name, arguments, aggregate):
        self._check()
        self._raw.create_window_function(name, arguments, aggregate)
        self._windows.add((name, arguments))

    def backup(self, target, *args, **kwargs):
        self._check()
        if isinstance(target, SQLiteCoreConnection):
            target._check()
            target = target._raw
        return self._raw.backup(target, *args, **kwargs)

    def iterdump(self):
        self._check()
        return self._raw.iterdump()

    def interrupt(self):
        self._check()
        return self._raw.interrupt()

    def getlimit(self, category):
        self._check()
        return self._raw.getlimit(category)

    def setlimit(self, category, value):
        self._check()
        return self._raw.setlimit(category, value)

    def close(self):
        if self._closed:
            return
        try:
            _clear_callbacks(self._raw)
            for limit, value in self.core.info['state_limits'].items():
                self._raw.setlimit(limit, value)
            for cursor in tuple(self._cursors):
                cursor.close()
            for name, arguments in self._functions:
                self._raw.create_function(name, arguments, None)
            for name, arguments in self._aggregates:
                self._raw.create_aggregate(name, arguments, None)
            for name in self._collations:
                self._raw.create_collation(name, None)
            for name, arguments in self._windows:
                self._raw.create_window_function(name, arguments, None)
        finally:
            self._closed = True
            _dbapi(self.core.close)

    def __enter__(self):
        self._check()
        return self

    def __exit__(self, kind, *_):
        if kind:
            self.rollback()
        else:
            try:
                self.commit()
            except BaseException:
                self.rollback()
                raise

    def __del__(self):
        if not getattr(self, '_closed', True):
            try:
                self.close()
            except Exception:
                pass


class SQLiteCoreCursor:
    def __init__(self, connection):
        self.connection = connection
        self.row_factory = connection.row_factory
        self.arraysize = 1
        self._result = None
        self._raw = None
        self._closed = False
        self._lastrowid = None

    def _check(self):
        self.connection._check()
        if self._closed:
            raise sqlite3.ProgrammingError('Cannot operate on a closed cursor.')

    @property
    def description(self):
        return self._raw.description if self._raw is not None else None

    @property
    def rowcount(self):
        return self._raw.rowcount if self._raw is not None else self._result.rowcount if self._result is not None else -1

    @property
    def lastrowid(self):
        return self._lastrowid

    def _accept(self, result):
        if self._result is not None:
            self._result.close()
        self._result, self._raw = result, result.cursor
        if self._raw is not None:
            self._raw.row_factory = self.row_factory
            self._raw.arraysize = self.arraysize

    def execute(self, statement, parameters=()):
        self._check()
        self._accept(self.connection._execute(statement, parameters))
        self._lastrowid = self.connection._last_insert_id
        return self

    def executemany(self, statement, parameters):
        self._check()
        # SQLAlchemy chooses executemany from a materialized sequence. An empty
        # sequence is a native no-op, never one default-value insertion.
        values = list(parameters)
        if values:
            self._accept(self.connection._execute(statement, values, many=True))
        else:
            source = statement if isinstance(statement, str) else str(statement.compile(dialect=self.connection.core.dialect))
            cursor = self.connection._raw.cursor()
            try:
                # Native preparation validates DML even for an empty input;
                # there is deliberately no database statement to execute here.
                cursor.executemany(source, [])
            except BaseException:
                cursor.close()
                raise
            if self._result is not None:
                self._result.close()
            elif self._raw is not None:
                self._raw.close()
            self._result, self._raw = None, cursor
        return self

    def executescript(self, script):
        self._check()
        self.connection.commit()  # SQLite executescript commits before its first statement.
        original = self.connection.isolation_level
        self.connection.isolation_level = None
        pending = ''
        try:
            for character in script:
                pending += character
                if character == ';' and sqlite3.complete_statement(pending):
                    self.connection._execute(pending).close()
                    pending = ''
            if pending.strip():
                self.connection._execute(pending).close()
        finally:
            self.connection.isolation_level = original
        return self

    def fetchone(self):
        self._check()
        return self._raw.fetchone() if self._raw is not None else None

    def fetchall(self):
        self._check()
        return self._raw.fetchall() if self._raw is not None else []

    def fetchmany(self, size=None):
        self._check()
        return self._raw.fetchmany(self.arraysize if size is None else size) if self._raw is not None else []

    def close(self):
        if not self._closed:
            if self._result is not None:
                self._result.close()
            elif self._raw is not None:
                self._raw.close()
            self._closed = True

    def __iter__(self):
        self._check()
        return self

    def __next__(self):
        self._check()
        if self._raw is None:
            raise StopIteration
        return next(self._raw)
