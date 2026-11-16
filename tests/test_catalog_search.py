"""Real SQLite retrieval over canonical metadata, with no source I/O on search."""
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

from harness.data import DataService, Source


def service(tmp_path, ddl='CREATE TABLE suppliers(supplier_id INTEGER PRIMARY KEY, amount REAL);'):
    business = tmp_path / 'business.db'
    with sqlite3.connect(business) as db:
        db.executescript(ddl)
    return DataService(tmp_path / 'catalog', [Source('business', 'sqlite', str(business))])


def add_description(subject, table, description):
    snapshot = subject.connector_registry.get('business').discover().to_dict()
    snapshot['observed_at'] = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
    for node in snapshot['nodes']:
        if node['kind'] == 'dataset' and node['name'] == table:
            node['properties']['description'] = description
    subject.ingest(snapshot)


def test_empty_catalog_explains_required_discovery_without_accessing_source(tmp_path, monkeypatch):
    subject = service(tmp_path)
    monkeypatch.setattr(subject.connector_registry.get('business'), 'discover',
                        lambda: pytest.fail('Search must not discover or mutate source metadata'))
    result = subject.search('fournisseurs')
    assert result['matches'] == []
    assert result['catalog']['status'] == 'uninitialized'
    assert result['catalog']['next_action'] == 'refresh_catalog'
    assert result['catalog']['resource_count'] == 0
    assert 'business' not in json.dumps(result['catalog'])
    with sqlite3.connect(subject.path) as db:
        assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0] == 0


def test_french_english_abbreviations_and_plural_terms_find_same_observed_table(tmp_path):
    subject = service(tmp_path)
    subject.refresh('business')
    for query in ('supplier', 'suppliers', 'fournisseur', 'fournisseurs', 'frs', 'vendor'):
        result = subject.search(query)
        assert 'data://business/main/suppliers' in [row['resource'] for row in result['matches']]
        assert all(row['dataset'] == 'data://business/main/suppliers' for row in result['matches'])
        assert result['catalog']['status'] == 'ready'
        assert result['catalog']['next_action'] is None
        assert result['retrieval']['engine'] == 'fts5_bm25'
        assert 'supplier' in result['retrieval']['expanded_terms']


def test_table_and_column_documentation_are_searchable_with_accents_and_keywords(tmp_path):
    subject = service(tmp_path, 'CREATE TABLE records(code TEXT, renewal_date TEXT);')
    add_description(subject, 'records', '[FR] Répertoire des échéances fournisseur. [EN] Supplier renewal dates.')
    for query in ('échéance', 'echeance', 'supplier', 'fournisseurs', 'renewal unknownword'):
        found = subject.search(query)['matches']
        table = next(row for row in found if row['resource'] == 'data://business/main/records')
        assert table['description'].startswith('[FR]')


def test_confirmed_annotations_join_search_and_changes_in_other_connections_stay_current(tmp_path):
    subject = service(tmp_path)
    subject.refresh('business')
    note = subject.annotate('data://business/main/suppliers', 'Helios label', provenance='review')
    assert subject.search('helios')['matches'] == []
    subject.confirm(note['id'])
    assert subject.search('helios')['matches']
    with sqlite3.connect(subject.path) as db:
        db.execute('UPDATE annotations SET text=? WHERE id=?', ('Selene label', note['id']))
    assert not subject.search('helios')['matches']
    assert subject.search('selene')['matches']
    with sqlite3.connect(subject.path) as db:
        db.execute('DELETE FROM annotations WHERE id=?', (note['id'],))
    assert not subject.search('selene')['matches']


def test_json_escaped_unicode_in_historical_columns_is_decoded_before_indexing(tmp_path):
    subject = service(tmp_path, 'CREATE TABLE records(code TEXT);')
    subject.refresh('business')
    columns = [{'name': 'code', 'type': 'TEXT', 'comment': 'Échéance contrôlée'}]
    with sqlite3.connect(subject.path) as db:
        db.execute("UPDATE resources SET columns_json=?,metadata_json='{}' WHERE kind='dataset'",
                   (json.dumps(columns, ensure_ascii=True),))
    assert subject.search('echeance')['matches'][0]['resource'] == 'data://business/main/records'
    assert subject.search('contrôlée')['matches'][0]['resource'] == 'data://business/main/records'


def test_index_updates_and_rollback_share_the_canonical_transaction(tmp_path):
    subject = service(tmp_path)
    subject.refresh('business')
    with sqlite3.connect(subject.path) as db:
        db.execute('BEGIN')
        db.execute("UPDATE resources SET name=? WHERE kind='dataset'", ('Orion',))
        assert db.execute("SELECT count(*) FROM resource_search_fts WHERE resource_search_fts MATCH 'Orion'").fetchone()[0] == 1
        db.rollback()
    assert not subject.search('Orion')['matches']
    assert subject.search('supplier')['matches']
    with sqlite3.connect(subject.path) as db:
        db.execute('DELETE FROM resources')
    assert not subject.search('supplier')['matches']


def test_migration_indexes_existing_canonical_records_without_changing_them(tmp_path):
    subject = service(tmp_path)
    subject.refresh('business')
    subject.annotate('data://business/main/suppliers', 'Existing confirmed alias',
                     provenance='existing', confirmed=True)
    with sqlite3.connect(subject.path) as db:
        records = db.execute('SELECT * FROM resources').fetchall()
        annotations = db.execute('SELECT * FROM annotations').fetchall()
        names = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'resource_search_%'")]
        for name in names:
            db.execute(f'DROP TRIGGER "{name}"')
        db.execute('DROP TABLE resource_search_fts')
    restored = DataService(subject.workspace, list(subject.sources.values()))
    assert restored.search('Existing confirmed alias')['matches']
    with sqlite3.connect(subject.path) as db:
        assert db.execute('SELECT * FROM resources').fetchall() == records
        assert db.execute('SELECT * FROM annotations').fetchall() == annotations


def test_search_has_no_persisted_side_effect_and_does_not_use_fts_operators(tmp_path):
    subject = service(tmp_path)
    subject.refresh('business')
    with sqlite3.connect(subject.path) as db:
        before = '\n'.join(db.iterdump())
    assert subject.search('"supplier" AND (')['matches']
    assert subject.search('fournisseurs avec une quantité inconnue')['matches']
    with sqlite3.connect(subject.path) as db:
        assert '\n'.join(db.iterdump()) == before


def test_resource_name_weight_and_result_limit_are_explicit(tmp_path):
    subject = service(tmp_path, 'CREATE TABLE supplier(id INTEGER); CREATE TABLE generic(id INTEGER);')
    add_description(subject, 'generic', 'Supplier report copy')
    result = subject.search('supplier', limit=1)
    assert result['matches'][0]['resource'] == 'data://business/main/supplier'
    assert result['truncated']
    assert isinstance(result['matches'][0]['search_rank'], float)
    assert subject.search('', limit=1)['truncated']


def test_partial_catalog_is_not_a_complete_negative_search_result(tmp_path):
    subject = service(tmp_path)
    second = tmp_path / 'other.db'
    with sqlite3.connect(second):
        pass
    from harness.connectors import SqlConnector
    subject.connector_registry.bind(SqlConnector(Source('other', 'sqlite', str(second))))
    subject.refresh('business')
    result = subject.search('notpresent')
    assert result['catalog']['status'] == 'partial'
    assert result['catalog']['next_action'] == 'refresh_catalog'
    subject.refresh('other')
    assert subject.search('notpresent')['catalog']['status'] == 'ready'


@pytest.mark.parametrize('query,limit', [(None, 1), ('x' * 4097, 1), ('x', True),
                                        ('x', 201), ('!!!', 1),
                                        (' '.join('term' + str(i) for i in range(65)), 1)])
def test_invalid_or_unbounded_searches_fail_explicitly(tmp_path, query, limit):
    subject = service(tmp_path)
    with pytest.raises(ValueError):
        subject.search(query, limit)
