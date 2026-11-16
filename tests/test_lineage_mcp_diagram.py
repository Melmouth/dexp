"""Automatic ETL traversal reaches the named MCP with its reusable Mermaid graph."""
import json

import pytest

pytest.importorskip('mcp')
from starlette.testclient import TestClient

from harness.compat import LegacyBridge
from harness.core import Registry, Runtime
from harness.data import DataService
from harness.graph import Edge, GraphSnapshot, Node, Provenance
from harness.transports.mcp import make_server
from mcp_protocol import initialize, rpc_result


TOKEN = 'lineage-diagram-local-fixture-token-123456789'
HEADERS = {'Accept': 'application/json, text/event-stream', 'Authorization': 'Bearer ' + TOKEN}


class MetadataOnly:
    name = 'fixture'
    capabilities = frozenset({'discover'})

    def discover(self):
        pytest.fail('Lineage reads must not refresh an external source')


def test_named_mcp_returns_automatic_graph_and_mermaid_without_measurements(tmp_path):
    provenance = Provenance('fixture:approved-etl-export', method='declared')
    raw, lookup, silver, gold, unrelated = [
        Node(f'data://fixture/{namespace}/{name}', 'dataset', name, namespace,
             provenance=provenance)
        for namespace, name in [('raw', 'orders'), ('raw', 'customers'),
                                ('silver', 'orders'), ('gold', 'orders'), ('gold', 'unrelated')]]
    clean = Node('etl://fixture/operations/clean', 'operation', 'clean', provenance=provenance)
    publish = Node('etl://fixture/operations/publish', 'operation', 'publish', provenance=provenance)
    edges = [Edge(f'urn:fixture:edge:{index}', left.id, right.id, kind, provenance=provenance)
             for index, (left, right, kind) in enumerate([
                 (raw, clean, 'reads'), (lookup, clean, 'reads'), (clean, silver, 'writes'),
                 (silver, publish, 'reads'), (publish, gold, 'writes'),
                 (unrelated, gold, 'join')])]
    snapshot = GraphSnapshot('fixture', 'fixture-lineage-revision', '2026-01-01T00:00:00Z',
                             (raw, lookup, silver, gold, unrelated, clean, publish), tuple(edges))
    service = DataService(tmp_path / 'catalog', connectors=[MetadataOnly()])
    service.ingest(snapshot.to_dict())
    registry = Registry()
    LegacyBridge(tmp_path, data_service=service).register(registry)
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite3', grants=('read', 'legacy'))
    server = make_server(runtime, transport='streamable-http', token=TOKEN)
    try:
        with TestClient(server.streamable_http_app(), base_url='http://127.0.0.1:8000') as client:
            initialize(client, HEADERS)

            def request(method, params):
                response = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1,
                    'method': method, 'params': params}, headers=HEADERS)
                return rpc_result(response)

            names = {item['name'] for item in request('tools/list', {})['tools']}
            assert {'etl_lineage', 'etl_trace_data'} <= names
            assert 'data_lineage' not in names
            for name in ('etl_lineage', 'etl_trace_data'):
                envelope = request('tools/call', {'name': name, 'arguments': {'table': silver.id}})
                assert envelope.get('isError') is False
                result = envelope.get('structuredContent') or json.loads(envelope['content'][0]['text'])
                assert result['ok'] and result['evidence_ids']
                report = result['data']
                if result.get('delivery',{}).get('complete') is False:
                    for field in ('upstream','downstream','mermaid','graph_observations'):
                        offset,restored=0,None
                        while offset is not None:
                            page=request('tools/call',{'name':'harness_read_result','arguments':{
                                'result_id':result['call_id'],'path':'/data/'+field,'offset':offset,
                                'view_sha256':result['delivery']['view_sha256']}})['structuredContent']
                            assert page['ok'] and not page['data'].get('content_deferred')
                            piece=page['data']['content']
                            if restored is None:
                                restored={} if isinstance(piece,dict) else ''
                            if isinstance(piece,dict):
                                restored.update(piece)
                            else:
                                restored+=piece
                            offset=page['data']['next_offset']
                        report[field]=restored
                assert report['tool'] == name and report['format'] == 'canonical_graph'
                assert not report['truncated']
                assert {node['id'] for node in report['upstream']['nodes']} == {
                    raw.id, lookup.id, clean.id, silver.id}
                assert {node['id'] for node in report['downstream']['nodes']} == {
                    silver.id, publish.id, gold.id}
                diagram = report['mermaid']
                assert diagram.startswith('flowchart LR\n') and '```' not in diagram
                assert all(label in diagram for label in (
                    'raw.orders', 'raw.customers', 'silver.orders', 'gold.orders', 'clean', 'publish'))
                assert 'unrelated' not in diagram and '-->|join|' not in diagram
                assert diagram.count('-->') == 5
                assert len(report['graph_observations']) == 1
                assert report['upstream']['depth_unit'] == 'dataset_hops'
    finally:
        runtime.store.close()
