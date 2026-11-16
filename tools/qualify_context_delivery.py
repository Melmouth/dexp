#!/usr/bin/env python3
"""Offline demonstration of the real ETL tools and progressive result delivery."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile

from harness import __version__
from harness.compat import LegacyBridge
from harness.context import TokenCounter
from harness.core import Registry, Result, Runtime
from harness.data import DataService
from harness.graph import Edge, GraphSnapshot, Node, Provenance
from harness.transports.mcp import make_server, result_wire_payload
from harness.transports.tool_names import named_input_schema, public_capabilities
from harness.transports.schema_compaction import compact_schema


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


class MetadataOnly:
    name = 'qualification'
    capabilities = frozenset({'discover'})

    def discover(self):
        raise AssertionError('No external discovery is permitted in this qualification')


async def qualify(root):
    from mcp.shared.memory import create_connected_server_and_client_session
    provenance = Provenance('fixture:context-delivery', method='declared')
    nodes = [Node(f'data://qualification/mart/table_{i:02}', 'dataset', f'table_{i:02}', 'mart',
        {'columns': [{'name': f'column_{j:02}', 'type': 'text', 'comment': 'Recorded column documentation.'}
                     for j in range(50)]}, provenance) for i in range(40)]
    sql = ('-- Définition déclarée ; aucun contrôle des données\n'
           + ('SELECT id, amount FROM mart.table_19;\n' * 3500)
           + '\nSELECT id FROM mart.table_19 WHERE NOT is_deleted AND valid_from <= posting_date;\n')
    operation = Node('etl://qualification/operations/transform', 'operation', 'transform',
        properties={'language': 'sql', 'expression': sql}, provenance=provenance)
    edges = [Edge(f'urn:qualification:lineage:{i}', nodes[i-1].id, nodes[i].id, 'lineage', provenance=provenance)
             for i in range(1, len(nodes))]
    edges += [Edge('urn:qualification:read', nodes[19].id, operation.id, 'reads', provenance=provenance),
              Edge('urn:qualification:write', operation.id, nodes[20].id, 'writes', provenance=provenance)]
    service = DataService(root/'catalog', connectors=[MetadataOnly()])
    service.ingest(GraphSnapshot('qualification', 'qualification-v1', '2026-01-01T00:00:00Z',
        tuple([*nodes, operation]), tuple(edges)).to_dict())
    registry = Registry()
    LegacyBridge(root, data_service=service).register(registry)
    runtime = Runtime(registry, root/'journal.sqlite3', grants=('read', 'legacy'))
    counter = TokenCounter()
    contracts = public_capabilities(registry.describe())
    original = [{'name': item['mcp_tool_name'], 'inputSchema': named_input_schema(item['input_schema'])}
                for item in contracts]
    compact = [{**item, 'inputSchema': compact_schema(item['inputSchema'])} for item in original]
    server = make_server(runtime)
    reader_calls = 0
    max_page_tokens = 0

    async with create_connected_server_and_client_session(server) as client:
        async def call(name, args):
            nonlocal reader_calls, max_page_tokens
            response = await client.call_tool(name, args)
            value = response.structuredContent or json.loads(response.content[0].text)
            if not value.get('ok'):
                raise AssertionError({'name': name, 'error': value.get('error')})
            estimate = counter.count(response.model_dump(exclude_none=True)).value
            if name == 'harness_read_result':
                reader_calls += 1
                max_page_tokens = max(max_page_tokens, estimate)
            return value

        lineage = await call('etl_lineage', {'table': nodes[20].id, 'max_depth': 25})
        raw_lineage = runtime.store.get_call(lineage['call_id'])['result']['data']
        graph_nodes = {node['id'] for direction in ('upstream', 'downstream')
                       for node in raw_lineage[direction]['nodes']}
        graph_edges = {edge['id'] for direction in ('upstream', 'downstream')
                       for edge in raw_lineage[direction]['edges']}
        assert graph_nodes == {node.id for node in [*nodes, operation]}
        assert graph_edges == {edge.id for edge in edges}
        assert not raw_lineage['truncated'] and raw_lineage['mermaid'].startswith('flowchart LR')
        found=await call('etl_search_sql',{'pattern':'is_deleted'})
        raw_search=runtime.store.get_call(found['call_id'])['result']['data']
        contexts=raw_search['matches'][0]['match_context']
        assert len(contexts)==1 and contexts[0]['match_start']==sql.index('is_deleted')
        assert contexts[0]['match_start']>32768 and 'NOT is_deleted' in contexts[0]['sql']
        assert len(contexts[0]['sql'])<=1024
        inspected = await call('etl_inspect_processor', {'processor_id': operation.id})
        full = runtime.store.get_call(inspected['call_id'])['result']
        assert full['data']['expressions'][0]['sql'] == sql
        assert inspected['delivery']['complete'] is False
        parts, offset = [], 0
        while offset is not None:
            page = await call('harness_read_result', {'result_id': inspected['call_id'],
                'view_sha256': inspected['delivery']['view_sha256'],
                'path': '/data/expressions/0/sql', 'offset': offset, 'limit': 16384})
            part = page['data']
            assert not part['source_reexecuted'] and not part['freshness_rechecked']
            parts.append(part['content'])
            offset = part['next_offset']
        reconstructed = ''.join(parts)
        assert reconstructed == sql
        business = [row for row in runtime.store._connection.execute('SELECT capability FROM calls').fetchall()
                    if row['capability'] in ('legacy.etl_lineage', 'legacy.etl_inspect_processor','legacy.etl_search_sql')]
        assert len(business) == 3
        limit = runtime.result_delivery._limit()
        assert max_page_tokens <= limit
        full_wire = counter.count(result_wire_payload(Result.from_dict(full)))
        initial_wire = counter.count(result_wire_payload(Result.from_dict(inspected)))
        report = {'schema_version': 1, 'product_version':__version__, 'status': 'passed',
            'scope':'Real MCP and original ETL tools over declared local synthetic metadata; no live model or customer source.',
            'evidence_kind': 'real_tools_with_synthetic_declared_metadata',
            'external_source_connections': 0, 'paid_model_calls': 0,
            'schemas': {'tools': len(original), 'original_bytes': len(encoded(original)),
                'compact_bytes': len(encoded(compact)), 'original_estimated_tokens': counter.count(original).value,
                'compact_estimated_tokens': counter.count(compact).value},
            'lineage': {'datasets': 40, 'nodes_preserved': len(graph_nodes), 'edges_preserved': len(graph_edges),
                'recorded_columns': 2000, 'mermaid': True, 'graph_truncated': False,
                'columns_on_explicit_inspection': True},
            'relevant_sql_context': {'match_start':contexts[0]['match_start'],
                'excerpt_characters':len(contexts[0]['sql']), 'original_characters':len(sql),
                'match_beyond_initial_preview':True, 'exact_unicode_source_offsets':True,
                'complete_source_continuation':contexts[0]['inspect_match']['tool']},
            'large_result': {'sql_characters': len(sql), 'full_wire_estimated_tokens': full_wire.value,
                'initial_wire_estimated_tokens': initial_wire.value, 'single_result_limit': limit,
                'max_page_wire_estimated_tokens': max_page_tokens, 'reader_calls': reader_calls,
                'sha256': hashlib.sha256(reconstructed.encode()).hexdigest(),
                'full_sql_reconstructed_exactly': True, 'business_tool_executions': len(business),
                'source_observation_time_unchanged': True},
            'token_accounting': {'method': full_wire.method, 'exact': full_wire.exact,
                'provider_usage_observed': False, 'model_tokens_consumed': 0,
                'note': 'Conservative local estimate, not a model-tokenizer measurement; counts both MCP representations.'}}
    runtime.store.close()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='harness-context-qualification-') as directory:
        report = asyncio.run(qualify(Path(directory)))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
