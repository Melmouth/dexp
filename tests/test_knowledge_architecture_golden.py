"""Replay the installed 0.6.1 behavior across catalog architecture changes."""
from __future__ import annotations

from itertools import count
import json
import os
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import pytest

from harness.compat.canonical import CanonicalCompatibility
from harness.compat.catalog_bridge import SharedCatalog
from harness.data import DataService
from harness.data.annotations import ANNOTATION_CATEGORIES
from harness.graph import Edge, GraphSnapshot, Node, Provenance


FIXTURE = Path(__file__).parent / 'fixtures/architecture/knowledge-lineage-0.6.1.json'
STAMP = '2026-01-01T12:00:00+00:00'


def catalog_behavior(root):
    """Deterministic synthetic observations; traversal cannot contact a source."""
    provenance = Provenance('fixture:architecture-golden', method='declared')

    def dataset(namespace, name, columns):
        return Node(f'data://warehouse/{namespace}/{name}', 'dataset', name, namespace,
                    properties={'columns': [{'name': column, 'type': 'text'} for column in columns],
                                'description': 'Fournisseurs et commandes par organisation'},
                    provenance=provenance)

    orders = dataset('raw', 'orders', ['id', 'supplier_id', 'organisation_id', 'ordered_at'])
    suppliers = dataset('raw', 'suppliers', ['id', 'organisation_id', 'valid_from', 'valid_to', 'deleted'])
    silver = dataset('silver', 'suppliers', ['id', 'organisation_id', 'valid_from', 'valid_to', 'deleted'])
    gold = dataset('gold', 'supplier_orders', ['id', 'supplier_id'])
    normalize, aggregate, feedback = [Node(f'urn:operation:{name}', 'operation', name,
        properties={'expression': expression}, provenance=provenance) for name, expression in (
            ('normalize', 'keep latest supplier version per organisation'),
            ('aggregate', 'preserve orders with applicable supplier version'),
            ('feedback', 'declared cycle for traversal protection'))]
    source_column = Node('column://warehouse/raw/suppliers/id', 'column', 'id', 'raw',
                         properties={'dataset': suppliers.id, 'type': 'text'}, provenance=provenance)
    silver_column = Node('column://warehouse/silver/suppliers/id', 'column', 'id', 'silver',
                         properties={'dataset': silver.id, 'type': 'text'}, provenance=provenance)
    links = [(orders, normalize, 'reads'), (suppliers, normalize, 'reads'),
             (normalize, silver, 'writes'), (silver, aggregate, 'reads'),
             (aggregate, gold, 'writes'), (gold, feedback, 'reads'), (feedback, silver, 'writes'),
             (source_column, silver_column, 'lineage')]
    edges = tuple(Edge(f'urn:edge:golden:{i}', source.id, target.id, kind,
                       provenance=provenance) for i, (source, target, kind) in enumerate(links))
    snapshot = GraphSnapshot('warehouse', 'fixture-revision-1', STAMP,
        (orders, suppliers, silver, gold, normalize, aggregate, feedback, source_column, silver_column), edges)

    class MetadataOnly:
        name = 'warehouse'
        capabilities = frozenset({'discover'})

        def discover(self):
            raise AssertionError('A catalog read must never rediscover the fixture source')

    sequence = count(1)
    with patch('harness.data.service.now', return_value=STAMP), \
            patch('harness.data.service.uuid4', side_effect=lambda: UUID(int=next(sequence))):
        service = DataService(root, connectors=[MetadataOnly()])
        service.ingest(snapshot.to_dict())
        SharedCatalog(service).install()
        for category in ANNOTATION_CATEGORIES:
            annotation = service.annotate(silver.id, 'Définition fournisseur : ' + category,
                                          category, 'fixture:reviewed-context')
            if category in ('rule', 'warning'):
                service.confirm(annotation['id'])
        service.annotate(silver_column.id, 'Identifiant fournisseur historisé', 'warning', 'fixture:column-context')
        simple = service.relate(orders.id, silver.id, 'join', 'fixture:simple-pair',
                                {'columns': ['supplier_id', 'id'], 'cardinality': 'N:1'})
        complete = {'columns': [['supplier_id', 'id'], ['organisation_id', 'organisation_id']],
                    'conditions': {'deleted': False}, 'null_semantics': 'nulls_distinct',
                    'temporal': {'source_time': 'ordered_at', 'start': 'valid_from',
                                 'end': 'valid_to', 'end_inclusive': False, 'open_end': True}}
        complex_relation = service.relate(orders.id, silver.id, 'join', 'fixture:complete-predicates', complete)
        etl = CanonicalCompatibility(service).call('etl_lineage', {'table': gold.id, 'max_depth': 1})
        assert etl.ok, etl.to_dict()
        result = {'investigation': service.investigate(silver.id, measure='never'),
                  'dataset_graph': service.graph(gold.id, depth=2),
                  'column_lineage': service.lineage(silver_column.id, depth=5),
                  'etl_lineage': etl.data,
                  'search': service.search('fournisseur'),
                  'relationship_ids': {'simple': simple['id'], 'complete': complex_relation['id']}}
        with service._connect() as connection:
            result['relations'] = [dict(row) for row in connection.execute('SELECT * FROM relations ORDER BY id')]
        return result


def test_existing_catalog_behaviors_match_installed_061_golden(tmp_path):
    expected = json.loads(FIXTURE.read_text())
    assert expected['source_version'] == '0.6.1' and expected['source_kind'] == 'immutable_installed_wheel'
    actual = catalog_behavior(tmp_path)
    # JSON roundtrip preserves the public representation of frozen graph values.
    assert json.loads(json.dumps(actual, ensure_ascii=False)) == expected['behavior']


def test_registered_sqlite_core_alembic_preserves_installed_061_catalog_behavior(tmp_path):
    from harness.persistence import PersistenceSettings, connect, register_tree
    from harness.persistence.revisions import HEAD
    from harness.persistence.sqlite_core import SQLiteCoreConnection
    register_tree(tmp_path, PersistenceSettings())
    actual = json.loads(json.dumps(catalog_behavior(tmp_path / 'data'), ensure_ascii=False))
    assert actual == json.loads(FIXTURE.read_text())['behavior']
    db = connect(tmp_path / 'data/catalog.sqlite3')
    try:
        assert isinstance(db, SQLiteCoreConnection)
        assert db.core.dialect.name == 'sqlite'
        assert db.execute('SELECT version_num FROM alembic_version').fetchone()[0] == HEAD
    finally:
        db.close()


@pytest.mark.skipif(not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'),
                    reason='Explicit isolated PostgreSQL qualification required')
def test_postgres_core_alembic_keeps_every_golden_resource_and_knowledge_field(tmp_path):
    from uuid import uuid4
    import psycopg2
    from psycopg2 import sql
    from harness.config import Config
    from harness.persistence import PersistenceSettings
    from harness.persistence.engines import dispose_engines
    from harness.persistence.migrations import migrate_workspace
    settings = PersistenceSettings(mode='postgres', dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
        migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
        application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'],
        namespace='architecture-golden-' + uuid4().hex)
    state = tmp_path / 'state'
    try:
        migrate_workspace(Config(tmp_path, state, compatibility=True, persistence=settings))
        actual = json.loads(json.dumps(catalog_behavior(state / 'data'), ensure_ascii=False))
        expected = json.loads(FIXTURE.read_text())['behavior']
        for key in expected.keys() - {'search'}:
            assert actual[key] == expected[key], key
        observed_search = actual['search']
        expected_search = expected['search']
        def searchable_fields(search):
            return {item['resource']: {key: value for key, value in item.items() if key != 'search_rank'}
                    for item in search['matches']}
        assert searchable_fields(observed_search) == searchable_fields(expected_search)
        assert len(observed_search['matches']) == len(expected_search['matches'])
        assert observed_search['truncated'] == expected_search['truncated']
        assert observed_search['catalog'] == expected_search['catalog']
        assert observed_search['retrieval'] == {**expected_search['retrieval'], 'engine': 'postgres_fts_rank'}
    finally:
        dispose_engines()
        db = psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN'])
        db.autocommit = True
        try:
            with db.cursor() as cursor:
                for logical in ('runtime.db', 'data/catalog.sqlite3', 'legacy/costs.sqlite3',
                                'legacy/evidence.sqlite3', 'legacy/etl.sqlite3'):
                    cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(
                        sql.Identifier(settings.database(logical).schema)))
        finally:
            db.close()
