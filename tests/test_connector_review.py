"""Independent regression cases found while reviewing connector integration."""
import sqlite3

import pytest

from harness.data import DataService, Source
from harness.graph import Edge, GraphSnapshot, Node, Provenance


class MetadataConnector:
    capabilities = frozenset({'discover'})

    def __init__(self, name):
        self.name = name

    def discover(self):
        raise AssertionError('These tests explicitly ingest already collected metadata')


def snapshot(connector, nodes, edges=()):
    return GraphSnapshot(
        connector=connector, snapshot_id='review-fixture-1', observed_at='2026-11-03T10:00:00Z',
        nodes=tuple(nodes), edges=tuple(edges),
    ).to_dict()


def test_legacy_schema_annotation_import_ignores_non_dataset_graph_entities(tmp_path):
    from harness.knowledge.annotation_store import AnnotationStore
    database = tmp_path / 'source.sqlite3'
    with sqlite3.connect(database) as connection:
        connection.execute('CREATE TABLE orders(id INTEGER)')
    service = DataService(tmp_path / 'state', [Source('warehouse', 'sqlite', str(database))],
                          connectors=[MetadataConnector('workflow')])
    service.refresh('warehouse')
    operation = Node('urn:review:operation', 'operation', 'publish',
                     provenance=Provenance('fixture:workflow'))
    service.ingest(snapshot('workflow', [operation]))
    assert {'dataset', 'column', 'operation'} <= {node['kind'] for node in service.graph_store.nodes()}
    legacy_path = tmp_path / 'legacy.sqlite3'
    annotations = AnnotationStore(str(legacy_path))
    annotations.add('schema', 'dwh', 'main', 'warning', 'Schema annotation from the retained catalog')
    result = service.import_legacy(str(legacy_path), {'dwh': 'warehouse'})
    assert result['imported']['annotations'] == 1
    report = service.investigate('data://warehouse/main/orders', measure='never')
    assert len(report['annotations']) == 1
    assert report['annotations'][0]['resource'] == 'data://warehouse/main/orders'
    assert report['annotations'][0]['status'] == 'proposed'
    assert report['annotations'][0]['text'] == 'Schema annotation from the retained catalog'
    service.import_legacy(str(legacy_path), {'dwh': 'warehouse'})
    assert len(service.investigate('data://warehouse/main/orders', measure='never')['annotations']) == 1


class MeasurementConnector(MetadataConnector):
    capabilities = frozenset({'discover', 'profile'})

    def __init__(self, measurement):
        super().__init__('meter')
        self.measurement = measurement
        self.calls = 0

    def profile(self, resource):
        self.calls += 1
        return {'resource': resource, 'row_count': 2, 'columns': [{'name': 'id'}],
                'non_null': {'id': 2}, **self.measurement}


def measurement_service(tmp_path, measurement):
    connector = MeasurementConnector(measurement)
    service = DataService(tmp_path / 'state', connectors=[connector])
    dataset = Node('data://meter/main/orders', 'dataset', 'orders', namespace='main',
                   properties={'columns': [{'name': 'id'}]}, provenance=Provenance('fixture:meter'))
    service.ingest(snapshot('meter', [dataset]))
    return service, connector, dataset.id


@pytest.mark.parametrize('measurement', [
    {}, {'observed_at': 'not-a-date'}, {'observed_at': '2026-11-03T10:00:00'},
    {'observed_at': None}, {'observed_at': 17},
])
def test_invalid_measurement_timestamp_cannot_be_reported_as_measured(tmp_path, measurement):
    service, connector, resource = measurement_service(tmp_path, measurement)
    with pytest.raises(ValueError):
        service.investigate(resource)
    assert connector.calls == 1
    metadata = service.investigate(resource, measure='never')
    assert metadata['profile']['status'] == 'not_requested'
    assert connector.calls == 1


def test_measurement_origin_comes_from_selected_connector_and_time_is_normalized(tmp_path):
    service, connector, resource = measurement_service(tmp_path, {
        'observed_at': '2026-11-03T11:00:00+01:00', 'connector': 'impostor',
    })
    profile = service.profile(resource)
    assert profile['status'] == 'measured'
    assert profile['connector'] == connector.name
    assert profile['observed_at'] == '2026-11-03T10:00:00.000000+00:00'
    assert profile['row_count'] == 2
    assert profile['metrics'][0]['verdict'] == 'unknown'


def test_public_graph_and_investigation_bound_high_degree_metadata(tmp_path):
    service = DataService(tmp_path / 'state', connectors=[MetadataConnector('workflow')])
    provenance = Provenance('fixture:high-degree-workflow')
    center = Node('urn:review:center', 'operation', 'center', provenance=provenance)
    upstream = [Node(f'urn:review:upstream:{index}', 'operation', str(index), provenance=provenance)
                for index in range(1005)]
    edges = [Edge(f'urn:review:edge:{index}', node.id, center.id, 'lineage', provenance=provenance)
             for index, node in enumerate(upstream)]
    service.ingest(snapshot('workflow', [center, *upstream], edges))
    graph = service.graph(center.id)
    assert graph['truncated'] is True
    assert len(graph['nodes']) <= 1000
    assert {node['id'] for node in graph['nodes']} == set(graph['resources'])
    assert all(edge['source'] in graph['resources'] and edge['target'] in graph['resources']
               for edge in graph['edges'])
    report = service.investigate(center.id, measure='never')
    assert report['graph']['truncated'] is True
    assert len(report['graph']['nodes']) <= 1000
    assert report['profile']['status'] == 'not_requested'


def test_first_etl_snapshot_preserves_historical_schema_without_claiming_a_fresh_observation(tmp_path):
    import json
    service = DataService(tmp_path / 'state', connectors=[MetadataConnector('workflow'), MetadataConnector('audit')])
    resource = 'data://warehouse/main/orders'
    historical_columns = [{'name': 'id', 'type': 'INTEGER'}, {'name': 'amount', 'type': 'NUMERIC'}]
    old_observed_at = '2025-01-02T03:04:05+00:00'
    # Equivalent to a retained pre-connector catalog: schema known, no graph observation.
    with service._connect() as connection:
        connection.execute('''INSERT INTO resources
            (id,source,namespace,name,columns_json,observed_at)
            VALUES(?,?,?,?,?,?)''',
            (resource, 'warehouse', 'main', 'orders', json.dumps(historical_columns), old_observed_at))
    annotation = service.annotate(resource, 'Keep this reviewed explanation', provenance='fixture:review')
    provenance = Provenance('fixture:workflow')
    declared = Node(resource, 'dataset', 'orders', namespace='main', provenance=provenance)
    service.ingest(snapshot('workflow', [declared]))
    report = service.investigate(resource, measure='never')
    metadata = report['metadata']
    assert 'columns' not in metadata['properties']
    assert metadata['historical_schema'] == {
        'columns': historical_columns, 'observed_at': old_observed_at,
        'provenance': 'pre-connector catalog',
    }
    search = service.search('orders')['matches'][0]
    assert search['historical_schema'] == metadata['historical_schema']
    assert search['schema_status'] == 'historical'
    assert search['columns_observed_at'] == old_observed_at
    with service._connect() as connection:
        current = connection.execute('SELECT columns_json FROM resources WHERE id=?', (resource,)).fetchone()
    assert json.loads(current[0]) == historical_columns
    assert report['annotations'][0]['id'] == annotation['id']

    # An explicit new schema supersedes the projection while retaining its history.
    columns = [{'name': 'id', 'type': 'TEXT'}]
    updated = Node(resource, 'dataset', 'orders', namespace='main', properties={'columns': columns},
                   provenance=provenance)
    observation = GraphSnapshot(connector='workflow', snapshot_id='review-fixture-2',
                                observed_at='2026-11-04T10:00:00Z', nodes=(updated,), edges=())
    service.ingest(observation.to_dict())
    report = service.investigate(resource, measure='never')
    assert report['metadata']['properties']['columns'] == columns
    assert report['metadata']['historical_schema']['columns'] == historical_columns
    search = service.search('orders')['matches'][0]
    assert search['schema_status'] == 'current'
    assert search['columns_observed_at'] == '2026-11-04T10:00:00.000000+00:00'
    with service._connect() as connection:
        current = connection.execute('SELECT columns_json FROM resources WHERE id=?', (resource,)).fetchone()
    assert json.loads(current[0]) == columns

    # Conflicting current producers do not silently resurrect the historical schema.
    conflict = Node(resource, 'dataset', 'orders', namespace='main',
                    properties={'columns': [{'name': 'id', 'type': 'BOOLEAN'}]}, provenance=Provenance('fixture:audit'))
    service.ingest(snapshot('audit', [conflict]))
    report = service.investigate(resource, measure='never')
    assert 'columns' not in report['metadata']['properties']
    assert 'properties.columns' in report['metadata']['conflicts']
    assert report['metadata']['historical_schema']['columns'] == historical_columns
    search = service.search('orders')['matches'][0]
    assert search['schema_status'] == 'conflicting'
    assert search['columns_observed_at'] is None
    with service._connect() as connection:
        current = connection.execute('SELECT columns_json FROM resources WHERE id=?', (resource,)).fetchone()
    assert json.loads(current[0]) == []


def test_unrelated_snapshot_cannot_reassign_existing_urn_resource_source(tmp_path):
    service = DataService(tmp_path / 'state', connectors=[MetadataConnector('first'), MetadataConnector('second')])
    first = Node('urn:review:first', 'operation', 'first operation', provenance=Provenance('fixture:first'))
    second = Node('urn:review:second', 'operation', 'second operation', provenance=Provenance('fixture:second'))
    service.ingest(snapshot('first', [first]))
    with service._connect() as connection:
        before = connection.execute('SELECT source FROM resources WHERE id=?', (first.id,)).fetchone()[0]
    service.ingest(snapshot('second', [second]))
    with service._connect() as connection:
        after = connection.execute('SELECT source FROM resources WHERE id=?', (first.id,)).fetchone()[0]
    assert after == before == ''
    observed = service.graph(first.id)['nodes'][0]['observations']
    assert {item['connector'] for item in observed} == {'first'}
