"""Original ETL names operate on real canonical graph observations, offline."""
from dataclasses import replace
import hashlib
import json

import pytest

from harness.compat.canonical import CanonicalCompatibility, TOOLS
from harness.connectors import DbtConnector
from harness.data import DataService
from harness.graph import Edge, GraphSnapshot, Node, Provenance


P = Provenance('fixture:approved-artifact', method='declared')
RAW = 'data://warehouse/raw/suppliers'
TARGET = 'data://warehouse/mart/suppliers'
OPERATION = 'etl://workflow/operations/normalize'
FLOW = 'etl://workflow/pipelines/procurement'
SUBFLOW = 'etl://workflow/pipelines/prepare'
SQL = 'SELECT id, amount FROM raw.suppliers WHERE active = TRUE'


class Metadata:
    capabilities = frozenset({'discover'})

    def __init__(self, observation):
        self.name, self.observation = observation.connector, observation

    def discover(self):
        return self.observation


def ingest(service, observation):
    service.connector_registry.bind(Metadata(observation))
    service.ingest(observation.to_dict())


def snapshot(*, producer='workflow', sql=SQL, column_lineage=False):
    columns = [{'name': 'id', 'type': 'integer'}, {'name': 'amount', 'type': 'numeric'}]
    nodes = [Node(RAW, 'dataset', 'suppliers', 'raw', {'columns': columns}, P),
             Node(TARGET, 'dataset', 'suppliers', 'mart', {'columns': columns}, P),
             Node('data://warehouse/mart/dimension', 'dataset', 'dimension', 'mart', {}, P),
             Node(FLOW, 'pipeline', 'procurement', properties={}, provenance=P),
             Node(SUBFLOW, 'pipeline', 'prepare', properties={}, provenance=P),
             Node(OPERATION, 'operation', 'normalize', properties={
                 'language': 'sql', 'expression': sql,
                 'run_result': {'status': 'success', 'execution_time': 1.25},
                 'adapter': 'PRIVATE_BACKEND', 'connection': 'PRIVATE_CONNECTION'}, provenance=P)]
    edges = [Edge('urn:test:read', RAW, OPERATION, 'reads', provenance=P),
             Edge('urn:test:write', OPERATION, TARGET, 'writes', provenance=P),
             Edge('urn:test:contain-flow', FLOW, SUBFLOW, 'contains', provenance=P),
             Edge('urn:test:contain-operation', SUBFLOW, OPERATION, 'contains', provenance=P),
             Edge('urn:test:join', TARGET, 'data://warehouse/mart/dimension', 'join', provenance=P)]
    if column_lineage:
        left, right = 'column://warehouse/raw/suppliers/id', 'column://warehouse/mart/suppliers/id'
        nodes.extend([Node(left, 'column', 'id', provenance=P), Node(right, 'column', 'id', provenance=P)])
        edges.extend([Edge('urn:test:raw-column', RAW, left, 'contains', provenance=P),
                      Edge('urn:test:target-column', TARGET, right, 'contains', provenance=P),
                      Edge('urn:test:column-lineage', left, right, 'lineage', provenance=P)])
    return GraphSnapshot(producer, producer + '-revision-1', '2026-01-01T00:00:00Z', tuple(nodes), tuple(edges))


@pytest.fixture
def adapter(tmp_path):
    service = DataService(tmp_path / 'catalog')
    ingest(service, snapshot())
    return CanonicalCompatibility(service)


def call(adapter, name, **arguments):
    result = adapter.call(name, arguments)
    assert result.ok, result.to_dict()
    assert result.data['format'] == 'canonical_graph'
    assert result.data['tool'] == name and result.data['schema_version'] == 1
    return result.data


@pytest.mark.parametrize(('name', 'arguments'), [
    ('etl_lineage', {'table': 'mart.suppliers'}),
    ('etl_impact', {'table': 'raw.suppliers'}),
    ('etl_search', {'query': 'normalize'}),
    ('etl_inspect_flow', {'process_group': 'procurement'}),
    ('etl_flow_status', {}),
    ('etl_get_sql', {'table': TARGET}),
    ('etl_inspect_processor', {'processor_id': OPERATION}),
    ('etl_search_sql', {'pattern': 'WHERE active'}),
    ('etl_trace_column', {'table': TARGET, 'column': 'id'}),
    ('etl_trace_data', {'table': TARGET}),
    ('etl_snapshot_info', {}),
])
def test_all_original_read_contracts_work_against_shared_graph(adapter, name, arguments):
    assert adapter.handles(name) and adapter.handles('legacy.' + name)
    report = call(adapter, name, **arguments)
    assert report['provenance_scope'] and report['limitations']
    assert 'PRIVATE_BACKEND' not in json.dumps(report)
    assert 'PRIVATE_CONNECTION' not in json.dumps(report)


def test_refresh_is_left_to_the_runtime_mutation_orchestrator(adapter):
    assert len(TOOLS) == 11 and not adapter.handles('etl_refresh_snapshot')
    assert adapter.call('etl_refresh_snapshot', {}).error.code == 'unknown_tool'


def test_ambiguous_table_names_never_choose_a_schema_arbitrarily(adapter):
    result = adapter.call('etl_lineage', {'table': 'suppliers'})
    assert not result.ok and result.error.code == 'ambiguous_resource'
    assert {item['id'] for item in result.error.details['candidates']} == {RAW, TARGET}
    assert call(adapter, 'etl_lineage', table='warehouse.mart.suppliers')['table'] == TARGET
    missing = adapter.call('etl_lineage', {'table': 'missing'})
    assert not missing.ok and missing.error.code == 'resource_not_found'


def test_lineage_impact_and_diagram_preserve_dependencies_and_exclude_joins(adapter):
    report = call(adapter, 'etl_lineage', table=TARGET)
    assert {node['id'] for node in report['upstream']['nodes']} == {RAW, OPERATION, TARGET}
    assert {edge['kind'] for edge in report['upstream']['edges']} == {'reads', 'writes'}
    assert report['mermaid'].startswith('flowchart LR') and 'mart.suppliers' in report['mermaid']
    assert all(edge['provenance']['method'] == 'declared' for edge in report['upstream']['edges'])
    impacts = call(adapter, 'etl_impact', table=RAW, direction='downstream')
    assert [item['resource']['id'] for item in impacts['impacted_tables']] == [TARGET]
    assert impacts['impacted_tables'][0]['distance_in_graph_edges'] == 2
    assert impacts['criticality']['status'] == 'unknown'


def test_nested_flow_depth_filter_and_last_run_are_distinct_from_live_status(adapter):
    shallow = call(adapter, 'etl_inspect_flow', process_group=FLOW)
    assert not shallow['operations'] and shallow['subflows'][0]['id'] == SUBFLOW
    assert shallow['truncated'] is True
    deep = call(adapter, 'etl_inspect_flow', process_group=FLOW, max_depth=2, filter='active')
    assert deep['operations'][0]['object']['id'] == OPERATION
    assert deep['operations'][0]['last_run_status'] == 'success'
    assert deep['operations'][0]['is_live'] is False
    status = call(adapter, 'etl_flow_status')
    assert all(item['last_run_status_counts'] == {'success': 1} for item in status['flows'])
    assert 'running/stopped' in status['status_scope']


def test_sql_is_exact_observed_text_with_hash_and_provenance(adapter):
    report = call(adapter, 'etl_get_sql', table=TARGET, column='id')
    assert len(report['expressions']) == 1
    sql = report['expressions'][0]
    assert sql['sql'] == SQL and sql['sha256'] == hashlib.sha256(SQL.encode()).hexdigest()
    assert sql['provenance']['method'] == 'declared' and sql['column_text_match'] is True
    assert sql['sql_truncated'] is False
    operation = call(adapter, 'etl_inspect_processor', processor_id='normalize')
    assert operation['expressions'][0]['sql'] == SQL
    assert operation['parent_flows'] == [SUBFLOW]


def test_sql_search_can_filter_by_direct_table_dependencies(adapter):
    report = call(adapter, 'etl_search_sql', pattern='ACTIVE', table='raw.suppliers')
    assert report['matches'][0]['operation']['id'] == OPERATION
    absent = call(adapter, 'etl_search_sql', pattern='ACTIVE', table='mart.dimension')
    assert absent['matches'] == []  # A declared join is not SQL input lineage.


def test_table_sql_occurrences_do_not_fabricate_column_derivation(adapter):
    trace = call(adapter, 'etl_trace_column', table=TARGET, column='id')
    assert trace['column_observed'] is True
    assert trace['column_observations'][0]['provenance']['method'] == 'declared'
    assert trace['column_lineage_status'] == 'unavailable' and trace['column_lineage'] is None
    assert trace['transformations'] and trace['table_dependencies']['edges']
    absent = call(adapter, 'etl_trace_column', table=TARGET, column='invented')
    assert absent['column_observed'] is False and absent['column_lineage_status'] == 'unavailable'


def test_explicit_column_lineage_keeps_its_declared_provenance(tmp_path):
    service = DataService(tmp_path / 'catalog')
    ingest(service, snapshot(column_lineage=True))
    trace = call(CanonicalCompatibility(service), 'etl_trace_column', table=TARGET, column='id')
    assert trace['column_lineage_status'] == 'recorded'
    assert len(trace['column_lineage']['edges']) == 1
    assert trace['column_lineage']['edges'][0]['provenance']['method'] == 'declared'


def test_conflicting_sql_observations_are_not_collapsed_or_hidden(adapter):
    alternative = 'SELECT id, amount FROM raw.suppliers WHERE reviewed = TRUE'
    ingest(adapter.service, snapshot(producer='independent', sql=alternative))
    report = call(adapter, 'etl_get_sql', table=TARGET)
    assert {item['sql'] for item in report['expressions']} == {SQL, alternative}
    inspected = call(adapter, 'etl_inspect_processor', processor_id=OPERATION)
    assert 'properties.expression' in inspected['operation']['conflicting_fields']
    assert call(adapter, 'etl_search', query='reviewed')['matches'][0]['object']['id'] == OPERATION


def test_unknown_transformation_language_is_not_labeled_sql(tmp_path):
    service = DataService(tmp_path / 'catalog')
    original = snapshot()
    nodes = tuple(replace(node, properties={'expression': 'print(42)'}) if node.id == OPERATION else node
                  for node in original.nodes)
    ingest(service, replace(original, nodes=nodes))
    adapter = CanonicalCompatibility(service)
    report = call(adapter, 'etl_get_sql', table=TARGET)
    assert report['expressions'] == [] and report['operations_without_sql'] == [OPERATION]
    assert call(adapter, 'etl_inspect_processor', processor_id=OPERATION)['last_run_status'] == 'unknown'


def test_non_sql_publication_points_to_immediate_dataset_and_upstream_sql_without_expanding_it(tmp_path):
    service=DataService(tmp_path/'catalog')
    staged='data://warehouse/build/invoices'
    published='data://warehouse/published/invoices'
    publisher='etl://publication/operations/copy'
    producer='etl://transform/operations/build'
    construction='SELECT invoice_id, net_amount FROM source.invoices WHERE removed = FALSE'
    ingest(service,GraphSnapshot('publication','publication-r1','2026-01-01T00:00:00Z',
        (Node(staged,'dataset','invoices','build',{},P),Node(published,'dataset','invoices','published',{},P),
         Node(publisher,'operation','Publish',properties={'resource_type':'Copy'},provenance=P)),
        (Edge('urn:publication:read',staged,publisher,'reads',provenance=P),
         Edge('urn:publication:write',publisher,published,'writes',provenance=P))))
    ingest(service,GraphSnapshot('transformation','build-r1','2026-01-01T00:00:00Z',
        (Node(RAW,'dataset','suppliers','raw',{},P),Node(staged,'dataset','invoices','build',{},P),
         Node(producer,'operation','Build',properties={'language':'sql','expression':construction},provenance=P)),
        (Edge('urn:build:read',RAW,producer,'reads',provenance=P),
         Edge('urn:build:write',producer,staged,'writes',provenance=P))))
    adapter=CanonicalCompatibility(service)
    report=call(adapter,'etl_get_sql',table=published)
    assert report['expressions']==[] and report['operations_without_sql']==[publisher]
    assert construction not in json.dumps(report)
    assert report['scope_sql']['scope']=='writer_flow_only'
    assert report['scope_sql']['sql_presence']=='not_recorded_in_scope'
    assert report['scope_sql']['upstream_datasets_scanned'] is False
    assert 'does not establish absence upstream' in report['scope_sql']['absence_meaning']
    assert [row['dataset']['id'] for row in report['upstream_inputs']['datasets']]==[staged]
    entry=report['upstream_inputs']['datasets'][0]
    assert entry['reader_operation_ids']==[publisher]
    connection=entry['connections'][0]
    assert connection['id']=='urn:publication:read' and connection['kind']=='reads'
    assert report['graph_observations'][connection['observation_ref']]['provenance']['ref']==P.ref
    assert not report['truncated'] and not report['upstream_inputs']['truncated']
    next_sql=entry['next_tools'][0]
    upstream=call(adapter,next_sql['tool'],**next_sql['arguments'])
    assert [row['sql'] for row in upstream['expressions']]==[construction]
    assert upstream['scope_sql']['sql_presence']=='recorded'
    next_lineage=entry['next_tools'][1]
    assert call(adapter,next_lineage['tool'],**next_lineage['arguments'])['table']==staged


@pytest.mark.parametrize('bound,reason',[('MAX_MATCHES','dataset_limit'),('MAX_EDGES','adjacency_limit')])
def test_immediate_upstream_inputs_report_their_existing_bounds_without_claiming_absence(tmp_path,monkeypatch,bound,reason):
    import harness.compat.canonical as module
    service=DataService(tmp_path/'catalog')
    inputs=[Node('data://warehouse/build/input'+str(index),'dataset','input'+str(index),'build',{},P) for index in range(3)]
    nodes=tuple(inputs+[Node(TARGET,'dataset','suppliers','mart',{},P),
        Node(OPERATION,'operation','Copy',properties={},provenance=P)])
    edges=tuple([Edge('urn:bounded:read:'+str(index),node.id,OPERATION,'reads',provenance=P) for index,node in enumerate(inputs)]
        +[Edge('urn:bounded:write',OPERATION,TARGET,'writes',provenance=P)])
    ingest(service,GraphSnapshot('fixture','bounded-r1','2026-01-01T00:00:00Z',nodes,edges))
    monkeypatch.setattr(module,bound,1)
    report=call(CanonicalCompatibility(service),'etl_get_sql',table=TARGET)
    assert report['truncated'] and report['upstream_inputs']['truncated']
    assert reason in report['upstream_inputs']['truncation_reasons']
    assert len(report['upstream_inputs']['datasets'])==1
    assert report['scope_sql']['sql_presence']=='not_recorded_in_scope'
    assert report['scope_sql']['upstream_datasets_scanned'] is False


def test_upstream_input_connections_keep_connector_local_edge_identity(tmp_path):
    service=DataService(tmp_path/'catalog')
    staged='data://warehouse/build/invoices'
    publisher='etl://publication/operations/copy'
    nodes=(Node(staged,'dataset','invoices','build',{},P),
        Node(TARGET,'dataset','suppliers','mart',{},P),
        Node(publisher,'operation','Copy',properties={},provenance=P))
    edges=(Edge('urn:shared:read',staged,publisher,'reads',provenance=P),
        Edge('urn:shared:write',publisher,TARGET,'writes',provenance=P))
    for producer in ('publication-a','publication-b'):
        ingest(service,GraphSnapshot(producer,'shared-revision','2026-01-01T00:00:00Z',nodes,edges))
    report=call(CanonicalCompatibility(service),'etl_get_sql',table=TARGET)
    connections=report['upstream_inputs']['datasets'][0]['connections']
    assert len(connections)==2
    assert {(edge['connector'],edge['id']) for edge in connections}=={
        ('publication-a','urn:shared:read'),('publication-b','urn:shared:read')}
    assert connections[0]!=connections[1]
    for edge in connections:
        observation=report['graph_observations'][edge['observation_ref']]
        assert observation['snapshot_id']=='shared-revision'
        assert observation['provenance']['ref']==P.ref


def test_bounds_are_explicit_for_graph_search_and_sql(adapter, monkeypatch):
    import harness.compat.canonical as module
    monkeypatch.setattr(module, 'MAX_NODES', 2)
    assert call(adapter, 'etl_lineage', table=TARGET)['truncated'] is True
    monkeypatch.setattr(module, 'MAX_SQL_CHARACTERS', 8)
    sql = call(adapter, 'etl_get_sql', table=TARGET, column='amount')
    assert sql['truncated'] and sql['expressions'][0]['sql'] == SQL[:8]
    assert sql['expressions'][0]['column_text_match'] is None
    monkeypatch.setattr(module, 'MAX_SCAN', 1)
    assert call(adapter, 'etl_search', query='absent')['scan_truncated'] is True


def test_snapshot_freshness_reports_observations_not_a_guessed_ttl(adapter, tmp_path):
    report = call(adapter, 'etl_snapshot_info')
    assert report['status'] == 'observed' and report['active_objects']['operation'] == 1
    assert report['snapshots'][0]['complete'] is True and report['ttl_seconds'] is None
    assert report['age_seconds'] is not None
    empty = call(CanonicalCompatibility(DataService(tmp_path / 'empty')), 'etl_snapshot_info')
    assert empty['status'] == 'empty' and empty['latest_observed_at'] is None


def test_summary_and_detail_share_graph_but_only_detail_adds_full_transformations(adapter):
    summary = call(adapter, 'etl_trace_data', table=TARGET)
    detail = call(adapter, 'etl_trace_data', table=TARGET, mode='detail', column='id')
    assert 'transformations' not in summary
    assert detail['transformations'][0]['sql'] == SQL
    assert summary['upstream']['edges'] == detail['upstream']['edges']
    assert detail['column_trace']['column_lineage_status'] == 'unavailable'


def test_metadata_queries_never_refresh_or_modify_the_catalog(adapter, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('An ETL read must not contact or refresh a source')
    monkeypatch.setattr(adapter.service, 'refresh', forbidden)
    before = hashlib.sha256(adapter.service.path.read_bytes()).hexdigest()
    call(adapter, 'etl_lineage', table=TARGET)
    call(adapter, 'etl_get_sql', table=TARGET)
    call(adapter, 'etl_snapshot_info')
    assert hashlib.sha256(adapter.service.path.read_bytes()).hexdigest() == before


def test_total_sql_budget_is_shared_across_observations(adapter, monkeypatch):
    import harness.compat.canonical as module
    ingest(adapter.service, snapshot(producer='independent', sql=SQL + ' AND reviewed'))
    monkeypatch.setattr(module, 'MAX_SQL_TOTAL_CHARACTERS', 10)
    result = call(adapter, 'etl_get_sql', table=TARGET)
    assert sum(len(item['sql']) for item in result['expressions']) == 10
    assert result['truncated'] and all(item['sql_truncated'] for item in result['expressions'])


@pytest.mark.parametrize(('name', 'arguments'), [
    ('etl_lineage', {'table': TARGET, 'max_depth': True}),
    ('etl_lineage', {'table': TARGET, 'max_depth': 26}),
    ('etl_impact', {'table': TARGET, 'direction': 'sideways'}),
    ('etl_inspect_flow', {'process_group': FLOW, 'max_depth': 6}),
    ('etl_trace_data', {'table': TARGET, 'mode': 'imagined'}),
    ('etl_search', {'query': ' '}),
    ('etl_get_sql', {'table': TARGET, 'extra': True}),
])
def test_invalid_arguments_remain_failures(adapter, name, arguments):
    result = adapter.call(name, arguments)
    assert not result.ok and result.error.code == 'invalid_arguments'


def test_real_dbt_artifact_is_translated_then_served_through_original_etl_tools(tmp_path):
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps({
        'metadata': {'dbt_schema_version': 'https://schemas.getdbt.com/dbt/manifest/v12.json',
                     'generated_at': '2026-01-01T00:00:00Z', 'project_name': 'procurement',
                     'invocation_id': 'fixture-1'},
        'sources': {'source.example.suppliers': {'unique_id': 'source.example.suppliers',
            'resource_type': 'source', 'name': 'suppliers', 'database': 'warehouse',
            'schema': 'raw', 'identifier': 'suppliers'}},
        'nodes': {'model.example.suppliers': {'unique_id': 'model.example.suppliers',
            'resource_type': 'model', 'name': 'suppliers', 'database': 'warehouse',
            'schema': 'mart', 'alias': 'suppliers', 'config': {'materialized': 'table', 'enabled': True},
            'depends_on': {'nodes': ['source.example.suppliers']}, 'compiled_code': SQL}},
        'disabled': {}}))
    connector = DbtConnector('workflow', path, mappings=[
        {'database': 'warehouse', 'schema': schema, 'source': 'warehouse'} for schema in ('raw', 'mart')],
        include_sql=True)
    service = DataService(tmp_path / 'catalog', connectors=[connector])
    service.refresh('workflow')
    adapter = CanonicalCompatibility(service)
    lineage = call(adapter, 'etl_lineage', table='mart.suppliers')
    assert RAW in {node['id'] for node in lineage['upstream']['nodes']}
    assert call(adapter, 'etl_get_sql', table=TARGET)['expressions'][0]['sql'] == SQL
    assert call(adapter, 'etl_trace_column', table=TARGET, column='id')['column_lineage_status'] == 'unavailable'


def test_large_lineage_summarizes_fifty_columns_per_node_without_losing_graph_coverage(tmp_path):
    from harness.compat.canonical import _node
    service = DataService(tmp_path / 'catalog')
    nodes, edges = [], []
    for index in range(40):
        columns = [{'name': f'column_{number:02}', 'type': 'text',
                    'comment': 'Detailed column description retained for explicit inspection.'}
                   for number in range(50)]
        nodes.append(Node(f'data://warehouse/mart/table_{index:02}', 'dataset', f'table_{index:02}', 'mart',
                          {'columns': columns, 'description': 'Full dataset documentation'}, P))
        if index:
            edges.append(Edge(f'urn:test:wide:{index}', nodes[index-1].id, nodes[index].id,
                              'lineage', provenance=P))
    ingest(service, GraphSnapshot('catalog', 'wide-snapshot', '2026-01-01T00:00:00Z', tuple(nodes), tuple(edges)))
    report = call(CanonicalCompatibility(service), 'etl_lineage', table=nodes[20].id, max_depth=25)
    summaries = {node['id']: node for direction in ('upstream', 'downstream') for node in report[direction]['nodes']}
    returned_edges = {edge['id'] for direction in ('upstream', 'downstream') for edge in report[direction]['edges']}
    assert set(summaries) == {node.id for node in nodes}
    assert returned_edges == {edge.id for edge in edges}
    assert not report['truncated'] and not report['scan_truncated']
    for node in summaries.values():
        assert node['properties']['column_count'] == 50
        assert node['properties']['column_count_status'] == 'recorded'
        assert node['properties']['details_omitted'] is True
        assert node['properties']['omitted_fields'] == ['columns', 'description']
        assert 'columns' not in node['properties']
        assert node['observations'][0]['provenance']['method'] == 'declared'
        exact = report['graph_observations'][node['observations'][0]['observation_ref']]
        assert exact['provenance']['ref'] == P.ref and exact['snapshot_id'] == 'wide-snapshot'
    assert len(report['graph_observations']) == 1
    for direction in ('upstream', 'downstream'):
        for edge in report[direction]['edges']:
            exact = report['graph_observations'][edge['observation_ref']]
            assert exact['provenance']['ref'] == P.ref
    inspection = report['summary_details']['dataset_inspection']
    assert inspection['tool'] == 'describe_schema' and 'measure' not in inspection
    assert {'schema', 'table', 'db'} <= inspection.keys()
    current = len(json.dumps(report, ensure_ascii=False).encode())
    # Reconstruct the prior full-node serialization with the very same graph,
    # bounds and exact provenance: the gain comes from presentation, not pruning.
    previous = json.loads(json.dumps(report))
    for direction in ('upstream', 'downstream'):
        previous[direction]['nodes'] = [_node(service.graph_store.get_node(node['id']), summary=False)
                                        for node in report[direction]['nodes']]
    baseline = len(json.dumps(previous, ensure_ascii=False).encode())
    assert current < 65000
    assert current < baseline / 5


def test_summary_unknown_or_conflicting_schema_does_not_claim_zero_columns(adapter):
    unknown = call(adapter, 'etl_lineage', table='mart.dimension')['upstream']['nodes'][0]
    assert unknown['properties']['column_count'] is None
    assert unknown['properties']['column_count_status'] == 'unknown'
    original = snapshot(producer='other')
    nodes = tuple(replace(node, properties={'columns': [{'name': 'different', 'type': 'text'}]})
                  if node.id == TARGET else node for node in original.nodes)
    ingest(adapter.service, replace(original, nodes=nodes))
    summary = call(adapter, 'etl_lineage', table=TARGET)['upstream']['nodes'][0]
    assert summary['properties']['column_count'] is None
    assert summary['properties']['column_count_status'] == 'conflicting'
    assert 'properties.columns' in summary['conflicting_fields']


def test_search_summaries_omit_prose_while_explicit_inspection_retains_sql_and_provenance(adapter):
    original = snapshot(producer='with-description')
    nodes = tuple(replace(node, properties={**node.properties, 'description': 'Specific transformation documentation'})
                  if node.id == OPERATION else node for node in original.nodes)
    ingest(adapter.service, replace(original, nodes=nodes))
    report = call(adapter, 'etl_search', query='Specific transformation')
    summary = report['matches'][0]['object']
    assert 'description' not in summary['properties']
    assert summary['properties']['omitted_fields'] == ['description']
    inspected = call(adapter, 'etl_inspect_processor', processor_id=OPERATION)
    assert inspected['operation']['properties']['description'] == 'Specific transformation documentation'
    assert all(record['sql'] == SQL and record['provenance']['ref'] == P.ref for record in inspected['expressions'])


def test_graph_observation_factoring_preserves_independent_provenance_and_only_emits_used_records(adapter):
    original = snapshot(producer='independent')
    provenance = Provenance('fixture:second-observation', method='observed', confidence=0.8)
    nodes = tuple(replace(node, provenance=provenance) for node in original.nodes)
    edges = tuple(replace(edge, provenance=provenance) for edge in original.edges)
    ingest(adapter.service, replace(original, nodes=nodes, edges=edges))
    report = call(adapter, 'etl_lineage', table=TARGET)
    references = set()
    for direction in ('upstream', 'downstream'):
        for node in report[direction]['nodes']:
            references.update(item['observation_ref'] for item in node['observations'])
        references.update(edge['observation_ref'] for edge in report[direction]['edges'])
    assert references == set(report['graph_observations'])
    assert {record['provenance']['ref'] for record in report['graph_observations'].values()} == {
        P.ref, provenance.ref}
    assert {record['provenance'].get('confidence') for record in report['graph_observations'].values()} == {None, 0.8}
    status = call(adapter, 'etl_flow_status')
    used = {item['observation_ref'] for flow in status['flows'] for item in flow['flow']['observations']}
    assert set(status['graph_observations']) == used
