"""Native producer values, partial execution and compatibility presentations."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import sqlite3
from types import SimpleNamespace
import time

import pytest

from harness.results.capture import Capture, CaptureLimitError, active
from harness.compat.ranking import validate_ranking_policy
from harness.analysis import settings as quality_registry
from harness.data import catalog_index as column_index

from harness.results import validate_tool_result


@pytest.fixture
def server(monkeypatch):
    from harness.compat.queries import CanonicalQueries
    from harness.access import SourceAccessPolicy
    connector = SimpleNamespace(capabilities={'query'}, query_dialect='sqlite')
    service = SimpleNamespace(connector_registry=SimpleNamespace(get=lambda name: connector),
        access_policy=SourceAccessPolicy())
    port = SimpleNamespace(execute_query_rows=lambda sql, db='dwh', **kwargs: (['n'], [(1,)], 1))
    class Dispatcher:
        def __init__(self, *args, **kwargs): pass
        def execute(self, request):
            columns, rows, total = port.execute_query_rows(request['sql'], request['source'])
            return {'columns':columns, 'rows':rows, 'total':total, 'truncated':False}
    monkeypatch.setattr('harness.compat.queries.QueryDispatcher', Dispatcher)
    port.adapter = CanonicalQueries(service)
    return port


def invoke(server, tool, arguments, **options):
    result = server.adapter.call(tool, arguments)
    return {'ok':result.ok,'typed_result':result.data,
        'code':result.error.code if result.error else None}


def test_cells_with_error_words_and_long_text_remain_successful_exact_data(server):
    tail = 'FINAL_VALUE_8f94a3'
    long_value = 'Erreur : a legitimate business value\t\n' + 'é' * 60_000 + tail
    instant = datetime(2026, 11, 12, 12, 3, 4, tzinfo=timezone.utc)
    values = [long_value, Decimal('1234567890123456789.001200'), None, '', instant, b'\x00\xff', timedelta(microseconds=3)]
    server.execute_query_rows = lambda *args, **kwargs: (['same', 'same', 'null', 'empty', 'at', 'bytes', 'interval'], [tuple(values)], 1)
    result = invoke(server, 'execute_sql', {'sql': 'SELECT 1', 'db': 'dwh'})
    assert result['ok'] is True
    data = validate_tool_result(result['typed_result'], 'execute_sql')
    block = data['blocks'][0]
    assert block['columns'][:2] == ['same', 'same']
    assert block['rows'][0] == [long_value, '1234567890123456789.001200', None, '', instant.isoformat(), '00ff', '0:00:00.000003']
    assert block['column_types'] == ['str', 'Decimal', 'unknown', 'str', 'datetime', 'bytes', 'timedelta']
    assert tail in block['rows'][0][0]  # Complete value is retained once, without a duplicate prose table.
    assert active() is None


def test_parallel_batch_preserves_requested_order_successes_and_safe_failure(server):
    def source(sql, db='dwh', **kwargs):
        if 'missing' in sql:
            raise RuntimeError('PRIVATE_DRIVER_CONNECTION_PASSWORD')
        if 'slow' in sql:
            time.sleep(.03)
        return ['label'], [(sql,)], 1
    server.execute_query_rows = source
    result = invoke(server, 'execute_sql_batch', {'queries': [
        {'sql': "SELECT 'slow'", 'label': 'first'},
        {'sql': 'SELECT missing', 'label': 'middle'},
        {'sql': "SELECT 'fast'", 'label': 'last'},
    ], 'db': 'dwh'})
    assert result['ok'] is False
    data = validate_tool_result(result['typed_result'], 'execute_sql_batch')
    assert data['status'] == 'partial'
    assert [block['status'] for block in data['blocks']] == ['completed', 'failed', 'completed']
    assert [block['index'] for block in data['blocks']] == [0, 1, 2]
    assert data['blocks'][0]['rows'] == [["SELECT 'slow'"]]
    assert data['blocks'][2]['rows'] == [["SELECT 'fast'"]]
    assert 'PRIVATE_DRIVER_CONNECTION_PASSWORD' not in json.dumps(result)
    assert not data.get('text')


def test_every_failed_batch_is_failed_not_partial_due_to_input_conventions(server):
    def source(*args, **kwargs):
        raise RuntimeError('private details')
    server.execute_query_rows = source
    result = invoke(server, 'execute_sql_batch', {'queries': [{'sql': 'SELECT missing'}], 'db': 'dwh'})
    assert result['ok'] is False and result['typed_result']['status'] == 'failed'
    validate_tool_result(result['typed_result'], 'execute_sql_batch')


def test_explicit_capture_bound_refuses_without_successful_truncation():
    capture = Capture('execute_sql', {}, max_bytes=1024)
    with pytest.raises(CaptureLimitError):
        capture.sql_block('large','SELECT fixture','business',['large'], [('x'*4000,)],1)
    assert capture.blocks == []


def test_capture_limit_is_cumulative_and_keeps_previous_blocks_explicit():
    capture = Capture('execute_sql_batch', {}, max_bytes=2300)
    capture.sql_block('first', 'SELECT 1', 'source', ['v'], [('x' * 1000,)], 1)
    with pytest.raises(CaptureLimitError):
        capture.sql_block('second', 'SELECT 2', 'source', ['v'], [('y' * 1000,)], 1)
    result = capture.result(text='safe', preprod_active=False)
    assert result['status'] == 'partial' and len(result['blocks']) == 1
    assert result['meta']['errors'][0]['code'] == 'result_storage_limit'
    assert len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode()) <= 2300


def test_assembled_metadata_and_text_cannot_escape_the_capture_bound():
    capture = Capture('perf_report', {}, max_bytes=1024)
    capture.record('report', {'native': 'x' * 700})
    with pytest.raises(CaptureLimitError):
        capture.result(text='y' * 700, preprod_active=False)


def test_failed_health_diagnostics_are_safe_but_business_verdicts_are_preserved():
    capture = Capture('km_healthcheck', {})
    capture.record('health', [
        {'status': 'error', 'reason': 'password=PRIVATE_DRIVER_SECRET', 'checks': {
            'source': {'passed': None, 'error': True, 'detail': 'postgres://PRIVATE_DRIVER_SECRET'},
            'target': {'passed': True}}},
        {'status': 'unhealthy', 'reason': 'The customer has no matching organization.',
         'checks': {'cardinality': {'passed': False, 'detail': 'Two active supplier versions overlap.'}}},
    ])
    capture.failure('health_measurement_unavailable', 'Some checks could not complete.')
    result = capture.result(text='Private renderer', preprod_active=False)
    assert 'PRIVATE_DRIVER_SECRET' not in json.dumps(result)
    assert result['data']['health'][1]['reason'] == 'The customer has no matching organization.'
    assert result['data']['health'][1]['checks']['cardinality']['detail'] == 'Two active supplier versions overlap.'
    assert result['status'] == 'partial' and result['text'] == ''


def test_mixed_and_nested_scalar_types_have_positional_hints_without_duplicate_values():
    capture = Capture('execute_sql', {})
    capture.sql_block('typed', 'SELECT fixture', 'source', ['mixed', 'nested'], [
        (Decimal('1.2300'), {'array': [Decimal('0.0000100'), b'\x00\xff']}),
        ('1.2300', {'array': ['0.0000100', '00ff']}),
    ], 2)
    result = validate_tool_result(capture.result(text='view', preprod_active=False), 'execute_sql')
    block = result['blocks'][0]
    assert block['rows'][0] == ['1.2300', {'array': ['0.0000100', '00ff']}]
    assert block['cell_types'] == [{'row': 0, 'column': 0, 'type': 'Decimal'},
                                   {'row': 1, 'column': 0, 'type': 'str'}]
    assert block['value_types'] == [
        {'row': 0, 'column': 1, 'path': ['array', 0], 'type': 'Decimal', 'encoding': 'exact_decimal_string'},
        {'row': 0, 'column': 1, 'path': ['array', 1], 'type': 'bytes', 'encoding': 'hex'},
    ]
    assert all('value' not in hint for hint in block['value_types'])


@pytest.mark.parametrize('alias',['business','renamed'])
def test_current_row_convention_is_owned_by_connector_not_source_alias(alias):
    from harness.connectors.sqlite_analysis import SqliteAnalysis
    session=SimpleNamespace(snapshot_id='fixture',columns=lambda *args:[{'name':'_record_end_date'}])
    reader=SqliteAnalysis(session,alias,'main','orders','data://'+alias+'/main/orders',None)
    assert reader.current_filter==' WHERE "_record_end_date" IS NULL'
    no_history=SimpleNamespace(snapshot_id='fixture',columns=lambda *args:[{'name':'id'}])
    reader=SqliteAnalysis(no_history,alias,'main','orders','data://'+alias+'/main/orders',None)
    assert reader.current_filter==''
    assert active() is None


def test_operator_ranking_can_be_neutral_and_rejects_executable_or_nonfinite_policy():
    index = column_index.ColumnIndex.__new__(column_index.ColumnIndex)
    index._fk_refs, index._join_degree = {}, {}
    index.configure_ranking({})
    item = {'column_name': 'value', 'table_name': 'orders', 'schema_name': 'tmp_data', 'db': 'dwh'}
    assert index._rank_score(item, []) == index._rank_score(dict(item, db='another', schema_name='public'), [])
    index.configure_ranking({'source_priorities': {'preferred': 2},
        'schema_penalties': [{'match': 'prefix', 'value': 'tmp_', 'penalty': 7}]})
    assert index._rank_score(dict(item, db='preferred'), []) == -1
    for policy in ({'free_code': 'print(1)'}, {'source_priorities': {'x': float('nan')}},
                   {'schema_penalties': [{'match': 'regex', 'value': '.*', 'penalty': 1}]}):
        with pytest.raises(ValueError):
            validate_ranking_policy(policy)


@pytest.mark.parametrize('value', [-1, 101, float('nan'), float('inf'), True, None])
def test_invalid_completeness_has_no_mutation(tmp_path, value):
    registry = quality_registry.QualityRegistry(str(tmp_path / 'quality.sqlite3'))
    registry.set_completeness_threshold('source', 'schema', 'table', 'amount', 90)
    before = registry.get_completeness_thresholds('source', 'schema', 'table')
    with pytest.raises(quality_registry.QualitySettingError) as error:
        registry.set_completeness_threshold('source', 'schema', 'table', 'amount', value)
    assert error.value.code == 'invalid_quality_setting'
    assert registry.get_completeness_thresholds('source', 'schema', 'table') == before


@pytest.mark.parametrize('alert,critical', [(-1, 1), (2, 1), (float('nan'), 3), (0, float('inf')), (True, 3)])
def test_invalid_freshness_bounds_have_no_mutation(tmp_path, alert, critical):
    path = tmp_path / 'quality.sqlite3'
    registry = quality_registry.QualityRegistry(str(path))
    registry.set_freshness_sla('Custom', 0, 0)
    before = registry.get_freshness_sla('Custom')
    with pytest.raises(quality_registry.QualitySettingError):
        registry.set_freshness_sla('Custom', alert, critical)
    with pytest.raises(quality_registry.QualitySettingError):
        registry.set_freshness_override('source', 'schema', 'table', alert, critical)
    assert registry.get_freshness_sla('Custom') == before
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT count(*) FROM freshness_override').fetchone()[0] == 0


@pytest.mark.parametrize('dependents', [-1, True, .5, None])
def test_invalid_dependency_count_has_no_mutation(tmp_path, dependents):
    registry = quality_registry.QualityRegistry(str(tmp_path / 'quality.sqlite3'))
    with pytest.raises(quality_registry.QualitySettingError):
        registry.set_spof('source', 'schema', 'table', 'critical', dependents)
    assert registry.get_spof('source', 'schema', 'table') is None


def test_native_values_are_captured_without_mutating_renderer_functions():
    capture = Capture('cost_rse_report', {})
    with capture.scope():
        capture.record('rse', [{'factor':Decimal('0.0000100')}])
    result = capture.result(text='', preprod_active=False)
    assert result['data']['rse'] == [{'factor':'0.0000100'}]
    assert active() is None
    validate_tool_result(result,'cost_rse_report')


def test_nested_parallel_scopes_keep_query_receipts_once_and_restore_parent():
    from harness.results.capture import ContextThreadPoolExecutor
    capture = Capture('km_healthcheck', {}, composed=True)
    with capture.scope():
        def read(index):
            active().sql_block(str(index),'SELECT fixture','business',['id'],[(index,)],1)
        with ContextThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(read, (1,2)))
        capture.record('health', [{'status':'healthy'}])
    value=validate_tool_result(capture.result(text='',preprod_active=False),'km_healthcheck')
    assert len(value['blocks'])==2 and value['meta']['executed'] is True
    assert active() is None


def test_cached_health_is_not_a_new_source_execution():
    capture=Capture('km_health_report', {})
    capture.record('stats',{'health':{'total':1,'healthy':1},'stored_verification':True})
    value=validate_tool_result(capture.result(text='',preprod_active=False),'km_health_report')
    assert not value['meta']['executed'] and not value['blocks']
    assert value['meta']['claim_availability']['claims']['observation'] is False


def test_caveats_are_not_lost_in_structured_capture():
    capture=Capture('cost_lookup', {})
    capture.record('price',{'available':False})
    capture.record('limitations',['Unpriced model','No independent certification'])
    value=validate_tool_result(capture.result(text='',preprod_active=False),'cost_lookup')
    assert value['meta']['limitations']==['Unpriced model','No independent certification']
