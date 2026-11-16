"""End-to-end catalog publication from real connector artifacts to named tools."""
from contextlib import contextmanager
import json
import sqlite3

from harness.compat import LegacyBridge
from harness.connectors import DbtConnector, SqlConnector
from harness.connectors import postgres
from harness.core import Registry, Runtime
from harness.data import DataService
from harness.data.orchestration import CatalogOrchestrator
from harness.data.sources import Source


def checked(runtime, tool, args, **kwargs):
    result = runtime.call('legacy.' + tool, args, **kwargs)
    assert result.ok, result.to_dict()
    return result.data


def test_real_dbt_artifact_and_sqlite_publish_atomic_catalog_then_named_relation_analysis(tmp_path):
    database = tmp_path / 'client.sqlite'
    with sqlite3.connect(database) as db:
        db.executescript('''
            CREATE TABLE orders(id INTEGER PRIMARY KEY, supplier_id INTEGER, org TEXT, ordered_at TEXT);
            CREATE TABLE suppliers(version_id INTEGER PRIMARY KEY, supplier_id INTEGER, org TEXT,
                                   valid_from TEXT, valid_to TEXT, deleted BOOLEAN);
            INSERT INTO orders VALUES(1,10,'A','2024-06-01'),(2,10,'A','2025-06-01'),(3,10,'B','2025-06-01');
            INSERT INTO suppliers VALUES(1,10,'A','2024-01-01','2025-01-01',0),
               (2,10,'A','2025-01-01',NULL,0),(3,10,'B','2024-01-01',NULL,0),(4,10,'A','2024-01-01',NULL,1);
        ''')
    declaration = {'schema_version': 1, 'name': 'supplier_valid_at_order',
        'source': 'data://client/main/orders', 'target': 'data://client/main/suppliers',
        'keys': [{'source': 'supplier_id', 'target': 'supplier_id'}, {'source': 'org', 'target': 'org'}],
        'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'deleted'},
                       'right': {'type': 'boolean', 'value': False}},
        'temporal': {'at': {'side': 'source', 'column': 'ordered_at'},
                     'start': {'side': 'target', 'column': 'valid_from'},
                     'end': {'side': 'target', 'column': 'valid_to'}},
        'source_grain': ['id'], 'target_grain': ['version_id'], 'cardinality': 'N:1',
        'provenance': {'ref': 'client:declared-relationship', 'method': 'declared'}}
    sql = ('SELECT o.id FROM main.orders o LEFT JOIN main.suppliers s ON o.supplier_id=s.supplier_id '
           'AND o.org=s.org AND o.ordered_at >= s.valid_from '
           'AND (o.ordered_at < s.valid_to OR s.valid_to IS NULL) AND s.deleted=FALSE')
    sources = {f'source.client.{name}': {'unique_id': f'source.client.{name}', 'resource_type': 'source',
        'name': name, 'database': 'fixture', 'schema': 'main', 'identifier': name} for name in ('orders', 'suppliers')}
    model = {'unique_id': 'model.client.output', 'resource_type': 'model', 'name': 'output',
        'database': 'fixture', 'schema': 'main', 'alias': 'output', 'config': {'materialized': 'table'},
        'depends_on': {'nodes': list(sources)}, 'compiled_code': sql,
        'meta': {'harness': {'relations': [declaration]}}}
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'metadata': {'dbt_schema_version': 'https://schemas.getdbt.com/dbt/manifest/v12.json',
        'generated_at': '2026-01-01T00:00:00Z', 'project_name': 'client', 'adapter_type': 'sqlite'},
        'nodes': {'model.client.output': model}, 'sources': sources}))
    service = DataService(tmp_path / 'catalog', [Source('client', 'sqlite', str(database))],
        connectors=[DbtConnector('etl', manifest,
            mappings=[{'database': 'fixture', 'schema': 'main', 'source': 'client'}],
            include_sql=True, extract_relations=True)])
    orchestrator = CatalogOrchestrator(service, {'sources': ['client', 'etl']})
    bridge = LegacyBridge(tmp_path / 'workspace', data_service=service, catalog_orchestrator=orchestrator)
    registry = Registry()
    bridge.register(registry)
    runtime = Runtime(registry, grants=('legacy', 'legacy.write'))
    try:
        refreshed = checked(runtime, 'etl_refresh_snapshot', {}, idempotency_key='publish-catalog')
        assert refreshed['published'] and refreshed['catalog']['status'] == 'ready'
        assert runtime.call('legacy.etl_refresh_snapshot', {}, idempotency_key='publish-catalog').replayed
        records = checked(runtime, 'km_list', {'format': 'versioned'})['relations']
        assert len(records) == 2 and all(record['observation_active'] for record in records)
        assert {record['definition']['provenance']['method'] for record in records} == {'declared', 'observed'}
        observed = next(record for record in records if record['definition']['provenance']['method'] == 'observed')
        assert len(observed['definition']['keys']) == 2
        assert observed['definition']['conditions'] and observed['definition']['source_grain'] == []
        incomplete = checked(runtime, 'validate_join', {'relation_id': observed['id'], 'revision': observed['revision']})
        assert incomplete['status'] == 'incomplete' and not incomplete['ok']
        declared = next(record for record in records if record['definition']['name'] == declaration['name'])
        reference = {'relation_id': declared['id'], 'revision': declared['revision']}
        report = checked(runtime, 'validate_join', reference)
        assert report['ok'] and report['measurements']['target_overlaps']['overlapping_pairs'] == 0
        plan = {'schema_version': 1, 'base': {'resource': declaration['source'], 'alias': 'o'},
            'joins': [{**reference, 'source_alias': 'o', 'target_alias': 's', 'join_type': 'left'}],
            'select': [{'column': {'alias': 'o', 'name': 'id'}, 'as': 'order_id'},
                       {'column': {'alias': 's', 'name': 'version_id'}, 'as': 'supplier_version'}],
            'order_by': [{'column': 'order_id'}]}
        result = checked(runtime, 'execute_sql', {'plan': plan})
        assert result['rows'] == [[1, 1], [2, 2], [3, 3]]
        assert result['relations'] == [reference]
        assert result['validations'][0]['source_state']['read_snapshot'] == result['read_snapshot']
        assert not result.get('_execution_receipts')
    finally:
        runtime.store.close()


def test_postgres_composite_fk_frozen_graph_publishes_to_km_without_network(tmp_path, monkeypatch):
    metadata = {postgres.RELATIONS_SQL: [
        ('orders', 'r', 'id', 'integer', False, True, 1, None, None),
        ('orders', 'r', 'supplier', 'integer', False, False, None, None, None),
        ('orders', 'r', 'org', 'text', False, False, None, None, None),
        ('suppliers', 'r', 'supplier', 'integer', False, True, 1, None, None),
        ('suppliers', 'r', 'org', 'text', False, True, 2, None, None),
    ], postgres.FOREIGN_KEYS_SQL: [
        ('supplier_in_org', 'orders', 'public', 'suppliers', ['supplier', 'org'], ['supplier', 'org'], True, 's', 'a', 'a')],
        postgres.VIEW_DEPENDENCIES_SQL: []}
    seen = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, sql, parameters=()):
            seen.append(sql)
            self.rows = metadata.get(sql, [])

        def fetchmany(self, count):
            return self.rows[:count]

        def fetchone(self):
            return (True,)

    class Connection:
        def cursor(self):
            return Cursor()

    @contextmanager
    def local_metadata(source):
        yield Connection()

    monkeypatch.setattr(Source, 'connect', local_metadata)
    connector = SqlConnector(Source('warehouse', 'postgres', 'UNSET_TEST_DSN'))
    service = DataService(tmp_path / 'catalog', connectors=[connector])
    orchestrator = CatalogOrchestrator(service, {'sources': ['warehouse']})
    registry = Registry()
    orchestrator.register(registry)
    runtime = Runtime(registry, grants=('read', 'data.write'))
    try:
        result = runtime.call('catalog.refresh', {}, idempotency_key='foreign-key-publication')
        assert result.ok and result.data['catalog']['status'] == 'ready', result.to_dict()
        record, = service.relationships.list()['relations']
        assert record['definition']['keys'] == [{'source': 'org', 'target': 'org'}, {'source': 'supplier', 'target': 'supplier'}]
        assert record['definition']['provenance']['method'] == 'observed'
        assert record['observation_active'] and record['definition']['source_grain'] == []
        assert seen[0] == 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY'
        assert 'has_schema_privilege' in seen[1]
        assert seen[2:] == [postgres.RELATIONS_SQL, postgres.FOREIGN_KEYS_SQL, postgres.VIEW_DEPENDENCIES_SQL]
    finally:
        runtime.store.close()
