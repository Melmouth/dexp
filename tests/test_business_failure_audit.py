"""Regressions reproduced in the desktop business investigation."""
import json

import pytest

from harness.compat.query_broker import QueryClient, QueryDispatcher, QueryFailure, failure_code, serve
from tests.parity.helpers import load_module
from tests.test_analytical_read_plans import RecordedPostgres
from harness.connectors.postgres_analysis import PostgresAnalysis
from tests.test_query_broker import CustomQuery, app


@pytest.mark.parametrize('data_type', ['boolean', 'bool', 'pg_catalog.bool', ' BOOLEAN '])
@pytest.mark.parametrize('scd2', [True, False])
def test_boolean_profile_uses_native_boolean_aggregates(data_type, scd2):
    class Session(RecordedPostgres):
        def columns(self, schema, table):
            columns = [{'name':'deleted','type':data_type}]
            return columns + ([{'name':'_record_end_date','type':'timestamp'}] if scd2 else [])
    session = Session(data_type)
    analysis = PostgresAnalysis(session, 'dwh', 'silver', 'contract','data://dwh/silver/contract',None)
    analysis.profile('deleted')
    statement = session.statements[0]
    assert 'BOOL_AND("deleted") AS min_val' in statement
    assert 'BOOL_OR("deleted") AS max_val' in statement
    assert ('"_record_end_date" IS NULL' in statement) is scd2
    assert 'COUNT("deleted")' in statement and 'COUNT(DISTINCT "deleted")' in statement


def test_profile_uses_actual_snapshot_type_instead_of_stale_catalog_estimate(tmp_path):
    index = load_module('column_index','current').ColumnIndex(str(tmp_path/'catalog.sqlite3'))
    with index._connect() as connection:
        connection.execute("INSERT INTO column_metadata(db,schema_name,table_name,column_name,data_type,search_text) "
            "VALUES('business','silver','contract','flag','numeric','flag')")
    assert index.get_column_type('business','silver','contract','flag') == 'numeric'
    session = RecordedPostgres('boolean')
    analysis = PostgresAnalysis(session, 'business','silver','contract','data://business/silver/contract',None)
    analysis.profile('flag')
    assert 'BOOL_AND("flag")' in session.statements[0]


def test_recorded_type_and_temporal_scope_preserve_case_sensitive_source_aliases(tmp_path):
    index = load_module('column_index', 'current').ColumnIndex(str(tmp_path / 'catalog.sqlite3'))
    with index._connect() as connection:
        connection.executemany(
            'INSERT INTO column_metadata(db,schema_name,table_name,column_name,data_type,search_text) '
            'VALUES(?,?,?,?,?,?)',
            [('Business', 'silver', 'contract', 'deleted', 'boolean', 'deleted'),
             ('Business', 'silver', 'contract', '_record_end_date', 'timestamp', 'end'),
             ('business', 'silver', 'contract', 'deleted', 'numeric', 'deleted')])
    assert index.get_column_type('Business', 'silver', 'contract', 'deleted') == 'boolean'
    assert index.get_column_type('business', 'silver', 'contract', 'deleted') == 'numeric'
    assert index.has_column('Business', 'silver', 'contract', '_record_end_date')
    assert not index.has_column('business', 'silver', 'contract', '_record_end_date')


@pytest.mark.parametrize(('code', 'expected'), [
    ('42601', 'query_syntax_error'), ('42703', 'query_column_unknown'),
    ('42P01', 'query_relation_unknown'), ('42702', 'query_column_ambiguous'),
    ('42883', 'query_operation_unsupported'), ('42804', 'query_type_mismatch'),
    ('42501', 'source_access_denied'), ('XX999', 'query_execution_failed'),
])
def test_driver_codes_cross_private_channel_without_private_error_text(tmp_path, code, expected):
    class DriverError(RuntimeError):
        pgcode = code
    calls = []
    def query(*args):
        calls.append(args)
        raise DriverError('SECRET_DSN_PASSWORD_AND_QUERY_CONTENT')
    connector = CustomQuery(callback=query)
    runtime = app(tmp_path, connector)
    try:
        result = runtime.call('legacy.execute_sql', {'sql': 'SELECT 1', 'db': 'business'})
        assert not result.ok and result.error.code == expected, result.to_dict()
        assert len(calls) == 1
        assert 'SECRET_' not in json.dumps(result.to_dict())
        assert runtime.store.get_run(result.run_id)['calls'] == 1
    finally:
        runtime.store.close()


def test_wrapped_and_unknown_driver_diagnostics_are_safe():
    inner = RuntimeError('private')
    inner.sqlstate = '42601'
    outer = RuntimeError('connection detail')
    outer.__cause__ = inner
    assert failure_code(outer) == 'query_syntax_error'
    outer.__cause__ = outer
    assert failure_code(outer) == 'query_execution_failed'
    inner.sqlstate = {'untrusted': 'object'}
    assert failure_code(inner) == 'query_execution_failed'


def test_generic_failure_is_not_silently_classified_from_its_message():
    error = ValueError('42601 syntax error including a private connection URL')
    assert failure_code(error) == 'query_execution_failed'
