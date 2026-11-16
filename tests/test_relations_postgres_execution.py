"""Explicit opt-in PostgreSQL source execution; all fixture tables are temporary."""
from copy import deepcopy
import os
from threading import Event, Timer
import time

import pytest

from harness.core import StoreError
from harness.data.query_session import QuerySession, relation_execution
from harness.relations import RelationError, assess_validation, compile_validation
from harness.relations.compiler import SQLBuilder


@pytest.fixture
def postgres():
    dsn = os.environ.get('HARNESS_RELATION_TEST_DSN')
    if not dsn:
        pytest.skip('Explicit disposable PostgreSQL relation fixture DSN required')
    psycopg2 = pytest.importorskip('psycopg2')
    connection = psycopg2.connect(dsn, connect_timeout=5)
    try:
        with connection.cursor() as cursor:
            cursor.execute('''CREATE TEMPORARY TABLE relation_orders(id INTEGER,k INTEGER,org TEXT,at TIMESTAMPTZ,
                __harness_relation_row INTEGER);
                CREATE TEMPORARY TABLE relation_versions(id INTEGER,k INTEGER,org TEXT,starts TIMESTAMPTZ,
                ends TIMESTAMPTZ,deleted BOOLEAN);
                INSERT INTO relation_orders VALUES(1,10,'A','2025-01-01',0),(1,10,'A','2025-01-01',0),
                    (2,10,'A','2025-06-01',0),(3,NULL,'A',NULL,0),(4,10,'B','2025-06-01',0);
                INSERT INTO relation_versions VALUES(1,10,'A','2024-01-01','2025-01-01',false),
                    (2,10,'A','2025-01-01',NULL,false),(2,10,'A','2025-01-01',NULL,false),
                    (3,10,'B','2025-01-01',NULL,false),(4,NULL,'A',NULL,NULL,false),
                    (5,10,'A','2025-01-01',NULL,true)''')
            cursor.execute('SELECT nspname FROM pg_namespace WHERE oid=pg_my_temp_schema()')
            schema = cursor.fetchone()[0]
        connection.commit()
        connection.set_session(readonly=True, isolation_level='REPEATABLE READ')
        session = QuerySession(connection, 'postgres')
        def resolve(uri):
            name = uri.rsplit('/', 1)[1]
            return {'source': 'fixture', 'namespace': schema, 'name': name, 'columns': session.columns(schema, name)}
        definition = {'schema_version': 1, 'name': 'Physical temporal relation',
            'source': f'data://fixture/{schema}/relation_orders', 'target': f'data://fixture/{schema}/relation_versions',
            'source_role': 'buyer', 'target_role': 'seller',
            'keys': [{'source': 'k', 'target': 'k'}, {'source': 'org', 'target': 'org'}],
            'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'deleted'},
                'right': {'type': 'boolean', 'value': False}},
            'temporal': {'at': {'side': 'source', 'column': 'at'},
                'start': {'side': 'target', 'column': 'starts'}, 'end': {'side': 'target', 'column': 'ends'}},
            'source_grain': ['id'], 'target_grain': ['id'], 'cardinality': 'N:1',
            'provenance': {'ref': 'temporary fixture', 'method': 'declared'}}
        yield connection, session, resolve, definition
    finally:
        connection.rollback()
        connection.close()


@pytest.mark.parametrize('mode', ['temporal', 'plain', 'self'])
def test_postgres_set_join_matches_per_row_oracle_with_physical_duplicates_and_nulls(postgres, mode):
    _, session, resolve, original = postgres
    value = deepcopy(original)
    if mode == 'plain':
        value['temporal'] = None
    if mode == 'self':
        value.update(target=value['source'], temporal=None, conditions=None)
    plan = compile_validation(value, resolve, 'postgres')
    measured = {}
    for name, query in plan.queries.items():
        measured[name] = session.query(query.sql, query.parameters, limit=2)
    report = assess_validation(plan, measured)
    for side in ('source', 'target'):
        builder = SQLBuilder(resolve, 'postgres')
        on = builder.relation(plan.definition)
        outer, inner, other = ('s', 't', 'target') if side == 'source' else ('t', 's', 'source')
        table, target = builder.schemas[plan.definition[side]], builder.schemas[plan.definition[other]]
        sql = (f'SELECT (SELECT COUNT(*) FROM {target.table} AS "{inner}" WHERE {on}) AS matches '
            f'FROM {table.table} AS "{outer}"')
        rows = session.query(builder.finish(sql), tuple(builder.parameters), limit=100)['rows']
        counts = [int(row[0]) for row in rows]
        expected = {'rows': len(counts), 'unmatched_rows': counts.count(0), 'single_match_rows': counts.count(1),
            'multi_match_rows': sum(count > 1 for count in counts), 'joined_rows': sum(counts), 'max_matches': max(counts, default=0)}
        assert report['measurements'][side + '_matches'] == expected


def test_real_postgres_deadline_cancels_server_statement(postgres):
    connection, _, _, _ = postgres
    session = QuerySession(connection, 'postgres', deadline=time.monotonic() + 0.08)
    started = time.monotonic()
    with pytest.raises(RelationError) as error:
        session.query('SELECT pg_sleep(5)')
    assert error.value.code == 'relation_deadline_exceeded'
    assert time.monotonic() - started < 1.5 and session.receipts == []


def test_real_postgres_runtime_cancel_interrupts_server_statement(postgres):
    connection, _, _, _ = postgres
    cancelled = Event()
    def check():
        if cancelled.is_set():
            raise StoreError('run_closed', 'Run is no longer running')
    with relation_execution(check_cancelled=check):
        session = QuerySession(connection, 'postgres')
        timer = Timer(0.04, cancelled.set)
        timer.start()
        started = time.monotonic()
        try:
            with pytest.raises(StoreError) as error:
                session.query('SELECT pg_sleep(5)')
        finally:
            timer.cancel()
            timer.join(timeout=1)
    assert error.value.code == 'run_closed'
    assert time.monotonic() - started < 1.5 and session.receipts == []


def test_real_postgres_operator_cancel_is_typed_without_claiming_a_deadline(postgres):
    connection, _, _, _ = postgres
    session = QuerySession(connection, 'postgres')
    timer = Timer(0.04, connection.cancel)
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(RelationError) as error:
            session.query('SELECT pg_sleep(5)')
    finally:
        timer.cancel()
        timer.join(timeout=1)
    assert error.value.code == 'relation_cancelled'
    assert time.monotonic() - started < 1.5 and session.receipts == []
