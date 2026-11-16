"""Adversarial local integration: catalog, immutable KM, snapshot checks and plans."""
from copy import deepcopy
import sqlite3

import pytest

from harness.data.service import DataService
from harness.data.sources import Source
from harness.data.query_session import QuerySession, query_session
from harness.relations import RelationError


@pytest.fixture
def system(tmp_path):
    path = tmp_path / 'business.sqlite'
    with sqlite3.connect(path) as db:
        db.executescript('''
            PRAGMA journal_mode=WAL;
            CREATE TABLE orders(id INTEGER PRIMARY KEY, supplier_id INTEGER, org TEXT, ordered_at TEXT, amount REAL);
            CREATE TABLE suppliers(version_id INTEGER PRIMARY KEY, supplier_id INTEGER, org TEXT,
                                   valid_from TEXT, valid_to TEXT, deleted BOOLEAN, credit REAL);
            CREATE TABLE details(id INTEGER PRIMARY KEY, score REAL);
            INSERT INTO orders VALUES(1,10,'A','2025-01-01',10),(2,10,'A','2025-01-02',20),(3,10,'B','2025-01-01',30);
            INSERT INTO suppliers VALUES(1,10,'A','2025-01-01',NULL,0,100),(2,10,'B','2025-01-01',NULL,0,200);
            INSERT INTO details VALUES(1,1000),(2,2000);
        ''')
    data = DataService(tmp_path / 'catalog', [Source('client', 'sqlite', str(path))])
    data.refresh('client')
    definition = {'schema_version': 1, 'name': 'suppliers_at_order',
        'source': 'data://client/main/orders', 'target': 'data://client/main/suppliers',
        'keys': [{'source': 'supplier_id', 'target': 'supplier_id'}, {'source': 'org', 'target': 'org'}],
        'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'deleted'},
                       'right': {'type': 'boolean', 'value': False}},
        'temporal': {'at': {'side': 'source', 'column': 'ordered_at'},
                     'start': {'side': 'target', 'column': 'valid_from'},
                     'end': {'side': 'target', 'column': 'valid_to'}},
        'source_grain': ['id'], 'target_grain': ['version_id'], 'cardinality': 'N:1',
        'provenance': {'ref': 'client:approved-description', 'method': 'declared'}}
    record = data.relationships.save(definition)
    plan = {'schema_version': 1, 'base': {'resource': definition['source'], 'alias': 'orders'},
        'joins': [{'relation_id': record['id'], 'revision': record['revision'],
                   'source_alias': 'orders', 'target_alias': 'suppliers'}],
        'select': [{'column': {'alias': 'orders', 'name': 'id'}, 'as': 'id'},
                   {'column': {'alias': 'suppliers', 'name': 'version_id'}, 'as': 'supplier_version'}],
        'order_by': [{'column': 'id'}], 'limit': 10}
    return data, path, definition, record, plan


def test_registered_relation_measured_then_executed_with_same_read_snapshot(system):
    data, _, _, record, plan = system
    assert record['measured'] is False and record['business_approval'] is False
    report = data.relationships.validate(relation_id=record['id'], revision=record['revision'])
    assert report['ok'] and report['receipt']['revision'] == record['revision']
    result = data.relationships.execute(plan)
    assert result['executed'] and result['status'] == 'complete'
    assert result['rows'] == [[1, 1], [2, 1], [3, 2]]
    assert {item['source_state']['read_snapshot'] for item in result['validations']} == {result['read_snapshot']}


def test_measurement_then_concurrent_write_cannot_change_the_analysis_snapshot(system, monkeypatch):
    data, path, _, _, plan = system
    original = QuerySession.query
    calls = []

    def mutate_after_first_measurement(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        calls.append(self.snapshot_id)
        if len(calls) == 1:
            with sqlite3.connect(path) as writer:
                writer.execute('UPDATE suppliers SET deleted=1 WHERE version_id=1')
                writer.execute('UPDATE orders SET amount=999 WHERE id=1')
        return result

    monkeypatch.setattr(QuerySession, 'query', mutate_after_first_measurement)
    result = data.relationships.execute(plan)
    assert result['rows'] == [[1, 1], [2, 1], [3, 2]]
    assert result['validations'][0]['ok']
    assert len(set(calls)) == 1
    fresh = data.relationships.execute(plan)
    assert fresh['rows'] == [[1, None], [2, None], [3, 2]]
    assert fresh['status'] == 'with_relation_limits'


def test_schema_drift_is_checked_against_live_columns(system):
    data, path, _, _, plan = system
    with sqlite3.connect(path) as writer:
        writer.execute('ALTER TABLE suppliers RENAME COLUMN supplier_id TO supplier_key')
    with pytest.raises(RelationError, match='absent'):
        data.relationships.execute(plan)


def test_validation_failure_is_not_saved_as_a_success(system, monkeypatch):
    data, _, _, record, _ = system
    original = QuerySession.query
    calls = []

    def fail(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 3:
            raise sqlite3.OperationalError('interrupted')
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QuerySession, 'query', fail)
    with pytest.raises(sqlite3.OperationalError, match='interrupted'):
        data.relationships.validate(relation_id=record['id'], revision=record['revision'])
    assert data.relationships.get(record['id'])['validation_history']['validations'] == []


def test_aggregation_rejects_fanout_but_detail_exposes_it(system):
    data, path, _, _, plan = system
    with sqlite3.connect(path) as writer:
        writer.execute("INSERT INTO suppliers VALUES(3,10,'A','2025-01-01',NULL,0,300)")
    detail = data.relationships.execute(plan)
    assert detail['status'] == 'with_relation_limits' and len(detail['rows']) == 5
    aggregate = deepcopy(plan)
    aggregate.pop('select')
    aggregate.pop('order_by')
    aggregate['measures'] = [{'function': 'sum', 'column': {'alias': 'orders', 'name': 'amount'}, 'as': 'total'}]
    result = data.relationships.execute(aggregate)
    assert result['executed'] is False and result['status'] == 'unsafe_aggregation'
    assert 'rows' not in result


@pytest.mark.parametrize('function,distinct', [('sum', False), ('sum', True), ('avg', False), ('avg', True), ('count', False)])
def test_target_measure_repeated_by_orders_requires_an_explicit_safe_grain(system, function, distinct):
    data, _, _, _, plan = system
    plan.pop('select')
    plan.pop('order_by')
    plan['measures'] = [{'function': function, 'distinct': distinct,
                         'column': {'alias': 'suppliers', 'name': 'credit'}, 'as': 'unsafe_total'}]
    result = data.relationships.execute(plan)
    assert result['executed'] is False and result['status'] == 'measure_grain_ambiguous'


@pytest.mark.parametrize('function,distinct,expected', [('min', False, 100), ('max', False, 200), ('count', True, 2)])
def test_duplicate_invariant_target_measures_remain_usable(system, function, distinct, expected):
    data, _, _, _, plan = system
    plan.pop('select')
    plan.pop('order_by')
    plan['measures'] = [{'function': function, 'distinct': distinct,
                         'column': {'alias': 'suppliers', 'name': 'credit'}, 'as': 'safe_measure'}]
    result = data.relationships.execute(plan)
    assert result['executed'] and result['rows'] == [[expected]]


def test_target_repetition_propagates_through_one_to_one_hop(system):
    data, _, _, _, plan = system
    second = data.relationships.save({'schema_version': 1, 'name': 'supplier_details',
        'source': 'data://client/main/suppliers', 'target': 'data://client/main/details',
        'keys': [{'source': 'version_id', 'target': 'id'}],
        'source_grain': ['version_id'], 'target_grain': ['id'], 'cardinality': '1:1',
        'provenance': {'ref': 'client:detail-definition'}})
    plan['joins'].append({'relation_id': second['id'], 'revision': second['revision'],
                          'source_alias': 'suppliers', 'target_alias': 'details'})
    plan.pop('select')
    plan.pop('order_by')
    plan['measures'] = [{'function': 'sum', 'column': {'alias': 'details', 'name': 'score'}, 'as': 'unsafe_total'}]
    result = data.relationships.execute(plan)
    assert not result['executed'] and result['status'] == 'measure_grain_ambiguous'


def test_read_snapshot_does_not_accept_writes(system):
    data, path, _, _, _ = system
    with query_session(data.sources['client']) as session:
        with pytest.raises(ValueError):
            session.query('DELETE FROM orders')
    with sqlite3.connect(path) as reader:
        assert reader.execute('SELECT COUNT(*) FROM orders').fetchone()[0] == 3


def test_distinct_catalog_aliases_can_share_verified_database_domain(system):
    data, path, definition, _, _ = system
    connected = DataService(data.workspace, [Source('client', 'sqlite', str(path)), Source('other_alias', 'sqlite', str(path))])
    connected.refresh('client')
    connected.refresh('other_alias')
    definition['target'] = 'data://other_alias/main/suppliers'
    record = connected.relationships.save(definition)
    report = connected.relationships.validate(relation_id=record['id'], revision=record['revision'])
    assert report['ok']


def test_custom_connector_without_source_adapter_executes_via_declared_session(system, tmp_path):
    from contextlib import contextmanager
    data, path, definition, _, plan = system
    observed = data.connector_registry.get('client').discover()

    class ClientConnector:
        name = 'client'
        capabilities = frozenset({'discover', 'query', 'relation_session'})
        relation_dialect = 'sqlite'
        execution_domain = 'client-owned-local-test-database'

        def __init__(self):
            self.sessions = 0

        def discover(self):
            return observed

        @contextmanager
        def relation_session(self):
            self.sessions += 1
            connection = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
            try:
                connection.execute('PRAGMA query_only=ON')
                connection.execute('BEGIN')
                yield QuerySession(connection, self.relation_dialect)
            finally:
                connection.close()

        def query(self, sql, parameters=(), limit=100):
            with self.relation_session() as session:
                return session.query(sql, parameters, limit)

    connector = ClientConnector()
    custom = DataService(tmp_path / 'custom-catalog', connectors=[connector])
    assert custom.sources == {} and not hasattr(connector, 'source')
    custom.refresh('client')
    record = custom.relationships.save(definition)
    plan['joins'][0].update(relation_id=record['id'], revision=record['revision'])
    result = custom.relationships.execute(plan)
    assert result['rows'] == [[1, 1], [2, 1], [3, 2]] and result['validations'][0]['ok']
    assert connector.sessions == 1


def test_metadata_only_connector_preserves_knowledge_without_inventing_query_capability(system, tmp_path):
    data, _, definition, _, _ = system
    observed = data.connector_registry.get('client').discover()

    class MetadataOnly:
        name = 'client'
        capabilities = frozenset({'discover'})

        def discover(self):
            return observed

    metadata = DataService(tmp_path / 'metadata-only', connectors=[MetadataOnly()])
    metadata.refresh('client')
    record = metadata.relationships.save(definition)
    assert metadata.relationships.get(record['id'])['definition']['conditions'] == definition['conditions']
    assert metadata.relationships.paths(definition['source'], definition['target'])['paths']
    with pytest.raises(RelationError) as caught:
        metadata.relationships.validate(relation_id=record['id'], revision=record['revision'])
    assert caught.value.code == 'measurement_unavailable'
    assert metadata.relationships.get(record['id'])['validation_history']['validations'] == []


def test_resolved_protected_target_stays_guarded_until_read_snapshot_finishes(system, tmp_path, monkeypatch):
    import threading
    from harness.access import SourceAccessPolicy
    from harness.relations import RelationStore
    _, path, definition, _, plan = system
    policy = SourceAccessPolicy({'protected': 'client'})
    policy.activate('HERE BE DRAGONS')
    # Exercise the application boundary directly, including trusted custom
    # co-location domains; operator config separately rejects mixed SQL aliases.
    service = DataService(tmp_path / 'gated-catalog',
        [Source('client', 'sqlite', str(path)), Source('protected', 'sqlite', str(path))], access_policy=policy)
    service.refresh('client')
    service.refresh('protected')
    definition['target'] = 'data://protected/main/suppliers'
    with service._connect() as db:
        record = RelationStore(db).put(definition, status='observed')
    plan['joins'][0].update(relation_id=record['id'], revision=record['revision'])
    original, started, closed, threads = QuerySession.query, threading.Event(), threading.Event(), []

    def close_gate():
        started.set()
        policy.deactivate()
        closed.set()

    def query(self, *args, **kwargs):
        if not threads:
            thread = threading.Thread(target=close_gate, daemon=True)
            threads.append(thread)
            thread.start()
            assert started.wait(1)
            assert not closed.wait(.05), 'Target source gate closed while the read snapshot was still active'
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QuerySession, 'query', query)
    result = service.relationships.execute(plan)
    assert result['rows'] == [[1, 1], [2, 1], [3, 2]]
    assert closed.wait(1)
    threads[0].join(timeout=1)


def test_removed_observation_remains_explicitly_inactive_in_paths_and_cannot_execute(system):
    from dataclasses import replace
    from datetime import datetime, timedelta
    from harness.graph import Edge, Provenance
    data, _, definition, _, plan = system
    snapshot = data.connector_registry.get('client').discover()
    edge = Edge('urn:test:observed-supplier-relation', definition['source'], definition['target'], 'join',
                properties={'relation_definition': definition}, provenance=Provenance('fixture:observed-rule'))
    data.ingest(replace(snapshot, snapshot_id='relation-present', edges=(*snapshot.edges, edge)).to_dict())
    observed = next(record for record in data.relationships.list()['relations'] if record['id'].startswith('observation:'))
    assert observed['observation_active']
    later = (datetime.fromisoformat(snapshot.observed_at) + timedelta(seconds=1)).isoformat()
    data.ingest(replace(snapshot, snapshot_id='relation-absent', observed_at=later).to_dict())
    paths = data.relationships.paths(definition['source'], definition['target'])
    historical = next(item for path in paths['paths'] for item in path if item['id'] == observed['id'])
    assert historical['observation_active'] is False
    assert any('inactive' in limit for limit in paths['limits'])
    plan['joins'][0].update(relation_id=observed['id'], revision=observed['revision'])
    with pytest.raises(RelationError) as caught:
        data.relationships.execute(plan)
    assert caught.value.code == 'observation_unavailable'


def test_metadata_producer_can_describe_an_unconfigured_execution_alias(system, tmp_path):
    from dataclasses import replace
    data, _, definition, _, _ = system
    snapshot = replace(data.connector_registry.get('client').discover(), connector='metadata')

    class Metadata:
        name = 'metadata'
        capabilities = frozenset({'discover'})

        def discover(self):
            return snapshot

    metadata = DataService(tmp_path / 'unconfigured-execution', connectors=[Metadata()])
    metadata.refresh('metadata')
    record = metadata.relationships.save(definition)
    with pytest.raises(RelationError) as caught:
        metadata.relationships.validate(relation_id=record['id'], revision=record['revision'])
    assert caught.value.code == 'measurement_unavailable'
    assert metadata.relationships.get(record['id'])['definition']['source'] == definition['source']


def test_connector_can_observe_a_then_b_then_a_without_mutating_revision_history(system):
    from copy import deepcopy
    from dataclasses import replace
    from datetime import datetime, timedelta
    from harness.graph import Edge, Provenance
    data, _, definition, _, _ = system
    snapshot = data.connector_registry.get('client').discover()
    revisions = []
    for index, deleted in enumerate((False, True, False)):
        rule = deepcopy(definition)
        rule['conditions']['right']['value'] = deleted
        edge = Edge('urn:test:stable-observed-rule', rule['source'], rule['target'], 'join',
                    properties={'relation_definition': rule}, provenance=Provenance('fixture:stable-constraint'))
        observed_at = (datetime.fromisoformat(snapshot.observed_at) + timedelta(seconds=index)).isoformat()
        data.ingest(replace(snapshot, snapshot_id='constraint-' + str(index), observed_at=observed_at,
                            edges=(*snapshot.edges, edge)).to_dict())
        record = next(record for record in data.relationships.list()['relations'] if record['id'].startswith('observation:'))
        revisions.append(record['revision'])
        assert record['status'] == 'observed' and record['observation_active']
        assert record['definition']['conditions']['right']['value'] is deleted
    assert revisions[0] == revisions[2] != revisions[1]
    with data._connect() as db:
        assert db.execute('SELECT count(*) FROM relation_revisions WHERE relation_id=?', (record['id'],)).fetchone()[0] == 2
