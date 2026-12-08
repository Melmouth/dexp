"""Database definitions and ETL artifacts share tools without losing their origin."""
from dataclasses import replace
import hashlib
import json

from harness.compat.canonical import CanonicalCompatibility
from harness.connectors import DbtConnector, SqlConnector
from harness.core import Registry, Runtime
from harness.data import DataService
from harness.data.orchestration import CatalogOrchestrator
from harness.data.sources import Source

from test_canonical_compat import ingest
from test_dbt_connector import manifest
from test_postgres_discovery import install_catalog


TARGET = 'data://warehouse/public/report'
OPERATION = 'etl://warehouse/views/public/report'


def call(adapter, name, **arguments):
    result = adapter.call(name, arguments)
    assert result.ok, result.to_dict()
    return result.data


def prepare(tmp_path, monkeypatch, sql='SELECT order_id FROM public.orders;'):
    install_catalog(monkeypatch, definitions=[('report', 'v', sql)])
    connector = SqlConnector(Source('warehouse', 'postgres', 'UNSET_DSN'), include_view_sql=True)
    service = DataService(tmp_path / 'catalog', connectors=[connector])
    observation = connector.discover()
    service.ingest(observation.to_dict())
    return service, CanonicalCompatibility(service), observation


def test_deployed_and_dbt_definitions_remain_distinct_within_existing_tools(tmp_path, monkeypatch):
    service, adapter, observation = prepare(tmp_path, monkeypatch)
    payload = manifest()
    payload['nodes'] = {'model.example.report': {
        'unique_id': 'model.example.report', 'resource_type': 'model', 'name': 'report',
        'database': 'warehouse', 'schema': 'public', 'alias': 'report',
        'config': {'materialized': 'view', 'enabled': True}, 'depends_on': {'nodes': []},
        'compiled_code': 'select order_id from public.orders', 'columns': {},
    }}
    payload['sources'] = {}
    artifact = tmp_path / 'manifest.json'
    artifact.write_text(json.dumps(payload))
    dbt = DbtConnector('transformations', artifact, include_sql=True,
                       mappings=[{'database': 'warehouse', 'schema': 'public', 'source': 'warehouse'}])
    ingest(service, dbt.discover())
    report = call(adapter, 'etl_get_sql', table=TARGET)
    records = report['expressions']
    assert len(records) == 2
    deployed = next(item for item in records if item['operation_id'] == OPERATION)
    compiled = next(item for item in records if item['connector'] == 'transformations')
    assert deployed['source_field'] == 'deployed_definition'
    assert deployed['expression_role'] == 'result'
    assert deployed['source_ref'] == 'pg_catalog.pg_get_viewdef:' + TARGET
    assert deployed['provenance']['method'] == 'observed'
    assert deployed['snapshot_id'] == observation.snapshot_id
    assert deployed['observed_at'] == observation.observed_at
    assert compiled['provenance']['method'] == 'declared'
    assert compiled['operation_id'] != deployed['operation_id']
    assert not report['scope_code']['source_code_executed']
    assert report['column_mapping_status'] == 'not_inferred_from_sql_text'
    inspected = call(adapter, 'etl_inspect_processor', processor_id=OPERATION)
    assert not inspected.get('run_result')
    assert inspected['expressions'][0]['sql'] == deployed['sql']
    search = call(adapter, 'etl_search_sql', pattern='public.orders', table=TARGET)
    assert OPERATION in json.dumps(search)
    lineage = call(adapter, 'etl_lineage', table=TARGET)
    assert 'data://warehouse/public/orders' in json.dumps(lineage)
    assert OPERATION in json.dumps(lineage)


def test_large_view_sql_is_fully_readable_and_refresh_invalidates_pinned_pages(tmp_path, monkeypatch):
    sql = 'SELECT order_id FROM public.orders; /*' + 'é漢字 ' * 30000 + '*/'
    service, adapter, first = prepare(tmp_path, monkeypatch, sql)
    record, = call(adapter, 'etl_get_sql', table=TARGET)['expressions']
    assert record['sql_truncated']
    pieces = [record['sql']]
    old_selection = record['sql_continuation']['arguments']
    while record.get('sql_continuation'):
        record, = call(adapter, 'etl_inspect_processor', **record['sql_continuation']['arguments'])['expressions']
        pieces.append(record['sql'])
    assert ''.join(pieces) == sql
    assert record['sha256'] == hashlib.sha256(sql.encode()).hexdigest()
    install_catalog(monkeypatch, definitions=[('report', 'v', 'SELECT 42 AS order_id;')])
    latest = service.connector_registry.get('warehouse').discover()
    service.ingest(replace(latest, observed_at='2099-01-01T00:00:00Z').to_dict())
    rejected = adapter.call('etl_inspect_processor', old_selection)
    assert not rejected.ok and rejected.error.code == 'sql_observation_pinned_unavailable'
    current, = call(adapter, 'etl_get_sql', table=TARGET)['expressions']
    assert current['sql'] == 'SELECT 42 AS order_id;'
    assert current['snapshot_id'] != first.snapshot_id


def test_failed_definition_refresh_retains_last_valid_catalog(tmp_path, monkeypatch):
    service, adapter, _ = prepare(tmp_path, monkeypatch)
    catalog = CatalogOrchestrator(service, {'sources': ['warehouse']})
    registry = Registry()
    catalog.register(registry)
    runtime = Runtime(registry, grants=('read', 'data.write'))
    before = call(adapter, 'etl_get_sql', table=TARGET)['expressions']
    install_catalog(monkeypatch, definitions=[('report', 'v', None)])
    failed = runtime.call('catalog.refresh', {}, idempotency_key='definition-unavailable')
    assert not failed.ok and not failed.data['published']
    assert call(adapter, 'etl_get_sql', table=TARGET)['expressions'] == before
