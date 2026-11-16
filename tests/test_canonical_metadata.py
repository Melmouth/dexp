"""Schema and LIKE tools share canonical observations, including views."""
from dataclasses import replace
import json

import pytest

from harness.compat.metadata import CanonicalMetadata
from harness.data import DataService, Source
from harness.graph import Edge, GraphSnapshot, Node, Provenance


DATE = '2026-01-01T00:00:00.000000+00:00'
P = Provenance('fixture:metadata', method='observed')


class Metadata:
    capabilities = frozenset({'discover'})

    def __init__(self, name):
        self.name = name

    def discover(self):
        pytest.fail('Metadata tools must not discover sources')


def ingest(service, nodes, *, producer='catalog', snapshot='one', observed_at=DATE):
    if producer not in {connector.name for connector in service.connector_registry}:
        service.connector_registry.bind(Metadata(producer))
    service.ingest(GraphSnapshot(producer, snapshot, observed_at, tuple(nodes), ()).to_dict())


def dataset(source='warehouse', namespace='silver', name='d_supplier', relation='view', columns=None):
    if columns is None:
        columns = [{'name': 'supplier_id', 'type': 'integer', 'nullable': False, 'primary_key': True,
                    'comment': '[FR] Identifiant fournisseur [EN] Supplier identifier'},
                   {'name': 'Supplier_Name', 'type': 'text'}, {'name': 'percent%value', 'type': 'numeric'},
                   {'name': 'under_score', 'type': 'text'}]
    return Node(f'data://{source}/{namespace}/{name}', 'dataset', name, namespace,
                {'relation_type': relation, 'columns': columns, 'comment': 'Référentiel fournisseur',
                 'connection': 'PRIVATE_DSN', 'adapter': 'PRIVATE_PROVIDER'}, P)


@pytest.fixture
def adapter(tmp_path):
    service = DataService(tmp_path / 'catalog')
    ingest(service, [dataset(), dataset(name='entity_identity', relation='table',
                                       columns=[{'name': 'id', 'type': 'integer'}]),
                     dataset(namespace='gold', name='materialized_supplier', relation='materialized_view')])
    return CanonicalMetadata(service)


def call(adapter, tool, **arguments):
    result = adapter.call(tool, arguments)
    assert result.ok, result.to_dict()
    assert result.data['format'] == 'canonical_metadata'
    assert result.data['provenance_scope'] and result.data['limitations']
    return result.data


def test_schema_lists_views_and_tables_with_comments_and_column_provenance(adapter):
    report = call(adapter, 'describe_schema', schema='silver')
    assert report['dataset_count'] == 2 and report['returned_columns'] == 5
    assert {table['relation_type'] for table in report['tables']} == {'view', 'table'}
    view = next(table for table in report['tables'] if table['relation_type'] == 'view')
    assert view['schema_status'] == 'current' and view['columns_observed_at'] == DATE
    assert view['observations'][0]['provenance']['method'] == 'observed'
    assert view['columns'][0]['comments']['comment'].startswith('[FR] Identifiant fournisseur')
    assert view['comments']['comment'] == 'Référentiel fournisseur'
    assert view['estimated_rows'] is None and view['estimated_rows_status'] == 'unavailable'
    assert 'PRIVATE_DSN' not in json.dumps(report) and 'PRIVATE_PROVIDER' not in json.dumps(report)
    assert not report['truncated']


def test_large_schema_is_a_complete_compact_overview_with_targeted_detail_lookup(tmp_path):
    service = DataService(tmp_path / 'catalog')
    nodes = [dataset(name=f'table_{index:02d}', columns=[
        {'name': f'detailed_column_{column}', 'type': 'text', 'comment': 'Wide schema comment ' * 10}
        for column in range(50)]) for index in range(30)]
    ingest(service, nodes)
    adapter = CanonicalMetadata(service)
    before = service.path.read_bytes()
    report = call(adapter, 'describe_schema', schema='silver')
    assert report['detail_mode'] == 'schema_overview'
    assert report['dataset_count'] == report['returned_datasets'] == 30
    assert report['returned_columns'] == 0 and not report['truncated']
    assert {row['resource'] for row in report['tables']} == {node.id for node in nodes}
    assert all(row['column_count'] == 50 and row['details_omitted'] == ['columns', 'observations']
               for row in report['tables'])
    assert len(json.dumps(report, ensure_ascii=False).encode()) < 20000
    lookup = report['detail_lookup']
    assert lookup['tool'] == 'describe_schema' and 'measure' not in lookup
    detail = call(adapter, 'describe_schema', schema='silver', db='warehouse', table=nodes[-1].name)
    assert len(detail['tables'][0]['columns']) == 50
    assert detail['detail_mode'] == 'table_detail'
    assert service.path.read_bytes() == before


def test_one_very_wide_table_also_uses_overview_without_claiming_columns_are_absent(tmp_path):
    service = DataService(tmp_path / 'catalog')
    ingest(service, [dataset(columns=[{'name': f'c_{i}', 'type': 'text'} for i in range(121)])])
    report = call(CanonicalMetadata(service), 'describe_schema', schema='silver')
    assert report['detail_mode'] == 'schema_overview' and not report['truncated']
    assert report['tables'][0]['column_count'] == 121


def test_targeted_metadata_pages_reach_every_column_without_discovery_or_measurement(tmp_path):
    service = DataService(tmp_path / 'catalog')
    columns = [{'name': f'c_{i:04}', 'type': 'text', 'comment': 'Meaning ' * 200} for i in range(430)]
    ingest(service, [dataset(columns=columns), dataset(name='other')])
    adapter = CanonicalMetadata(service)
    before = service.path.read_bytes()
    offset, collected, pages = 0, [], 0
    while offset is not None:
        report = call(adapter, 'describe_schema', schema='silver', db='warehouse',
                      table='d_supplier', column_offset=offset, column_limit=200)
        assert report['returned_datasets'] == 1 and report['column_count'] == len(columns)
        assert report['tables'][0]['table'] == 'd_supplier'
        page = report['tables'][0]['columns']
        assert page and report['returned_columns'] == len(page)
        assert [item['ordinal_position'] for item in page] == list(range(offset + 1, offset + len(page) + 1))
        assert len(json.dumps(report, ensure_ascii=False).encode()) < 30000
        collected.extend(item['name'] for item in page)
        following = report['next_column_offset']
        assert following is None or following > offset
        assert report['truncated'] == (following is not None)
        offset = following
        pages += 1
    assert pages > 3 and collected == [column['name'] for column in columns]
    assert report['knowledge_lookup'] == {'tool': 'doc_lookup', 'db': 'warehouse',
                                          'schema_name': 'silver', 'table_name': 'd_supplier'}
    assert service.path.read_bytes() == before


@pytest.mark.parametrize('arguments', [
    {'table': 'missing'}, {'table': "d_supplier' OR 1=1 --"},
    {'table': 'd_supplier', 'column_limit': 0}, {'table': 'd_supplier', 'column_limit': 201},
    {'table': 'd_supplier', 'column_offset': -1}, {'column_offset': 1}, {'column_limit': 2},
])
def test_targeted_metadata_refuses_invalid_scope_and_pagination(adapter, arguments):
    result = adapter.call('describe_schema', {'schema': 'silver', **arguments})
    assert not result.ok


def test_targeted_metadata_preserves_unknown_schema_instead_of_zero_columns(tmp_path):
    service = DataService(tmp_path / 'catalog')
    node = dataset()
    ingest(service, [replace(node, properties={'relation_type': 'table'})])
    report = call(CanonicalMetadata(service), 'describe_schema', schema='silver', table='d_supplier')
    assert report['column_count'] is None
    assert report['tables'][0]['schema_status'] == 'unknown'
    assert report['tables'][0]['columns'] == []


def test_targeted_metadata_keeps_declared_join_columns_and_provenance_without_validation(tmp_path):
    service = DataService(tmp_path / 'catalog', connectors=[Metadata('catalog')])
    left, right = dataset(), dataset(name='company')
    relation = Edge('urn:fk:supplier-company', left.id, right.id, 'join',
                    {'type': 'foreign_key', 'validated': False,
                     'column_pairs': [{'source': 'company_id', 'target': 'company_id'}],
                     'connection': 'PRIVATE_CONNECTION'}, P)
    service.ingest(GraphSnapshot('catalog', 'fk', DATE, (left, right), (relation,)).to_dict())
    report = call(CanonicalMetadata(service), 'describe_schema', schema='silver', table='d_supplier')
    assert len(report['observed_joins']) == 1 and not report['joins_truncated']
    join = report['observed_joins'][0]
    assert join['properties']['validated'] is False
    assert join['properties']['column_pairs'] == [{'source': 'company_id', 'target': 'company_id'}]
    assert join['provenance']['ref'] == P.ref
    assert 'PRIVATE_CONNECTION' not in json.dumps(report)
    assert 'no new cardinality' in report['join_scope']


def test_targeted_metadata_bounds_adversarial_conflict_names_and_provenance(tmp_path):
    service = DataService(tmp_path / 'catalog')
    key = 'field_' + 'x' * 600000
    original = dataset()
    ingest(service, [replace(original, properties={**original.properties, key: 'first'})])
    ingest(service, [replace(original, properties={**original.properties, key: 'second'})], producer='other')
    report = call(CanonicalMetadata(service), 'describe_schema', schema='silver', table='d_supplier')
    record = report['tables'][0]
    assert record['conflicting_fields_truncated']
    assert len(json.dumps(report, ensure_ascii=False).encode()) <= report['bounds']['maximum_bytes']
    assert all(len(field) <= 256 for field in record['conflicting_fields'])
    # Exact references are retained for the observations returned; omitted
    # observations are explicit, never represented by fabricated shortened refs.
    service = DataService(tmp_path / 'many_observations')
    for i in range(20):
        ingest(service, [replace(original, provenance=Provenance('p' * 4000 + str(i), 'observed'))],
               producer=f'observer{i}')
    report = call(CanonicalMetadata(service), 'describe_schema', schema='silver', table='d_supplier')
    assert report['tables'][0]['observations_truncated']
    assert all(item['provenance']['ref'].startswith('p' * 4000) for item in report['tables'][0]['observations'])
    assert report['returned_columns'] == 4
    assert len(json.dumps(report, ensure_ascii=False).encode()) <= report['bounds']['maximum_bytes']


def test_materialized_views_and_recorded_estimates_remain_metadata(adapter):
    table = dataset(namespace='gold', relation='materialized_view')
    ingest(adapter.service, [replace(table, properties={**table.properties, 'estimated_rows': 42})],
           producer='second')
    report = call(adapter, 'describe_schema', schema='gold')
    recorded = next(table for table in report['tables'] if table['table'] == 'd_supplier')
    assert recorded['estimated_rows'] == 42 and recorded['estimated_rows_status'] == 'recorded'


@pytest.mark.parametrize(('pattern', 'names'), [
    ('%supplier%', {'supplier_id'}), ('%Supplier%', {'Supplier_Name'}),
    ('supplier_id', {'supplier_id'}), ('supplier%', {'supplier_id'}),
    ('%supplier', set()), ('%_id', {'supplier_id'}),
    (r'%\%%', {'percent%value'}), (r'under\_score', {'under_score'}),
    ('under_score', {'under_score'}), ('%', {'supplier_id', 'Supplier_Name', 'percent%value', 'under_score', 'id'}),
    ("%' OR 1=1 --", set()), ('', set()),
])
def test_find_columns_preserves_case_sensitive_sql_like_without_source_sql(adapter, pattern, names):
    report = call(adapter, 'find_columns', pattern=pattern)
    assert {column['column_name'] for column in report['matches']} == names
    assert report['matching'] == {'operator': 'LIKE', 'case_sensitive': True, 'escape': '\\'}
    assert not report['truncated']


def test_aliases_of_one_database_span_schemas_without_exposing_configuration(tmp_path):
    sources = [Source('silver_alias', 'postgres', 'PRIVATE_DSN_ENV', 'silver'),
               Source('gold_alias', 'postgres', 'PRIVATE_DSN_ENV', 'gold')]
    service = DataService(tmp_path / 'catalog', sources)
    ingest(service, [dataset(source='silver_alias'), dataset(source='gold_alias', namespace='gold')])
    adapter = CanonicalMetadata(service)
    report = call(adapter, 'find_columns', pattern='%supplier%', db='silver_alias')
    assert {column['table_schema'] for column in report['matches']} == {'silver', 'gold'}
    assert 'database_aliases' not in report
    assert report['scope']['database_resolution'] == 'unambiguous'
    assert {match['dataset']['db'] for match in report['matches']} == {'gold_alias', 'silver_alias'}
    assert 'PRIVATE_DSN_ENV' not in json.dumps(report)
    assert call(adapter, 'describe_schema', schema='gold')['returned_datasets'] == 1


def test_database_ambiguity_is_explicit_but_schema_can_disambiguate(tmp_path):
    service = DataService(tmp_path / 'catalog')
    ingest(service, [dataset(source='left'), dataset(source='right'),
                     dataset(source='left', namespace='only_left')])
    adapter = CanonicalMetadata(service)
    for tool, arguments in [('find_columns', {'pattern': '%'}), ('describe_schema', {'schema': 'silver'})]:
        result = adapter.call(tool, arguments)
        assert not result.ok and result.error.code == 'ambiguous_database'
        assert result.error.details['candidates'] == [{'aliases': ['left']}, {'aliases': ['right']}]
    assert {table['db'] for table in call(adapter, 'describe_schema', schema='silver', db='right')['tables']} == {'right'}
    assert {table['db'] for table in call(adapter, 'describe_schema', schema='only_left')['tables']} == {'left'}
    unknown = adapter.call('describe_schema', {'schema': 'silver', 'db': 'missing'})
    assert unknown.error.code == 'database_not_found'


def test_unknown_schema_uninitialized_and_observed_empty_are_different(adapter, tmp_path):
    missing = adapter.call('describe_schema', {'schema': 'missing'})
    assert missing.error.code == 'schema_not_found'
    assert missing.error.details['available_schemas'] == ['gold', 'silver']
    service = DataService(tmp_path / 'empty')
    fresh = CanonicalMetadata(service)
    assert fresh.call('describe_schema', {'schema': 'silver'}).error.code == 'catalog_uninitialized'
    ingest(service, [])
    assert fresh.call('find_columns', {'pattern': '%'}).error.code == 'catalog_empty'


def test_schema_conflicts_and_unknown_columns_do_not_masquerade_as_empty_schemas(adapter):
    ingest(adapter.service, [dataset(columns=[{'name': 'different', 'type': 'text'}]),
                            Node('data://warehouse/silver/unknown', 'dataset', 'unknown', 'silver', {}, P)],
           producer='competing')
    report = call(adapter, 'describe_schema', schema='silver')
    conflicting = next(table for table in report['tables'] if table['table'] == 'd_supplier')
    unknown = next(table for table in report['tables'] if table['table'] == 'unknown')
    assert conflicting['column_count'] is None and conflicting['schema_status'] == 'conflicting'
    assert conflicting['columns'] == [] and 'properties.columns' in conflicting['conflicting_fields']
    assert unknown['column_count'] is None and unknown['schema_status'] == 'unknown'
    matches = call(adapter, 'find_columns', pattern='%supplier%')
    assert {item['schema_status'] for item in matches['unavailable_schemas']} == {'unknown', 'conflicting'}
    assert {item['table_schema'] for item in matches['matches']} == {'gold'}


def test_missing_datasets_are_excluded(adapter):
    ingest(adapter.service, [dataset(name='remaining', relation='table')], snapshot='two',
           observed_at='2026-01-02T00:00:00Z')
    assert call(adapter, 'describe_schema', schema='silver')['dataset_count'] == 1
    report = call(adapter, 'find_columns', pattern='%')
    assert {match['table_name'] for match in report['matches']} == {'remaining'}


def test_read_only_and_bounds_are_explicit(adapter, monkeypatch):
    import harness.compat.metadata as module
    monkeypatch.setattr(module, 'MAX_DATASETS', 1)
    monkeypatch.setattr(module, 'MAX_COLUMNS', 2)
    monkeypatch.setattr(module, 'MAX_MATCHES', 1)
    monkeypatch.setattr(adapter.service, 'refresh', lambda *args: pytest.fail('no source discovery'))
    before = adapter.service.path.read_bytes()
    report = call(adapter, 'describe_schema', schema='silver')
    assert report['dataset_count'] == 2 and report['returned_datasets'] == 1
    assert report['returned_columns'] == 2 and report['truncated']
    found = call(adapter, 'find_columns', pattern='%')
    assert found['returned_columns'] == 1 and found['truncated']
    assert adapter.service.path.read_bytes() == before


@pytest.mark.parametrize(('name', 'args'), [
    ('describe_schema', {}), ('describe_schema', {'schema': ''}),
    ('describe_schema', {'schema': 'silver', 'db': 1}),
    ('describe_schema', {'schema': 'silver', 'invented': True}),
    ('find_columns', {'pattern': '\\'}), ('find_columns', {'pattern': 'x' * 1025}),
])
def test_original_contract_validation_and_bounded_patterns(adapter, name, args):
    assert adapter.call(name, args).error.code == 'invalid_arguments'


def test_only_two_names_are_handled_and_legacy_prefix_is_supported(adapter):
    assert adapter.handles('describe_schema') and adapter.handles('legacy.find_columns')
    assert not adapter.handles('execute_sql') and not adapter.handles(None)
    assert adapter.call('execute_sql', {}).error.code == 'unknown_tool'
    assert adapter.call('legacy.describe_schema', {'schema': 'silver'}).ok


def test_retained_historical_columns_keep_their_old_observation_date(adapter):
    with adapter.service._connect() as db:
        row = db.execute("SELECT * FROM resources WHERE name='d_supplier'").fetchone()
        metadata = json.loads(row['metadata_json'])
        metadata['historical_schema'] = {'columns': json.loads(row['columns_json']), 'observed_at': DATE,
                                         'provenance': 'fixture:historical'}
        metadata['properties'].pop('columns')
        for item in metadata['observations']:
            item['node']['properties'].pop('columns')
            item['observed_at'] = '2026-02-01T00:00:00Z'
        db.execute('UPDATE resources SET metadata_json=?,observed_at=? WHERE id=?',
                   (json.dumps(metadata), '2026-02-01T00:00:00Z', row['id']))
    report = call(adapter, 'describe_schema', schema='silver')
    table = next(table for table in report['tables'] if table['table'] == 'd_supplier')
    assert table['schema_status'] == 'historical' and table['columns_observed_at'] == DATE
    assert table['historical_schema_provenance'] == 'fixture:historical'
    assert table['observed_at'] == '2026-02-01T00:00:00Z'
    found = call(adapter, 'find_columns', pattern='supplier_id')
    historical = next(match for match in found['matches'] if match['table_schema'] == 'silver')
    assert historical['dataset']['schema_status'] == 'historical'


def test_configured_unobserved_alias_can_resolve_observed_sibling_schema(tmp_path):
    sources = [Source('silver_alias', 'postgres', 'SHARED_DSN', 'silver'),
               Source('gold_alias', 'postgres', 'SHARED_DSN', 'gold'),
               Source('unobserved', 'postgres', 'DISTINCT_DSN', 'silver')]
    service = DataService(tmp_path / 'catalog', sources)
    ingest(service, [dataset(source='gold_alias', namespace='gold')])
    adapter = CanonicalMetadata(service)
    assert call(adapter, 'find_columns', pattern='supplier_id', db='silver_alias')['returned_columns'] == 1
    assert adapter.call('find_columns', {'pattern': '%', 'db': 'unobserved'}).error.code == 'database_uninitialized'


def test_find_columns_reports_scan_limits_without_inventing_total_match_count(adapter, monkeypatch):
    import harness.compat.metadata as module
    monkeypatch.setattr(module, 'MAX_COLUMN_SCAN', 1)
    report = call(adapter, 'find_columns', pattern='%absent%')
    assert report['truncated'] and report['inspected_columns'] == 1 and report['returned_columns'] == 0
    assert 'total' in report['count_scope']
    monkeypatch.setattr(module, 'MAX_COLUMN_SCAN', 50000)
    monkeypatch.setattr(module, 'MAX_SCAN', 1)
    report = call(adapter, 'find_columns', pattern='%absent%')
    assert report['truncated']


def test_large_metadata_details_have_an_explicit_output_bound(adapter, monkeypatch):
    import harness.compat.metadata as module
    monkeypatch.setattr(module, 'MAX_OUTPUT_BYTES', 2400)
    report = call(adapter, 'describe_schema', schema='silver')
    assert report['truncated']
    assert len(json.dumps(report['tables'], ensure_ascii=False).encode()) < 2450
    found = call(adapter, 'find_columns', pattern='%')
    assert found['truncated']
    assert len(json.dumps(found['matches'], ensure_ascii=False).encode()) < 2450


def test_original_system_namespaces_are_excluded_from_like_search(tmp_path):
    service = DataService(tmp_path / 'catalog')
    ingest(service, [dataset(namespace='pg_catalog'), dataset(namespace='information_schema'), dataset()])
    report = call(CanonicalMetadata(service), 'find_columns', pattern='supplier_id')
    assert {match['table_schema'] for match in report['matches']} == {'silver'}


def test_unsupported_schema_structure_is_reported_as_metadata_quality(adapter):
    # Historical catalog rows predate the graph's stricter interchange contract.
    with adapter.service._connect() as db:
        db.execute('INSERT INTO resources(id,source,namespace,name,columns_json,observed_at) VALUES(?,?,?,?,?,?)',
                   ('data://warehouse/silver/invalid', 'warehouse', 'silver', 'invalid',
                    json.dumps({'unsupported': 'shape'}), DATE))
    report = call(adapter, 'describe_schema', schema='silver')
    table = next(table for table in report['tables'] if table['table'] == 'invalid')
    assert table['schema_status'] == 'unsupported' and table['column_count'] is None
    report = call(adapter, 'find_columns', pattern='%')
    assert report['unavailable_schemas'][0]['schema_status'] == 'unsupported'
