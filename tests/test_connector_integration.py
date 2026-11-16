"""Connector observations reach the shared catalog/runtime without requiring SQL."""
from dataclasses import replace
import json
import sqlite3
import subprocess
import sys

import pytest

from harness.core import Registry, Runtime
from harness.data import DataService, Source
from harness.graph import Edge, GraphSnapshot, Node, Provenance


PROVENANCE = Provenance('fixture:etl-export', method='declared')


def dataset(name, source='metadata', columns=None):
    return Node(id=f'data://{source}/main/{name}', kind='dataset', name=name, namespace='main',
                properties={'columns': columns or [{'name': 'id', 'type': 'integer'}]},
                provenance=PROVENANCE)


def flow(source='metadata', producer='metadata', revision=1):
    raw, target, dimension = [dataset(name, source) for name in ('raw_orders', 'orders', 'customers')]
    operation = Node(id='etl://flows/operations/aggregate', kind='operation', name='aggregate',
                     properties={'language': 'sql', 'expression': 'SELECT id FROM raw_orders'},
                     provenance=PROVENANCE)
    pipeline = Node(id='etl://flows/pipelines/orders', kind='pipeline', name='orders', provenance=PROVENANCE)
    edges = (
        Edge('urn:fixture:read', raw.id, operation.id, 'reads', provenance=PROVENANCE),
        Edge('urn:fixture:write', operation.id, target.id, 'writes', provenance=PROVENANCE),
        Edge('urn:fixture:contains', pipeline.id, operation.id, 'contains', provenance=PROVENANCE),
        Edge('urn:fixture:join', target.id, dimension.id, 'join',
             properties={'columns': [{'source': 'id', 'target': 'id'}], 'cardinality': 'N:1'},
             provenance=PROVENANCE),
    )
    return GraphSnapshot(producer, f'fixture-{revision}', f'2026-11-03T00:00:{revision:02d}+00:00',
                         (raw, target, dimension, operation, pipeline), edges)


class MetadataConnector:
    capabilities = frozenset({'discover'})

    def __init__(self, snapshot):
        self.name, self.snapshot = snapshot.connector, snapshot
        self.calls = []

    def discover(self):
        self.calls.append('discover')
        return self.snapshot

    def profile(self, resource):
        raise AssertionError('Metadata-only connector must never be asked to measure')

    def query(self, sql, **kwargs):
        raise AssertionError('Metadata-only connector must never execute SQL')


def service_with_flow(tmp_path):
    connector = MetadataConnector(flow())
    service = DataService(tmp_path / 'catalog', connectors=[connector])
    service.refresh(connector.name)
    return service, connector


def test_metadata_only_investigation_includes_transformation_and_keeps_join_separate(tmp_path):
    service, connector = service_with_flow(tmp_path)
    target = 'data://metadata/main/orders'
    service.annotate('etl://flows/operations/aggregate', 'Aggregation rule', 'rule', 'fixture:review')
    result = service.investigate(target)
    assert result['profile'] == {'status': 'unavailable', 'reason': 'unsupported', 'metrics': [], 'row_count': None}
    assert result['findings'] == []
    assert set(result['lineage']['resources']) == {
        target, 'data://metadata/main/raw_orders', 'etl://flows/operations/aggregate'}
    assert {edge['kind'] for edge in result['lineage']['edges']} == {'reads', 'writes'}
    assert len(result['joins']) == 1
    assert result['joins'][0]['properties']['cardinality'] == 'N:1'
    assert result['annotations'][0]['text'] == 'Aggregation rule'
    assert all(node['observations'] for node in result['graph']['nodes'])
    assert connector.calls == ['discover']
    assert service.investigate('etl://flows/operations/aggregate')['profile']['reason'] == 'unsupported'


def test_measurement_modes_are_explicit_and_missing_measurements_are_not_passes(tmp_path):
    service, _ = service_with_flow(tmp_path)
    target = 'data://metadata/main/orders'
    assert service.investigate(target, measure='never')['profile']['status'] == 'not_requested'
    with pytest.raises(ValueError, match='required live profiling'):
        service.investigate(target, measure='required')
    with pytest.raises(ValueError, match='supporting live profiling'):
        service.profile(target)
    with pytest.raises(ValueError, match='does not support query'):
        service.query('metadata', 'SELECT 1')
    with pytest.raises(ValueError, match='measure must'):
        service.investigate(target, measure='invent')


def test_sql_measurement_selected_by_resource_identity_not_etl_producer(tmp_path, monkeypatch):
    path = tmp_path / 'warehouse.db'
    with sqlite3.connect(path) as db:
        db.executescript('CREATE TABLE orders(id INTEGER); INSERT INTO orders VALUES(1),(NULL);')
    source = Source('warehouse', 'sqlite', str(path))
    connector = MetadataConnector(flow(source='warehouse', producer='etl'))
    service = DataService(tmp_path / 'catalog', [source], connectors=[connector])
    service.refresh('warehouse')
    resource = 'data://warehouse/main/orders'
    service.threshold(resource, 'id', 100)
    service.refresh('etl')
    result = service.investigate(resource, measure='required')
    assert result['profile']['status'] == 'measured'
    assert result['profile']['row_count'] == 2
    assert result['findings'][0]['completeness_pct'] == 50
    assert 'properties.columns' in result['metadata']['conflicts']
    assert 'etl://flows/operations/aggregate' in result['lineage']['resources']
    def fail(*args, **kwargs):
        raise RuntimeError('fixture measurement failure')
    monkeypatch.setattr(Source, 'connect', fail)
    assert service.investigate(resource, measure='never')['profile']['status'] == 'not_requested'
    registry = Registry()
    service.register(registry)
    runtime = Runtime(registry, tmp_path / 'runtime.db')
    try:
        failed = runtime.call('data.investigate', {'resource': resource})
        assert not failed.ok
        assert failed.error.code == 'execution_failed'
    finally:
        runtime.store.close()


def test_raw_ingestion_has_distinct_permission_idempotence_and_runtime_proofs(tmp_path):
    connector = MetadataConnector(flow())
    service = DataService(tmp_path / 'catalog', connectors=[connector])
    registry = Registry()
    service.register(registry)
    runtime = Runtime(registry, tmp_path / 'runtime.db', grants=('read', 'data.write', 'data.ingest'))
    restricted = Runtime(registry, runtime.store, grants=('read', 'data.write'))
    args = {'snapshot': connector.snapshot.to_dict()}
    try:
        assert restricted.call('data.ingest', args, idempotency_key='x').error.code == 'permission_denied'
        assert runtime.call('data.ingest', args).error.code == 'idempotency_required'
        result = runtime.call('data.ingest', args, idempotency_key='x')
        assert result.ok and result.evidence_ids
        replay = runtime.call('data.ingest', args, idempotency_key='x')
        assert replay.ok and replay.replayed and replay.evidence_ids == result.evidence_ids
        assert len(service.snapshots()['snapshots']) == 1
        assert any(event['topic'] == 'catalog.changed' for event in runtime.store.events(result.run_id))
        report = runtime.call('data.investigate', {'resource': 'data://metadata/main/orders'})
        assert report.ok and report.data['profile']['reason'] == 'unsupported'
        assert runtime.store.list_evidence(report.run_id)
    finally:
        runtime.store.close()


def test_projection_failure_rolls_back_snapshot_and_catalog_together(tmp_path, monkeypatch):
    service, connector = service_with_flow(tmp_path)
    original = service._project_graph
    before = service.search()
    changed = replace(connector.snapshot, snapshot_id='new', observed_at='2026-11-03T00:01:00Z',
                      nodes=(), edges=())
    def fail(connection, snapshot, receipt):
        original(connection, snapshot, receipt)
        raise RuntimeError('fixture projection failure')
    monkeypatch.setattr(service, '_project_graph', fail)
    with pytest.raises(RuntimeError, match='projection failure'):
        service.ingest(changed.to_dict())
    assert service.search() == before
    assert len(service.snapshots()['snapshots']) == 1
    assert service.graph_store.get_node('data://metadata/main/orders')['status'] == 'active'


def test_refresh_errors_and_incomplete_snapshots_preserve_observations(tmp_path):
    service, connector = service_with_flow(tmp_path)
    target = 'data://metadata/main/orders'
    service.annotate(target, 'Retained knowledge', provenance='fixture:review')
    service.relate('data://metadata/main/raw_orders', target, 'lineage', 'fixture:manual')
    connector.snapshot = GraphSnapshot('metadata', 'partial', '2026-11-03T00:01:00Z', (), (), complete=False)
    service.refresh('metadata')
    assert service.investigate(target)['metadata']['status'] == 'active'
    connector.snapshot = GraphSnapshot('metadata', 'complete', '2026-11-03T00:02:00Z', (), ())
    result = service.refresh('metadata')
    assert target in result['missing_resources']
    report = service.investigate(target, measure='never')
    assert report['metadata']['status'] == 'missing'
    assert report['annotations'][0]['text'] == 'Retained knowledge'
    assert not report['lineage']['edges']
    connector.snapshot = replace(flow(), snapshot_id='restored', observed_at='2026-11-03T00:03:00Z')
    service.refresh('metadata')
    assert any(edge['provenance'] == 'fixture:manual' for edge in service.lineage(target)['edges'])
    connector.snapshot = replace(flow(), snapshot_id='older')
    with pytest.raises(ValueError, match='strictly newer'):
        service.refresh('metadata')
    assert service.investigate(target)['metadata']['status'] == 'active'


def test_conflicting_schema_observations_are_visible_without_last_writer_wins(tmp_path):
    first = MetadataConnector(flow())
    alternate = dataset('orders', columns=[{'name': 'id', 'type': 'text'}])
    second = MetadataConnector(GraphSnapshot('alternate', 'a1', '2026-11-03T00:00:01Z', (alternate,), ()))
    service = DataService(tmp_path / 'catalog', connectors=[first, second])
    service.refresh('metadata')
    service.refresh('alternate')
    result = service.investigate(alternate.id)
    assert 'properties.columns' in result['metadata']['conflicts']
    assert 'columns' not in result['metadata']['properties']
    assert {item['connector'] for item in result['metadata']['observations']} == {'metadata', 'alternate'}
    first.snapshot = GraphSnapshot('metadata', 'missing', '2026-11-03T00:01:00Z', (), ())
    service.refresh('metadata')
    result = service.investigate(alternate.id)
    assert result['metadata']['status'] == 'active'
    assert not result['metadata']['conflicts']
    assert result['metadata']['properties']['columns'][0]['type'] == 'text'


def test_replayed_snapshot_is_a_historical_receipt_not_a_state_rollback(tmp_path):
    service, connector = service_with_flow(tmp_path)
    original = connector.snapshot
    connector.snapshot = GraphSnapshot('metadata', 'empty', '2026-11-03T00:01:00Z', (), ())
    service.refresh('metadata')
    receipt = service.ingest(original.to_dict())
    assert receipt['replayed']
    assert service.investigate('data://metadata/main/orders', measure='never')['metadata']['status'] == 'missing'


def test_operations_cannot_be_misrepresented_as_joinable_datasets(tmp_path):
    service, _ = service_with_flow(tmp_path)
    with pytest.raises(ValueError, match='Join endpoints'):
        service.relate('etl://flows/operations/aggregate', 'data://metadata/main/orders', 'join', 'fixture')


def test_self_join_keeps_its_predicate_and_does_not_create_lineage(tmp_path):
    service, _ = service_with_flow(tmp_path)
    resource = 'data://metadata/main/customers'
    service.relate(resource, resource, 'join', 'fixture:hierarchy',
                   {'columns': ['parent_id', 'id'], 'source_alias': 'child', 'target_alias': 'parent'})
    result = service.investigate(resource)
    assert not result['lineage']['edges']
    join = next(edge for edge in result['joins'] if edge['source'] == edge['target'])
    assert join['properties']['source_alias'] == 'child'


def test_existing_catalog_migrates_without_losing_manual_knowledge(tmp_path):
    path = tmp_path / 'source.db'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE orders(id INTEGER)')
    directory = tmp_path / 'catalog'
    directory.mkdir()
    with sqlite3.connect(directory / 'catalog.sqlite3') as db:
        db.executescript('''CREATE TABLE resources(id TEXT PRIMARY KEY, source TEXT NOT NULL,
            namespace TEXT NOT NULL, name TEXT NOT NULL, columns_json TEXT NOT NULL, observed_at TEXT NOT NULL);
            INSERT INTO resources VALUES('data://warehouse/main/orders','warehouse','main','orders',
            '[{"name":"id","type":"INTEGER"}]','2026-11-01T00:00:00Z');''')
    service = DataService(directory, [Source('warehouse', 'sqlite', str(path))])
    service.annotate('data://warehouse/main/orders', 'Historical knowledge', provenance='fixture:migration')
    service.refresh('warehouse')
    result = service.investigate('data://warehouse/main/orders')
    assert result['annotations'][0]['text'] == 'Historical knowledge'
    assert result['profile']['row_count'] == 0


def test_cli_snapshot_import_and_metadata_investigation_survive_process_restart(tmp_path):
    (tmp_path / 'flow.json').write_text(json.dumps(flow().to_dict()))
    (tmp_path / 'harness.toml').write_text('[harness]\ngrants=["read","data.write"]\n'
                                         '[harness.authorization]\ntechnical_capabilities=["data.refresh"]\n'
                                         '[sources.metadata]\ndriver="snapshot"\nlocation="flow.json"\n')
    def invoke(*args):
        result = subprocess.run([sys.executable, '-m', 'harness', '--workspace', str(tmp_path), *args],
                                text=True, capture_output=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)
    refresh = invoke('call', 'data.refresh', '--args', '{"source":"metadata"}', '--idempotency-key', 'refresh')
    assert refresh['ok']
    report = invoke('call', 'data.investigate', '--args', '{"resource":"data://metadata/main/orders"}')
    assert report['ok'] and report['data']['profile']['reason'] == 'unsupported'
    assert report['data']['graph']['schema_version'] == 1
    assert len(report['data']['lineage']['edges']) == 2
    assert invoke('call', 'data.snapshots')['data']['snapshots']
