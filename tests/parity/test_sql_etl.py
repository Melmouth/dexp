"""Reference algorithms versus canonical services on deterministic offline inputs.

The oracle remains immutable. Current measurements execute SQLite; PostgreSQL
and source authentication are not claimed by this suite. Differences in SQL
spelling or prose cannot substitute for equivalent facts and failure semantics.
"""
from __future__ import annotations

from dataclasses import asdict
from copy import deepcopy
import json
import sqlite3
from types import SimpleNamespace

import pytest

from harness.analysis import quality
from harness.analysis.settings import QualityRegistry
from harness.compat import LegacyBridge
from harness.compat.canonical import CanonicalCompatibility
from harness.compat.measurements import CanonicalMeasurements
from harness.compat.queries import CanonicalQueries
from harness.connectors import default_registry
from harness.data import DataService, Source
from harness.sql_policy import validate_readonly_sql

from .helpers import load_module

SQL_CASES = {
    'profile_table': {'schema': 'dwh_core', 'table': 'orders'},
    'profile_column': {'schema': 'dwh_core', 'table': 'orders', 'column': 'amount'},
    'value_distribution': {'schema': 'dwh_core', 'table': 'orders', 'column': 'amount', 'limit': 3},
    'check_freshness': {'schema': 'dwh_core', 'table': 'orders'},
    'check_duplicates': {'schema': 'dwh_core', 'table': 'orders', 'columns': 'id,amount'},
    'check_nulls': {'schema': 'dwh_core', 'table': 'orders', 'columns': 'amount'},
    'check_scd2_consistency': {'schema': 'dwh_core', 'table': 'orders', 'code_column': 'id'},
    'check_cardinality': {'source_schema': 'dwh_core', 'source_table': 'orders', 'source_column': 'id', 'target_schema': 'dwh_core', 'target_table': 'customers', 'target_column': 'id'},
    'check_orphans': {'child_schema': 'dwh_core', 'child_table': 'orders', 'child_column': 'customer_id', 'parent_schema': 'dwh_core', 'parent_table': 'customers', 'parent_column': 'id'},
    'find_join_columns': {'schema1': 'dwh_core', 'table1': 'orders', 'schema2': 'dwh_core', 'table2': 'customers'},
    'execute_sql': {'sql': 'SELECT id, amount FROM dwh_core.orders'},
    'describe_schema': {'schema': 'dwh_core'},
    'find_columns': {'pattern': '%amount%'},
    'smart_sample': {'schema': 'dwh_core', 'table': 'orders', 'n': 3, 'seed': 'parity-fixture'},
    'execute_sql_batch': {'queries': [{'sql': 'SELECT 1', 'label': 'first'}, {'sql': 'SELECT 2', 'label': 'second', 'db': 'raw'}]},
    'audit_table': {'schema': 'dwh_core', 'table': 'orders', 'columns': 'amount', 'code_column': 'id'},
    'validate_join': {'source_schema': 'dwh_core', 'source_table': 'orders', 'source_column': 'customer_id', 'target_schema': 'dwh_core', 'target_table': 'customers', 'target_column': 'id'},
    'infra_check': {},
    'quality_score': {'schema': 'dwh_core', 'table': 'orders'},
    'quality_overview': {},
    'quality_set_threshold': {'scope': 'completeness', 'schema_name': 'dwh_core', 'table_name': 'orders', 'column_name': 'amount', 'value': 95},
    'quality_set_spof': {'db': 'dwh', 'schema_name': 'dwh_core', 'table_name': 'orders', 'impact': 'reporting', 'dependents': 4},
}


def fixture_flow():
    def processor(pid, name, kind, properties):
        return {'component': {'id': pid, 'name': name, 'type': 'org.example.' + kind,
                              'state': 'RUNNING', 'parentGroupId': 'fixture-group',
                              'config': {'properties': properties}}}
    return {'processGroupFlow': {'breadcrumb': {'breadcrumb': {'name': 'Fixture'}}, 'flow': {
        'processors': [
            processor('read', 'Read Orders', 'ExecuteSQL', {'SQL select query': 'SELECT id, amount FROM raw_source.orders'}),
            processor('write', 'Write Orders', 'PutDatabaseRecord', {'Table Name': 'orders', 'Schema Name': 'dwh_core', 'Statement Type': 'INSERT'}),
            processor('mart', 'Build Reporting', 'PutSQL', {'SQL Statement': 'INSERT INTO dmt_reporting.orders SELECT id, amount * 2 FROM dwh_core.orders'}),
        ],
        'connections': [{'component': {'source': {'id': 'read', 'name': 'Read Orders', 'type': 'PROCESSOR'},
                                       'destination': {'id': 'write', 'name': 'Write Orders', 'type': 'PROCESSOR'},
                                       'selectedRelationships': ['success']}}],
        'processGroups': [],
    }}}


class FixtureConnection:
    _base_url = 'https://offline.invalid'

    def __init__(self, failing=False):
        self.failing = failing

    def _check(self):
        if self.failing:
            raise RuntimeError('fixture unavailable')

    def is_available(self):
        return True

    def get_flow(self, identifier):
        self._check()
        return fixture_flow()

    def get_root_flow(self):
        self._check()
        return {'processGroupFlow': {'flow': {'processGroups': [{'component': {'name': 'Fixture'}, 'runningCount': 3, 'stoppedCount': 1, 'disabledCount': 8}]}}}

    def search(self, query):
        self._check()
        return {'searchResultsDTO': {'processorResults': [{'name': 'Read Orders', 'id': 'read', 'parentGroup': {'name': 'Fixture'}}]}}

    def get_processor(self, identifier):
        self._check()
        return next(p for p in fixture_flow()['processGroupFlow']['flow']['processors'] if p['component']['id'] == identifier)


def etl_module(variant='reference', failing=False):
    assert variant == 'reference'
    module = load_module('etl_nifi', variant)
    cache = load_module('session_cache', variant).SessionCache()
    # Auth methods contain unrecoverable lines in the source. Build the real ETL
    # facade with an in-memory transport, without invoking NiFiConnection.
    etl = module.ETLModule.__new__(module.ETLModule)
    etl._conn, etl._cache = FixtureConnection(failing), cache
    etl._sql_index, etl._conn_index = module.SQLIndex(), module.ConnectionIndex()
    etl._builder = module.LineageBuilder(etl._conn, cache, etl._sql_index, etl._conn_index)
    etl._builder._parse_flow(fixture_flow(), 'Fixture')
    etl._builder._resolve_implicit_sources()
    etl._builder._resolve_template_targets()
    etl._builder._loaded = True
    return etl


@pytest.fixture
def sql_environment(tmp_path):
    database = tmp_path / 'business.sqlite'
    with sqlite3.connect(database) as db:
        db.executescript('''
            CREATE TABLE orders(id INTEGER, amount REAL, customer_id INTEGER,
                _modified_date TEXT, _record_start_date TEXT, _record_end_date TEXT);
            CREATE TABLE customers(id INTEGER);
            INSERT INTO customers VALUES(1),(1),(2);
            CREATE TABLE undated(id INTEGER, amount REAL, recorded_at TEXT);
            INSERT INTO undated VALUES(1,12,'2026-01-01'),(1,NULL,'2026-01-01');
            CREATE TABLE no_checks(label TEXT);
            INSERT INTO no_checks VALUES('value');
        ''')
        db.executemany('INSERT INTO orders VALUES(?,?,?,?,?,?)', [
            (1,10,1,'2020-01-01T00:00:00Z','2020-01-01',None),
            (1,10,1,'2020-01-01T00:00:00Z','2020-01-01',None),
            (3,None,3,'2020-01-01T00:00:00Z','2020-01-01',None),
        ])
    service = DataService(tmp_path / 'catalog', [Source('dwh', 'sqlite', str(database)),
                                                Source('raw', 'sqlite', str(database))])
    service.refresh('dwh'); service.refresh('raw')
    bridge = LegacyBridge(tmp_path, state_path=tmp_path / 'state', data_service=service)
    return SimpleNamespace(service=service, bridge=bridge, database=database, root=tmp_path)


def arguments_for(name):
    args = deepcopy(SQL_CASES[name])
    for key, value in args.items():
        if value == 'dwh_core':
            args[key] = 'main'
        elif key == 'sql':
            args[key] = value.replace('dwh_core.', 'main.')
    return args


@pytest.mark.parametrize('name', SQL_CASES)
def test_all_named_sql_contracts_reach_canonical_services(sql_environment, name):
    """Every previously composed name stays callable, with source limits explicit."""
    result = sql_environment.bridge.call(name, arguments_for(name),
        grants=('read', 'legacy', 'legacy.write'), idempotency_key='parity-'+name)
    if name in ('infra_check', 'quality_overview'):
        assert not result.ok
        assert result.error.code in ('unsupported_connector_capability', 'quality_monitoring_unavailable')
        return
    assert result.ok, result.to_dict()
    assert isinstance(result.data, dict) and result.data.get('format') != 'legacy_text'
    assert result.evidence_ids
    if 'blocks' in result.data:
        assert all(isinstance(block.get('rows'), list) for block in result.data['blocks'])


def test_actual_anomalies_and_missing_dimensions_survive(sql_environment):
    bridge = sql_environment.bridge
    audits = bridge.call('audit_table', arguments_for('audit_table'))
    assert audits.ok, audits.to_dict()
    measured = audits.data['measurements']
    assert measured['completeness']['fill_pct']['amount'] == pytest.approx(200 / 3)
    assert measured['duplicates']['implicated_rows'] == 2
    assert measured['consistency']['active_duplicate_groups'] == 1
    assert measured['freshness']['delay_hours'] > 48
    dimensions = {item['name']: item for item in measured['quality']['dimensions']}
    assert dimensions['consistency']['verdict'] == 'CRITIQUE'
    assert dimensions['volume']['measured'] is dimensions['referential']['measured'] is False
    orphan = bridge.call('check_orphans', arguments_for('check_orphans'))
    assert orphan.ok and orphan.data['measurements']['orphans']['orphans'] == 1


def test_zero_orphans_cannot_certify_aggregate_safety_with_duplicate_targets(sql_environment):
    with sqlite3.connect(sql_environment.database) as db:
        db.execute('UPDATE orders SET customer_id=1')
    cardinality = sql_environment.bridge.call('check_cardinality', {
        **arguments_for('check_cardinality'), 'source_column': 'customer_id'})
    orphan = sql_environment.bridge.call('check_orphans', arguments_for('check_orphans'))
    assert cardinality.ok and orphan.ok
    assert cardinality.data['measurements']['cardinality']['target_duplicates'] == 1
    assert orphan.data['measurements']['orphans']['orphans'] == 0
    assert any('aggregate safety' in text for text in cardinality.data['limitations'])
    relation = sql_environment.bridge.call('validate_join', arguments_for('validate_join'))
    assert relation.ok, relation.to_dict()
    report = relation.data
    assert report['coverage']['status'] == 'complete'
    assert report['measurements']['source_matches']['multi_match_rows'] == 3
    assert report['aggregation_safety']['source_rows_multiplied'] is True
    assert report['business_approval'] is False


@pytest.mark.parametrize('name', ['check_freshness', 'check_duplicates', 'check_cardinality',
                                  'validate_join', 'value_distribution', 'audit_table'])
def test_disappeared_source_never_becomes_zero_or_success(sql_environment, name):
    with sqlite3.connect(sql_environment.database) as db:
        db.execute('DROP TABLE orders')
    result = sql_environment.bridge.call(name, arguments_for(name))
    assert not result.ok and result.error
    if result.data and result.data.get('measurements'):
        assert not result.data['measurements'].get('quality', {}).get('global_score')


def test_partial_audit_retains_other_checks_without_guessing_unrelated_date(sql_environment):
    result = sql_environment.bridge.call('audit_table',
        {'db': 'dwh', 'schema': 'main', 'table': 'undated', 'columns': 'amount'})
    assert result.ok, result.to_dict()
    assert result.data['claim_availability']['claims']['freshness'] is False
    assert 'freshness' not in result.data['measurements']
    assert result.data['measurements']['completeness']['fill_pct'] == {'amount': 50.0}
    assert result.data['measurements']['duplicates']['total_rows'] == 2
    assert not any('recorded_at' in json.dumps(block) for block in result.data['blocks'])


def test_audit_without_applicable_measurement_is_explicitly_unmeasured(sql_environment):
    result = sql_environment.bridge.call('audit_table',
        {'db': 'dwh', 'schema': 'main', 'table': 'no_checks'})
    assert result.ok, result.to_dict()
    assert result.data['blocks'] == []
    assert result.data['claim_availability']['claims']['observation'] is False
    assert result.data['measurements']['quality']['global_score'] is None


@pytest.mark.parametrize('has_date', [False, True])
def test_scheduled_sql_failure_is_a_failure_in_both_execution_ledgers(sql_environment, monkeypatch, has_date):
    from harness.analysis.errors import AnalysisError
    from harness.connectors.sqlite_analysis import SqliteAnalysis
    original = SqliteAnalysis.query
    scheduled = []
    def fail(self, label, sql, limit=1000):
        scheduled.append(label)
        if label == 'Nullité':
            raise AnalysisError('query_failed', 'Fixture source unavailable')
        return original(self, label, sql, limit)
    monkeypatch.setattr(SqliteAnalysis, 'query', fail)
    result = sql_environment.bridge.call('audit_table', {'db':'dwh', 'schema':'main',
        'table':'orders' if has_date else 'undated', 'columns':'amount'})
    assert not result.ok and result.error.code == 'query_failed'
    assert ('Fraîcheur' in scheduled) is has_date
    if has_date:
        assert result.data['measurements']['freshness']['global_maximum_verified'] is True
    with sqlite3.connect(sql_environment.bridge.state_path / 'evidence.sqlite3') as db:
        assert db.execute("SELECT status FROM tool_call WHERE tool='audit_table'").fetchone()[0] == 'error'


@pytest.mark.parametrize('statement', ['SELECT 1;', 'SELECT 1; SELECT 2',
                                      "SELECT set_config('default_transaction_read_only','off',false)"])
def test_sql_gate_repairs_are_explicit_against_immutable_reference(statement):
    old = load_module('sql_generators', 'reference')
    assert old._validate_readonly_sql(statement, 'dwh') == statement
    if statement == 'SELECT 1;':
        assert validate_readonly_sql(statement, dialect='postgres') == 'SELECT 1'
    else:
        with pytest.raises(ValueError):
            validate_readonly_sql(statement, dialect='postgres')


@pytest.mark.parametrize('missing', [False, True])
def test_quality_scores_coverage_and_thresholds_match_immutable_oracle(tmp_path, missing):
    reports = []
    for variant in ('reference', 'current'):
        module = load_module('quality_engine', 'reference') if variant == 'reference' else quality
        registry_class = load_module('quality_registry', 'reference').QualityRegistry if variant == 'reference' else QualityRegistry
        path = tmp_path / (variant + '.sqlite')
        registry = registry_class(str(path))
        with sqlite3.connect(path) as db:
            for table in ('freshness_sla','freshness_schema_default','freshness_override','completeness_threshold','spof'):
                db.execute('DELETE FROM ' + table)
        registry.set_freshness_sla('Daily', 24, 48)
        registry.set_freshness_schema_default('dwh', 'dwh_core', 'Daily')
        registry.set_completeness_threshold('dwh', 'dwh_core', 'orders', 'amount', 95)
        reopened = registry_class(str(path))
        assert reopened.get_completeness_thresholds('dwh', 'dwh_core', 'orders')[0]['min_fill_pct'] == 95
        inputs = {} if missing else {
            'freshness': module.FreshnessInput(36, 'Daily'),
            'completeness': module.CompletenessInput({'amount':80, 'id':100}),
            'consistency': module.ConsistencyInput(total_rows=10, active_duplicates=1, is_scd2=True,
                                                   duplicates_checked=True, dates_checked=True),
            'referential': module.ReferentialInput(2,1,20),
            'volume': module.VolumeInput(10,30),
        }
        engine = module.QualityEngine(reopened)
        report = engine.score_table('dwh', 'dwh_core', 'orders', **inputs)
        if missing:
            assert report.global_score is None and report.coverage == 0
        reports.append((asdict(report), engine.format_report(report)))
    assert reports[0] == reports[1]


def test_batch_retains_order_and_typed_partial_failure(sql_environment):
    result = CanonicalQueries(sql_environment.service).call('execute_sql_batch', {'queries':[
        {'sql':'SELECT 1 AS value','label':'first'},
        {'sql':'SELECT unknown FROM main.orders','label':'second'},
        {'sql':'SELECT 2 AS value','label':'third'},
    ]})
    assert not result.ok and result.data['status'] == 'partial'
    assert [block['label'] for block in result.data['blocks']] == ['first','second','third']
    assert [block['status'] for block in result.data['blocks']] == ['completed','failed','completed']
    assert result.data['blocks'][1]['total'] is None
    assert result.data['blocks'][2]['rows'] == [[2]]
    assert result.data['meta']['claim_availability']['claims']['observation'] is False


def test_protected_source_gate_is_checked_again_after_a_successful_profile(sql_environment):
    from harness.access import SourceAccessPolicy
    service = sql_environment.service
    policy = SourceAccessPolicy({'dwh': 'raw'})
    service.access_policy = policy
    adapter = CanonicalMeasurements(service)
    args = {'db':'dwh','schema':'main','table':'orders'}
    assert not adapter.call('profile_table', args).ok
    policy.activate('HERE BE DRAGONS')
    assert adapter.call('profile_table', args).ok
    policy.deactivate()
    assert not adapter.call('profile_table', args).ok


def canonical_etl(tmp_path, payload=None):
    payload = deepcopy(payload) if payload is not None else fixture_flow()
    payload['processGroupFlow']['id'] = 'fixture-group'
    payload['processGroupFlow']['name'] = 'Fixture'
    payload['processGroupFlow']['flow']['connections'][0]['component']['id'] = 'read-to-write'
    path = tmp_path / 'flow.json'
    path.write_text(json.dumps(payload))
    connector = default_registry().create('integration', {
        'driver':'nifi', 'location':str(path), 'include_sql':True,
        'mappings':[{'database':'warehouse','schema':schema,'source':'warehouse'}
                    for schema in ('raw_source','dwh_core','dmt_reporting')],
    }, tmp_path)
    service = DataService(tmp_path / 'catalog', connectors=[connector])
    service.refresh('integration')
    return service, CanonicalCompatibility(service), path


def dataset_labels(graph):
    return {'.'.join(filter(None, (node['namespace'],node['name'])))
            for node in graph['nodes'] if node['kind'] == 'dataset'}


ETL_CASES = {
    'etl_lineage': {'table':'dwh_core.orders'},
    'etl_impact': {'table':'dwh_core.orders'},
    'etl_search': {'query':'Orders'},
    'etl_inspect_flow': {'process_group':'fixture-group'},
    'etl_flow_status': {},
    'etl_get_sql': {'table':'dmt_reporting.orders'},
    'etl_inspect_processor': {'processor_id':'read'},
    'etl_search_sql': {'pattern':'amount'},
    'etl_trace_column': {'table':'dwh_core.orders','column':'amount'},
    'etl_trace_data': {'table':'dmt_reporting.orders','column':'amount'},
    'etl_snapshot_info': {},
}


@pytest.mark.parametrize('name', ETL_CASES)
def test_every_etl_read_contract_works_from_canonical_signal(tmp_path, name):
    _, adapter, _ = canonical_etl(tmp_path)
    result = adapter.call(name, ETL_CASES[name])
    assert result.ok, result.to_dict()
    assert isinstance(result.data, dict) and result.data.get('format') != 'legacy_text'


def test_source_transformations_and_multihop_lineage_preserve_original_facts(tmp_path):
    old = etl_module()
    _, adapter, _ = canonical_etl(tmp_path)
    current = adapter.call('etl_lineage', {'table':'dwh_core.orders'})
    assert current.ok, current.to_dict()
    assert old._builder._graph['dwh_core.orders'].sources == {'raw_source.orders'}
    assert old._builder._graph['dmt_reporting.orders'].sources == {'dwh_core.orders'}
    assert dataset_labels(current.data['upstream']) == {'raw_source.orders','dwh_core.orders'}
    assert dataset_labels(current.data['downstream']) == {'dwh_core.orders','dmt_reporting.orders'}
    expressions = adapter.call('etl_get_sql', {'table':'dmt_reporting.orders'}).data['expressions']
    expected = fixture_flow()['processGroupFlow']['flow']['processors'][2]['component']['config']['properties']['SQL Statement']
    assert expected in {item['sql'] for item in expressions}
    assert current.data['mermaid'].startswith('flowchart LR')
    assert current.data['truncated'] is False


def test_unknown_etl_resource_is_never_fabricated(tmp_path):
    service, adapter, _ = canonical_etl(tmp_path)
    before = service.graph_store.nodes()
    result = adapter.call('etl_lineage', {'table':'missing.table'})
    assert not result.ok
    assert service.graph_store.nodes() == before
    assert 'non trouvée' in etl_module().lineage('missing.table')


@pytest.mark.parametrize('sql', [
    'INSERT INTO dwh_core.orders SELECT id, amount FROM raw_source.orders',
    'CREATE TABLE dmt_reporting.summary AS SELECT id FROM dwh_core.orders',
    'UPDATE dwh_core.orders SET amount = src.amount FROM raw_source.orders src',
    'INSERT INTO ${schema}.${table} SELECT id FROM raw_source.orders',
])
def test_sql_signal_preserves_supported_sources_targets_and_dynamic_uncertainty(tmp_path, sql):
    payload=fixture_flow()
    payload['processGroupFlow']['flow']['processors'][2]['component']['config']['properties']['SQL Statement']=sql
    service,_,_=canonical_etl(tmp_path,payload)
    labels={'.'.join(filter(None,(node['namespace'],node['name'])))
            for node in service.graph_store.nodes() if node['kind']=='dataset'}
    old_sources,old_targets,dynamic=load_module('etl_nifi','reference')._extract_tables_from_sql(sql)
    assert set(old_targets)<=labels
    if not dynamic:
        assert set(old_sources)<=labels
    else:
        assert not any('${' in label for label in labels)
        operation=next(node for node in service.graph_store.nodes() if node['name']=='Build Reporting')
        from harness.graph.signals import SIGNAL_KEY
        assert 'dynamic_sql_expression_unresolved' in operation['properties'][SIGNAL_KEY]['coverage']['unsupported']


def test_empty_optional_connection_name_in_persisted_snapshot_remains_readable(tmp_path):
    from datetime import datetime,timedelta
    service,adapter,_=canonical_etl(tmp_path)
    snapshot=service.connector_registry.get('integration').discover().to_dict()
    snapshot['snapshot_id']='historical-empty-connection-label'
    snapshot['observed_at']=(datetime.fromisoformat(snapshot['observed_at'])+timedelta(seconds=1)).isoformat()
    connection=next(edge for edge in snapshot['edges'] if edge['properties'].get('external_id')=='read-to-write')
    connection['properties']['name']=''
    service.ingest(snapshot)
    result=adapter.call('etl_lineage',{'table':'dwh_core.orders'})
    assert result.ok, result.to_dict()
    assert 'raw_source.orders' in dataset_labels(result.data['upstream'])


@pytest.mark.parametrize('failure', ['invalid_source','persistence'])
def test_refresh_failure_preserves_published_graph_and_cannot_claim_success(tmp_path, monkeypatch, failure):
    service, adapter, path = canonical_etl(tmp_path)
    before = service.graph_store.nodes()
    if failure == 'invalid_source':
        path.write_text('{invalid JSON')
    else:
        def unavailable(*args, **kwargs):
            raise sqlite3.OperationalError('fixture disk full')
        monkeypatch.setattr(service.graph_store, 'ingest', unavailable)
    with pytest.raises((ValueError, sqlite3.Error)):
        service.refresh('integration')
    assert service.graph_store.nodes() == before
    retained = adapter.call('etl_lineage', {'table':'dwh_core.orders'})
    assert retained.ok and 'raw_source.orders' in dataset_labels(retained.data['upstream'])
    reopened = DataService(tmp_path / 'catalog', connectors=list(service.connector_registry))
    restored = CanonicalCompatibility(reopened).call('etl_lineage', {'table':'dwh_core.orders'})
    assert restored.ok and restored.data['upstream'] == retained.data['upstream']
