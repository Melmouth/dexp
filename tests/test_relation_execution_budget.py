"""Execution deadlines and cancellation interrupt actual SQL, not just its result."""
from contextlib import closing
from threading import Event, Timer
import sqlite3
import time

import pytest

from harness.connectors import default_registry
from harness.core import StoreError
from harness.data.query_session import QuerySession, relation_execution
from harness.data.sources import Source
from harness.relations import RelationError


EXPENSIVE = '''WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<100000000)
    SELECT SUM(x) FROM n'''


@pytest.mark.parametrize('value', [False, 0, -1, 121, 1.5, '120'])
def test_relation_timeout_is_bounded_operator_configuration(value):
    with pytest.raises(ValueError):
        Source('local', 'sqlite', 'unused', relation_timeout_seconds=value)
    with pytest.raises(ValueError):
        default_registry().validate('local', {'driver': 'sqlite', 'location': 'unused', 'relation_timeout_seconds': value})


def test_configured_timeout_reaches_source_factory_without_model_argument(tmp_path):
    connector = default_registry().create('local', {'driver': 'sqlite', 'location': 'unused',
        'relation_timeout_seconds': 7}, tmp_path)
    assert connector.source.relation_timeout_seconds == 7


def test_strictest_logical_source_timeout_controls_a_shared_execution_snapshot(tmp_path, monkeypatch):
    from harness.data import DataService
    path = tmp_path / 'fixture.sqlite3'
    with closing(sqlite3.connect(path)) as db:
        db.executescript('CREATE TABLE source_rows(id INTEGER PRIMARY KEY);'
            'CREATE TABLE target_rows(id INTEGER PRIMARY KEY);'
            'INSERT INTO source_rows VALUES(1);INSERT INTO target_rows VALUES(1)')
    data = DataService(tmp_path / 'catalog', [Source('slow', 'sqlite', str(path), relation_timeout_seconds=120),
        Source('strict', 'sqlite', str(path), relation_timeout_seconds=1)])
    data.refresh('slow')
    data.refresh('strict')
    observed = []
    original = QuerySession.query
    def capture(self, *args, **kwargs):
        observed.append(self.deadline - self.started_at)
        return original(self, *args, **kwargs)
    monkeypatch.setattr(QuerySession, 'query', capture)
    report = data.relationships.validate(definition={'schema_version': 1, 'name': 'Explicit cross-alias rule',
        'source': 'data://slow/main/source_rows', 'target': 'data://strict/main/target_rows',
        'keys': [{'source': 'id', 'target': 'id'}], 'source_grain': ['id'], 'target_grain': ['id'],
        'cardinality': '1:1', 'provenance': {'ref': 'fixture', 'method': 'declared'}})
    assert report['ok'] and observed and all(seconds <= 1 for seconds in observed)


def test_sqlite_deadline_interrupts_statement_and_records_no_successful_receipt():
    with closing(sqlite3.connect(':memory:')) as db:
        session = QuerySession(db, 'sqlite', deadline=time.monotonic() + 0.04)
        started = time.monotonic()
        with pytest.raises(RelationError) as error:
            session.query(EXPENSIVE)
        assert error.value.code == 'relation_deadline_exceeded'
        assert time.monotonic() - started < 0.8
        assert session.receipts == []
        assert db.execute('SELECT 1').fetchone() == (1,)


def test_sqlite_explicit_cancellation_interrupts_statement():
    with closing(sqlite3.connect(':memory:')) as db:
        session = QuerySession(db, 'sqlite')
        timer = Timer(0.03, session.cancel)
        timer.start()
        started = time.monotonic()
        try:
            with pytest.raises(RelationError) as error:
                session.query(EXPENSIVE)
        finally:
            timer.cancel()
            timer.join(timeout=1)
        assert error.value.code == 'relation_cancelled'
        assert time.monotonic() - started < 0.8 and session.receipts == []


def test_runtime_cancellation_scope_is_checked_while_sql_is_executing():
    cancelled = Event()
    def check():
        if cancelled.is_set():
            raise StoreError('run_closed', 'Run is no longer running')
    with closing(sqlite3.connect(':memory:')) as db, relation_execution(check_cancelled=check):
        session = QuerySession(db, 'sqlite')
        timer = Timer(0.02, cancelled.set)
        timer.start()
        try:
            with pytest.raises(StoreError) as error:
                session.query(EXPENSIVE)
        finally:
            timer.cancel()
            timer.join(timeout=1)
        assert error.value.code == 'run_closed' and session.receipts == []


class CancelledPostgres:
    def __init__(self):
        self.cancelled = Event()
        self.commands = []

    def cancel(self):
        self.cancelled.set()

    def cursor(self):
        connection = self
        class Cursor:
            description = [('sum',)]
            def execute(self, sql, parameters=()):
                connection.commands.append((sql, parameters))
                if 'harness_relation_result' in sql:
                    assert connection.cancelled.wait(1), 'watchdog failed to cancel blocked SQL'
                    raise RuntimeError('driver cancelled statement')
            def close(self):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *_):
                self.close()
        return Cursor()


def test_postgres_deadline_sets_server_timeout_and_cancels_blocked_driver():
    connection = CancelledPostgres()
    session = QuerySession(connection, 'postgres', deadline=time.monotonic() + 0.04)
    with pytest.raises(RelationError) as error:
        session.query('SELECT 1')
    assert error.value.code == 'relation_deadline_exceeded'
    assert connection.cancelled.is_set() and session.receipts == []
    assert connection.commands[0][0].startswith('SELECT set_config')
    assert 1 <= int(connection.commands[0][1][0]) <= 40


def test_postgres_runtime_cancellation_preserves_original_public_error_code():
    connection = CancelledPostgres()
    cancelled = Event()
    def check():
        if cancelled.is_set():
            raise StoreError('run_closed', 'Run is no longer running')
    with relation_execution(check_cancelled=check):
        session = QuerySession(connection, 'postgres')
        timer = Timer(0.02, cancelled.set)
        timer.start()
        try:
            with pytest.raises(StoreError) as error:
                session.query('SELECT 1')
        finally:
            timer.cancel()
            timer.join(timeout=1)
    assert error.value.code == 'run_closed' and connection.cancelled.is_set() and session.receipts == []
