"""Opt-in PostgreSQL qualification; use a disposable operator-provided database."""
import os
import uuid

import pytest

from harness.compat.canonical import CanonicalCompatibility
from harness.connectors import SqlConnector
from harness.data import DataService
from harness.data.sources import Source


@pytest.fixture
def database(monkeypatch):
    dsn = os.environ.get('HARNESS_TEST_VIEW_SQL_DSN')
    if not dsn:
        pytest.skip('Set HARNESS_TEST_VIEW_SQL_DSN to an explicitly provisioned disposable PostgreSQL')
    psycopg2 = pytest.importorskip('psycopg2')
    from psycopg2 import sql
    token = uuid.uuid4().hex[:12]
    schema, role = 'views_' + token, 'reader_' + token
    connection = psycopg2.connect(dsn)
    connection.autocommit = True
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
            cursor.execute(sql.SQL('CREATE ROLE {} LOGIN').format(sql.Identifier(role)))
            cursor.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(schema)))
            cursor.execute('CREATE TABLE orders (id integer PRIMARY KEY, amount numeric)')
            cursor.execute('INSERT INTO orders VALUES (1, 12.50)')
            cursor.execute('CREATE VIEW report AS SELECT id, amount FROM orders WHERE amount > 0')
            cursor.execute('CREATE MATERIALIZED VIEW materialized_report AS SELECT id FROM orders')
            cursor.execute('CREATE VIEW constant_report AS SELECT 1 AS one')
            cursor.execute('CREATE VIEW hidden_report AS SELECT 2 AS two')
            cursor.execute('CREATE VIEW "résumé / achats" AS SELECT id FROM orders')
            cursor.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(role)))
            cursor.execute(sql.SQL('GRANT SELECT ON orders, report, materialized_report, constant_report, "résumé / achats" TO {}')
                           .format(sql.Identifier(role)))
        from psycopg2.extensions import make_dsn
        monkeypatch.setenv('HARNESS_VIEW_SQL_READER_DSN', make_dsn(dsn, user=role))
        connector = SqlConnector(Source('warehouse', 'postgres', 'HARNESS_VIEW_SQL_READER_DSN', schema=schema),
                                 include_view_sql=True)
        yield connector, connection, schema
    finally:
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))
            cursor.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(role)))
        connection.close()


def test_real_view_definitions_rights_qualified_names_and_materialized_metadata(database, tmp_path):
    connector, _, schema = database
    observation = connector.discover()
    operations = [node for node in observation.nodes if node.kind == 'operation']
    assert len(operations) == 4
    assert not any(node.name == 'hidden_report' for node in observation.nodes)
    report = next(node for node in operations if node.name == 'report')
    expression = report.properties['expressions'][0]['expression']
    assert schema + '.orders' in expression
    assert 'amount >' in expression
    assert any(node.id.endswith('/r%C3%A9sum%C3%A9%20%2F%20achats') for node in operations)
    materialized = next(node for node in operations if node.name == 'materialized_report')
    assert 'execution' not in materialized.properties['urn:harness:signal:1']
    constant = next(node for node in operations if node.name == 'constant_report')
    assert not any(edge.kind == 'reads' and edge.target == constant.id for edge in observation.edges)
    service = DataService(tmp_path / 'catalog', connectors=[connector])
    service.ingest(observation.to_dict())
    result = CanonicalCompatibility(service).call('etl_get_sql', {'table': f'data://warehouse/{schema}/report'})
    assert result.ok, result.to_dict()
    assert result.data['expressions'][0]['sql'] == expression
    assert not result.data['expressions'][0]['source_sql_executed']


def test_real_replace_and_drop_update_current_observation(database, tmp_path):
    connector, connection, schema = database
    service = DataService(tmp_path / 'catalog', connectors=[connector])
    service.refresh('warehouse')
    adapter = CanonicalCompatibility(service)
    args = {'table': f'data://warehouse/{schema}/report'}
    original = adapter.call('etl_get_sql', args).data['expressions'][0]
    with connection.cursor() as cursor:
        cursor.execute('CREATE OR REPLACE VIEW report AS SELECT id, amount FROM orders WHERE amount > 10')
    service.refresh('warehouse')
    replacement = adapter.call('etl_get_sql', args).data['expressions'][0]
    assert replacement['sha256'] != original['sha256']
    assert replacement['snapshot_id'] != original['snapshot_id']
    with connection.cursor() as cursor:
        cursor.execute('DROP VIEW report')
    service.refresh('warehouse')
    assert not adapter.call('etl_get_sql', args).ok
    assert not adapter.call('etl_inspect_processor', {'processor_id': original['operation_id']}).ok
