"""Differential storage/search tests against the retained reference algorithms.

Both sides use the same controlled data, identity and empty starting catalog.
Reference seed injection is disabled only in the fixture: the product deliberately
does not bootstrap historical business knowledge into a new workspace.
"""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import re
import sqlite3
import sys
import types

import pytest

from .helpers import load_module, load_server_functions
from harness.compat.auxiliary import CanonicalAuxiliary
from harness.access import SourceAccessPolicy
from harness.telemetry.context import TelemetryContext, context_scope
from harness.compat import LegacyBridge


def normalized(value):
    if isinstance(value, str):
        # Display timestamps and measured latency are not semantic differences.
        value = re.sub(r'\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?', '<timestamp>', value)
        value = re.sub(r'\d+(?:\.\d+)?\s*ms\b', '<latency>', value)
        return value
    if isinstance(value, dict):
        return {k: normalized(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalized(v) for v in value]
    return value


class ToolFacade:
    """Exercise real dispatch; positional adaptation exists only in this oracle fixture."""
    def __init__(self, adapter, actor='parity-reviewer'):
        self.adapter, self.actor = adapter, actor
    def __getattr__(self, name):
        def call(*values, **arguments):
            manifest = next(tool for tool in LegacyBridge.manifest() if tool['name'] == name)
            arguments = dict(zip([item['name'] for item in manifest['arguments']], values)) | arguments
            with context_scope(TelemetryContext(self.adapter.workspace, self.adapter.state_path, self.actor)):
                result = self.adapter.call(name, arguments)
            return result.data['text'] if result.ok else result
        return call


@pytest.fixture
def local_pair(tmp_path, monkeypatch):
    pair = []
    for variant in ('reference', 'current'):
        if variant == 'reference':
            km = load_module('knowledge_manager')
            annotations = load_module('annotation_store')
            logger = types.ModuleType(km.__package__ + '.mcp_logger')
            logger.log_sub_timing = lambda *args, **kwargs: None
            monkeypatch.setitem(sys.modules, logger.__name__, logger)
            index = load_module('column_index')
            monkeypatch.setattr(km, 'INITIAL_JOINS', [])
            monkeypatch.setattr(km, 'CURRENT_USER', 'parity-author')
            monkeypatch.setattr(annotations, 'CURRENT_USER', 'parity-author')
        else:
            from harness.knowledge import join_store as km, annotation_store as annotations
            from harness.data import catalog_index as index
        path = tmp_path / variant / 'catalog.sqlite3'
        with context_scope(TelemetryContext(tmp_path, path.parent, 'parity-author')):
            catalog = km.JoinCatalog(str(path))
            notes = annotations.AnnotationStore(str(path))
            columns = index.ColumnIndex(str(path))
            rows = [
                ('public', 'orders', 'customer_id', 'integer', 1, 'Identifiant client / Customer identifier', 'Commandes / Orders'),
                ('public', 'orders', 'amount', 'numeric', 2, 'Montant commande / Order amount', 'Commandes / Orders'),
                ('public', 'customers', 'id', 'integer', 1, 'Identifiant / Identifier', 'Clients / Customers'),
                ('public', 'customers', 'name', 'text', 2, 'Nom du client / Customer name', 'Clients / Customers'),
                ('public', 'customers', 'country_id', 'integer', 3, 'Pays / Country', 'Clients / Customers'),
                ('public', 'countries', 'id', 'integer', 1, 'Identifiant pays / Country identifier', 'Pays / Countries'),
            ]
            columns._ingest_db('dwh', columns._transform_rows('dwh', rows))
            catalog.add('public', 'orders', 'customer_id', 'public', 'customers', 'id', 'N:1', 0.95, context='sales')
            catalog.add('public', 'customers', 'country_id', 'public', 'countries', 'id', 'N:1', 0.9, context='sales')
            notes.add('table', 'dwh', 'public', 'warning', 'Historical orders include cancelled orders', table_name='orders')
            notes.add('column', 'dwh', 'public', 'rule', 'Amount is net of tax', table_name='orders', column_name='amount')
        columns = index.ColumnIndex(str(path))
        catalog = km.JoinCatalog(str(path))
        if variant == 'reference':
            preprod, errors = load_module('preprod'), load_module('errors')
            server = load_server_functions('reference', dict(catalog=catalog, annot_store=notes, col_index=columns,
                base_db=preprod.base_db, is_preprod=preprod.is_preprod, CURRENT_USER='parity-reviewer',
                format_block_error=errors.format_block_error))
        else:
            server = ToolFacade(CanonicalAuxiliary(None, tmp_path, path.parent, SourceAccessPolicy()))
        pair.append((server, path))
    return pair


LOCAL_CASES = [
    ('km_lookup', {'source_table': 'orders'}),
    ('km_list', {'schema': 'public', 'context': 'sales', 'min_confidence': 0.9}),
    ('km_stats', {}),
    ('km_find_path', {'source_table': 'orders', 'target_table': 'countries'}),
    ('km_health_report', {'only_unhealthy': False}),
    ('search_columns', {'query': 'montant', 'limit': 3}),
    ('search_columns', {'query': 'customer', 'db': 'dwh', 'schema': 'public', 'data_type': 'integer'}),
    ('column_index_stats', {}),
    ('search_columns_batch', {'queries': ['amount', {'query': 'customer', 'label': 'Customers', 'limit': 1}]}),
    ('doc_lookup', {'db': 'dwh', 'schema_name': 'public', 'table_name': 'orders'}),
    ('doc_search', {'query': 'tax'}),
    ('doc_search_batch', {'queries': ['tax', {'query': 'orders', 'category': 'warning'}]}),
    ('km_delete', {'join_id': 999}),
    ('doc_delete', {'annotation_id': 999}),
    ('doc_add', {'scope': 'column', 'db': 'dwh', 'schema_name': 'public', 'category': 'rule', 'content': 'Missing table'}),
    ('km_healthcheck', {'join_ids': 'not-an-id'}),
]


@pytest.mark.parametrize(('tool', 'arguments'), LOCAL_CASES, ids=[f'{n}-{i}' for i, (n, _) in enumerate(LOCAL_CASES)])
def test_local_tools_match_reference(local_pair, tool, arguments):
    if tool.endswith('_batch'):
        reference, modern = (server for server, _ in local_pair)
        result = modern.adapter.call(tool, arguments)
        assert result.ok
        assert len(result.data['data']['searches']) == len(arguments['queries'])
        for index, query in enumerate(arguments['queries']):
            args = {'query': query} if isinstance(query, str) else {k: v for k, v in query.items() if k != 'label'}
            oracle = getattr(reference, tool.removesuffix('_batch'))(**args)
            receipt = result.data['data']['searches'][index]
            for match in receipt['matches']:
                assert str(match.get('column_name') or match.get('content')) in oracle
        return
    reference, modern = (getattr(server, tool)(**arguments) for server, _ in local_pair)
    if not isinstance(modern, str):
        assert not modern.ok and modern.data['status'] in {'failed', 'unavailable', 'partial'}
        assert 'Erreur' in reference or 'erreur' in reference
        return
    results = [normalized(reference), normalized(modern)]
    if tool == 'column_index_stats':
        heading = "--- Construction de l'index (contenu) ---"
        disclosure = ('  indexed_at date le contenu indexé ; consulter methodology.catalog_freshness, '
                      'si disponible, pour la revalidation du catalogue.\n')
        assert results[1].count(heading) == 1 and results[1].count(disclosure) == 1
        # Only this reviewed display change differs; every value and all other
        # renderer output must still match the immutable recovered reference.
        results[1] = results[1].replace(heading, '--- Fraîcheur ---', 1).replace(disclosure, '', 1)
    assert results[0] == results[1]
    if tool == 'km_find_path':
        assert 'orders' in results[0] and 'countries' in results[0]
        assert 'Historical orders' in results[0]
    if tool == 'search_columns' and arguments['query'] == 'montant':
        assert 'amount' in results[0]


def test_catalog_and_annotations_mutations_persist_and_match(local_pair):
    outputs, rows = [], []
    for server, path in local_pair:
        calls = [server.km_add('public','orders','customer_id','public','customers','id','N:1'),
                 server.doc_add('column','dwh','public','alias','Revenue', 'orders','amount'),
                 server.doc_confirm(3), server.doc_confirm(3), server.doc_delete(1), server.km_delete(2)]
        outputs.append(normalized(calls))
        # Compare actual stored state, not only human-readable confirmations.
        with sqlite3.connect(path) as db:
            rows.append((db.execute('SELECT source_table,target_table,cardinality,created_by FROM join_catalog ORDER BY id').fetchall(),
                         db.execute('SELECT content,active,confirmations,confirmed_by FROM data_annotations ORDER BY id').fetchall()))
    assert outputs[0] == outputs[1]
    assert rows[0] == rows[1]
    assert len(rows[0][0]) == 1
    assert rows[0][1][-1][2] == 3  # Initial count plus two explicit confirmations.


def test_configured_source_name_is_accepted_for_catalog_writes(tmp_path):
    from harness.compat import LegacyBridge
    from harness.core import Registry, Runtime
    registry = Registry()
    bridge = LegacyBridge(tmp_path, {'warehouse': 'PARITY_UNUSED_DSN'})
    bridge.register(registry)
    runtime = Runtime(registry, grants=('legacy', 'legacy.write'))
    result = runtime.call('legacy.km_add', dict(source_schema='public', source_table='orders', source_column='customer_id',
        target_schema='public', target_table='customers', target_column='id', cardinality='N:1',
        source_db='warehouse', target_db='warehouse'), idempotency_key='custom-source')
    assert result.ok, result.to_dict()
    with sqlite3.connect(bridge.data_service.path) as db:
        assert db.execute('SELECT source_db,target_db FROM join_catalog').fetchall() == [('warehouse','warehouse')]


def test_healthcheck_without_database_configuration_is_failure_and_preserves_history(tmp_path):
    from harness.compat import LegacyBridge
    bridge = LegacyBridge(tmp_path)
    created = bridge.call('km_add', dict(source_schema='public', source_table='orders', source_column='customer_id',
        target_schema='public', target_table='customers', target_column='id', cardinality='N:1'),
        grants=('legacy.write',), idempotency_key='create-relationship')
    assert created.ok, created.to_dict()
    with sqlite3.connect(bridge.state_path / 'catalog.sqlite3') as connection:
        connection.execute("UPDATE join_catalog SET healthy=1,health_details='last known healthy',last_checked_at='2026-01-01'")
    result = bridge.call('km_healthcheck', {}, grants=('legacy.write',), idempotency_key='check-offline')
    assert not result.ok, result.to_dict()
    with sqlite3.connect(bridge.state_path / 'catalog.sqlite3') as connection:
        assert connection.execute('SELECT healthy,health_details,last_checked_at FROM join_catalog').fetchall() == [
            (1, 'last known healthy', '2026-01-01')]


def test_annotations_preserve_authorship_and_confirmation_across_workers(tmp_path, monkeypatch):
    from harness.compat import LegacyBridge
    monkeypatch.setattr('harness.compat.auxiliary.current_actor', lambda: 'fixture-author')
    bridge = LegacyBridge(tmp_path)
    created = bridge.call('doc_add', dict(scope='table',db='dwh',schema_name='public',category='warning',
        content='Fixture annotation',table_name='orders'), grants=('legacy.write',), idempotency_key='add-note')
    assert created.ok, created.to_dict()
    monkeypatch.setattr('harness.compat.auxiliary.current_actor', lambda: 'fixture-reviewer')
    reviewer_bridge = LegacyBridge(tmp_path)
    confirmed = reviewer_bridge.call('doc_confirm', {'annotation_id':1}, grants=('legacy.approve',),
                                      idempotency_key='confirm-note')
    assert confirmed.ok, confirmed.to_dict()
    replay = LegacyBridge(tmp_path).call('doc_confirm', {'annotation_id':1}, grants=('legacy.approve',),
                                         idempotency_key='confirm-note')
    assert replay.ok and replay.replayed
    with sqlite3.connect(bridge.state_path / 'catalog.sqlite3') as connection:
        assert connection.execute('SELECT created_by,confirmed_by,confirmations FROM data_annotations').fetchall() == [
            ('fixture-author', 'fixture-reviewer', 2)]
    lookup = reviewer_bridge.call('doc_lookup', {'db':'dwh','schema_name':'public','table_name':'orders'})
    assert lookup.ok and 'Fixture annotation' in lookup.data['text']
