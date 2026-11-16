"""Fresh source facts stay distinct from persistent catalog and model assertions."""
from datetime import datetime, timezone
import json
import sqlite3

import pytest

from harness.access import SourceAccessPolicy
from harness.compat import LegacyBridge
from harness.core import Registry, Runtime
from harness.data import DataService
from harness.graph import SIGNAL_KEY, Edge, GraphSnapshot, Node, Provenance


class ObservedSource:
    name = 'workflow'
    capabilities = frozenset({'discover', 'observe'})

    def __init__(self):
        self.calls = 0
        self.fail = False
        self.state = 'stopped'
        self.stale = False
        self.complete = True
        self.producer = self.name
        self.padding = ''

    def snapshot(self, state, observed, identity, *, complete=True, producer=None):
        provenance = Provenance('fixture:workflow-observation')
        pipeline = Node('etl://workflow/root', 'pipeline', 'workflow', provenance=provenance)
        operation = Node('etl://workflow/normalize', 'operation', 'normalize',
            properties={SIGNAL_KEY: {'version': 1, 'operation': {'kind': 'transformation'},
                'execution': {'state': state, 'observed_at': observed, 'origin': 'live'},
                'configuration': ([{'name': 'public_payload', 'value': self.padding,
                                    'kind': 'literal', 'status': 'observed'}] if self.padding else [])}},
            provenance=provenance)
        return GraphSnapshot(producer or self.name, identity, observed, (pipeline, operation),
            (Edge('urn:fixture:contains', pipeline.id, operation.id, 'contains', provenance=provenance),),
            complete=complete)

    def discover(self):
        return self.snapshot('running', '2020-01-01T00:00:00Z', 'recorded')

    def observe(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError('private-transport-canary')
        date = '2020-01-02T00:00:00Z' if self.stale else datetime.now(timezone.utc).isoformat()
        return self.snapshot(self.state, date, 'fresh-' + str(self.calls),
                             producer=self.producer, complete=self.complete)


def make_runtime(tmp_path, *, grants=('legacy',), maximum=1_000_000, access=None):
    connector = ObservedSource()
    service = DataService(tmp_path / 'catalog', connectors=[connector], access_policy=access)
    service.ingest(connector.discover().to_dict())
    registry = Registry()
    LegacyBridge(tmp_path / 'workspace', data_service=service).register(registry)
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite3', grants=grants, max_result_bytes=maximum)
    return service, connector, runtime


def recorded(service):
    with sqlite3.connect(service.path.as_uri() + '?mode=ro', uri=True) as db:
        return db.execute('SELECT connector,snapshot_id,digest FROM graph_snapshots ORDER BY connector,snapshot_id').fetchall()


def test_fresh_read_is_evidenced_without_catalog_or_knowledge_write(tmp_path):
    service, connector, runtime = make_runtime(tmp_path)
    before = recorded(service)
    try:
        result = runtime.call('legacy.etl_inspect_processor', {'processor_id': 'etl://workflow/normalize'})
        assert result.ok, result.to_dict()
        assert connector.calls == 1
        assert result.data['reported_runtime_state'] == 'stopped'
        assert result.data['is_live'] is True
        assert result.data['observation_scope']['catalog_published'] is False
        assert result.data['observation_scope']['mode'] == 'fresh'
        assert recorded(service) == before
        stored = service.graph_store.get_node('etl://workflow/normalize')
        assert stored['properties'][SIGNAL_KEY]['execution']['state'] == 'running'
        assert len(result.evidence_ids) >= 2
        with sqlite3.connect(runtime.store.path) as db:
            sources = {r[0] for r in db.execute('SELECT source FROM evidence')}
        assert 'connector.observation' in sources
    finally:
        runtime.store.close()


def test_source_failure_never_becomes_a_successful_historical_fallback(tmp_path):
    service, connector, runtime = make_runtime(tmp_path)
    before = recorded(service)
    connector.fail = True
    try:
        result = runtime.call('legacy.etl_flow_status', {})
        assert not result.ok
        assert result.error.code == 'source_observation_failed'
        assert 'private-transport-canary' not in json.dumps(result.to_dict())
        assert recorded(service) == before
    finally:
        runtime.store.close()


@pytest.mark.parametrize('alteration', ['stale', 'incomplete', 'wrong_producer'])
def test_invalid_collection_cannot_claim_freshness_or_change_recorded_facts(tmp_path, alteration):
    service, connector, runtime = make_runtime(tmp_path)
    before = recorded(service)
    if alteration == 'stale':
        connector.stale = True
    elif alteration == 'incomplete':
        connector.complete = False
    else:
        connector.producer = 'impostor'
    try:
        result = runtime.call('legacy.etl_flow_status', {})
        assert not result.ok and result.error.code == 'source_observation_failed'
        assert recorded(service) == before
    finally:
        runtime.store.close()


def test_invalid_arguments_denied_permission_and_snapshot_info_do_not_observe(tmp_path):
    _service, connector, runtime = make_runtime(tmp_path)
    try:
        invalid = runtime.call('legacy.etl_lineage', {'table': 'orders', 'max_depth': 26})
        assert not invalid.ok and invalid.error.code == 'invalid_arguments'
        assert connector.calls == 0
        assert runtime.call('legacy.etl_snapshot_info', {}).ok
        assert connector.calls == 0
    finally:
        runtime.store.close()
    _service, connector, runtime = make_runtime(tmp_path / 'denied', grants=())
    try:
        assert not runtime.call('legacy.etl_flow_status', {}).ok
        assert connector.calls == 0
    finally:
        runtime.store.close()


def test_closed_protected_observer_exposes_only_explicitly_recorded_metadata(tmp_path):
    access = SourceAccessPolicy({'workflow': 'production'})
    access.activate('HERE BE DRAGONS')
    service, connector, runtime = make_runtime(tmp_path, access=access)
    access.deactivate()
    try:
        result = runtime.call('legacy.etl_inspect_processor', {'processor_id': 'etl://workflow/normalize'})
        assert result.ok, result.to_dict()
        assert connector.calls == 0
        assert result.data['is_live'] is False
        assert result.data['reported_runtime_state'] == 'running'
        assert result.data['observation_scope']['mode'] == 'recorded'
        assert result.data['observation_scope']['not_refreshed'][0]['reason'] == 'source_access_closed'
    finally:
        runtime.store.close()


def test_bounded_evidence_fragments_preserve_the_full_normalized_signal(tmp_path):
    service, connector, runtime = make_runtime(tmp_path, maximum=12000)
    # The signal is larger than one evidence frame but remains within its typed
    # configuration bound. The public response summarizes oversized configuration.
    connector.padding = 'public-observation ' * 1300
    try:
        result = runtime.call('legacy.etl_flow_status', {})
        assert result.ok, result.to_dict()
        import base64
        with sqlite3.connect(runtime.store.path) as db:
            rows = [json.loads(r[0]) for r in db.execute(
                "SELECT data FROM evidence WHERE source='connector.observation.fragment' ORDER BY created_at,id")]
        assert len(rows) > 1
        rows.sort(key=lambda value: value['part'])
        document = b''.join(base64.b64decode(value['content']) for value in rows)
        reconstructed = GraphSnapshot.from_dict(json.loads(document))
        assert reconstructed.digest == rows[0]['collection']['sha256']
        operation = next(node for node in reconstructed.nodes if node.id == 'etl://workflow/normalize')
        assert operation.properties[SIGNAL_KEY]['configuration'][0]['value'] == connector.padding
        assert len(recorded(service)) == 1
    finally:
        runtime.store.close()


def test_the_same_semantic_signal_is_consumed_from_a_portable_snapshot_without_its_original_adapter(tmp_path):
    from harness.connectors import MetadataSnapshotConnector
    from harness.compat.canonical import CanonicalCompatibility
    producer = ObservedSource()
    producer.padding = 'Approved public configuration'
    snapshot = producer.discover()
    path = tmp_path / 'portable.json'
    path.write_text(snapshot.canonical_json())
    service = DataService(tmp_path / 'portable-state', connectors=[MetadataSnapshotConnector(producer.name, path)])
    service.refresh(producer.name)
    report = CanonicalCompatibility(service).call('etl_inspect_processor',
        {'processor_id': 'etl://workflow/normalize'})
    assert report.ok, report.to_dict()
    assert report.data['reported_runtime_state'] == 'running'
    # A live-origin sample stored in an artifact never becomes a current read.
    assert report.data['is_live'] is False
    signals = report.data['signal_observations']
    assert signals[0]['signal']['configuration'][0]['value'] == producer.padding
    assert producer.calls == 0


@pytest.mark.parametrize(('field', 'value'), [
    ('connection_url', 'postgresql://reader:OBSERVATION_PRIVATE_CANARY@database.invalid/data'),
    ('opaque_payload', {'nested': [{'token': 'OBSERVATION_PRIVATE_CANARY'}]}),
    ('opaque_payload', {'nested': {'api.token': 'OBSERVATION_PRIVATE_CANARY'}}),
    ('opaque_payload', 'https://source.invalid/status?access_token=OBSERVATION_PRIVATE_CANARY'),
    ('opaque_payload', '/status?token=OBSERVATION_PRIVATE_CANARY'),
    ('opaque_payload', 'Bearer OBSERVATION_PRIVATE_CANARY'),
    ('dsn', 'OBSERVATION_PRIVATE_CANARY'),
    ('pwd', 'OBSERVATION_PRIVATE_CANARY'),
])
def test_fresh_observation_rejects_credentials_in_opaque_properties_before_evidence(tmp_path, field, value):
    from dataclasses import replace
    service, connector, runtime = make_runtime(tmp_path)
    before = recorded(service)
    original = connector.observe

    def unsafe_observation():
        snapshot = original()
        nodes = tuple(replace(node, properties={**node.to_dict()['properties'], field: value})
                      if node.kind == 'operation' else node for node in snapshot.nodes)
        return replace(snapshot, nodes=nodes)

    connector.observe = unsafe_observation
    try:
        result = runtime.call('legacy.etl_inspect_processor', {'processor_id': 'etl://workflow/normalize'})
        assert not result.ok and result.error.code == 'source_observation_failed'
        assert 'OBSERVATION_PRIVATE_CANARY' not in json.dumps(result.to_dict())
        with sqlite3.connect(runtime.store.path) as db:
            assert not any('OBSERVATION_PRIVATE_CANARY' in row[0] for row in db.execute('SELECT data FROM evidence'))
            assert db.execute("SELECT count(*) FROM evidence WHERE source LIKE 'connector.observation%'").fetchone()[0] == 0
        assert recorded(service) == before
    finally:
        runtime.store.close()


@pytest.mark.parametrize('location', ['name', 'provenance', 'property_key'])
def test_public_text_check_covers_names_provenance_and_property_keys(tmp_path, location):
    from dataclasses import replace
    service, connector, runtime = make_runtime(tmp_path)
    original = connector.observe
    private = 'https://source.invalid/status?token=OBSERVATION_PRIVATE_CANARY'

    def unsafe_observation():
        snapshot = original()
        nodes = []
        for node in snapshot.nodes:
            if node.kind == 'operation':
                if location == 'name':
                    node = replace(node, name=private)
                elif location == 'provenance':
                    node = replace(node, provenance=Provenance(private))
                else:
                    node = replace(node, properties={**node.to_dict()['properties'], private: 'opaque value'})
            nodes.append(node)
        return replace(snapshot, nodes=tuple(nodes))

    connector.observe = unsafe_observation
    try:
        result = runtime.call('legacy.etl_inspect_processor', {'processor_id': 'etl://workflow/normalize'})
        assert not result.ok and result.error.code == 'source_observation_failed'
        assert 'OBSERVATION_PRIVATE_CANARY' not in json.dumps(result.to_dict())
        with sqlite3.connect(runtime.store.path) as db:
            assert not any('OBSERVATION_PRIVATE_CANARY' in row[0] for row in db.execute('SELECT data FROM evidence'))
    finally:
        runtime.store.close()


def test_noncredential_opaque_business_properties_remain_available_in_observation_evidence(tmp_path):
    from dataclasses import replace
    _service, connector, runtime = make_runtime(tmp_path)
    original = connector.observe

    def public_observation():
        snapshot = original()
        nodes = tuple(replace(node, properties={**node.to_dict()['properties'],
                      'signal': {'business': 'opaque'}, 'token_count': 17,
                      'credential_available': False, 'password': None})
                      if node.kind == 'operation' else node for node in snapshot.nodes)
        return replace(snapshot, nodes=nodes)

    connector.observe = public_observation
    try:
        result = runtime.call('legacy.etl_inspect_processor', {'processor_id': 'etl://workflow/normalize'})
        assert result.ok, result.to_dict()
        with sqlite3.connect(runtime.store.path) as db:
            frames = [json.loads(row[0]) for row in db.execute(
                "SELECT data FROM evidence WHERE source='connector.observation.fragment'")]
        import base64
        assert frames
        encoded = b''.join(base64.b64decode(frame['content']) for frame in sorted(frames, key=lambda f: f['part']))
        observed = GraphSnapshot.from_dict(json.loads(encoded))
        assert observed.digest == frames[0]['collection']['sha256']
        operation = next(node.to_dict() for node in observed.nodes if node.kind == 'operation')
        assert operation['properties']['token_count'] == 17
        assert operation['properties']['signal'] == {'business': 'opaque'}
    finally:
        runtime.store.close()


@pytest.mark.parametrize(('identifier', 'source_failure', 'error_code'), [
    ('etl://workflow/normalize', False, None),
    ('etl://workflow/missing', False, 'resource_not_found'),
    ('etl://workflow/normalize', True, 'source_observation_failed'),
])
def test_observation_call_closes_all_opened_sqlite_connections_before_return(
        tmp_path, monkeypatch, identifier, source_failure, error_code):
    _service, connector, runtime = make_runtime(tmp_path)
    connector.fail = source_failure
    # Session-owned stores stay open across calls. Initialize the historical
    # ledger too, before tracking the temporary resources owned by each read.
    assert runtime.call('legacy.etl_snapshot_info', {}).ok
    original_connect = sqlite3.connect
    opened = []

    class TrackedConnection(sqlite3.Connection):
        was_closed = False

        def close(self):
            super().close()
            self.was_closed = True

    def tracked_connect(*args, **kwargs):
        kwargs['factory'] = TrackedConnection
        connection = original_connect(*args, **kwargs)
        opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, 'connect', tracked_connect)
    try:
        for _ in range(2):
            previous = len(opened)
            result = runtime.call('legacy.etl_inspect_processor', {'processor_id': identifier})
            if error_code is None:
                assert result.ok, result.to_dict()
            else:
                assert not result.ok and result.error.code == error_code, result.to_dict()
            connections = opened[previous:]
            assert connections
            # Strong references keep all real handles alive: success must not
            # depend on garbage collection before temporary-file removal.
            assert all(connection.was_closed for connection in connections)
            for connection in connections:
                with pytest.raises(sqlite3.ProgrammingError, match='closed database'):
                    connection.execute('SELECT 1')
    finally:
        runtime.store.close()
