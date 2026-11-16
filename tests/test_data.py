import sqlite3

import pytest

from harness.core import Registry, Runtime
from harness.data import DataService, Source
from harness.data.sources import parse_resource, resource_id


@pytest.fixture
def dataset(tmp_path):
    path = tmp_path / 'business.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript('CREATE TABLE raw_orders(id INTEGER, amount REAL); CREATE TABLE orders(id INTEGER, amount REAL);')
        db.executemany('INSERT INTO orders VALUES(?,?)', [(1, 20), (2, None), (3, 60)])
    service = DataService(tmp_path / 'state', [Source('business', 'sqlite', str(path))])
    service.refresh('business')
    return service, path


def test_investigation_combines_actual_measurement_lineage_and_knowledge(dataset):
    service, path = dataset
    orders = 'data://business/main/orders'
    raw = 'data://business/main/raw_orders'
    service.relate(raw, orders, 'lineage', 'migration.sql', {'transform': 'SELECT id, amount FROM raw_orders'})
    service.relate(orders, raw, 'join', 'review #42', {'columns': ['id', 'id']})
    service.annotate(raw, 'An upstream import may omit amount', 'warning', 'support #12')
    service.threshold(orders, 'amount', 90)
    result = service.investigate(orders)
    assert result['profile']['row_count'] == 3
    assert result['findings'][0]['column'] == 'amount'
    assert result['findings'][0]['completeness_pct'] == pytest.approx(200 / 3)
    assert raw in result['lineage']['resources']
    assert result['annotations'][0]['status'] == 'proposed'
    assert len(result['joins']) == 1


def test_permissions_provenance_and_idempotent_knowledge(dataset, tmp_path):
    service, _ = dataset
    registry = Registry()
    service.register(registry)
    runtime = Runtime(registry, tmp_path / 'events.sqlite3', grants=['read', 'data.write'])
    resource = 'data://business/main/orders'
    args = {'resource': resource, 'text': 'Turnover', 'kind': 'alias', 'provenance': 'glossary'}
    assert not runtime.call('data.annotate', args).ok
    run = runtime.create_run()
    added = runtime.call('data.annotate', args, run_id=run, idempotency_key='note-1')
    assert added.ok, added.to_dict()
    replay = runtime.call('data.annotate', args, run_id=run, idempotency_key='note-1')
    assert replay.replayed
    assert not runtime.call('data.confirm', {'annotation_id': added.data['id']}, run_id=run, idempotency_key='confirm').ok
    assert not runtime.call('data.annotate', {**args, 'confirmed': True}, run_id=run, idempotency_key='bypass').ok
    assert not service.search('Turnover')['matches']
    service.confirm(added.data['id'])
    assert service.search('Turnover')['matches'][0]['resource'] == resource
    result = runtime.call('data.investigate', {'resource': resource})
    assert result.ok and len(result.evidence_ids) >= 2


def test_sql_read_only_and_limit(dataset):
    service, path = dataset
    source = service.sources['business']
    assert source.query('SELECT * FROM orders', limit=1)['truncated']
    for sql in ('DELETE FROM orders', 'WITH a AS (SELECT 1) DELETE FROM orders', 'SELECT 1; DROP TABLE orders', "SELECT load_extension('/tmp/x')"):
        with pytest.raises((ValueError, sqlite3.DatabaseError)):
            source.query(sql)
    assert source.query('SELECT COUNT(*) FROM orders')['rows'] == [[3]]


def test_quoted_identifiers_and_empty_tables(tmp_path):
    path = tmp_path / 'odd.sqlite'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE "a/b \"\" table" ("v\"\"alue" TEXT)')
    service = DataService(tmp_path / 'state', [Source('odd', 'sqlite', str(path))])
    result = service.refresh('odd')
    rid = result['resources'][0]
    assert parse_resource(rid)[2] == 'a/b " table'
    assert service.profile(rid)['metrics'][0]['verdict'] == 'unknown'
    assert service.profile(rid)['metrics'][0]['completeness_pct'] is None


def test_lineage_cycles_and_depth_are_bounded(dataset):
    service, _ = dataset
    a, b = ('data://business/main/' + x for x in ('orders', 'raw_orders'))
    service.relate(a, b, 'lineage', 'pipeline')
    service.relate(b, a, 'lineage', 'pipeline')
    assert service.lineage(a)['resources'] == sorted([a, b])
    assert len(service.lineage(a)['edges']) == 2
    with pytest.raises(ValueError):
        service.lineage(a, depth=100)


def test_refresh_does_not_delete_knowledge_for_missing_table(dataset):
    service, path = dataset
    rid = 'data://business/main/orders'
    service.annotate(rid, 'Historical rule', provenance='archive')
    with sqlite3.connect(path) as db:
        db.execute('DROP TABLE orders')
    assert rid in service.refresh('business')['missing_resources']
    with pytest.raises(ValueError):
        service.profile(rid)
    matches = service.search('orders')['matches']
    assert next(item for item in matches if item['resource'] == rid)['status'] == 'missing'


def test_legacy_catalog_import_into_actual_investigation(dataset, tmp_path):
    service, _ = dataset
    from harness.knowledge.join_store import JoinCatalog
    from harness.knowledge.annotation_store import AnnotationStore
    from harness.data.catalog_index import ColumnIndex
    path = tmp_path / 'legacy.sqlite3'
    catalog, annotations = JoinCatalog(str(path)), AnnotationStore(str(path))
    ColumnIndex(str(path))
    catalog.add('main', 'orders', 'id', 'main', 'raw_orders', 'id', '1:1')
    annotations.add('table', 'dwh', 'main', 'warning', 'Legacy purchase rule', 'orders')
    with sqlite3.connect(path) as db:
        for table in ('orders', 'raw_orders'):
            db.execute('INSERT INTO column_metadata(db,schema_name,table_name,column_name,data_type,search_text) VALUES(?,?,?,?,?,?)', ('dwh', 'main', table, 'id', 'integer', table + ' id'))
    first = service.import_legacy(str(path), {'dwh': 'business'})
    assert first['imported'] == {'resources': 2, 'joins': 1, 'annotations': 1}
    service.import_legacy(str(path), {'dwh': 'business'})
    result = service.investigate('data://business/main/orders')
    assert result['profile']['row_count'] == 3
    assert len(result['annotations']) == 1
    assert result['annotations'][0]['text'] == 'Legacy purchase rule'
    assert result['annotations'][0]['status'] == 'proposed'
    assert len(result['joins']) == 1
    assert not result['lineage']['edges']  # A join never becomes fabricated lineage.


def test_invalid_configuration(tmp_path):
    with pytest.raises(ValueError):
        Source('a/b', 'sqlite', 'x')
    with pytest.raises(ValueError):
        Source('a', 'postgres', 'postgres://secret')
    source = Source('a', 'sqlite', str(tmp_path / 'absent.sqlite'))
    with pytest.raises(ValueError):
        source.tables()
    assert not (tmp_path / 'absent.sqlite').exists()
