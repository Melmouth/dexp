"""One read snapshot for relation checks and the analysis using those checks."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, copy_context
import sqlite3
import hashlib
import json
import math
from threading import Event, Thread
import time
from uuid import uuid4

from .sources import identifier, serializable
from harness.sql_policy import validate_readonly_sql


_CANCELLATION = ContextVar('harness_relation_cancellation', default=None)


@contextmanager
def relation_execution(*, check_cancelled=None):
    """Trusted runtime cancellation, never supplied by model arguments."""
    token = _CANCELLATION.set(check_cancelled)
    try:
        yield
    finally:
        _CANCELLATION.reset(token)


class QuerySession:
    def __init__(self, connection, driver, *, timeout_seconds=120, deadline=None, check_cancelled=None, started_at=None):
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 120:
            raise ValueError('Relation timeout must be an integer between 1 and 120')
        self.connection, self.driver = connection, driver
        self.snapshot_id = uuid4().hex
        self.receipts = []
        self.started_at = started_at if started_at is not None else time.monotonic()
        self.deadline = deadline if deadline is not None else self.started_at + timeout_seconds
        self.check_cancelled = check_cancelled if check_cancelled is not None else _CANCELLATION.get()
        self._interruption = None
        self._next_cancel_check = 0.0

    def restrict_timeout(self, timeout_seconds):
        """The strictest source policy applies to aliases sharing this snapshot."""
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 120:
            raise ValueError('Relation timeout must be an integer between 1 and 120')
        self.deadline = min(self.deadline, self.started_at + timeout_seconds)
        self._poll(force=True)

    def _poll(self, *, force=False):
        from harness.relations import RelationError
        if self._interruption is not None:
            raise self._interruption
        now = time.monotonic()
        if self.check_cancelled is not None and (force or now >= self._next_cancel_check):
            self._next_cancel_check = now + 0.05
            self.check_cancelled()
        if now >= self.deadline:
            raise RelationError('relation_deadline_exceeded', 'The relation execution deadline was exceeded; no complete validation is available.')

    def cancel(self):
        """Interrupt the actual source statement; cancellation grants no retry."""
        from harness.relations import RelationError
        self._interruption = RelationError('relation_cancelled', 'Relation execution was cancelled; no complete validation is available.')
        if self.driver == 'sqlite':
            self.connection.interrupt()
        else:
            self.connection.cancel()

    @contextmanager
    def _interruptible(self, *, configure_timeout=True):
        self._poll(force=True)
        stopped = Event()
        monitor = None
        server_timeout_installed = False
        if self.driver != 'sqlite':
            def watch():
                while not stopped.wait(0.05):
                    try:
                        self._poll(force=True)
                    except Exception as error:
                        self._interruption = error
                        try:
                            self.connection.cancel()
                        except Exception:
                            pass
                        return
            inherited = copy_context()
            monitor = Thread(target=inherited.run, args=(watch,), daemon=True)
            monitor.start()
        try:
            if self.driver == 'sqlite':
                # The absolute deadline applies to CPU execution and lock
                # waiting across all measurements in the same read snapshot.
                remaining = max(1, int((self.deadline - time.monotonic()) * 1000))
                self.connection.execute('PRAGMA busy_timeout=' + str(remaining))
                def progress():
                    try:
                        self._poll()
                        return 0
                    except Exception as error:
                        self._interruption = error
                        return 1
                self.connection.set_progress_handler(progress, 1000)
            elif configure_timeout:
                with self.connection.cursor() as cursor:
                    cursor.execute('SELECT set_config(\'statement_timeout\',%s,true)',
                        (str(max(1, math.ceil((self.deadline - time.monotonic()) * 1000))),))
                server_timeout_installed = True
            self._poll(force=True)
            yield
            self._poll(force=True)
        except Exception as error:
            if self._interruption is not None:
                raise self._interruption from None
            self._poll(force=True)
            if server_timeout_installed and getattr(error, 'pgcode', None) == '57014':
                # The monotonic poll above identifies our deadline or runtime
                # cancellation first. An earlier server/operator cancellation
                # is still a typed incomplete measurement, never raw SQL text.
                from harness.relations import RelationError
                raise RelationError('relation_cancelled',
                    'The source statement was cancelled; no complete validation is available.') from None
            raise
        finally:
            stopped.set()
            if monitor is not None:
                monitor.join(timeout=1)
            if self.driver == 'sqlite':
                self.connection.set_progress_handler(None, 0)

    def columns(self, namespace, table):
        with self._interruptible():
            return self._columns(namespace, table)

    def _columns(self, namespace, table):
        if self.driver == 'sqlite':
            if namespace != 'main':
                raise ValueError('SQLite relation execution supports the main schema')
            rows = self.connection.execute(f'PRAGMA table_info({identifier(table)})').fetchall()
            return [{'name': row[1], 'type': row[2], 'nullable': not bool(row[3]), 'primary_key': bool(row[5])}
                    for row in rows]
        with self.connection.cursor() as cursor:
            cursor.execute('''SELECT c.column_name,c.data_type,c.is_nullable,EXISTS(
                SELECT 1 FROM information_schema.table_constraints p JOIN information_schema.key_column_usage k
                ON k.constraint_catalog=p.constraint_catalog AND k.constraint_schema=p.constraint_schema
                    AND k.constraint_name=p.constraint_name AND k.table_name=p.table_name
                WHERE p.constraint_type='PRIMARY KEY' AND p.table_schema=c.table_schema
                    AND p.table_name=c.table_name AND k.column_name=c.column_name),c.character_maximum_length
                FROM information_schema.columns c WHERE c.table_schema=%s AND c.table_name=%s
                ORDER BY c.ordinal_position''', (namespace, table))
            return [{'name': row[0], 'type': row[1], 'nullable': row[2] == 'YES', 'primary_key': bool(row[3]),
                     'character_maximum_length': row[4]}
                    for row in cursor.fetchall()]

    def query(self, sql, parameters=(), limit=1000):
        with self._interruptible():
            return self._query(sql, parameters, limit)

    def _query(self, sql, parameters=(), limit=1000):
        if type(limit) is not int or not 1 <= limit <= 10000:
            raise ValueError('Query result limit must be between 1 and 10000')
        sql = validate_readonly_sql(sql, dialect=self.driver)
        if self.driver == 'sqlite':
            permitted = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
            def authorize(action, arg1, arg2, database, trigger):
                if action == sqlite3.SQLITE_FUNCTION and (arg2 or '').lower() in ('load_extension', 'writefile'):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK if action in permitted else sqlite3.SQLITE_DENY
            self.connection.set_authorizer(authorize)
        cursor = self.connection.cursor()
        try:
            bounded = f'SELECT * FROM ({sql}\n) AS harness_relation_result LIMIT {limit + 1}'
            if parameters:
                cursor.execute(bounded, parameters)
            else:
                cursor.execute(bounded)
            if cursor.description is None:
                raise ValueError('Expected a read-only query returning rows')
            rows = cursor.fetchmany(limit + 1)
            self.receipts.append({'sql': sql, 'parameters_hash': hashlib.sha256(json.dumps(
                parameters, default=serializable, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
                'returned_rows': min(len(rows), limit), 'truncated': len(rows) > limit,
                'read_snapshot': self.snapshot_id})
            from harness.results.values import typed_rows
            result = typed_rows([item[0] for item in cursor.description], rows[:limit])
            # Connector observations retain their published binary envelope;
            # positional type hints still describe the original source cells.
            result['rows'] = [[{'encoding': 'hex', 'value': bytes(value).hex()}
                if isinstance(value, (bytes, bytearray, memoryview)) else encoded
                for value, encoded in zip(row, converted)]
                for row, converted in zip(rows[:limit], result['rows'])]
            return {**result,
                    'truncated': len(rows) > limit, 'limit': limit}
        finally:
            cursor.close()
            if self.driver == 'sqlite':
                self.connection.set_authorizer(None)


@contextmanager
def query_session(source):
    """Source credentials and access policy stay behind the connector boundary.

    Every check and final SELECT sees the same database snapshot. The connection
    is read-only and closed without committing. A timeout or query error aborts
    the whole analysis; its checks are never presented as an approved result.
    """
    timeout = getattr(source, 'relation_timeout_seconds', 120)
    if type(timeout) is not int or not 1 <= timeout <= 120:
        raise ValueError('Relation timeout must be an integer between 1 and 120')
    started_at = time.monotonic()
    deadline = started_at + timeout
    check = _CANCELLATION.get()
    if check is not None:
        check()
    with source.connect(timeout_seconds=timeout) as connection:
        if source.driver == 'sqlite':
            connection.execute('BEGIN')
        else:
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        session = QuerySession(connection, source.driver, timeout_seconds=timeout, deadline=deadline, started_at=started_at)
        session._poll(force=True)
        yield session
