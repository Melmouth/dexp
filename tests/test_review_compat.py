"""Regression cases found through independent adversarial review."""
import socket
import sqlite3

import pytest

from harness.compat import LegacyBridge
from harness.data import DataService, Source


@pytest.mark.parametrize(('name', 'arguments'), [
    ('execute_sql', {'sql': 'SELECT * FROM orders', 'db': 'review'}),
    ('profile_table', {'schema': 'main', 'table': 'orders', 'db': 'review'}),
    ('execute_sql_batch', {'queries': [{'sql': 'SELECT * FROM orders', 'label': 'probe'}], 'db': 'review'}),
])
def test_sql_failure_inside_report_is_not_reported_as_success(tmp_path, monkeypatch, name, arguments):
    def forbidden(*args, **kwargs):
        raise AssertionError('A failed local query must never fall back to a network source')
    monkeypatch.setattr(socket, 'socket', forbidden)
    source = tmp_path / 'source.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE orders(id INTEGER)')
    service = DataService(tmp_path / 'catalog', [Source('review', 'sqlite', str(source))])
    service.refresh('review')
    with sqlite3.connect(source) as db:
        db.execute('DROP TABLE orders')
    bridge = LegacyBridge(tmp_path / 'client', data_service=service)
    result = bridge.call(name, arguments)
    assert not result.ok
    assert result.evidence_ids
    if name == 'profile_table':
        assert result.error.code == 'profile_failed'
        assert result.data is None  # No fabricated count or successful measurement.
        # Metadata remain separately available even when physical reads fail.
        metadata = bridge.call('doc_lookup', {'db': 'review', 'schema_name': 'main', 'table_name': 'orders'})
        assert metadata.ok
        assert service.describe('data://review/main/orders')['metadata']['name'] == 'orders'
        return
    assert result.error.code == 'query_execution_failed'
    # Failures retain their actual typed blocks, including in a batch. They
    # remain failures rather than being collapsed into an opaque empty value.
    receipt = result.data
    assert receipt['format'] == 'tool_result' and receipt['tool'] == name
    assert receipt.get('text', '') == ''
    assert receipt['status'] == 'failed'
    assert receipt['blocks'] and all(block['status'] == 'failed' for block in receipt['blocks'])
    assert all(block['rows'] == [] and block['error']['code'] == 'query_execution_failed'
               for block in receipt['blocks'])
    assert receipt['meta']['coverage']['completed_queries'] == 0
    assert receipt['meta']['coverage']['requested_queries'] == 1
    assert receipt['meta']['claim_availability']['claims']['observation'] is False
    assert any(error['code'] == 'query_execution_failed' for error in receipt['meta']['errors'])


def test_unconfigured_etl_is_failed_without_network(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Unconfigured ETL must not open a source connection')
    monkeypatch.setattr(socket, 'socket', forbidden)
    result = LegacyBridge(tmp_path).call('etl_lineage', {'table': 'public.orders'})
    assert not result.ok
    assert result.error.code == 'connector_runtime_required'


def test_empty_catalog_is_valid_observation(tmp_path):
    result = LegacyBridge(tmp_path).call('km_stats', {})
    assert result.ok, result.to_dict()
    assert 'Total : 0' in result.data['text']


@pytest.mark.parametrize(('name', 'arguments'), [
    ('execute_sql', {'sql': 'SELECT 1'}),
    ('profile_table', {'schema': 'public', 'table': 'orders'}),
    ('execute_sql_batch', {'queries': [{'sql': 'SELECT 1'}]}),
])
def test_unconfigured_runtime_cannot_use_inherited_deployment_dsn(tmp_path, monkeypatch, name, arguments):
    def forbidden(*args, **kwargs):
        raise AssertionError('An unconfigured runtime must not try inherited credentials')
    monkeypatch.setattr(socket, 'socket', forbidden)
    monkeypatch.setenv('HLK_DWH_URL', 'invalid inherited DSN')
    result = LegacyBridge(tmp_path).call(name, arguments)
    assert not result.ok
    assert result.error.code == 'connector_runtime_required'
