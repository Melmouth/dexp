"""NiFi source operations are local, explicit, bounded and do not expose credentials."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading

import pytest

from harness.connectors import NiFiConnector, default_registry
from harness.connectors.nifi_transport import NiFiReadError, NiFiReader
from harness.data import DataService
from harness.graph.signals import SIGNAL_KEY


FIXTURE = Path(__file__).parent / 'fixtures/nifi/parity-flow.json'


def settings(location, **extra):
    return {'driver': 'nifi', 'location': str(location), 'include_sql': True,
            'mappings': [{'database': 'warehouse', 'schema': schema, 'source': 'warehouse'}
                         for schema in ('bronze', 'silver', 'gold')], **extra}


def artifact(tmp_path, value=None, **extra):
    path = tmp_path / 'flow.json'
    path.write_text(json.dumps(value if value is not None else json.loads(FIXTURE.read_text())))
    return NiFiConnector('integration', settings(path, **extra), tmp_path)


def test_configuration_and_factories_do_not_touch_sources_or_credentials(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Source access during configuration')
    monkeypatch.setattr(Path, 'open', forbidden)
    monkeypatch.setattr(Path, 'is_file', forbidden)
    monkeypatch.setattr(NiFiReader, 'get', forbidden)
    for location in ('absent/export.json', 'https://nifi.example.invalid'):
        c = default_registry().create('integration', settings(location), tmp_path)
        assert isinstance(c, NiFiConnector)
        assert ('observe' in c.capabilities) == location.startswith('https:')


@pytest.mark.parametrize('change', [
    {'location': 'https://user:password@example.invalid'},
    {'location': 'https://example.invalid?token=private'},
    {'location': 'https://example.invalid/#part'},
    {'location': 'http://example.invalid', 'allow_insecure_http': True},
    {'location': 'http://127.0.0.1:9000'}, {'location': 'ftp://example.invalid/export'},
    {'token_env': 'literal token'}, {'username_env': 'NIFI_TEST_USER'},
    {'sql_dialect': 'not_a_dialect'}, {'include_sql': 'yes'}, {'max_groups': True},
    {'max_depth': -1}, {'unknown': True}, {'mappings': [{'database': 'warehouse'}]},
    {'controller_service_mappings': []}, {'public_properties': ['one', 'one']},
])
def test_configuration_rejects_unsafe_or_ambiguous_settings(change, tmp_path):
    with pytest.raises(ValueError):
        default_registry().create('integration', {**settings('https://nifi.example.invalid'), **change}, tmp_path)


def test_export_replay_classifies_secrets_and_keeps_all_expressions(tmp_path):
    payload = json.loads(FIXTURE.read_text())
    proc = payload['flowContents']['processGroups'][0]['processors'][0]
    proc['properties']['sql-pre-query'] = 'SELECT s.supplier_id FROM bronze.supplier s'
    proc['validationErrors'] = ['Scheduling period must be positive', 'Password=DO_NOT_EXPORT was rejected']
    c = artifact(tmp_path, payload)
    first, second = c.discover(), c.discover()
    assert first.canonical_json() == second.canonical_json()
    assert first.complete and 'DO_NOT_EXPORT' not in first.canonical_json()
    reader = next(n for n in first.nodes if n.name == 'Read supplier')
    assert len(reader.properties['expressions']) == 2
    messages = reader.properties[SIGNAL_KEY]['operation']['validation']['messages']
    assert 'Scheduling period must be positive' in messages and any('redacted' in m for m in messages)
    controller = next(n for n in first.nodes if n.name == 'Warehouse reader')
    assert controller.properties[SIGNAL_KEY]['operation']['kind'] == 'controller_service'
    assert not any('jdbc:' in json.dumps(n.to_dict()) for n in first.nodes)
    assert 'observe' not in c.capabilities
    with pytest.raises(NiFiReadError, match='fresh live'):
        c.observe()


def test_sql_opt_out_retains_graph_but_not_literal_expressions(tmp_path):
    snapshot = artifact(tmp_path, include_sql=False).discover()
    assert any(n.kind == 'dataset' for n in snapshot.nodes) and any(e.kind == 'lineage' for e in snapshot.edges)
    assert all('expressions' not in n.properties and 'expression' not in n.properties for n in snapshot.nodes)
    assert all('expression' not in e.properties for e in snapshot.edges)


def test_flow_version_clock_is_preserved_separately_from_observation_and_execution(tmp_path):
    snapshot = artifact(tmp_path).discover()
    root = next(n for n in snapshot.nodes if n.name == 'Client data integration')
    signal = root.properties[SIGNAL_KEY]
    configuration = {entry['name']: entry['value'] for entry in signal['configuration']}
    assert configuration['source_version'] == 1
    assert configuration['source_version_timestamp'] == 1760000000000
    assert configuration['source_version_timestamp_unit'] == 'milliseconds_since_unix_epoch'
    assert signal['execution']['observed_at'] == snapshot.observed_at
    assert signal['execution']['origin'] == 'artifact'
    assert signal['execution']['state'] == 'unknown'
    assert 'snapshotMetadata' not in root.properties


@pytest.mark.parametrize('metadata', [None, {'version': 'not-a-version', 'timestamp': 'not-a-clock'},
                                      {'version': 0, 'timestamp': -1}, ['invalid-metadata']])
def test_missing_or_invalid_source_version_is_not_replaced_by_the_local_clock(tmp_path, metadata):
    payload = json.loads(FIXTURE.read_text())
    if metadata is None:
        payload.pop('snapshotMetadata')
    else:
        payload['snapshotMetadata'] = metadata
    snapshot = artifact(tmp_path, payload).discover()
    root = next(n for n in snapshot.nodes if n.name == 'Client data integration')
    signal = root.properties[SIGNAL_KEY]
    values = {entry['name']: entry['value'] for entry in signal.get('configuration', ())}
    assert 'source_version' not in values
    if metadata is None:
        assert 'source_version_timestamp' not in values
    else:
        assert signal['coverage']['complete'] is False
        assert signal['coverage']['unsupported']


def test_ambiguous_mapping_and_dynamic_names_are_not_fabricated(tmp_path):
    c = artifact(tmp_path, mappings=[{'database': 'a', 'schema': 'bronze', 'source': 'left'},
                                    {'database': 'b', 'schema': 'bronze', 'source': 'right'}])
    snapshot = c.discover()
    assert not any(n.kind == 'dataset' for n in snapshot.nodes)
    assert any(n.properties.get(SIGNAL_KEY, {}).get('coverage', {}).get('unsupported')
               for n in snapshot.nodes if n.kind == 'operation')


def test_failed_discovery_does_not_replace_previous_graph(tmp_path):
    c = artifact(tmp_path)
    data = DataService(tmp_path / 'catalog', connectors=[c]);data.refresh(c.name)
    before = data.graph_store.snapshots()
    c.path.write_text('{"flowContents":{},"flowContents":{}}')
    with pytest.raises(NiFiReadError, match='duplicate'):
        data.refresh(c.name)
    assert data.graph_store.snapshots() == before


def test_control_connections_to_sql_reader_do_not_claim_record_derivation(tmp_path):
    payload = json.loads(FIXTURE.read_text());group=payload['flowContents']['processGroups'][0]
    group['connections'].append({'identifier': 'trigger',
        'source': {'id': group['processors'][2]['identifier']},
        'destination': {'id': group['processors'][0]['identifier']}, 'selectedRelationships': ['success']})
    snapshot = artifact(tmp_path, payload).discover()
    trigger = next(e for e in snapshot.edges if e.properties.get('external_id') == 'trigger')
    assert trigger.kind == 'control' and trigger.properties['data_transfer'] is False


def rest_flow(group):
    return {'processGroupFlow': {'id': group['identifier'], 'breadcrumb': {'breadcrumb': {'name': group['name']}},
        'flow': {'processors': [{'component': {'id': p['identifier'], 'name': p['name'], 'type': p['type'],
                    'state': p['scheduledState'], 'config': {'properties': p['properties'],
                        'descriptors': p.get('propertyDescriptors', {})}}} for p in group['processors']],
                 'connections': [{'component': c} for c in group['connections']], 'processGroups': []}}}


@pytest.fixture
def local_api():
    group = json.loads(FIXTURE.read_text())['flowContents']['processGroups'][0]
    state = {'requests': [], 'mode': 'ok', 'group': group}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
            state['requests'].append(('POST', self.path, body))
            self.send_response(201);self.end_headers();self.wfile.write(b'local-fixture-token')
        def do_GET(self):
            state['requests'].append(('GET', self.path, self.headers.get('Authorization')))
            if state['mode'] == 'denied':
                self.send_response(403);self.end_headers();self.wfile.write(b'private-error-body');return
            if state['mode'] == 'redirect':
                self.send_response(302);self.send_header('Location', 'https://outside.example.invalid');self.end_headers();return
            payload = ({'controllerServices': [{'component': service} for service in group['controllerServices']]}
                       if '/controller-services?' in self.path else rest_flow(group))
            raw = json.dumps(payload).encode()
            self.send_response(200);self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)));self.end_headers();self.wfile.write(raw)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True);thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', state
    finally:
        server.shutdown();server.server_close();thread.join(timeout=2)


def test_live_read_authenticates_lazily_and_only_uses_read_endpoints(local_api, monkeypatch):
    location, state = local_api
    monkeypatch.setenv('NIFI_TEST_USERNAME', 'fixture-reader')
    monkeypatch.setenv('NIFI_TEST_PASSWORD', 'fixture-password-canary')
    c = NiFiConnector('integration', settings(location, allow_insecure_http=True,
        username_env='NIFI_TEST_USERNAME', password_env='NIFI_TEST_PASSWORD'))
    assert state['requests'] == []
    snapshot = c.observe()
    assert state['requests'][0][:2] == ('POST', '/nifi-api/access/token')
    assert len([r for r in state['requests'] if r[0] == 'POST']) == 1
    assert all(r[0] == 'GET' and r[2] == 'Bearer local-fixture-token' for r in state['requests'][1:])
    assert 'fixture-password-canary' not in snapshot.canonical_json() and 'local-fixture-token' not in snapshot.canonical_json()
    assert all(n.properties[SIGNAL_KEY]['execution']['origin'] == 'live'
               for n in snapshot.nodes if n.kind in ('operation', 'pipeline'))
    assert next(n for n in snapshot.nodes if n.kind == 'pipeline').name == 'Supplier normalization'


@pytest.mark.parametrize('mode', ['denied', 'redirect'])
def test_source_failures_and_redirects_do_not_leak_source_bodies(local_api, mode):
    location, state = local_api;state['mode']=mode
    c = NiFiConnector('integration', settings(location, allow_insecure_http=True))
    with pytest.raises(NiFiReadError) as failure:
        c.observe()
    assert 'private-error-body' not in str(failure.value) and len(state['requests']) == 1


def test_request_and_response_bounds_stop_the_whole_collection(local_api):
    location, _ = local_api
    c = NiFiConnector('integration', settings(location, allow_insecure_http=True, max_requests=1))
    with pytest.raises(NiFiReadError, match='request limit'):
        c.observe()
    c = NiFiConnector('integration', settings(location, allow_insecure_http=True, max_response_bytes=1024))
    with pytest.raises(NiFiReadError, match='length|byte limit'):
        c.observe()


@pytest.mark.parametrize('cycle', [False, True])
def test_reconverging_attribute_paths_are_bounded_and_cycles_remain_unknown(tmp_path, monkeypatch, cycle):
    from harness.connectors.nifi_signal import _Translation
    processors = [{'identifier': 'seed', 'name': 'Literal target',
        'type': 'org.apache.nifi.processors.standard.UpdateAttribute',
        'properties': {'target.table': 'diamond_target', 'target.schema': 'silver'}}]
    connections, previous = [], ['seed']
    for level in range(25):
        current = [f'branch-{level}-{side}' for side in range(2)]
        for identity in current:
            processors.append({'identifier': identity, 'name': identity,
                'type': 'org.apache.nifi.processors.standard.UpdateAttribute', 'properties': {}})
            for source in previous:
                connections.append({'identifier': f'edge-{len(connections)}', 'source': {'id': source},
                    'destination': {'id': identity}, 'selectedRelationships': ['success']})
        previous = current
    processors.append({'identifier': 'writer', 'name': 'Writer',
        'type': 'org.apache.nifi.processors.standard.PutDatabaseRecord',
        'properties': {'Table Name': '${target.table}', 'Schema Name': '${target.schema}'}})
    for source in previous:
        connections.append({'identifier': f'edge-{len(connections)}', 'source': {'id': source},
            'destination': {'id': 'writer'}, 'selectedRelationships': ['success']})
    if cycle:
        connections.append({'identifier': 'cycle', 'source': {'id': previous[0]},
            'destination': {'id': 'branch-0-0'}, 'selectedRelationships': ['success']})
    payload = {'flowContents': {'identifier': 'root', 'name': 'Diamond', 'processors': processors,
                               'connections': connections, 'processGroups': []}}
    visits, maximum = [], len(processors) * (256 if cycle else 10)
    original = _Translation.attribute_values
    def bounded(self, identity, name, seen=None):
        visits.append((identity, name))
        assert len(visits) <= maximum, 'Attribute traversal enumerated paths instead of bounded graph states'
        return original(self, identity, name, seen)
    monkeypatch.setattr(_Translation, 'attribute_values', bounded)
    snapshot = artifact(tmp_path, payload).discover()
    targets = {n.name for n in snapshot.nodes if n.kind == 'dataset'}
    if cycle:
        assert targets == set()
        writer = next(n for n in snapshot.nodes if n.name == 'Writer')
        assert 'dynamic_table_identity_unresolved' in writer.properties[SIGNAL_KEY]['coverage']['unsupported']
    else:
        assert targets == {'diamond_target'}
    assert len(visits) <= maximum
