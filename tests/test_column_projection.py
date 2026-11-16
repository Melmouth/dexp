"""The canonical catalog and original FTS reader share one transactional index."""
import json
import sqlite3

import pytest

from harness.compat.column_projection import install_column_projection
from harness.data.catalog_index import ColumnIndex
from harness.data import DataService


STAMP = '2026-01-01T00:00:00.000000+00:00'
LATER = '2026-02-01T00:00:00.000000+00:00'


def resource(db, *, table='supplier', source='business', namespace='mart', columns=None,
             metadata=None, status='active', observed=STAMP):
    columns = columns if columns is not None else [{'name': 'supplier_id', 'type': 'integer'}]
    identifier = f'data://{source}/{namespace}/{table}'
    db.execute('''INSERT INTO resources(id,source,namespace,name,columns_json,observed_at,status,kind,metadata_json,graph_managed)
        VALUES(?,?,?,?,?,?,?,'dataset',?,1)''',
               (identifier, source, namespace, table, json.dumps(columns), observed, status, json.dumps(metadata or {})))
    return identifier


@pytest.fixture

def catalog(tmp_path):
    service = DataService(tmp_path / 'catalog')
    with sqlite3.connect(service.path) as db:
        db.execute('BEGIN')
        install_column_projection(db)
    return service.path


def columns(path):
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute('SELECT * FROM column_metadata ORDER BY db,schema_name,table_name,column_name')]


def matching(db, query):
    return db.execute('''SELECT column_name FROM column_metadata_fts
        JOIN column_metadata m ON m.id=column_metadata_fts.rowid
        WHERE column_metadata_fts MATCH ? ORDER BY column_name''', (query,)).fetchall()


def test_backfill_and_original_bm25_reader_use_canonical_rows(tmp_path):
    service = DataService(tmp_path / 'catalog')
    with sqlite3.connect(service.path) as db:
        resource(db, columns=[{'name': 'supplier_id', 'type': 'integer',
                              'comment': '[FR] Identifiant fournisseur [EN] Supplier identifier'}])
        install_column_projection(db)
    index = ColumnIndex(str(service.path))
    for query in ('fournisseur', 'supplier', 'identifiant'):
        result = index.search(query, db='business', schema='mart')
        assert 'supplier_id' in result
    assert 'Total : 1 colonnes indexées' in index.stats()


@pytest.mark.parametrize('comment', [
    '[FR] Montant fournisseur [EN] Supplier amount',
    'Sans traduction',
    '[fr] Première ligne\nSeconde ligne [en] Supplier label',
    '[FR]\n\tMontant\u00a0\n[EN]\n Amount\t\r',
    '[FR] Valeur [EN] TO INFORM.',
    '[FR] Valeur [EN] .TO INFORM.',
    '[FR] Valeur',
    '[EN] English only',
    '',
])
def test_bilingual_parser_and_abbreviation_expansion_match_original_reader(catalog, comment):
    table_comment = '[FR] Fiche fournisseur. Phrase ignorée [EN] Supplier profile. Omitted sentence'
    with sqlite3.connect(catalog) as db:
        resource(db, table='frs_grp', columns=[{'name': 'amt_id', 'type': 'numeric', 'comment': comment}],
                 metadata={'properties': {'comment': table_comment}})
    row = columns(catalog)[0]
    fr, en = ColumnIndex.parse_bilingual_comment(comment)
    table_fr, table_en = ColumnIndex.parse_bilingual_comment(table_comment)
    assert (row['comment_fr'], row['comment_en']) == (fr, en)
    expected = ColumnIndex.build_search_text('amt_id', 'frs_grp', 'mart', 'numeric', fr, en, table_fr, table_en)
    assert row['search_text'].split() == expected.split()
    assert row['column_comment'] == comment and row['table_comment'] == table_comment
    assert row['indexed_at'] == STAMP and row['ordinal_position'] == 1


def test_explicit_language_comments_and_declared_ordinal_are_preserved(catalog):
    with sqlite3.connect(catalog) as db:
        resource(db, columns=[{'name': 'amount', 'type': 'numeric', 'ordinal_position': 7,
                              'description': 'Fallback', 'comment_fr': 'Montant', 'comment_en': 'Amount'}],
                 metadata={'properties': {'comment_fr': 'Facture. Suite', 'comment_en': 'Invoice. More'}})
    row = columns(catalog)[0]
    assert row['comment_fr'] == 'Montant' and row['comment_en'] == 'Amount'
    assert row['ordinal_position'] == 7 and 'Facture' in row['search_text'] and 'Invoice' in row['search_text']


def test_cross_process_resource_updates_remove_stale_columns_and_update_fts(catalog):
    with sqlite3.connect(catalog) as first:
        identifier = resource(first, columns=[{'name': 'old_column', 'type': 'integer'}])
    # This independent connection registers no Python functions.
    with sqlite3.connect(catalog) as second:
        second.execute('UPDATE resources SET columns_json=?,observed_at=? WHERE id=?',
                       (json.dumps([{'name': 'new_amount', 'type': 'numeric', 'comment': 'Montant'}]), LATER, identifier))
        assert matching(second, 'old_column') == []
        assert matching(second, 'montant') == [('new_amount',)]
        status = second.execute('SELECT column_count,comment_count,indexed_at FROM column_index_status').fetchone()
        assert status == (1, 1, LATER)
        second.execute("INSERT INTO column_metadata_fts(column_metadata_fts) VALUES('integrity-check')")
    assert [row['column_name'] for row in columns(catalog)] == ['new_amount']


def test_missing_and_deleted_datasets_remove_only_their_projected_columns(catalog):
    with sqlite3.connect(catalog) as db:
        identifier = resource(db)
        db.execute("INSERT INTO column_metadata(db,schema_name,table_name,column_name,data_type,search_text) "
                   "VALUES('independent','other','manual','retained','text','retained')")
        db.execute("UPDATE resources SET status='missing' WHERE id=?", (identifier,))
        assert matching(db, 'supplier') == [] and matching(db, 'retained') == [('retained',)]
        assert db.execute("SELECT column_count FROM column_index_status WHERE db='business'").fetchone() == (0,)
        db.execute("UPDATE resources SET status='active' WHERE id=?", (identifier,))
        assert matching(db, 'supplier') == [('supplier_id',)]
        db.execute('DELETE FROM resources WHERE id=?', (identifier,))
        assert matching(db, 'supplier') == [] and matching(db, 'retained') == [('retained',)]


def test_etl_refresh_does_not_falsely_refresh_schema_observation_date(catalog):
    observation = {'observed_at': STAMP, 'status': 'active',
                   'node': {'properties': {'columns': [{'name': 'supplier_id', 'type': 'integer'}]}}}
    with sqlite3.connect(catalog) as db:
        resource(db, observed=LATER, metadata={'observations': [observation,
            {'observed_at': LATER, 'status': 'active', 'node': {'properties': {'database': 'example'}}}]})
    assert columns(catalog)[0]['indexed_at'] == STAMP
    with sqlite3.connect(catalog) as db:
        db.execute('UPDATE resources SET metadata_json=?',
                   (json.dumps({'historical_schema': {'observed_at': STAMP}}),))
    assert columns(catalog)[0]['indexed_at'] == STAMP


def test_conflicting_schema_is_not_projected_as_an_authoritative_column_list(catalog):
    with sqlite3.connect(catalog) as db:
        resource(db)
        db.execute('UPDATE resources SET metadata_json=?',
                   (json.dumps({'conflicts': {'properties.columns': [{'value': []}]}}),))
        assert matching(db, 'supplier') == []
        db.execute("UPDATE resources SET metadata_json='{}'")
        assert matching(db, 'supplier') == [('supplier_id',)]


def test_projection_is_transactional_and_installation_is_idempotent(catalog):
    with sqlite3.connect(catalog) as db:
        resource(db)
    before = columns(catalog)
    with sqlite3.connect(catalog) as db:
        db.execute('BEGIN')
        install_column_projection(db)
        assert db.in_transaction
        db.execute("UPDATE resources SET status='missing'")
        assert not matching(db, 'supplier')
        db.rollback()
    assert columns(catalog) == before
    with sqlite3.connect(catalog) as db:
        db.execute('BEGIN')
        install_column_projection(db)
    assert columns(catalog) == before


def test_installation_does_not_commit_ddl_or_preceding_writes(tmp_path):
    service = DataService(tmp_path / 'catalog')
    with sqlite3.connect(service.path) as db:
        db.execute('BEGIN')
        resource(db)
        install_column_projection(db)
        assert matching(db, 'supplier') == [('supplier_id',)]
        db.rollback()
        assert db.execute('SELECT COUNT(*) FROM resources').fetchone() == (0,)
        assert db.execute("SELECT name FROM sqlite_master WHERE name='column_metadata'").fetchone() is None
        with pytest.raises(ValueError, match='transaction'):
            install_column_projection(db)


def test_quoted_identifier_tokens_and_updates_remain_data(catalog):
    table = 'a"b\\_frs'
    with sqlite3.connect(catalog) as db:
        resource(db, table=table, namespace="quoted'schema", columns=[{'name': 'x"_amt', 'type': 'numeric'}])
    row = columns(catalog)[0]
    expected = ColumnIndex.build_search_text('x"_amt', table, "quoted'schema", 'numeric', '', '')
    assert row['search_text'].split() == expected.split()
    with sqlite3.connect(catalog) as db:
        db.execute('BEGIN')
        install_column_projection(db)
        assert matching(db, 'montant') == [('x"_amt',)]
