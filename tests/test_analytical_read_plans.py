"""Technical oracles for connector plans; no external database or model calls."""
from copy import deepcopy
import sqlite3

import pytest

from harness.analysis.plans import ReadPlan, ReadStep, PlanExecutor
from harness.core import StoreError
from harness.data.query_session import QuerySession


@pytest.fixture
def session():
    connection = sqlite3.connect(':memory:')
    connection.executescript('CREATE TABLE items(id INTEGER, value NUMERIC); '
        'INSERT INTO items VALUES(1,10),(2,20),(3,NULL);')
    connection.commit()
    connection.execute('BEGIN')
    try:
        yield QuerySession(connection, 'sqlite')
    finally:
        connection.close()


def test_semantically_identical_steps_share_a_receipt_only_inside_one_snapshot(session):
    executor = PlanExecutor(session, 'sqlite')
    query = 'SELECT COUNT(*) AS n FROM items'
    result = executor.execute(ReadPlan((ReadStep('count', 'Volume', query),
        ReadStep('same', 'Réutilisation', query, depends_on=('count',))), 'sqlite'))
    assert [item['result']['rows'] for item in result] == [[[3]], [[3]]]
    assert [item['reused_within_snapshot'] for item in result] == [False, True]
    assert len(session.receipts) == 1
    result[0]['result']['rows'][0][0] = 999
    later = executor.execute(ReadPlan((ReadStep('later', 'Volume', query),), 'sqlite'))
    assert later[0]['result']['rows'] == [[3]]
    assert len(session.receipts) == 1


@pytest.mark.parametrize('steps', [
    (ReadStep('same', 'A', 'SELECT 1'), ReadStep('same', 'B', 'SELECT 2')),
    (ReadStep('before', 'A', 'SELECT 1', depends_on=('after',)), ReadStep('after', 'B', 'SELECT 2')),
    (ReadStep('safe', 'A', 'SELECT 1'), ReadStep('write', 'B', 'DELETE FROM items')),
])
def test_the_complete_plan_is_validated_before_source_execution(session, steps):
    with pytest.raises(ValueError):
        PlanExecutor(session, 'sqlite').execute(ReadPlan(steps, 'sqlite'))
    assert not session.receipts
    assert session.connection.execute('SELECT COUNT(*) FROM items').fetchone()[0] == 3


def test_failure_keeps_prefix_evidence_and_never_retries_the_same_source_snapshot(session):
    executor = PlanExecutor(session, 'sqlite')
    results = executor.execute(ReadPlan((ReadStep('one', 'One', 'SELECT 1'),
        ReadStep('bad', 'Bad', 'SELECT * FROM absent'), ReadStep('dependent', 'Dependent',
        'SELECT 2', depends_on=('bad',)), ReadStep('other', 'Other', 'SELECT 3')), 'sqlite'))
    assert [item['status'] for item in results] == ['completed', 'failed', 'skipped', 'skipped']
    assert results[0]['result']['rows'] == [[1]]
    assert len(session.receipts) == 1
    assert 'absent' not in str(results[1]['error'])
    again = executor.execute(ReadPlan((ReadStep('again', 'Again', 'SELECT * FROM absent'),), 'sqlite'))
    assert again[0]['status'] == 'skipped'
    assert len(session.receipts) == 1


def test_snapshot_change_cannot_reuse_old_reads(session):
    executor = PlanExecutor(session, 'sqlite')
    session.snapshot_id = 'different'
    with pytest.raises(ValueError, match='snapshot'):
        executor.execute(ReadPlan((ReadStep('count', 'Count', 'SELECT 1'),), 'sqlite'))
    assert not session.receipts


def test_runtime_cancellation_is_not_converted_to_a_source_failure(session):
    def cancelled():
        raise StoreError('run_cancelled', 'Cancelled')
    session.check_cancelled = cancelled
    with pytest.raises(StoreError) as error:
        PlanExecutor(session, 'sqlite').execute(ReadPlan((ReadStep('one', 'One', 'SELECT 1'),), 'sqlite'))
    assert error.value.code == 'run_cancelled'
    assert not session.receipts


def test_mutable_parameters_cannot_modify_an_admitted_plan():
    with pytest.raises(ValueError, match='immutable'):
        ReadStep('one', 'One', 'SELECT ?', parameters=([1],))


class RecordedPostgres:
    """SQL/type-contract fixture, explicitly not a live PostgreSQL execution."""
    snapshot_id = 'postgres-fixture'
    driver = 'postgres'

    def __init__(self, column_type='boolean'):
        self.column_type, self.statements, self.receipts = column_type, [], []

    def columns(self, _schema, _table):
        return [{'name': 'flag', 'type': self.column_type, 'nullable': True}]

    def query(self, sql, parameters=(), limit=1000):
        import sqlglot
        assert sqlglot.parse_one(sql, dialect='postgres')
        self.statements.append(sql)
        if 'source_clock_utc' in sql:
            values = {'last_update_raw': '2026-01-01T00:00:00Z', 'last_update': '2026-01-01T00:00:00Z',
                'total_rows': 3, 'non_null_timestamps': 2, 'delay_hours': '4.5', 'source_clock_utc': '2026-01-01T04:30:00Z'}
        elif 'last_update_raw' in sql:
            values = {'last_update_raw': '2026-01-01', 'total_rows': 3, 'non_null_timestamps': 2}
        elif 'distinct_values' in sql:
            values = {'total': 3, 'non_null': 2, 'distinct_values': 2, 'null_pct': '33.33', 'min_val': False, 'max_val': True}
        elif 'stored_type' in sql:
            values = {'value': True, 'stored_type': 'boolean', 'cnt': 1, 'pct': '50.00'}
        else:
            values = {'total_rows': 3}
        result = {'columns': list(values), 'rows': [list(values.values())], 'truncated': False}
        self.receipts.append({'sql': sql, 'returned_rows': 1, 'truncated': False, 'read_snapshot': self.snapshot_id})
        return deepcopy(result)


def test_postgres_boolean_profile_uses_native_aggregates_without_legacy_server():
    from harness.connectors.postgres_analysis import PostgresAnalysis
    session = RecordedPostgres()
    analysis = PostgresAnalysis(session, 'customer', 'silver', 'items', 'data://customer/silver/items', None)
    analysis.profile('flag')
    assert 'BOOL_AND("flag")' in session.statements[0]
    assert 'BOOL_OR("flag")' in session.statements[0]
    assert analysis.measurements['profile']['min_val'] is False
    assert len(session.statements) == 2
    assert analysis.result('profile_column')['dialect'] == 'postgres'


@pytest.mark.parametrize(('kind', 'zone', 'verified'), [
    ('timestamp with time zone', None, True),
    ('timestamp without time zone', None, False),
    ('timestamp without time zone', 'Europe/Paris', True),
    ('date', None, False),
])
def test_postgres_freshness_requires_observed_timezone_semantics(kind, zone, verified):
    from harness.connectors.postgres_analysis import PostgresAnalysis
    session = RecordedPostgres(kind)
    analysis = PostgresAnalysis(session, 'customer', 'silver', 'items', 'data://customer/silver/items', None,
        temporal_timezone=zone)
    observed = analysis.freshness('flag')
    assert observed['global_maximum_verified'] is verified
    assert (observed['delay_hours'] == 4.5) if verified else observed['delay_hours'] is None
    assert len(session.statements) == 1


def test_raw_sql_runtime_cancellation_interrupts_cpu_query_without_worker(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from harness.data.sources import Source
    from harness.data.query_session import relation_execution
    path = tmp_path / 'cancel.sqlite3'
    with sqlite3.connect(path):
        pass
    source = Source('business','sqlite',str(path))
    entered, cancelled = Event(), Event()
    def check():
        entered.set()
        if cancelled.is_set():
            raise StoreError('run_cancelled','Cancelled')
    def read():
        with relation_execution(check_cancelled=check):
            return source.query_rows('WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<100000000) SELECT SUM(x) FROM n')
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(read)
        assert entered.wait(2)
        cancelled.set()
        with pytest.raises(StoreError) as error:
            future.result(timeout=5)
        assert error.value.code == 'run_cancelled'


def test_historical_relation_score_never_credits_current_quality():
    from types import SimpleNamespace
    from harness.analysis.quality_history import relationship_history
    from harness.analysis.quality import QualityEngine
    row = {'id':'business-relation','revision':'v1','dependency':{'kind':'relation','id':'business-relation'}}
    history = {'created_at':'2020-01-01T00:00:00Z','scope':{'source':'observed'},
        'source_state':{'snapshot':'old'},'report':{'status':'valid','ok':True,
            'measurements':{'source_matches':{'rows':10,'unmatched_rows':0}}}}
    service = SimpleNamespace(relationships=SimpleNamespace(
        list=lambda **args:{'relations':[row],'truncated':False},
        get=lambda *args:{'validation_history':{'validations':[history]}}))
    result, dependencies = relationship_history(service,'data://business/main/orders',QualityEngine(None))
    assert result['historical_score']['score'] == 100 and result['measured_relations'] == 1
    assert result['counted_in_current_quality_score'] is False and result['freshness']=='not_assumed'
    assert len(result['observations']) == 1 and dependencies == [row['dependency']]
    history['report']['status'] = 'incomplete'
    result, _ = relationship_history(service,'data://business/main/orders',QualityEngine(None))
    assert result['historical_score'] is None and result['measured_relations'] == 0
