"""Read-only source adapters. Secrets are resolved only when a connection opens."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
import datetime
import decimal
import math
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import quote, unquote, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def temporal_timezone(value):
    """Validate an operator-declared IANA zone, without inferring a default."""
    if value is None:
        return None
    if not isinstance(value,str) or not value or len(value)>128:
        raise ValueError('temporal_timezone must be a valid IANA timezone name')
    try:
        ZoneInfo(value)
    except (ValueError,ZoneInfoNotFoundError):
        raise ValueError('temporal_timezone must be a valid IANA timezone name') from None
    return value


def identifier(value: str) -> str:
    if not isinstance(value, str) or not value or '\x00' in value:
        raise ValueError('An identifier must be nonempty and contain no NUL')
    return '"' + value.replace('"', '""') + '"'


def resource_id(source: str, namespace: str, table: str) -> str:
    return f'data://{quote(source, safe="")}/{quote(namespace, safe="")}/{quote(table, safe="")}'


def parse_resource(value: str) -> tuple[str, str, str]:
    parsed = urlsplit(value)
    parts = parsed.path.split('/')
    if parsed.scheme != 'data' or not parsed.netloc or len(parts) != 3 or not all(parts[1:]) or parsed.query or parsed.fragment:
        raise ValueError('Expected data://source/schema/table')
    return tuple(unquote(x) for x in (parsed.netloc, *parts[1:]))


def serializable(value):
    if isinstance(value, (datetime.date, datetime.datetime, decimal.Decimal)):
        return str(value)
    if isinstance(value, bytes):
        return {'encoding': 'hex', 'value': value.hex()}
    return value


def _retryable_postgres_error(error):
    """Classify transport failures without logging private libpq diagnostics."""
    try:
        import psycopg2
    except ImportError:
        return False
    cause = error.__cause__ if isinstance(error, RuntimeError) and error.__cause__ else error
    if not isinstance(cause, (psycopg2.OperationalError, psycopg2.InterfaceError)):
        return False
    code = getattr(cause, 'pgcode', None)
    if code is not None:
        return code.startswith('08')
    if isinstance(cause, psycopg2.InterfaceError):
        return True
    # libpq connect errors often have no SQLSTATE, including invalid passwords.
    # Limit their recovery to recognizable transport failures, never every
    # OperationalError or a generic "could not connect" authentication failure.
    message = str(cause).lower()
    return any(marker in message for marker in (
        'connection refused', 'connection timed out', 'timeout expired',
        'network is unreachable', 'no route to host', 'connection reset by peer',
        'server closed the connection unexpectedly', 'could not receive data from server',
        'could not send data to server', 'ssl syscall error: eof detected',
        'ssl connection has been closed unexpectedly',
    ))


@dataclass(frozen=True)
class Source:
    name: str
    driver: str
    location: str
    schema: str = ''
    access_policy: object = field(default=None, repr=False, compare=False)
    relation_timeout_seconds: int = 120
    temporal_timezone: str | None = None

    def __post_init__(self):
        if not re.fullmatch(r'[A-Za-z0-9_-]+', self.name):
            raise ValueError('Source name must contain letters, digits, underscores or dashes')
        if self.driver not in ('sqlite', 'postgres'):
            raise ValueError(f'Unsupported source driver: {self.driver}')
        if not self.location:
            raise ValueError('Source location is required')
        if self.driver == 'postgres' and not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', self.location):
            raise ValueError('PostgreSQL location must be a DSN environment variable name')
        if type(self.relation_timeout_seconds) is not int or not 1 <= self.relation_timeout_seconds <= 120:
            raise ValueError('relation_timeout_seconds must be an integer between 1 and 120')
        temporal_timezone(self.temporal_timezone)
        if self.temporal_timezone is not None and self.driver!='postgres':
            raise ValueError('temporal_timezone normalization requires PostgreSQL')

    @property
    def namespace(self):
        return self.schema or ('main' if self.driver == 'sqlite' else 'public')

    @contextmanager
    def connect(self, timeout_seconds: int = 15):
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 120:
            raise ValueError('timeout_seconds must be between 1 and 120')
        with self.access_policy.operation((self.name,)) if self.access_policy else nullcontext():
            opening = self._open_connection() if timeout_seconds == 15 else self._open_connection(timeout_seconds)
            with opening as connection:
                yield connection

    @contextmanager
    def _open_connection(self, timeout_seconds: int = 15):
        if self.driver == 'sqlite':
            path = Path(self.location).resolve()
            if not path.is_file():
                raise ValueError(f'SQLite source does not exist: {self.name}')
            connection = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=min(5, timeout_seconds))
            from .sampling import sqlite_sample_hash
            connection.create_function('harness_sample_hash', -1, sqlite_sample_hash, deterministic=True)
            connection.create_function('harness_ln', 1,
                lambda value: math.log(value) if isinstance(value, (int, float)) and value > 0 else None,
                deterministic=True)
            connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1_000_000)
            connection.execute('PRAGMA query_only=ON')
            deadline = time.monotonic() + timeout_seconds
            connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        else:
            try:
                import psycopg2
            except ImportError as exc:
                raise RuntimeError('Install the postgres extra to use PostgreSQL') from exc
            dsn = os.environ.get(self.location)
            if not dsn:
                raise ValueError(f'DSN environment variable is missing: {self.location}')
            try:
                connection = psycopg2.connect(dsn, connect_timeout=min(5, timeout_seconds),
                    options='-c standard_conforming_strings=on')
            except Exception as exc:
                raise RuntimeError(f'Cannot connect to source {self.name}') from exc
        try:
            if self.driver == 'postgres':
                connection.set_session(readonly=True, autocommit=False)
                with connection.cursor() as cur:
                    cur.execute(f'SET LOCAL statement_timeout = {timeout_seconds * 1000}')
                    if self.temporal_timezone is not None:
                        # SET, rather than SELECT set_config, preserves the
                        # ability to establish REPEATABLE READ before a query.
                        cur.execute('SET LOCAL TIME ZONE %s',(self.temporal_timezone,))
            yield connection
        finally:
            connection.close()

    def tables(self):
        with self.connect() as connection:
            if self.driver == 'sqlite':
                if self.namespace != 'main':
                    raise ValueError('SQLite sources expose only the main namespace')
                rows = connection.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
            else:
                with connection.cursor() as cur:
                    cur.execute('SELECT table_name FROM information_schema.tables WHERE table_schema=%s ORDER BY table_name', (self.namespace,))
                    rows = cur.fetchall()
        return [r[0] for r in rows]

    def columns(self, table: str):
        with self.connect() as connection:
            if self.driver == 'sqlite':
                rows = connection.execute(f'PRAGMA table_info({identifier(table)})').fetchall()
                return [{'name': r[1], 'type': r[2], 'nullable': not bool(r[3]), 'primary_key': bool(r[5])} for r in rows]
            with connection.cursor() as cur:
                cur.execute('SELECT column_name,data_type,is_nullable FROM information_schema.columns WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position', (self.namespace, table))
                return [{'name': r[0], 'type': r[1], 'nullable': r[2] == 'YES'} for r in cur.fetchall()]

    def query(self, sql: str, parameters=(), limit: int = 100):
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 10000:
            raise ValueError('limit must be between 1 and 10000')
        # Share the lexical gate with compatibility tools. Quoted text and
        # comments cannot be confused with a second statement or write keyword.
        from harness.sql_policy import validate_readonly_sql
        sql = validate_readonly_sql(sql, dialect=self.driver)
        with self.connect() as connection:
            if self.driver == 'sqlite':
                permitted = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
                def authorize(action, arg1, arg2, database, trigger):
                    if action == sqlite3.SQLITE_FUNCTION and (arg2 or '').lower() in ('load_extension', 'writefile'):
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK if action in permitted else sqlite3.SQLITE_DENY
                connection.set_authorizer(authorize)
                cursor = connection.execute(sql, parameters)
            else:
                cursor = connection.cursor()
                # Bound rows on the server: fetchmany alone does not bound the
                # libpq result buffer of an ordinary psycopg2 cursor.
                # The limit is a validated integer. Binding it as an extra %s
                # would also activate psycopg2 interpolation inside otherwise
                # unparameterized SQL (LIKE '%name%', modulo, literal '%%').
                bounded = f'SELECT * FROM ({sql}\n) AS harness_result LIMIT {limit + 1}'
                if parameters:
                    cursor.execute(bounded, parameters)
                else:
                    cursor.execute(bounded)
            if cursor.description is None:
                raise ValueError('Query did not return rows')
            names = [x[0] for x in cursor.description]
            rows = cursor.fetchmany(limit + 1)
            return {'columns': names, 'rows': [[serializable(v) for v in row] for row in rows[:limit]], 'truncated': len(rows) > limit, 'limit': limit}

    def query_rows(self, sql: str, parameters=(), max_rows: int = 500,
                   timeout_seconds: int = 120, include_total: bool = True):
        """Typed read-only execution; exported rows are bounded before rendering.

        PostgreSQL's ordinary cursor preserves the historical exact result total
        for analysis. Exports use a server cursor, retaining at most the requested
        rows plus one probe. SQLite can count a result by draining its cursor in
        bounded batches; this executes the query once in the same read snapshot.
        """
        if type(max_rows) is not int or not 1 <= max_rows <= 5_000_000:
            raise ValueError('max_rows must be between 1 and 5000000')
        if type(include_total) is not bool:
            raise ValueError('include_total must be boolean')
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 120:
            raise ValueError('timeout_seconds must be between 1 and 120')
        from harness.sql_policy import validate_readonly_sql
        sql = validate_readonly_sql(sql, dialect=self.driver, max_length=1_000_000)
        deadline = time.monotonic() + timeout_seconds
        for attempt in range(3):
            try:
                return self._query_rows_once(sql, parameters, max_rows,
                                             max(1, math.ceil(deadline - time.monotonic())), include_total)
            except Exception as error:
                # Preserve bounded network recovery from the recovered executor.
                # Never replay a SQL error, cancelled statement, or custom source.
                retry = self.driver == 'postgres' and _retryable_postgres_error(error)
                delay = 0.5 * 2 ** attempt
                if not retry or attempt == 2 or time.monotonic() + delay >= deadline:
                    raise
                time.sleep(delay)

    def _query_rows_once(self, sql, parameters, max_rows, timeout_seconds, include_total):
        from .query_session import QuerySession
        with self.connect(timeout_seconds=timeout_seconds) as connection:
            execution = QuerySession(connection, self.driver, timeout_seconds=timeout_seconds)
            with execution._interruptible(configure_timeout=False):
                return self._read_query_rows(connection, sql, parameters, max_rows, include_total)

    def _read_query_rows(self, connection, sql, parameters, max_rows, include_total):
        if self.driver == 'sqlite':
            permitted = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
            def authorize(action, arg1, arg2, database, trigger):
                if action == sqlite3.SQLITE_FUNCTION and (arg2 or '').lower() in ('load_extension', 'writefile'):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK if action in permitted else sqlite3.SQLITE_DENY
            connection.set_authorizer(authorize)
            cursor = connection.execute(sql, parameters)
        else:
            from uuid import uuid4
            cursor = connection.cursor() if include_total else connection.cursor(name='harness_' + uuid4().hex)
            if parameters:
                cursor.execute(sql, parameters)
            else:
                cursor.execute(sql)
        rows, count = [], 0
        # Named PostgreSQL cursors populate description on their first fetch.
        while True:
            drain = include_total and self.driver == 'sqlite'
            batch = cursor.fetchmany(5000 if drain else min(5000, max_rows + 1 - count))
            if not batch:
                break
            if len(rows) < max_rows:
                rows.extend(batch[:max_rows - len(rows)])
            count += len(batch)
            if not drain and count > max_rows:
                break
        if cursor.description is None:
            raise ValueError('Query did not return rows')
        names = [item[0] for item in cursor.description]
        total = count if self.driver == 'sqlite' and include_total else None
        if include_total and self.driver == 'postgres':
            value = cursor.rowcount
            total = value if type(value) is int and value >= count else None
        truncated = count > max_rows or (total is not None and total > len(rows))
        if not truncated:
            total = len(rows)
        return {'columns': names, 'rows': rows, 'total': total, 'truncated': truncated}
