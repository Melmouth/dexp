"""Canonical reads retain historical knowledge without loading its writer layer."""
from __future__ import annotations

import builtins
import json
import sqlite3

import pytest

from harness.compat.catalog_bridge import SharedCatalog
from harness.knowledge import annotation_store
from harness.data import DataService, Source
from harness.telemetry.context import TelemetryContext, context_scope
from harness.data.knowledge_read_model import annotations_for_resources


SOURCE = 'data://business/main/orders'
TARGET = 'data://business/main/suppliers'


@pytest.fixture
def historical_catalog(tmp_path):
    source = tmp_path / 'source.sqlite3'
    with sqlite3.connect(source) as db:
        db.executescript('CREATE TABLE orders(id INTEGER,supplier_id INTEGER,org TEXT);'
                         'CREATE TABLE suppliers(id INTEGER,org TEXT,valid_from TEXT,valid_to TEXT,deleted BOOLEAN);')
    service = DataService(tmp_path / 'catalog', [Source('business', 'sqlite', str(source))])
    service.refresh('business')
    SharedCatalog(service).install()
    store = annotation_store.AnnotationStore(str(service.path), sources=service.sources)
    with context_scope(TelemetryContext(service.workspace, service.workspace, actor_id='fixture-author')):
        store.add('schema', 'business', 'main', 'rule', 'Keep the effective business period')
        store.add('column', 'business', 'main', 'warning', 'Preserve the organisation key',
                  table_name='orders', column_name='org')
    return service


def test_reopened_catalog_retains_all_scopes_and_approval_without_importing_compat(historical_catalog, monkeypatch):
    service = historical_catalog
    expected = service.investigate(SOURCE, measure='never')
    notes = expected['annotations']
    assert {(item['scope'], item['column_name']) for item in notes} == {('schema', ''), ('column', 'org')}
    assert all(item['status'] == 'proposed' and item['legacy_annotation_id'] is not None for item in notes)
    assert all('confirmations' in item and 'confirmed_by' in item and 'created_by' in item for item in notes)
    assert {item['created_by'] for item in notes} == {'fixture-author'}

    original = builtins.__import__

    def without_compat(name, *args, **kwargs):
        if name == 'harness.compat' or name.startswith('harness.compat.'):
            raise AssertionError('Canonical catalog reads must not load the compatibility writers')
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', without_compat)
    reopened = DataService(service.workspace, list(service.sources.values()))
    assert reopened.investigate(SOURCE, measure='never') == expected
    simple = reopened.relate(SOURCE, TARGET, 'join', 'Preserved native declaration',
                             {'columns': ['supplier_id', 'id']})
    assert reopened.relate(SOURCE, TARGET, 'join', 'Same reviewed relationship',
                           {'columns': ['supplier_id', 'id']})['id'] == simple['id']


def test_investigation_reads_annotations_once_without_dropping_projected_columns(historical_catalog, monkeypatch):
    service = historical_catalog
    statements = []
    original = service._connect

    from contextlib import contextmanager

    @contextmanager
    def traced():
        with original() as connection:
            connection.set_trace_callback(statements.append)
            yield connection

    monkeypatch.setattr(service, '_connect', traced)
    result = service.investigate(SOURCE, measure='never')
    assert len(result['annotations']) == 2
    reads = [sql for sql in statements if 'FROM annotations' in sql]
    assert len(reads) == 1
    assert 'shared_annotation_map' in reads[0]
    assert next(item for item in result['annotations'] if item['scope'] == 'column')['column_name'] == 'org'


def test_read_projection_batches_deduplicates_and_does_not_silence_broken_history(historical_catalog):
    service = historical_catalog
    with service._connect() as connection:
        expected = annotations_for_resources(connection, [SOURCE])
        assert annotations_for_resources(connection, []) == []
        assert annotations_for_resources(connection, [SOURCE] * 805) == expected
        connection.execute('DROP VIEW shared_resource_scope')
        with pytest.raises(sqlite3.OperationalError, match='shared_resource_scope'):
            annotations_for_resources(connection, [SOURCE])


@pytest.mark.parametrize('change', [
    {'conditions': {'deleted': False}},
    {'conditions': {'organisation': 'second-organisation'}},
    {'temporal': {'start': 'valid_from', 'end': 'valid_to', 'end_inclusive': False}},
    {'null_semantics': 'nulls_distinct'},
    {'columns': [['supplier_id', 'id'], ['org', 'org']]},
])
def test_old_complex_identity_is_reused_only_for_exact_semantics(historical_catalog, change):
    service = historical_catalog
    original = {'columns': ['supplier_id', 'id'], 'conditions': {'organisation': 'first-organisation'},
                'temporal': {'start': 'valid_from', 'end': 'valid_to', 'end_inclusive': True},
                'null_semantics': 'nulls_equal'}
    first = service.relate(SOURCE, TARGET, 'join', 'Historical complete definition', original)
    with service._connect() as connection:
        connection.execute('UPDATE relations SET identity=? WHERE id=?', ('pre-upgrade-pair-identity', first['id']))
    same = service.relate(SOURCE, TARGET, 'join', 'Reviewed historical definition', original)
    assert same['id'] == first['id']
    altered = {**original, **change}
    second = service.relate(SOURCE, TARGET, 'join', 'Separate business conditions', altered)
    assert second['id'] != first['id']
    with service._connect() as connection:
        rows = [dict(row) for row in connection.execute('SELECT * FROM relations ORDER BY id')]
        assert len(rows) == 2
        assert json.loads(next(row for row in rows if row['id'] == first['id'])['details_json']) == original
        assert json.loads(next(row for row in rows if row['id'] == second['id'])['details_json']) == altered
        assert connection.execute('SELECT count(*) FROM join_catalog').fetchone()[0] == 0
