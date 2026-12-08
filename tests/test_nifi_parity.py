"""Differential NiFi facts and the same named MCP, without any external service.

The old source is an oracle for supported facts, not for its deployment-specific
aliases, unsafe transport defaults or branch-dropping heuristics.
"""

from tools.compatibility_baseline import baseline_path
from copy import deepcopy
import inspect
import json
from pathlib import Path

import pytest

from harness.compat import LegacyBridge
from harness.compat.canonical import CanonicalCompatibility
from harness.connectors import default_registry
from harness.core import Registry, Runtime
from harness.data import DataService
from harness.data.orchestration import CatalogOrchestrator
from harness.graph.signals import SIGNAL_KEY
from harness.transports.mcp import make_server
from mcp_protocol import initialize, rpc_result, complete_result


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tests/fixtures/nifi/parity-flow.json'
SERVICE = '00000000-0000-4000-8000-000000000900'
TOKEN = 'local-nifi-parity-fixture-token-not-a-real-credential'
HEADERS = {'Accept': 'application/json, text/event-stream', 'Authorization': 'Bearer ' + TOKEN}


def settings(path):
    return {'driver': 'nifi', 'location': str(path), 'include_sql': True,
            'mappings': [{'database': 'warehouse', 'schema': schema, 'source': 'warehouse'}
                         for schema in ('bronze', 'silver', 'gold')],
            'controller_service_mappings': {SERVICE: 'warehouse'}, 'public_properties': ['routing.label']}


def connector(tmp_path, payload=None, name='integration'):
    path = tmp_path / (name + '.json')
    path.write_text(json.dumps(payload if payload is not None else json.loads(FIXTURE.read_text())))
    return default_registry().create(name, settings(path), tmp_path)


def original_builder(payload):
    # These pure functions remain byte-for-byte the original reference source.
    # No legacy authentication, snapshot load, live discovery or output cache is run.
    from parity.helpers import load_module
    original = load_module('etl_nifi', 'reference')
    text = (baseline_path('scripts/data_analysis/etl_nifi.py')).read_text()
    for name in ('_extract_tables_from_sql', '_extract_column_mapping', '_extract_mapping_from_statement'):
        assert inspect.getsource(getattr(original, name)) in text
    for name in ('_parse_flow', '_resolve_implicit_sources', '_resolve_template_targets'):
        assert inspect.getsource(getattr(original.LineageBuilder, name)) in text
    builder = original.LineageBuilder(None, None, original.SQLIndex(), original.ConnectionIndex())

    def visit(group):
        frame = {'processGroupFlow': {'breadcrumb': {'breadcrumb': {'name': group['name']}}, 'flow': {
            'processors': [{'component': {'id': p['identifier'], 'name': p['name'], 'type': p['type'],
                'state': p['scheduledState'], 'config': {'properties': p['properties']}}}
                for p in group.get('processors', [])],
            'connections': [{'component': c} for c in group.get('connections', [])],
            'processGroups': [{'id': g['identifier'], 'component': {'name': g['name']}}
                              for g in group.get('processGroups', [])]}}}
        builder._parse_flow(frame, group['name'])
        for child in group.get('processGroups', []):
            visit(child)
    visit(payload['flowContents'])
    builder._resolve_implicit_sources()
    builder._resolve_template_targets()
    builder._loaded = True
    return original, builder


def call(adapter, name, **arguments):
    result = adapter.call(name, arguments)
    assert result.ok, result.to_dict()
    return result.data


def labels(graph):
    return {'.'.join(filter(None, [node['namespace'], node['name']]))
            for node in graph['nodes'] if node['kind'] == 'dataset'}


def test_original_facts_are_preserved_and_the_other_upstream_branch_is_no_longer_dropped(tmp_path):
    payload = json.loads(FIXTURE.read_text())
    original, old = original_builder(payload)
    producer = connector(tmp_path, payload)
    service = DataService(tmp_path / 'state', connectors=[producer])
    service.refresh(producer.name)
    adapter = CanonicalCompatibility(service)
    lineage = call(adapter, 'etl_lineage', table='silver.supplier_version')
    expected = {'bronze.supplier', 'bronze.organisation', 'bronze.supplier_override'}
    assert old._graph['silver.supplier_version'].sources < expected  # old first-branch heuristic
    assert labels(lineage['upstream']) == expected | {'silver.supplier_version'}
    assert 'gold.supplier_summary' in labels(lineage['downstream'])
    impacts = call(adapter, 'etl_impact', table='bronze.supplier')['impacted_tables']
    assert {'silver.supplier_version', 'gold.supplier_summary'} <= {
        '.'.join(filter(None, [i['resource']['namespace'], i['resource']['name']])) for i in impacts}
    assert lineage['mermaid'].startswith('flowchart LR')
    assert not lineage['truncated']
    sql = payload['flowContents']['processGroups'][0]['processors'][4]['properties']['SQL Statement']
    old_sources, old_targets, _ = original._extract_tables_from_sql(sql)
    expressions = call(adapter, 'etl_get_sql', table='gold.supplier_summary')['expressions']
    assert sql in {item['sql'] for item in expressions}
    assert set(old_sources) == {'silver.supplier_version'}
    assert set(old_targets) == {'gold.supplier_summary'}
    assert original._extract_column_mapping(sql)['display_name'] == ['display_name']
    trace = call(adapter, 'etl_trace_column', table='gold.supplier_summary', column='display_name')
    assert trace['column_lineage_status'] == 'recorded'
    assert trace['column_lineage']['edges']
    assert all(e['provenance']['method'] == 'inferred' for e in trace['column_lineage']['edges'])


def test_same_native_identifiers_in_different_connectors_do_not_collide(tmp_path):
    left, right = connector(tmp_path, name='first'), connector(tmp_path, name='second')
    a, b = left.discover(), right.discover()
    operation_a = {n.id for n in a.nodes if n.kind in ('operation', 'pipeline')}
    operation_b = {n.id for n in b.nodes if n.kind in ('operation', 'pipeline')}
    assert operation_a and operation_b and operation_a.isdisjoint(operation_b)
    service = DataService(tmp_path / 'state', connectors=[left, right])
    service.refresh(left.name); service.refresh(right.name)
    ambiguous = CanonicalCompatibility(service).call('etl_inspect_processor', {
        'processor_id': '00000000-0000-4000-8000-000000000001'})
    assert not ambiguous.ok and ambiguous.error.code == 'ambiguous_resource'
    assert len(ambiguous.error.details['candidates']) == 2
    # Data identity is deliberately common: both configured observations map to warehouse.
    assert {n.id for n in a.nodes if n.kind == 'dataset'} == {n.id for n in b.nodes if n.kind == 'dataset'}
    for snapshot in (a, b):
        assert 'DO_NOT_EXPORT' not in snapshot.canonical_json()
        assert not any('${' in n.name for n in snapshot.nodes if n.kind == 'dataset')
        unresolved = next(n for n in snapshot.nodes if n.name == 'Dynamic writer')
        assert unresolved.properties[SIGNAL_KEY]['coverage']['unsupported']


def test_all_historical_read_tools_work_through_named_mcp_with_the_connector_signal(tmp_path):
    pytest.importorskip('mcp')
    from starlette.testclient import TestClient
    producer = connector(tmp_path)
    service = DataService(tmp_path / 'state', connectors=[producer])
    service.refresh(producer.name)
    snapshot = producer.discover()
    ids = {n.name: n.id for n in snapshot.nodes if n.kind in ('pipeline', 'operation')}
    registry = Registry()
    LegacyBridge(tmp_path, data_service=service).register(registry)
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite3', grants=('read', 'legacy'))
    server = make_server(runtime, transport='streamable-http', token=TOKEN)
    try:
        with TestClient(server.streamable_http_app(), base_url='http://127.0.0.1:8000') as client:
            initialize(client, HEADERS)
            counter = 1

            def request(method, params):
                nonlocal counter
                counter += 1
                return rpc_result(client.post('/mcp', json={'jsonrpc': '2.0', 'id': counter,
                    'method': method, 'params': params}, headers=HEADERS))

            def tool(name,arguments):
                envelope=request('tools/call',{'name':name,'arguments':arguments})
                result=envelope.get('structuredContent') or json.loads(envelope['content'][0]['text'])
                return complete_result(result,lambda reader,args: (
                    request('tools/call',{'name':reader,'arguments':args})['structuredContent']))

            inventory = {item['name'] for item in request('tools/list', {})['tools']}
            assert 'etl_lineage' in inventory and 'data_lineage' not in inventory
            matrix = {
                'etl_lineage': {'table': 'silver.supplier_version'},
                'etl_impact': {'table': 'bronze.supplier'},
                'etl_search': {'query': 'Preserve attributes'},
                'etl_inspect_flow': {'process_group': ids['Client data integration'], 'max_depth': 2},
                'etl_flow_status': {},
                'etl_get_sql': {'table': 'gold.supplier_summary'},
                'etl_inspect_processor': {'processor_id': ids['Preserve attributes']},
                'etl_search_sql': {'pattern': 'UPPER'},
                'etl_trace_column': {'table': 'silver.supplier_version', 'column': 'display_name'},
                'etl_trace_data': {'table': 'silver.supplier_version'},
                'etl_snapshot_info': {},
            }
            outcomes = {}
            for name, arguments in matrix.items():
                envelope = request('tools/call', {'name': name, 'arguments': arguments})
                assert envelope.get('isError') is False, (name, envelope)
                result = envelope.get('structuredContent') or json.loads(envelope['content'][0]['text'])
                assert result['ok'], (name, result)
                assert result['evidence_ids'], name
                assert 'DO_NOT_EXPORT' not in json.dumps(result), name
                outcomes[name] = complete_result(result,lambda reader,args: (
                    request('tools/call',{'name':reader,'arguments':args})['structuredContent']))['data']
            assert len(outcomes) == 11
            assert outcomes['etl_search']['matches']
            connection_result = tool('etl_search',{'query':'approved records'})
            assert connection_result['ok'] and len(connection_result['data']['connections']) == 3
            assert outcomes['etl_trace_column']['column_lineage_status'] == 'recorded'
            assert len(outcomes['etl_inspect_flow']['operations']) == 7  # six processors plus the observed controller service
            native_result = tool('etl_inspect_processor',{
                'processor_id':'00000000-0000-4000-8000-000000000003'})
            assert native_result['ok']
            assert native_result['data']['operation']['id'] == ids['Preserve attributes']
            assert outcomes['etl_search_sql']['matches']
            for flow in outcomes['etl_flow_status']['flows']:
                assert flow['runtime_state_counts']['scope'] == 'enumerated_selected_operations'
                assert flow['runtime_state_counts']['counts'] == {
                    'running': 4, 'stopped': 1, 'disabled': 1, 'unknown': 1}
            operation = outcomes['etl_inspect_processor']['operation']
            assert operation['name'] == 'Preserve attributes'
            config = operation['properties']['signal']['configuration']
            assert any(item['name'] == 'routing.label' and item['value'] == 'approved'
                       and item['status'] == 'observed' for item in config)
            assert outcomes['etl_inspect_processor']['is_live'] is False
    finally:
        runtime.store.close()


def test_refresh_failure_never_replaces_previously_published_signal(tmp_path):
    producer = connector(tmp_path)
    service = DataService(tmp_path / 'state', connectors=[producer])
    path = tmp_path / 'integration.json'
    catalog = CatalogOrchestrator(service, {producer.name: settings(path)})
    registry = Registry()
    LegacyBridge(tmp_path, data_service=service, catalog_orchestrator=catalog).register(registry)
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite3', grants=('legacy', 'legacy.write'))
    try:
        initial = runtime.call('legacy.etl_refresh_snapshot', {}, idempotency_key='initial-metadata')
        assert initial.ok, initial.to_dict()
        before = call(CanonicalCompatibility(service), 'etl_lineage', table='silver.supplier_version')
        path.write_text('{broken-export')
        failed = runtime.call('legacy.etl_refresh_snapshot', {}, idempotency_key='failed-metadata')
        assert not failed.ok and failed.error.code == 'catalog_discovery_failed'
        after = call(CanonicalCompatibility(service), 'etl_lineage', table='silver.supplier_version')
        assert after == before
        replay = runtime.call('legacy.etl_refresh_snapshot', {}, idempotency_key='initial-metadata')
        assert replay.ok and replay.replayed
    finally:
        runtime.store.close()


def test_conflicting_duplicate_native_identifier_is_not_silently_merged(tmp_path):
    payload = json.loads(FIXTURE.read_text())
    group = payload['flowContents']['processGroups'][0]
    duplicate = deepcopy(group['processors'][0])
    duplicate['name'] = 'Different operation with the same identity'
    group['processors'].append(duplicate)
    with pytest.raises(ValueError):
        connector(tmp_path, payload).discover()


def test_actual_mcp_read_observes_fresh_nifi_signal_without_publishing_and_never_falls_back_on_error(tmp_path, monkeypatch):
    """A loopback-only source exercises transport -> connector -> core -> named MCP."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from datetime import datetime, timedelta, timezone
    from itertools import count
    from urllib.parse import urlsplit
    from starlette.testclient import TestClient

    # Keep these sequential synthetic observations independent of host clock
    # corrections; the real connector, HTTP transport and graph guards still run.
    anchor, observations = datetime.now(timezone.utc), count()
    class ObservationClock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = anchor + timedelta(microseconds=next(observations))
            return value.astimezone(tz or timezone.utc)
    monkeypatch.setattr('harness.connectors.nifi.datetime', ObservationClock)
    # The collection window and its producer must share the fixture clock.
    # Otherwise a slow/parallel run makes the synthetic observation appear
    # older than the real window, correctly tripping the freshness guard.
    monkeypatch.setattr('harness.data.observations.datetime', ObservationClock)

    payload = json.loads(FIXTURE.read_text())
    groups = {}

    def index(group):
        groups[group['identifier']] = group
        for child in group.get('processGroups', []):
            index(child)
    index(payload['flowContents'])
    state = {'stopped': False, 'refuse': False, 'requests': 0}
    root_id = payload['flowContents']['identifier']

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            state['requests'] += 1
            route = urlsplit(self.path).path.removeprefix('/nifi-api')
            if state['refuse']:
                self.send_response(403); self.end_headers(); self.wfile.write(b'DO_NOT_EXPORT')
                return
            prefix = '/flow/process-groups/'
            if not route.startswith(prefix):
                self.send_response(404); self.end_headers()
                return
            tail = route.removeprefix(prefix)
            source_id = tail.split('/')[0]
            source_id = root_id if source_id == 'root' else source_id
            group = deepcopy(groups[source_id])
            if tail.endswith('/controller-services'):
                value = {'controllerServices': [{'component': {
                    **service, 'id': service['identifier']}}
                    for service in group.get('controllerServices', [])]}
            else:
                processors = []
                for processor in group.get('processors', []):
                    status = processor['scheduledState']
                    if state['stopped'] and processor['name'] == 'Read supplier':
                        status = 'STOPPED'
                    processors.append({'component': {'id': processor['identifier'], 'name': processor['name'],
                        'type': processor['type'], 'state': status,
                        'config': {'properties': processor['properties'],
                                   'descriptors': processor.get('propertyDescriptors', {})}},
                        'permissions': {'canRead': True}})
                value = {'processGroupFlow': {'id': source_id,
                    'breadcrumb': {'breadcrumb': {'name': group['name']}},
                    'permissions': {'canRead': True}, 'flow': {
                        'processors': processors,
                        'connections': [{'component': {**c, 'id': c['identifier']}}
                                        for c in group.get('connections', [])],
                        'processGroups': [{'id': c['identifier'], 'component': {
                            'id': c['identifier'], 'name': c['name'], 'runningCount': 3 if state['stopped'] else 4,
                            'stoppedCount': 2 if state['stopped'] else 1, 'disabledCount': 1}}
                            for c in group.get('processGroups', [])]}}}
            body = json.dumps(value).encode()
            self.send_response(200); self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)

    source = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=source.serve_forever, daemon=True); thread.start()
    config = settings(tmp_path / 'unused')
    config.update(location=f'http://127.0.0.1:{source.server_port}', allow_insecure_http=True)
    producer = default_registry().create('integration', config, tmp_path)
    service = DataService(tmp_path / 'catalog', connectors=[producer])
    runtime = None
    try:
        service.refresh(producer.name)
        before = service.snapshots()['snapshots']
        native = '00000000-0000-4000-8000-000000000001'
        recorded = call(CanonicalCompatibility(service), 'etl_inspect_processor', processor_id=native)
        assert recorded['is_live'] is False
        assert recorded['operation']['properties']['signal']['execution']['state'] == 'running'
        state['stopped'] = True
        registry = Registry(); LegacyBridge(tmp_path, data_service=service).register(registry)
        runtime = Runtime(registry, tmp_path / 'runtime.sqlite3', grants=('read', 'legacy'))
        server = make_server(runtime, transport='streamable-http', token=TOKEN)
        with TestClient(server.streamable_http_app(), base_url='http://127.0.0.1:8000') as client:
            initialize(client, HEADERS)

            def raw_tool(name,arguments):
                envelope = rpc_result(client.post('/mcp', json={'jsonrpc': '2.0', 'id': 17,
                    'method': 'tools/call', 'params': {'name': name,
                        'arguments':arguments}}, headers=HEADERS))
                return envelope.get('structuredContent') or json.loads(envelope['content'][0]['text'])

            def request(name='etl_inspect_processor', arguments=None):
                result=raw_tool(name,{'processor_id':native} if arguments is None else arguments)
                observed_requests=state['requests']
                full=complete_result(result,raw_tool)
                assert state['requests']==observed_requests,'Journal reads must not consult the source again'
                return full

            fresh = request()
            assert fresh['ok'], fresh
            assert fresh['data']['is_live'] is True
            assert fresh['data']['operation']['properties']['signal']['execution']['state'] == 'stopped'
            assert fresh['evidence_ids']
            status = request('etl_flow_status', {})
            assert status['ok'], status
            group = next(f for f in status['data']['flows'] if f['flow']['name'] == 'Supplier normalization')
            assert group['runtime_state_counts']['scope'] == 'reported_descendants'
            assert group['runtime_state_counts']['counts'] == {'running': 3, 'stopped': 2, 'disabled': 1}
            assert service.snapshots()['snapshots'] == before
            assert state['requests'] >= 8
            state['refuse'] = True
            refused = request()
            assert not refused['ok']
            assert 'DO_NOT_EXPORT' not in json.dumps(refused)
            assert service.snapshots()['snapshots'] == before
        old = call(CanonicalCompatibility(service), 'etl_inspect_processor', processor_id=native)
        assert old['is_live'] is False
        assert old['operation']['properties']['signal']['execution']['state'] == 'running'
    finally:
        if runtime:
            runtime.store.close()
        source.shutdown(); source.server_close(); thread.join(timeout=3)


def test_unique_literal_flow_attributes_resolve_a_dynamic_writer_without_evaluating_expression_language(tmp_path):
    payload = json.loads(FIXTURE.read_text())
    group = payload['flowContents']['processGroups'][0]
    assignment = group['processors'][2]
    assignment['properties'].update({'target.table': 'supplier_version_copy', 'target.schema': 'silver'})
    writer = group['processors'][5]
    writer['properties']['Schema Name'] = '${target.schema}'
    group['connections'].append({'identifier': '00000000-0000-4000-8000-000000000104',
        'name': 'assigned target', 'source': {'id': assignment['identifier'], 'type': 'PROCESSOR'},
        'destination': {'id': writer['identifier'], 'type': 'PROCESSOR'}, 'selectedRelationships': ['success']})
    producer = connector(tmp_path, payload)
    service = DataService(tmp_path / 'state', connectors=[producer]); service.refresh(producer.name)
    report = call(CanonicalCompatibility(service), 'etl_lineage', table='silver.supplier_version_copy')
    assert {'bronze.supplier', 'bronze.organisation', 'bronze.supplier_override'} <= labels(report['upstream'])
    assert not any('${' in n['name'] for n in report['upstream']['nodes'])


def test_conflicting_literal_attributes_remain_unresolved_instead_of_choosing_an_upstream_branch(tmp_path):
    payload = json.loads(FIXTURE.read_text()); group = payload['flowContents']['processGroups'][0]
    assignment = group['processors'][2]; writer = group['processors'][5]
    for number, table in [(7, 'candidate_one'), (8, 'candidate_two')]:
        group['processors'].append({'identifier': f'00000000-0000-4000-8000-{number:012d}',
            'name': 'Assign ' + table, 'type': 'org.apache.nifi.processors.attributes.UpdateAttribute',
            'properties': {'target.table': table}, 'scheduledState': 'RUNNING'})
    group['connections'] = [
        {'identifier': f'00000000-0000-4000-8000-{number:012d}', 'selectedRelationships': ['success'],
         'source': {'id': f'00000000-0000-4000-8000-{left:012d}', 'type': 'PROCESSOR'},
         'destination': {'id': f'00000000-0000-4000-8000-{right:012d}', 'type': 'PROCESSOR'}}
        for number, (left, right) in enumerate([(1, 7), (2, 8), (7, 3), (8, 3), (3, 6)], 101)]
    snapshot = connector(tmp_path, payload).discover()
    assert not any(n.name in ('candidate_one', 'candidate_two') for n in snapshot.nodes if n.kind == 'dataset')
    dynamic = next(n for n in snapshot.nodes if n.name == writer['name'])
    assert dynamic.properties[SIGNAL_KEY]['coverage']['unsupported']
    assert assignment['properties'] == {'routing.label': 'approved', 'Password': 'DO_NOT_EXPORT'}


def test_unrelated_ddl_sibling_is_not_used_as_proof_of_a_template_target(tmp_path):
    payload = json.loads(FIXTURE.read_text()); group = payload['flowContents']['processGroups'][0]
    # The original fallback guesses this sibling as the target even without a
    # connection or an attribute binding. Preserve the uncertainty, not the guess.
    prototype = deepcopy(group['processors'][4])
    prototype.update(identifier='00000000-0000-4000-8000-000000000007', name='Templated transformation')
    prototype['properties']['SQL Statement'] = (
        'CREATE TABLE ${target.schema}.${target.table} AS SELECT supplier_id FROM bronze.supplier')
    sibling = deepcopy(prototype)
    sibling.update(identifier='00000000-0000-4000-8000-000000000008', name='Unrelated table structure')
    sibling['properties']['SQL Statement'] = 'CREATE TABLE silver.unrelated_archive (supplier_id INTEGER)'
    group['processors'].extend([prototype, sibling])
    _, old = original_builder(payload)
    assert 'bronze.supplier' in old._graph['silver.unrelated_archive'].sources
    producer = connector(tmp_path, payload)
    service = DataService(tmp_path / 'state', connectors=[producer]); service.refresh(producer.name)
    report = call(CanonicalCompatibility(service), 'etl_lineage', table='silver.unrelated_archive')
    assert 'bronze.supplier' not in labels(report['upstream'])
    operation = next(n for n in producer.discover().nodes if n.name == 'Templated transformation')
    assert operation.properties[SIGNAL_KEY]['coverage']['unsupported']


def test_failed_reader_relationship_does_not_fabricate_successful_record_column_lineage(tmp_path):
    payload = json.loads(FIXTURE.read_text())
    group = payload['flowContents']['processGroups'][0]
    for connection in group['connections'][:2]:
        connection['selectedRelationships'] = ['failure']
    producer = connector(tmp_path, payload)
    service = DataService(tmp_path / 'state', connectors=[producer]); service.refresh(producer.name)
    adapter = CanonicalCompatibility(service)
    trace = call(adapter, 'etl_trace_column', table='silver.supplier_version', column='display_name')
    assert trace['column_lineage_status'] == 'unavailable'
    sql = call(adapter, 'etl_get_sql', table='silver.supplier_version')
    assert sql['expressions'] == []
    flow_id = next(n.id for n in producer.discover().nodes if n.name == 'Supplier normalization')
    flow = call(adapter, 'etl_inspect_flow', process_group=flow_id)
    failure_connections = [c for c in flow['connections'] if c.get('properties', {}).get('relationships') == ['failure']]
    assert len(failure_connections) == 2
    assert all(c['properties']['data_transfer'] is False for c in failure_connections)


def test_conflicting_inherited_controller_service_identity_is_not_silently_chosen(tmp_path):
    payload = json.loads(FIXTURE.read_text())
    inherited = deepcopy(payload['flowContents']['processGroups'][0]['controllerServices'][0])
    inherited['name'] = 'Different service with the same native identity'
    inherited['type'] = 'org.apache.nifi.dbcp.DifferentConnectionService'
    payload['flowContents']['controllerServices'].append(inherited)
    with pytest.raises(ValueError):
        connector(tmp_path, payload).discover()
