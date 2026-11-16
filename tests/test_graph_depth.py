"""Traversal depth describes the business reach, and omissions stay visible."""
from dataclasses import replace

import pytest

from harness.compat.canonical import CanonicalCompatibility
from harness.knowledge.join_store import JoinCatalog
from harness.data import DataService
from harness.graph import Edge, GraphSnapshot, GraphStore, Node, Provenance


PROVENANCE = Provenance('fixture:depth-audit', method='declared')


def node(name, kind='dataset'):
    identifier = f'data://fixture/public/{name}' if kind == 'dataset' else f'urn:depth:{name}'
    return Node(identifier, kind, name, 'public', provenance=PROVENANCE)


def edge(left, right, kind='lineage'):
    return Edge(f'urn:depth:edge:{left.name}:{right.name}', left.id, right.id, kind,
                provenance=PROVENANCE)


def snapshot(nodes, edges):
    return GraphSnapshot('fixture', 'depth-audit', '2026-01-01T00:00:00Z', tuple(nodes), tuple(edges))


def adapter(tmp_path, observation):
    class Connector:
        name = 'fixture'
        capabilities = frozenset({'discover'})

        def discover(self):
            pytest.fail('Traversal must not refresh a source')

    service = DataService(tmp_path, connectors=[Connector()])
    service.ingest(observation.to_dict())
    return CanonicalCompatibility(service)


def lineage(compatibility, table, depth=5):
    result = compatibility.call('etl_lineage', {'table': table.id, 'max_depth': depth})
    assert result.ok, result.to_dict()
    return result.data


def chain(length=6):
    datasets = [node(f'table-{i}') for i in range(length + 1)]
    operations = [node(f'operation-{i}', 'operation') for i in range(length)]
    edges = [relation for index, operation in enumerate(operations) for relation in (
        edge(datasets[index], operation, 'reads'), edge(operation, datasets[index + 1], 'writes'))]
    return datasets, snapshot(datasets + operations, edges)


@pytest.mark.parametrize('direction', ['upstream', 'downstream'])
def test_default_lineage_reaches_five_dataset_stages_including_transformations(tmp_path, direction):
    datasets, observation = chain()
    start = datasets[-1] if direction == 'upstream' else datasets[0]
    boundary = datasets[1] if direction == 'upstream' else datasets[5]
    report = lineage(adapter(tmp_path, observation), start)[direction]
    assert report['depth_unit'] == 'dataset_hops'
    assert report['depth_reached'] == 5
    assert len(report['nodes']) == 11 and len(report['edges']) == 10
    assert report['distances_in_dataset_hops'][boundary.id] == 5
    assert report['distances_in_graph_edges'][boundary.id] == 10
    assert report['truncation_reasons'] == ['depth_limit']
    assert len(report['frontier']) == 1
    assert report['frontier'][0]['resource'] == boundary.id
    assert report['frontier'][0]['depth'] == 5
    assert report['frontier'][0]['reasons'] == ['depth_limit']
    assert report['frontier'][0]['next_resources'][0]['kind'] == 'operation'
    assert not report['frontier_truncated']
    assert report['complete_within_depth'] is True
    extended = lineage(adapter(tmp_path / 'extended', observation), start, 6)[direction]
    assert extended['truncated'] is False and extended['frontier'] == []
    assert len(extended['nodes']) == 13 and extended['depth_reached'] == 6


def test_one_hop_keeps_all_inputs_and_outputs_without_turning_joins_into_lineage(tmp_path):
    left, right, target, other = [node(name) for name in ('left', 'right', 'target', 'other')]
    operation = node('combine', 'operation')
    observation = snapshot([left, right, target, other, operation], [
        edge(left, operation, 'reads'), edge(right, operation, 'reads'),
        edge(operation, target, 'writes'), edge(operation, other, 'writes'), edge(left, other, 'join')])
    compatibility = adapter(tmp_path, observation)
    upstream = lineage(compatibility, target, 1)['upstream']
    assert {item['id'] for item in upstream['nodes']} == {left.id, right.id, target.id, operation.id}
    assert not upstream['truncated']
    downstream = lineage(compatibility, left, 1)['downstream']
    assert {item['id'] for item in downstream['nodes']} == {left.id, target.id, other.id, operation.id}
    assert {item['kind'] for item in downstream['edges']} == {'reads', 'writes'}


def test_cycles_close_without_losing_edges_or_claiming_missing_datasets(tmp_path):
    left, right = node('left'), node('right')
    compatibility = adapter(tmp_path, snapshot([left, right], [edge(left, right), edge(right, left)]))
    report = lineage(compatibility, left, 1)['downstream']
    assert len(report['nodes']) == 2 and len(report['edges']) == 2
    assert not report['truncated']


def test_operation_chains_do_not_consume_dataset_depth_and_shortest_route_wins(tmp_path):
    start, shortcut, target = node('start'), node('shortcut'), node('target')
    first, second, final = [node(name, 'operation') for name in ('first', 'second', 'final')]
    observation = snapshot([start, shortcut, target, first, second, final], [
        edge(start, shortcut), edge(shortcut, final, 'reads'),
        edge(start, first, 'reads'), edge(first, second), edge(second, final),
        edge(final, target, 'writes')])
    report = lineage(adapter(tmp_path, observation), start, 1)['downstream']
    assert report['distances_in_dataset_hops'][target.id] == 1
    assert report['distances_in_graph_edges'][target.id] == 3
    assert not report['truncated']


@pytest.mark.parametrize(('bound', 'value', 'reason'), [
    ('MAX_NODES', 2, 'node_limit'), ('MAX_EDGES', 1, 'edge_limit')])
def test_canonical_structural_bounds_are_distinguished_from_depth(tmp_path, monkeypatch, bound, value, reason):
    datasets, observation = chain(2)
    monkeypatch.setattr('harness.compat.canonical.' + bound, value)
    report = lineage(adapter(tmp_path, observation), datasets[0])['downstream']
    assert reason in report['truncation_reasons']
    assert report['frontier'] and not report['complete_within_depth']
    assert report['frontier'][0]['next_resources']


def test_volume_frontier_identifies_omitted_datasets_for_targeted_continuation(tmp_path, monkeypatch):
    root, left, right = [node(name) for name in ('root', 'left', 'right')]
    monkeypatch.setattr('harness.compat.canonical.MAX_NODES', 2)
    compatibility = adapter(tmp_path, snapshot([root, left, right], [edge(root, left), edge(root, right)]))
    report = lineage(compatibility, root)['downstream']
    returned = {item['id'] for item in report['nodes']}
    omitted = {left.id, right.id} - returned
    assert set(report['frontier'][0]['next_resources'][0].values()) == {omitted.pop(), 'dataset'}
    assert not report['frontier_truncated']


def test_a_bounded_continuation_list_never_claims_to_name_every_omitted_neighbor(tmp_path, monkeypatch):
    root, *children = [node(f'table-{index}') for index in range(7)]
    monkeypatch.setattr('harness.compat.canonical.MAX_NODES', 2)
    compatibility = adapter(tmp_path, snapshot([root, *children], [edge(root, child) for child in children]))
    report = lineage(compatibility, root)['downstream']
    assert report['truncated'] and report['frontier_truncated']
    assert report['frontier'][0]['next_resources_truncated']
    assert len(report['frontier'][0]['next_resources']) == 2


def test_generic_graph_depth_remains_in_edges_and_reports_boundary(tmp_path):
    datasets, observation = chain(2)
    store = GraphStore(tmp_path / 'graph.db')
    store.ingest(observation)
    report = store.traverse(datasets[0].id, 'downstream', 2)
    assert report['depth_unit'] == 'graph_edges' and report['depth_reached'] == 2
    assert report['distances_in_graph_edges'][datasets[1].id] == 2
    assert report['truncation_reasons'] == ['depth_limit']
    assert report['frontier'][0]['resource'] == datasets[1].id
    limited = store.traverse(datasets[0].id, 'downstream', 5, max_nodes=2)
    assert limited['truncation_reasons'] == ['node_limit'] and not limited['complete_within_depth']


def test_service_graph_reports_effective_edge_depth_and_never_hides_omitted_cycle_edge(tmp_path):
    datasets, observation = chain(2)
    service = adapter(tmp_path, observation).service
    report = service.graph(datasets[0].id, 'downstream', 2)
    assert report['depth_unit'] == 'graph_edges' and report['depth_reached'] == 2
    assert report['truncation_reasons'] == ['depth_limit']
    assert report['frontier'][0]['resource'] == datasets[1].id
    service.relate(datasets[1].id, datasets[0].id, 'lineage', 'fixture:declared-cycle')
    report = service.graph(datasets[0].id, 'downstream', 2)
    assert report['truncated']  # The outgoing cycle edge is outside this edge-depth view.


def test_impact_reports_business_and_graph_distances_separately(tmp_path):
    datasets, observation = chain(6)
    compatibility = adapter(tmp_path, observation)
    result = compatibility.call('etl_impact', {'table': datasets[0].id, 'direction': 'downstream'})
    assert result.ok
    last = next(item for item in result.data['impacted_tables'] if item['resource']['id'] == datasets[-1].id)
    assert last['distance_in_dataset_hops'] == 6 and last['distance_in_graph_edges'] == 12
    assert not result.data['truncated']


def test_km_candidate_cap_is_visible_without_changing_historical_limit(tmp_path, monkeypatch):
    monkeypatch.delenv('HARNESS_CONTEXT_PACK', raising=False)
    catalog = JoinCatalog(str(tmp_path / 'joins.db'))
    for index in range(60):
        intermediate = f'bridge_{index:02d}'
        catalog.add('public', 'start', 'id', 'public', intermediate, 'id', '1:1')
        catalog.add('public', intermediate, 'id', 'public', 'target', 'id', '1:1')
    text, tables, _ = catalog.find_path('start', 'target', max_depth=9)
    assert 'sur 50 candidats' in text and 'Recherche partielle' in text
    assert 'Profondeur demandée=9, profondeur effective=6' in text
    assert len(tables) == 12  # The historical top ten paths, not 60 unreviewed candidates.


def test_column_lineage_keeps_edge_depth_without_inferred_table_derivation(tmp_path):
    datasets, observation = chain(1)
    columns = [node(f'column-{i}', 'column') for i in range(2)]
    observation = replace(observation, nodes=observation.nodes + tuple(columns), edges=observation.edges + (
        edge(datasets[0], columns[0], 'contains'), edge(datasets[1], columns[1], 'contains'),
        edge(columns[0], columns[1])))
    compatibility = adapter(tmp_path, observation)
    result = compatibility.call('etl_trace_column', {'table': datasets[1].id, 'column': columns[1].name})
    assert result.ok
    assert result.data['column_lineage']['depth_unit'] == 'graph_edges'
    assert result.data['table_dependencies']['depth_unit'] == 'dataset_hops'
