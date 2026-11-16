"""Independent schema observations enrich metadata without hiding disagreement."""
from copy import deepcopy
from dataclasses import replace
import json
import sqlite3

import pytest

from harness.data import DataService, Source
from harness.compat.catalog_bridge import SharedCatalog
from harness.graph import GraphSnapshot, GraphStore, Node, Provenance


RESOURCE = 'data://warehouse/main/orders'
COLUMNS = [
    {'name': 'id', 'type': 'INTEGER', 'nullable': False, 'primary_key': True, 'comment': None},
    {'name': 'label', 'type': 'TEXT', 'nullable': True, 'primary_key': False, 'comment': None},
]


def observation(producer, columns, revision=1, *, extra=None, include=True):
    properties = dict(extra or {})
    if include:
        properties['columns'] = columns
    node = Node(RESOURCE, 'dataset', 'orders', namespace='main', properties=properties,
                provenance=Provenance(f'fixture:{producer}'))
    return GraphSnapshot(producer, f'revision-{revision}', f'2026-11-10T00:00:{revision:02d}Z',
                         (node,), ())


class MetadataConnector:
    capabilities = frozenset({'discover'})

    def __init__(self, snapshot):
        self.name = snapshot.connector
        self.snapshot = snapshot

    def discover(self):
        return self.snapshot


@pytest.mark.parametrize('reverse', [False, True])
def test_optional_column_metadata_is_merged_without_changing_raw_observations(tmp_path, reverse):
    sql = observation('warehouse', COLUMNS, extra={'relation_type': 'table'})
    declared = [{key: value for key, value in column.items() if key != 'comment'} for column in COLUMNS]
    publication = observation('publication', declared, extra={'relation_type': 'r'})
    snapshots = [sql, publication]
    store = GraphStore(tmp_path / 'catalog.db')
    for snapshot in reversed(snapshots) if reverse else snapshots:
        store.ingest(snapshot)
    result = store.get_node(RESOURCE)
    assert result['properties']['columns'] == COLUMNS
    assert set(result['conflicts']) == {'properties.relation_type'}
    originals = {item.connector: item.nodes[0].to_dict() for item in snapshots}
    assert {item['connector']: item['node'] for item in result['observations']} == originals
    assert [column['name'] for column in result['properties']['columns']] == ['id', 'label']


def test_only_explicit_unknown_column_fields_accept_an_observed_known_value(tmp_path):
    unknown = [{'name': 'id', 'nullable': None, 'primary_key': None, 'comment': None}]
    known = [{'name': 'id', 'nullable': False, 'primary_key': True, 'comment': 'Business identifier',
              'type': 'INTEGER'}]
    store = GraphStore(tmp_path / 'catalog.db')
    store.ingest(observation('declared', unknown))
    store.ingest(observation('warehouse', known))
    result = store.get_node(RESOURCE)
    assert result['properties']['columns'] == known
    assert not result['conflicts']
    assert result['observations'][0]['node']['properties']['columns'] == unknown


@pytest.mark.parametrize('change', [
    lambda columns: columns[0].update(type='TEXT'),
    lambda columns: columns[0].update(nullable=True),
    lambda columns: columns[0].update(primary_key=False),
    lambda columns: columns[0].update(comment='First assertion') or columns[1].update(type='BLOB'),
    lambda columns: columns.pop(),
    lambda columns: columns.append({'name': 'new_column'}),
    lambda columns: columns.reverse(),
    lambda columns: columns.clear(),
])
def test_real_schema_disagreement_stays_an_explicit_conflict(tmp_path, change):
    other = deepcopy(COLUMNS)
    change(other)
    store = GraphStore(tmp_path / 'catalog.db')
    store.ingest(observation('warehouse', COLUMNS))
    store.ingest(observation('publication', other))
    result = store.get_node(RESOURCE)
    assert 'columns' not in result['properties']
    assert {item['connector']: item['value'] for item in result['conflicts']['properties.columns']} == {
        'warehouse': COLUMNS, 'publication': other}


@pytest.mark.parametrize('left,right', [
    ({'comment': 'First'}, {'comment': 'Second'}),
    ({'default': None}, {'default': '0'}),
    ({'type': 'INTEGER'}, {'type': 'integer'}),
])
def test_field_conflicts_are_not_normalized_or_replaced_by_arrival_order(tmp_path, left, right):
    store = GraphStore(tmp_path / 'catalog.db')
    for producer, fields in [('warehouse', left), ('publication', right)]:
        store.ingest(observation(producer, [{'name': 'id', **fields}]))
    assert 'properties.columns' in store.get_node(RESOURCE)['conflicts']


def test_absent_schema_is_no_assertion_but_explicit_empty_schema_is_one(tmp_path):
    store = GraphStore(tmp_path / 'catalog.db')
    store.ingest(observation('warehouse', COLUMNS))
    store.ingest(observation('publication', None, include=False))
    assert store.get_node(RESOURCE)['properties']['columns'] == COLUMNS
    store.ingest(observation('publication', [], revision=2))
    assert 'properties.columns' in store.get_node(RESOURCE)['conflicts']
    store.ingest(observation('publication', None, revision=3, include=False))
    assert store.get_node(RESOURCE)['properties']['columns'] == COLUMNS


def test_current_producer_schema_replaces_its_history_and_missing_producer_resolves_conflict(tmp_path):
    store = GraphStore(tmp_path / 'catalog.db')
    store.ingest(observation('warehouse', COLUMNS))
    store.ingest(observation('publication', COLUMNS[:1]))
    store.ingest(observation('warehouse', COLUMNS[:1], revision=2))
    result = store.get_node(RESOURCE)
    assert result['properties']['columns'] == COLUMNS[:1]
    assert not result['conflicts']
    store.ingest(observation('publication', COLUMNS, revision=2))
    store.ingest(GraphSnapshot('publication', 'revision-3', '2026-11-10T00:00:03Z', (), ()))
    result = store.get_node(RESOURCE)
    assert result['properties']['columns'] == COLUMNS[:1]
    assert {row['connector']: row['status'] for row in result['observations']} == {
        'publication': 'missing', 'warehouse': 'active'}


def test_sql_then_publication_keeps_materialized_schema_and_search_index(tmp_path):
    business = tmp_path / 'warehouse.db'
    with sqlite3.connect(business) as db:
        db.execute('CREATE TABLE orders(id INTEGER PRIMARY KEY, label TEXT)')
    declared = observation('publication', [])
    connector = MetadataConnector(declared)
    service = DataService(tmp_path / 'state', [Source('warehouse', 'sqlite', str(business))],
                          connectors=[connector])
    SharedCatalog(service).install()
    service.refresh('warehouse')
    sql = service.graph_store.get_node(RESOURCE)['properties']['columns']
    connector.snapshot = observation('publication', [
        {key: value for key, value in column.items() if key != 'comment'} for column in sql])
    service.refresh('publication')
    with service._connect() as db:
        row = db.execute('SELECT columns_json,metadata_json FROM resources WHERE id=?', (RESOURCE,)).fetchone()
        assert json.loads(row['columns_json']) == sql
        assert 'properties.columns' not in json.loads(row['metadata_json'])['conflicts']
        assert {row['column_name'] for row in db.execute(
            "SELECT column_name FROM column_metadata WHERE table_name='orders'")} == {'id', 'label'}
    connector.snapshot = observation('publication', sql[:1], revision=2)
    service.refresh('publication')
    with service._connect() as db:
        row = db.execute('SELECT columns_json,metadata_json FROM resources WHERE id=?', (RESOURCE,)).fetchone()
        assert json.loads(row['columns_json']) == []
        assert 'properties.columns' in json.loads(row['metadata_json'])['conflicts']


def legacy_projection(tmp_path):
    business = tmp_path / 'warehouse.db'
    with sqlite3.connect(business) as db:
        for name, count in [('d_user', 12), ('f_purchase_order_item', 42)]:
            columns = ','.join(f'c{i} INTEGER' for i in range(count))
            db.execute(f'CREATE TABLE {name}({columns})')
    source = Source('warehouse', 'sqlite', str(business))
    connector = MetadataConnector(observation('publication', []))
    service = DataService(tmp_path / 'state', [source], connectors=[connector])
    SharedCatalog(service).install()
    service.refresh('warehouse')
    nodes = []
    for graph in service.graph_store.nodes('dataset'):
        columns = [{key: value for key, value in column.items() if key != 'comment'}
                   for column in graph['properties']['columns']]
        nodes.append(replace(observation('publication', columns).nodes[0],
            id=graph['id'], name=graph['name']))
    connector.snapshot = GraphSnapshot('publication', 'revision-1', '2026-11-10T00:00:01Z', tuple(nodes), ())
    service.refresh('publication')
    service.annotate(nodes[0].id, 'Retain the supplier business rule', 'rule', 'fixture:analyst')
    service.relate(nodes[0].id, nodes[1].id, 'join', 'fixture:analyst', {'columns': ['c0', 'c0']})
    with service._connect() as db:
        db.execute("UPDATE resources SET columns_json='[]'")
        db.execute("DELETE FROM graph_meta WHERE key='resource_projection_revision'")
        db.execute('CREATE TABLE repair_audit(resource TEXT)')
        db.execute("CREATE TRIGGER repair_audit_update AFTER UPDATE ON resources WHEN NEW.kind='dataset' BEGIN "
                   'INSERT INTO repair_audit VALUES(NEW.id); END')
    return service, source, connector


def preserved_rows(service):
    with service._connect() as db:
        names = {'annotations', 'relations', 'data_annotations', 'join_catalog',
                 'shared_annotation_map', 'shared_join_map', 'graph_nodes', 'graph_edges', 'graph_snapshots'}
        names.update(row['name'] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'knowledge_%'"))
        return {name: [tuple(row) for row in db.execute('SELECT * FROM ' + name + ' ORDER BY rowid')]
                for name in names}


def test_startup_repairs_committed_legacy_projection_once_without_source_io_or_km_change(tmp_path, monkeypatch):
    service, source, connector = legacy_projection(tmp_path)
    preserved = preserved_rows(service)

    def forbidden(*args, **kwargs):
        raise AssertionError('A local derived projection migration must not contact a source')

    monkeypatch.setattr(Source, 'connect', forbidden)
    monkeypatch.setattr(connector, 'discover', forbidden)
    repaired = DataService(service.workspace, [source], connectors=[connector])
    assert preserved_rows(repaired) == preserved
    with repaired._connect() as db:
        rows = list(db.execute("SELECT name,columns_json FROM resources WHERE kind='dataset' ORDER BY name"))
        assert {row['name']: len(json.loads(row['columns_json'])) for row in rows} == {
            'd_user': 12, 'f_purchase_order_item': 42}
        assert db.execute('SELECT count(*) FROM repair_audit').fetchone()[0] == 2
        assert db.execute('SELECT count(*) FROM column_metadata').fetchone()[0] == 54
        assert db.execute("SELECT value FROM graph_meta WHERE key='resource_projection_revision'").fetchone()[0] == '1'
        assert not db.execute('SELECT * FROM shared_catalog_guard').fetchall()
    restarted = DataService(service.workspace, [source], connectors=[connector])
    assert preserved_rows(restarted) == preserved
    with restarted._connect() as db:
        assert db.execute('SELECT count(*) FROM repair_audit').fetchone()[0] == 2


def test_projection_upgrade_failure_rolls_back_metadata_index_guard_and_revision(tmp_path, monkeypatch):
    service, source, connector = legacy_projection(tmp_path)
    preserved = preserved_rows(service)
    original = DataService._project_resources

    def fail(self, connection, snapshot):
        original(self, connection, snapshot)
        assert connection.execute('SELECT count(*) FROM repair_audit').fetchone()[0] == 2
        raise RuntimeError('Fixture derived projection failure')

    monkeypatch.setattr(DataService, '_project_resources', fail)
    with pytest.raises(RuntimeError, match='Fixture derived projection failure'):
        DataService(service.workspace, [source], connectors=[connector])
    assert preserved_rows(service) == preserved
    with service._connect() as db:
        assert {row[0] for row in db.execute('SELECT columns_json FROM resources')} == {'[]'}
        assert not db.execute("SELECT * FROM graph_meta WHERE key='resource_projection_revision'").fetchall()
        assert not db.execute('SELECT * FROM shared_catalog_guard').fetchall()
        assert not db.execute('SELECT * FROM repair_audit').fetchall()
        assert db.execute('SELECT count(*) FROM column_metadata').fetchone()[0] == 0
