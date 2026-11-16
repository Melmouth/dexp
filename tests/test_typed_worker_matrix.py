"""Every retained non-file/non-ETL tool through real SQLite and owned services.

No model, network database or provider home is accessed.
"""
import hashlib
import sqlite3

import pytest

from harness.compat import LegacyBridge
from harness.compat.canonical import TOOLS as ETL_TOOLS
from harness.knowledge.annotation_store import AnnotationStore
from harness.knowledge.join_store import JoinCatalog
from harness.results import validate_tool_result


TABLE = {'schema': 'main', 'table': 'orders'}
PAIR = {'source_schema': 'main', 'source_table': 'orders', 'source_column': 'customer_id',
        'target_schema': 'main', 'target_table': 'customers', 'target_column': 'id'}
CASES = {
    'profile_table': TABLE,
    'profile_column': dict(TABLE, column='amount'),
    'value_distribution': dict(TABLE, column='amount'),
    'check_freshness': dict(TABLE, date_column='_modified_date'),
    'check_duplicates': dict(TABLE, columns='id'),
    'check_nulls': dict(TABLE, columns='amount'),
    'check_scd2_consistency': dict(TABLE, code_column='id'),
    'check_cardinality': PAIR,
    'check_orphans': {'child_schema': 'main', 'child_table': 'orders', 'child_column': 'customer_id',
                      'parent_schema': 'main', 'parent_table': 'customers', 'parent_column': 'id'},
    'find_join_columns': {'schema1': 'main', 'table1': 'orders', 'schema2': 'main', 'table2': 'customers'},
    'km_lookup': {'source_table': 'orders'},
    'km_add': dict(PAIR, cardinality='N:1'),
    'km_delete': {'join_id': 1},
    'km_list': {}, 'km_stats': {},
    'km_find_path': {'source_table': 'orders', 'target_table': 'customers'},
    'km_healthcheck': {}, 'km_health_report': {},
    'search_columns': {'query': 'amount'}, 'column_index_stats': {},
    'doc_add': {'scope': 'table', 'db': 'dwh', 'schema_name': 'main', 'table_name': 'orders',
                'category': 'warning', 'content': 'A second reusable fixture rule.'},
    'doc_confirm': {'annotation_id': 1}, 'doc_delete': {'annotation_id': 1},
    'doc_lookup': {'db': 'dwh', 'schema_name': 'main', 'table_name': 'orders'},
    'doc_search': {'query': 'fixture'},
    'execute_sql': {'sql': 'SELECT 1'},
    'describe_schema': {'schema': 'main'}, 'find_columns': {'pattern': 'amount'},
    'smart_sample': dict(TABLE, n=2, seed='fixture'),
    'search_columns_batch': {'queries': ['amount', 'customer']},
    'doc_search_batch': {'queries': ['fixture']},
    'execute_sql_batch': {'queries': [{'sql': 'SELECT 1'}, {'sql': 'SELECT 2'}]},
    'audit_table': dict(TABLE, columns='amount', code_column='id'),
    'validate_join': PAIR,
    'infra_check': {}, 'demonstrability_score': {},
    'quality_score': TABLE, 'quality_overview': {},
    'quality_set_threshold': {'scope': 'freshness_sla', 'schema_name': 'Daily', 'value': 12, 'reason': '24'},
    'quality_set_spof': {'db': 'dwh', 'schema_name': 'main', 'table_name': 'orders', 'impact': 'Fixture only', 'dependents': 2},
    'preprod_activate': {'confirm': 'HERE BE DRAGONS'},
    'preprod_deactivate': {}, 'preprod_status': {},
    'usage_session_cost': {}, 'usage_report': {}, 'usage_top_sessions': {},
    'usage_compare_codeburn': {}, 'usage_refresh_cache': {},
    'cost_lookup': {},
    'cost_set_price': {'model_key': 'fixture', 'input_per_mtok': 1, 'output_per_mtok': 2, 'source': 'Synthetic test'},
    'cost_set_rse_factor': {'model_key': 'fixture', 'wh_per_mtok_input': 1, 'source': 'Synthetic test'},
    'cost_set_carbon_intensity': {'zone': 'fixture', 'gco2e_per_kwh': 100, 'year': 2026, 'source': 'Synthetic test'},
    'cost_rse_report': {}, 'perf_report': {},
}


def test_worker_matrix_covers_all_fifty_four_retained_names():
    historical = {item['name'] for item in LegacyBridge.manifest()}
    files = {'file_inspect', 'file_read', 'file_search', 'file_write', 'file_join', 'export_query_to_file'}
    assert set(CASES) == historical - ETL_TOOLS - {'etl_refresh_snapshot'} - files
    assert len(CASES) == 54


@pytest.mark.parametrize('tool', sorted(CASES))
def test_real_worker_receipt_for_every_retained_name(tmp_path, tool):
    from harness.data import DataService, Source
    workspace = tmp_path / 'public'
    workspace.mkdir()
    source = tmp_path / 'source.sqlite3'
    with sqlite3.connect(source) as db:
        db.executescript("""CREATE TABLE orders(id INTEGER,customer_id INTEGER,amount NUMERIC,
            _record_start_date TEXT,_record_end_date TEXT,_modified_date TEXT);
            INSERT INTO orders VALUES(1,10,42,'2026-01-01',NULL,'2026-11-01');
            CREATE TABLE customers(id INTEGER); INSERT INTO customers VALUES(10);""")
    data = DataService(tmp_path / 'catalog', [Source('dwh', 'sqlite', str(source))])
    data.refresh('dwh')
    catalog = JoinCatalog(str(data.path), sources=('dwh',))
    annotations = AnnotationStore(str(data.path), sources=('dwh',))
    catalog.add(**PAIR, cardinality='N:1')
    annotations.add(scope='table', db='dwh', schema_name='main', table_name='orders',
        category='rule', content='A reusable fixture rule.')
    bridge = LegacyBridge(workspace, state_path=tmp_path / 'state', data_service=data)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    result = bridge.call(tool, CASES[tool], grants=('legacy', 'legacy.write', 'legacy.approve'),
        idempotency_key='matrix-'+tool)
    unavailable = {
        'usage_session_cost', 'usage_report', 'usage_top_sessions', 'usage_compare_codeburn',
        'infra_check', 'quality_overview',
    }
    if tool in unavailable:
        assert not result.ok, result.to_dict()
        assert result.error.code in {'usage_unavailable', 'unsupported_connector_capability',
            'quality_monitoring_unavailable', 'source_unavailable', 'measurement_unavailable'}
    else:
        assert result.ok, result.to_dict()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    if result.data and result.data.get('format') == 'tool_result':
        value = validate_tool_result(result.data, tool)
        assert value['tool'] == tool
        if tool == 'km_health_report':
            assert value['meta']['executed'] is False


@pytest.mark.parametrize('tool', ['profile_table', 'profile_column', 'value_distribution', 'check_freshness',
    'find_join_columns', 'audit_table', 'quality_score', 'infra_check'])
def test_conditional_measurement_tools_use_real_sqlite_port_without_mutating_source(tmp_path, tool):
    from harness.data import DataService, Source
    source = tmp_path / 'source.sqlite3'
    connection = sqlite3.connect(source)
    try:
        connection.executescript('''CREATE TABLE orders(id INTEGER,customer_id INTEGER,amount NUMERIC,recorded_at TEXT);
            INSERT INTO orders VALUES(1,10,12,'2026-11-01T12:00:00Z'),(2,10,15,'2026-11-02T12:00:00Z');
            CREATE TABLE customers(id INTEGER); INSERT INTO customers VALUES(10);''')
        connection.commit()
    finally:
        connection.close()
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    data = DataService(tmp_path / 'data', [Source('business', 'sqlite', str(source))])
    data.refresh('business')
    bridge = LegacyBridge(tmp_path / 'public', state_path=tmp_path / 'legacy', data_service=data)
    arguments = dict(CASES[tool], db='business')
    if tool == 'check_freshness':
        arguments['date_column'] = 'recorded_at'
    result = bridge.call(tool, arguments)
    if tool == 'infra_check':
        assert not result.ok and result.error.code == 'unsupported_connector_capability'
        assert result.error.details['source_queries_executed'] == 0
    else:
        assert result.ok, result.to_dict()
        assert result.data['format'] == ('connector_profile' if tool == 'profile_table' else 'connector_measurement')
        if tool == 'profile_table':
            assert result.data['row_count'] == 2
        elif tool == 'find_join_columns':
            assert result.data['metadata_source'] == 'physical_columns_in_connector_read_snapshot'
            assert result.data['claim_availability']['claims']['observation'] is False
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
