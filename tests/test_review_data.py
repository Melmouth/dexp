"""Regression coverage for loss of alternate joins during catalog migration."""
import sqlite3

from harness.data import DataService, Source


def catalog(tmp_path):
    path = tmp_path / 'source.db'
    with sqlite3.connect(path) as db:
        db.executescript('CREATE TABLE users(id INTEGER, email TEXT); '
                         'CREATE TABLE orders(id INTEGER, user_id INTEGER, user_email TEXT)')
    service = DataService(tmp_path / 'state', [Source('arbitrary', 'sqlite', str(path))])
    service.refresh('arbitrary')
    return service


def test_parallel_joins_between_same_tables_are_preserved(tmp_path):
    service = catalog(tmp_path)
    orders, users = 'data://arbitrary/main/orders', 'data://arbitrary/main/users'
    first = service.relate(orders, users, 'join', 'review-id', {'columns': ['user_id', 'id']})
    second = service.relate(orders, users, 'join', 'review-email', {'columns': ['user_email', 'email']})
    assert first['id'] != second['id']
    joins = service.investigate(orders)['joins']
    assert len(joins) == 2
    assert {j['provenance'] for j in joins} == {'review-id', 'review-email'}


def test_import_preserves_multiple_join_column_pairs(tmp_path):
    from harness.knowledge.join_store import JoinCatalog
    service = catalog(tmp_path)
    path = tmp_path / 'legacy.db'
    legacy = JoinCatalog(str(path))
    legacy.add('main', 'orders', 'user_id', 'main', 'users', 'id', 'N:1')
    legacy.add('main', 'orders', 'user_email', 'main', 'users', 'email', 'N:1')
    service.import_legacy(str(path), {'dwh': 'arbitrary'})
    joins = service.investigate('data://arbitrary/main/orders')['joins']
    assert len(joins) == 2
    service.import_legacy(str(path), {'dwh': 'arbitrary'})
    assert len(service.investigate('data://arbitrary/main/orders')['joins']) == 2
