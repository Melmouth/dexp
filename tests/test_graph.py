"""Graph acceptance: independent producers, atomic ingestion and truthful reads."""
from dataclasses import FrozenInstanceError, replace
from importlib.resources import files
import json
from pathlib import Path
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from harness.graph import Edge, GraphSnapshot, GraphStore, Node, Provenance


def dataset(name='orders', *, columns=None):
    return Node(id=f'data://warehouse/public/{name}', kind='dataset', name=name,
                namespace='public', properties={'columns': columns or [{'name': 'id', 'type': 'integer'}]},
                provenance=Provenance('schema:fixture'))


def operation(name='load'):
    return Node(id=f'etl://flow/operations/{name}', kind='operation', name=name,
                properties={'expression': 'project id'}, provenance=Provenance('flow:fixture'))


def edge(source, target, kind='lineage', id='urn:edge:lineage', **kwargs):
    return Edge(id=id, source=source.id, target=target.id, kind=kind,
                provenance=Provenance('flow:fixture'), **kwargs)


def snapshot(nodes=(), edges=(), *, connector='source', number=1, complete=True):
    return GraphSnapshot(connector=connector, snapshot_id=f'revision-{number}',
                         observed_at=f'2026-01-01T00:00:{number:02d}Z', nodes=tuple(nodes), edges=tuple(edges),
                         complete=complete)


def test_json_roundtrip_is_immutable_and_order_independent():
    columns = [{'name': 'id', 'type': 'integer'}]
    source, target = dataset('raw', columns=columns), dataset()
    original = snapshot([source, target], [edge(source, target)])
    columns[0]['type'] = 'not-the-observed-type'
    assert source.properties['columns'][0]['type'] == 'integer'
    exported = original.to_dict()
    assert GraphSnapshot.from_dict(json.loads(json.dumps(exported))) == original
    exported['nodes'][0]['properties']['columns'][0]['type'] = 'edited'
    assert source.properties['columns'][0]['type'] == 'integer'
    with pytest.raises(TypeError):
        source.properties['columns'][0]['type'] = 'mutated'
    with pytest.raises(FrozenInstanceError):
        original.connector = 'another'
    assert replace(original, nodes=tuple(reversed(original.nodes))).digest == original.digest
    assert original.observed_at == '2026-01-01T00:00:01.000000+00:00'


@pytest.mark.parametrize('change', [
    lambda p: p.update(schema_version=2),
    lambda p: p.update(schema_version=True),
    lambda p: p.update(complete='yes'),
    lambda p: p.update(observed_at='2026-01-01T00:00:00'),
    lambda p: p.update(connector='../../another'),
    lambda p: p.update(extra='silent-schema-drift'),
    lambda p: p['nodes'].append(dict(p['nodes'][0])),
    lambda p: p['nodes'][0].update(provenance=None),
    lambda p: p['nodes'][0].update(id='data://warehouse/public/different'),
    lambda p: p['nodes'][0].update(kind='operation'),
    lambda p: p['nodes'][0].update(kind=[]),
    lambda p: p['nodes'][0].update(kind={}),
    lambda p: p['nodes'][0]['properties'].update(columns=[{'name': 'id'}, {'name': 'id'}]),
    lambda p: p['nodes'][0]['properties'].update(columns=[{'name': 'id', 'nullable': 'maybe'}]),
    lambda p: p['nodes'][0]['properties'].update(rate=float('nan')),
    lambda p: p['nodes'][0]['provenance'].update(confidence=True),
    lambda p: p['nodes'][0]['provenance'].update(confidence=1.1),
])
def test_invalid_or_ambiguous_snapshots_are_rejected(change):
    payload = snapshot([dataset()]).to_dict()
    change(payload)
    with pytest.raises(ValueError):
        GraphSnapshot.from_dict(payload)


@pytest.mark.parametrize('identifier', [
    'not-an-uri', 'https://username:password@example.test/x', 'etl://invalid host/name', 'urn:bad%escape',
])
def test_invalid_entity_identifiers_do_not_enter_the_graph(identifier):
    with pytest.raises(ValueError):
        replace(operation(), id=identifier)


def test_canonical_dataset_encoding_and_unknown_column_metadata():
    node = Node(id='data://warehouse/public/order%20items', kind='dataset', name='order items',
                namespace='public', properties={'columns': [{'name': 'price', 'nullable': None}]},
                provenance=Provenance('contract:metadata', 'declared'))
    assert node.to_dict()['properties']['columns'][0]['nullable'] is None
    with pytest.raises(ValueError, match='canonical'):
        replace(dataset(), id='data://warehouse/public/%6Frders')


def test_replay_is_durable_and_never_runs_projection_twice(tmp_path):
    path = tmp_path / 'catalog.sqlite3'
    store = GraphStore(path)
    calls = []
    def project(connection, observation, receipt):
        calls.append(observation.snapshot_id)
        connection.execute('CREATE TABLE projection(id TEXT PRIMARY KEY)')
        connection.execute('INSERT INTO projection VALUES(?)', (observation.nodes[0].id,))
        assert store.get_node(observation.nodes[0].id, connection=connection)['status'] == 'active'
        receipt['projected'] = 1
    observation = snapshot([dataset()])
    first = store.ingest(observation, project)
    replay = GraphStore(path).ingest(observation, project)
    assert not first['replayed'] and replay['replayed']
    assert replay['projected'] == 1 and calls == ['revision-1']
    assert len(store.snapshots()) == 1
    with sqlite3.connect(path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM projection').fetchone()[0] == 1
    with pytest.raises(ValueError, match='different content'):
        store.ingest(replace(observation, nodes=(dataset('new'),)))
    assert [node['id'] for node in store.nodes()] == [dataset().id]


def test_graph_and_catalog_projection_roll_back_together(tmp_path):
    path = tmp_path / 'catalog.sqlite3'
    store = GraphStore(path)
    original = dataset()
    store.ingest(snapshot([original]))
    def fail(connection, observation, receipt):
        assert store.get_node(dataset('new').id, connection=connection)['status'] == 'active'
        assert store.get_node(original.id, connection=connection)['status'] == 'missing'
        connection.execute('CREATE TABLE projected_failure(value TEXT)')
        connection.execute("INSERT INTO projected_failure VALUES('must-rollback')")
        raise RuntimeError('projection failed')
    with pytest.raises(RuntimeError, match='projection failed'):
        store.ingest(snapshot([dataset('new')], number=2), fail)
    assert [node['id'] for node in store.nodes()] == [original.id]
    assert len(store.snapshots()) == 1
    with sqlite3.connect(path) as connection:
        assert not connection.execute("SELECT name FROM sqlite_master WHERE name='projected_failure'").fetchall()


def test_missing_edge_endpoint_rejects_every_change_atomically(tmp_path):
    store = GraphStore(tmp_path / 'graph.db')
    old, new = dataset('old'), dataset('new')
    store.ingest(snapshot([old]))
    with pytest.raises(ValueError, match='endpoint is absent'):
        store.ingest(snapshot([new], [edge(old, new)], number=2))
    assert [node['id'] for node in store.nodes()] == [old.id]
    assert len(store.snapshots()) == 1


def test_partial_observation_retains_omitted_nodes_and_can_reference_existing_nodes(tmp_path):
    store = GraphStore(tmp_path / 'graph.db')
    old, new = dataset('old'), dataset('new')
    store.ingest(snapshot([old]))
    partial = store.ingest(snapshot([new], [edge(old, new)], number=2, complete=False))
    assert partial['missing_nodes'] == []
    assert {node['id'] for node in store.nodes()} == {old.id, new.id}
    assert store.traverse(new.id)['resources'] == sorted([old.id, new.id])
    full = store.ingest(snapshot([new], number=3))
    assert full['missing_nodes'] == [old.id]
    assert full['missing_edges'] == ['urn:edge:lineage']
    assert store.get_node(old.id)['status'] == 'missing'
    assert store.edges() == []
    assert store.edges(include_missing=True)[0]['status'] == 'missing'


def test_wire_snapshot_must_declare_full_or_partial_scope_before_any_change(tmp_path):
    store = GraphStore(tmp_path / 'graph.db')
    existing = dataset('existing')
    store.ingest(snapshot([existing]))
    delta = snapshot([dataset('new')], number=2, complete=False).to_dict()
    del delta['complete']
    with pytest.raises(ValueError, match='missing required fields'):
        store.ingest(GraphSnapshot.from_dict(delta))
    assert [node['id'] for node in store.nodes()] == [existing.id]
    assert len(store.snapshots()) == 1


def test_connectors_preserve_each_others_observations_and_report_conflicts(tmp_path):
    store = GraphStore(tmp_path / 'graph.db')
    first = dataset(columns=[{'name': 'id', 'type': 'integer'}])
    second = dataset(columns=[{'name': 'id', 'type': 'text'}])
    store.ingest(snapshot([first], connector='database'))
    store.ingest(snapshot([second], connector='etl'))
    result = store.get_node(first.id)
    assert 'columns' not in result['properties']
    assert {item['connector'] for item in result['conflicts']['properties.columns']} == {'database', 'etl'}
    assert len(result['observations']) == 2
    store.ingest(snapshot([], connector='etl', number=2))
    result = store.get_node(first.id)
    assert result['status'] == 'active'
    assert result['properties']['columns'][0]['type'] == 'integer'
    assert result['conflicts'] == {}
    assert {item['connector']: item['status'] for item in result['observations']} == {
        'database': 'active', 'etl': 'missing'}


def test_merged_view_is_independent_of_connector_arrival_order(tmp_path):
    left, right = GraphStore(tmp_path / 'left.db'), GraphStore(tmp_path / 'right.db')
    a = snapshot([dataset(columns=[{'name': 'a'}])], connector='one')
    b = snapshot([dataset(columns=[{'name': 'b'}])], connector='two')
    left.ingest(a)
    left.ingest(b)
    right.ingest(b)
    right.ingest(a)
    assert left.nodes() == right.nodes()


def test_cross_source_edges_become_unresolved_without_destroying_their_evidence(tmp_path):
    store = GraphStore(tmp_path / 'graph.db')
    left, right = dataset('left'), dataset('right')
    store.ingest(snapshot([left, right], connector='schema'))
    store.ingest(snapshot(edges=[edge(left, right)], connector='etl'))
    assert len(store.edges()) == 1
    store.ingest(snapshot([right], connector='schema', number=2))
    assert store.edges() == []
    unresolved = store.edges(include_missing=True)[0]
    assert unresolved['status'] == 'unresolved' and unresolved['observation_status'] == 'active'
    assert unresolved['unresolved_endpoints'] == [left.id]
    assert store.traverse(right.id)['resources'] == [right.id]
    store.ingest(snapshot([left, right], connector='schema', number=3))
    assert len(store.edges()) == 1


@pytest.mark.parametrize('observed_at', ['2025-12-31T23:59:59Z', '2026-01-01T01:00:01+01:00'])
def test_older_and_ambiguous_equal_timestamp_snapshots_cannot_overwrite(tmp_path, observed_at):
    store = GraphStore(tmp_path / 'graph.db')
    store.ingest(snapshot([dataset()]))
    candidate = replace(snapshot([dataset('new')], number=2), observed_at=observed_at)
    with pytest.raises(ValueError, match='strictly newer'):
        store.ingest(candidate)
    assert [node['id'] for node in store.nodes()] == [dataset().id]


def test_existing_edge_identity_cannot_be_reinterpreted(tmp_path):
    store = GraphStore(tmp_path / 'graph.db')
    a, b, c = dataset('a'), dataset('b'), dataset('c')
    store.ingest(snapshot([a, b, c], [edge(a, b)]))
    with pytest.raises(ValueError, match='endpoints or kind'):
        store.ingest(snapshot([a, b, c], [edge(a, c)], number=2))
    assert store.edges()[0]['target'] == b.id


def test_entity_and_edge_identity_cannot_be_reinterpreted_by_another_producer(tmp_path):
    store = GraphStore(tmp_path / 'graph.db')
    op = operation()
    store.ingest(snapshot([op], connector='one'))
    with pytest.raises(ValueError, match='entity kind'):
        store.ingest(snapshot([replace(op, kind='pipeline')], connector='two'))
    store.ingest(snapshot([], connector='one', number=2))
    with pytest.raises(ValueError, match='entity kind'):
        store.ingest(snapshot([replace(op, kind='pipeline')], connector='two'))
    a, b, c = dataset('a'), dataset('b'), dataset('c')
    store.ingest(snapshot([a, b, c], [edge(a, b)], connector='edges'))
    with pytest.raises(ValueError, match='endpoints or kind'):
        store.ingest(snapshot(edges=[edge(a, c)], connector='other'))
    assert store.get_node(op.id)['kind'] == 'operation'
    assert store.edges()[0]['target'] == b.id


def test_snapshot_payload_and_collection_sizes_are_bounded_before_ingestion():
    oversized = snapshot().to_dict()
    oversized['nodes'] = [{}] * 10001
    with pytest.raises(ValueError, match='snapshot size limit'):
        GraphSnapshot.from_dict(oversized)
    large = 'x' * 900_000
    nodes = [replace(operation(str(i)), properties={'expression': large}) for i in range(20)]
    with pytest.raises(ValueError, match='16 MiB'):
        snapshot(nodes)
    oversized['nodes'] = [node.to_dict() for node in nodes]
    with pytest.raises(ValueError, match='16 MiB'):
        GraphSnapshot.from_dict(oversized)


def test_reads_writes_form_lineage_but_joins_control_and_contains_do_not(tmp_path):
    store = GraphStore(tmp_path / 'graph.db')
    a, b, c, op = dataset('raw'), dataset('clean'), dataset('customer'), operation()
    pipeline = Node(id='etl://flow/pipeline/load', kind='pipeline', name='pipeline', provenance=Provenance('flow'))
    edges = [edge(a, op, 'reads', 'urn:read'), edge(op, b, 'writes', 'urn:write'),
             edge(c, b, 'join', 'urn:join'), edge(pipeline, op, 'contains', 'urn:contains'),
             edge(pipeline, op, 'control', 'urn:control')]
    store.ingest(snapshot([a, b, c, op, pipeline], edges))
    upstream = store.traverse(b.id)
    assert upstream['resources'] == sorted([a.id, b.id, op.id])
    assert {e['kind'] for e in upstream['edges']} == {'reads', 'writes'}
    assert upstream['truncated'] is False
    assert store.traverse(a.id, direction='downstream')['resources'] == upstream['resources']
    bounded = store.traverse(b.id, depth=1)
    assert bounded['resources'] == sorted([b.id, op.id]) and bounded['truncated']


def test_self_joins_preserve_aliases_without_fabricating_lineage(tmp_path):
    store = GraphStore(tmp_path / 'graph.db')
    node = dataset('employees')
    join = edge(node, node, 'join', properties={
        'left_alias': 'employee', 'right_alias': 'manager', 'columns': ['manager_id', 'id']})
    store.ingest(snapshot([node], [join]))
    result = store.edges_for(node.id, kinds=['join'])
    assert len(result) == 1 and result[0]['properties']['right_alias'] == 'manager'
    assert store.traverse(node.id)['edges'] == []


@pytest.mark.parametrize('kind', ['reads', 'writes'])
def test_edge_semantics_reject_inconsistent_endpoint_kinds(tmp_path, kind):
    store = GraphStore(tmp_path / 'graph.db')
    a, b = dataset('a'), dataset('b')
    with pytest.raises(ValueError, match='endpoint kinds'):
        store.ingest(snapshot([a, b], [edge(a, b, kind)]))
    assert store.nodes() == [] and store.snapshots() == []


def test_cycles_and_fanout_are_bounded_and_report_truncation(tmp_path):
    store = GraphStore(tmp_path / 'graph.db')
    nodes = [dataset(str(i)) for i in range(10)]
    edges = [edge(node, nodes[0], id=f'urn:input:{i}') for i, node in enumerate(nodes[1:], 1)]
    edges += [edge(nodes[0], nodes[1], id='urn:cycle')]
    store.ingest(snapshot(nodes, edges))
    complete = store.traverse(nodes[0].id)
    assert len(complete['resources']) == 10 and len(complete['edges']) == 10 and not complete['truncated']
    limited = store.traverse(nodes[0].id, max_nodes=3)
    assert len(limited['resources']) <= 3 and limited['truncated']
    limited = store.traverse(nodes[0].id, max_edges=2)
    assert len(limited['edges']) == 2 and limited['truncated']
    assert store.traverse(nodes[0].id, depth=1)['truncated']
    with pytest.raises(ValueError):
        store.traverse(nodes[0].id, depth=True)


def test_adjacency_is_filtered_bounded_and_does_not_scan_all_node_identities(tmp_path):
    store = GraphStore(tmp_path / 'graph.db')
    a, b, c = dataset('a'), dataset('b'), dataset('c')
    store.ingest(snapshot([a, b, c], [edge(a, b, id='urn:lineage:1'), edge(c, b, id='urn:lineage:2'),
                                    edge(a, b, 'join', 'urn:join')]))
    assert len(store.edges_for(b.id, 'upstream', kinds=['lineage'], limit=1)) == 1
    assert len(store.edges_for(a.id, 'downstream', kinds=['join'])) == 1
    assert store.edges_for(b.id, 'downstream') == []
    assert store.edges_for(a.id, kinds=[]) == []
    queries = []
    with sqlite3.connect(store.path) as connection:
        connection.set_trace_callback(queries.append)
        assert store.edges_for(b.id, connection=connection)
    assert any('EXISTS' in query for query in queries)
    assert not any('SELECT DISTINCT id FROM graph_nodes' in query for query in queries)
    for kwargs in ({'limit': True}, {'limit': 50002}, {'kinds': 'lineage'}, {'kinds': [[]]}):
        with pytest.raises(ValueError):
            store.edges_for(a.id, **kwargs)


def test_two_writers_apply_same_snapshot_and_projection_once(tmp_path):
    path = tmp_path / 'graph.db'
    a, b = GraphStore(path), GraphStore(path)
    calls = []
    def project(connection, observation, receipt):
        calls.append(observation.snapshot_id)
    observation = snapshot([dataset()])
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(store.ingest, observation, project) for store in (a, b)]
        results = [future.result() for future in futures]
    assert sorted(result['replayed'] for result in results) == [False, True]
    assert calls == ['revision-1'] and len(a.snapshots()) == 1


def test_borrowed_connections_remain_open_and_uncommitted(tmp_path):
    store = GraphStore(tmp_path / 'graph.db')
    store.ingest(snapshot([dataset()]))
    with sqlite3.connect(store.path) as connection:
        connection.execute('CREATE TABLE another(value INTEGER)')
        connection.execute('INSERT INTO another VALUES(1)')
        assert store.nodes(connection=connection)
        assert store.edges(connection=connection) == []
        assert store.snapshots(connection=connection)
        assert connection.in_transaction
        connection.rollback()
        assert connection.execute('SELECT COUNT(*) FROM another').fetchone()[0] == 0


def test_storage_version_drift_fails_closed(tmp_path):
    path = tmp_path / 'graph.db'
    GraphStore(path)
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE graph_meta SET value='2' WHERE key='schema_version'")
    with pytest.raises(ValueError, match='stored graph schema'):
        GraphStore(path)


def test_historical_observation_remains_available_after_schema_changes(tmp_path):
    store = GraphStore(tmp_path / 'graph.db')
    original = snapshot([dataset(columns=[{'name': 'id', 'type': 'integer'}])])
    store.ingest(original)
    store.ingest(snapshot([dataset(columns=[{'name': 'id', 'type': 'text'}])], number=2))
    assert store.get_node(dataset().id)['properties']['columns'][0]['type'] == 'text'
    recovered = GraphStore(store.path).get_snapshot('source', 'revision-1')
    assert recovered.digest == original.digest
    assert recovered.nodes[0].properties['columns'][0]['type'] == 'integer'
    with sqlite3.connect(store.path) as connection:
        connection.execute("UPDATE graph_snapshots SET digest='corrupted' WHERE snapshot_id='revision-1'")
    with pytest.raises(ValueError, match='integrity check'):
        store.get_snapshot('source', 'revision-1')


def test_packaged_exchange_schema_validates_fixtures_and_rejects_wire_drift():
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import ValidationError

    schema = json.loads(files('harness.graph').joinpath('schema-v1.json').read_text())
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    raw, clean, op = dataset('raw'), dataset('clean'), operation()
    fixture = snapshot([raw, clean, op], [edge(raw, op, 'reads', 'urn:read'),
                                         edge(op, clean, 'writes', 'urn:write')]).to_dict()
    validator.validate(fixture)
    example = json.loads((Path(__file__).parents[1] / 'examples/connectors/flow.json').read_text())
    validator.validate(example)
    # The real parser remains authoritative for semantic invariants beyond the
    # structural schema. Both accepted exchange examples must also parse.
    GraphSnapshot.from_dict(fixture)
    GraphSnapshot.from_dict(example)
    missing_scope = {key: value for key, value in fixture.items() if key != 'complete'}
    for invalid in (missing_scope, {**fixture, 'schema_version': 2}, {**fixture, 'unknown': True}):
        with pytest.raises(ValidationError):
            validator.validate(invalid)
        with pytest.raises(ValueError):
            GraphSnapshot.from_dict(invalid)
