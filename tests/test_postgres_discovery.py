"""Catalog discovery tests inject read-only cursors; no network is contacted."""
from contextlib import contextmanager
import sqlite3

import pytest

from harness.connectors import SqlConnector, default_registry
from harness.connectors import postgres
from harness.data.sources import Source
from harness.graph import GraphStore


RELATIONS = [
    ('customers', 'r', 'tenant_id', 'integer', False, True, 1, None, None),
    ('customers', 'r', 'customer_id', 'integer', False, True, 2, None, None),
    ('orders', 'r', 'tenant_id', 'integer', False, True, 1, None, None),
    ('orders', 'r', 'order_id', 'integer', False, True, 2, None, None),
    ('orders', 'r', 'customer_id', 'integer', True, False, None, None, None),
    ('report', 'v', 'order_id', 'integer', True, False, None, None, None),
]
FOREIGN_KEYS = [('orders_customer_fk', 'orders', 'public', 'customers',
                 ['tenant_id', 'customer_id'], ['tenant_id', 'customer_id'], True, 's', 'a', 'a')]


def install_catalog(monkeypatch, *, relations=None, foreign_keys=None, views=None):
    queries = []
    data = {postgres.RELATIONS_SQL: RELATIONS if relations is None else relations,
            postgres.FOREIGN_KEYS_SQL: FOREIGN_KEYS if foreign_keys is None else foreign_keys,
            postgres.VIEW_DEPENDENCIES_SQL: [('report', 'public', 'orders')] if views is None else views}
    class Cursor:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def execute(self, sql, parameters=()):
            queries.append((sql, parameters))
            self.rows = data.get(sql, [])
        def fetchmany(self, limit):
            return self.rows[:limit]
        def fetchone(self):
            return (True,)
    class Connection:
        def cursor(self):
            return Cursor()
    @contextmanager
    def connect(source):
        queries.append(('CONNECT', source.name))
        yield Connection()
    monkeypatch.setattr(Source, 'connect', connect)
    return queries


def test_primary_composite_foreign_keys_and_view_dependencies_are_observed_atomically(tmp_path, monkeypatch):
    queries = install_catalog(monkeypatch)
    connector = SqlConnector(Source('warehouse', 'postgres', 'UNSET_DSN'))
    snapshot = connector.discover()
    assert sum(sql == 'CONNECT' for sql, _ in queries) == 1
    assert queries[1][0] == 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY'
    assert all(params == ('public',) for sql, params in queries[2:])
    orders = next(n for n in snapshot.nodes if n.id == 'data://warehouse/public/orders')
    assert orders.properties['primary_key'] == ('tenant_id', 'order_id')
    assert [c['primary_key'] for c in orders.properties['columns']] == [True, True, False]
    joins = [e for e in snapshot.edges if e.kind == 'join']
    assert len(joins) == 1
    assert joins[0].source == 'data://warehouse/public/orders'
    assert joins[0].target == 'data://warehouse/public/customers'
    assert joins[0].to_dict()['properties']['column_pairs'] == [
        {'source': 'tenant_id', 'target': 'tenant_id'}, {'source': 'customer_id', 'target': 'customer_id'}]
    assert joins[0].provenance.method == 'observed'
    lineage = [e for e in snapshot.edges if e.kind == 'lineage']
    assert [(e.source, e.target) for e in lineage] == [
        ('data://warehouse/public/orders', 'data://warehouse/public/report')]
    store = GraphStore(tmp_path / 'graph.sqlite3')
    assert store.ingest(snapshot)
    assert all(e.kind not in {'reads', 'writes'} for e in snapshot.edges)


def test_cross_schema_references_use_explicit_alias_and_keep_observed_stub(tmp_path, monkeypatch):
    foreign_keys = [('orders_customer_fk', 'orders', 'crm', 'customer keys',
                     ['tenant_id', 'customer_id'], ['tenant_id', 'id'], False, 's', 'a', 'a')]
    install_catalog(monkeypatch, foreign_keys=foreign_keys, views=[('report', 'crm', 'customer keys')])
    connector = SqlConnector(Source('warehouse', 'postgres', 'UNSET_DSN'), schema_sources={'crm': 'customers'})
    snapshot = connector.discover()
    target = next(n for n in snapshot.nodes if n.id == 'data://customers/crm/customer%20keys')
    assert target.properties == {}  # A dependency observes identity, not remote columns.
    assert any(e.kind == 'join' and e.target == target.id for e in snapshot.edges)
    assert any(e.kind == 'lineage' and e.source == target.id for e in snapshot.edges)
    assert GraphStore(tmp_path / 'graph.sqlite3').ingest(snapshot)


def test_unmapped_schema_is_explicit_unresolved_metadata_without_fabricated_alias(monkeypatch):
    install_catalog(monkeypatch, views=[('report', 'unknown', 'upstream')], foreign_keys=[
        ('external_fk', 'orders', 'unknown', 'keys', ['tenant_id'], ['id'], True, 's', 'a', 'a')])
    snapshot = SqlConnector(Source('warehouse', 'postgres', 'UNSET_DSN')).discover()
    assert all(n.namespace == 'public' for n in snapshot.nodes)
    assert not any(e.kind in {'join', 'lineage'} for e in snapshot.edges)
    orders = next(n for n in snapshot.nodes if n.id == 'data://warehouse/public/orders')
    assert orders.properties['unresolved_dependencies'][0]['reason'] == 'missing_schema_source_mapping'
    assert orders.properties['unresolved_dependencies'][0]['target_schema'] == 'unknown'


@pytest.mark.parametrize('schema_sources', [[], {'public': 'other'}, {'': 'target'}, {'crm': 'not an alias'}])
def test_invalid_schema_mapping_rejected_before_connect(tmp_path, monkeypatch, schema_sources):
    def forbidden(*args, **kwargs):
        raise AssertionError('Unexpected connection')
    monkeypatch.setattr(Source, 'connect', forbidden)
    with pytest.raises(ValueError):
        default_registry().create('warehouse', {'driver': 'postgres', 'location': 'UNSET_DSN',
                                               'schema_sources': schema_sources}, tmp_path)


def test_discovery_failure_propagates_without_partial_snapshot(monkeypatch):
    @contextmanager
    def broken(source):
        raise RuntimeError('catalog unavailable')
        yield
    monkeypatch.setattr(Source, 'connect', broken)
    with pytest.raises(RuntimeError, match='catalog unavailable'):
        SqlConnector(Source('warehouse', 'postgres', 'UNSET_DSN')).discover()


def test_sql_profile_still_uses_source_measurement_contract(monkeypatch):
    calls = []
    monkeypatch.setattr(Source, 'columns', lambda self, table: [
        {'name': 'id', 'type': 'integer', 'nullable': False},
        {'name': 'amount', 'type': 'numeric', 'nullable': True}])
    def query(self, sql, parameters=(), limit=100):
        calls.append((sql, limit))
        return {'rows': [[3, 3, 2]]}
    monkeypatch.setattr(Source, 'query', query)
    connector = SqlConnector(Source('warehouse', 'postgres', 'UNSET_DSN'))
    assert connector.profile('data://warehouse/public/orders')['non_null'] == {'id': 3, 'amount': 2}
    assert calls == [('SELECT COUNT(*), COUNT("id"), COUNT("amount") FROM "public"."orders"', 1)]


def test_observed_bilingual_comments_roundtrip_to_graph_catalog_and_search(tmp_path, monkeypatch):
    from harness.data import DataService
    table_comment = '[FR] Répertoire fournisseurs [EN] Supplier directory'
    column_comment = '[FR] Date d’échéance [EN] Renewal date'
    queries = install_catalog(monkeypatch, relations=[
        ('entities', 'r', 'renewal', 'date', True, False, None, table_comment, column_comment),
        ('empty_relation', 'r', None, None, None, False, None, 'Uncatalogued details', None),
    ], foreign_keys=[], views=[])
    connector = SqlConnector(Source('warehouse', 'postgres', 'UNSET_DSN'))
    snapshot = connector.discover()
    assert 'pg_catalog.obj_description' in postgres.RELATIONS_SQL
    assert 'pg_catalog.col_description' in postgres.RELATIONS_SQL
    assert sum(sql == 'CONNECT' for sql, _ in queries) == 1
    table = next(node for node in snapshot.nodes if node.id == 'data://warehouse/public/entities')
    column = next(node for node in snapshot.nodes if node.id == 'column://warehouse/public/entities/renewal')
    assert table.properties['comment'] == table_comment
    assert table.properties['columns'][0]['comment'] == column_comment
    assert column.properties['comment'] == column_comment
    service = DataService(tmp_path / 'catalog', connectors=[connector])
    service.ingest(snapshot.to_dict())
    for query in ('fournisseurs', 'Supplier', 'échéance', 'echeance', 'Renewal'):
        found = service.search(query)['matches']
        assert any(row['dataset'] == table.id for row in found)
    inspected = service.investigate(table.id, measure='never')
    assert inspected['metadata']['properties']['comment'] == table_comment
    assert inspected['metadata']['properties']['columns'][0]['comment'] == column_comment
    assert inspected['profile']['status'] == 'not_requested'
    from harness.compat.column_projection import install_column_projection
    from harness.data.catalog_index import ColumnIndex
    with sqlite3.connect(service.path) as db:
        db.execute('BEGIN')
        install_column_projection(db)
        projected = db.execute('''SELECT table_comment,column_comment,comment_fr,comment_en
            FROM column_metadata WHERE db='warehouse' AND table_name='entities' AND column_name='renewal' ''').fetchone()
    assert projected == (table_comment, column_comment, 'Date d’échéance', 'Renewal date')
    legacy_index = ColumnIndex(str(service.path))
    for query in ('fournisseur', 'Supplier', 'échéance', 'Renewal'):
        text = legacy_index.search(query, db='warehouse')
        assert 'entities' in text and 'renewal' in text
    assert sum(sql == 'CONNECT' for sql, _ in queries) == 1
