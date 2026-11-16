"""Source aliases/search schemas do not become stronger than SQL credentials."""
import os
from types import SimpleNamespace

import pytest

from harness.access import SourceAccessPolicy
from harness.data.sources import Source
from harness.product.sql_scope import connection_domain, validate_sql_source_scope
from harness.product.store import ProductError


def service(sources, protected=None):
    return SimpleNamespace(sources={source.name: source for source in sources},
                           access_policy=SourceAccessPolicy(protected))


def test_same_postgres_connection_cannot_be_split_by_schema_or_environment_reference(monkeypatch):
    monkeypatch.setenv('SQL_ALLOWED', 'host=localhost port=5432 dbname=warehouse user=reader password=first options=-csearch_path=silver')
    monkeypatch.setenv('SQL_DENIED', 'postgresql://other:second@127.0.0.1:5432/warehouse?options=-csearch_path%3Dbronze')
    value = service([Source('silver', 'postgres', 'SQL_ALLOWED', schema='silver'),
                     Source('bronze', 'postgres', 'SQL_DENIED', schema='bronze')])
    with pytest.raises(ProductError, match='sql_source_domain_not_isolated') as caught:
        validate_sql_source_scope(value, 'legacy.execute_sql', {'db': 'silver', 'sql': 'SELECT * FROM bronze.private'}, ('silver',))
    assert 'password' not in caught.value.message and 'first' not in caught.value.message
    # An actor authorized to the complete connection domain retains SQL.
    assert validate_sql_source_scope(value, 'legacy.execute_sql', {'db': 'silver'}, ('silver', 'bronze')) is None


def test_postgres_local_socket_and_tcp_do_not_create_distinct_discovery_domains(monkeypatch):
    monkeypatch.setenv('SQL_SOCKET', 'host=/var/run/postgresql dbname=warehouse user=reader')
    monkeypatch.setenv('SQL_TCP', 'host=::1 dbname=warehouse user=reader')
    value = service([Source('a', 'postgres', 'SQL_SOCKET'), Source('b', 'postgres', 'SQL_TCP')])
    with pytest.raises(ProductError, match='sql_source_domain_not_isolated'):
        validate_sql_source_scope(value, 'data.query', {'source': 'a'}, ('a',))


def test_distinct_databases_retain_sql_and_rotation_rechecks_domain(monkeypatch):
    monkeypatch.setenv('SQL_A', 'host=db.example.test dbname=allowed user=reader')
    monkeypatch.setenv('SQL_B', 'host=db.example.test dbname=separate user=reader')
    value = service([Source('a', 'postgres', 'SQL_A'), Source('b', 'postgres', 'SQL_B')])
    assert validate_sql_source_scope(value, 'data.query', {'source': 'a'}, ('a',)) is None
    monkeypatch.setenv('SQL_B', os.environ['SQL_A'])
    with pytest.raises(ProductError, match='sql_source_domain_not_isolated'):
        validate_sql_source_scope(value, 'data.query', {'source': 'a'}, ('a',))


@pytest.mark.parametrize('dsn', [None, 'not a valid DSN', 'service=external', 'host=db.example.test'])
def test_unknown_source_domains_fail_closed_for_partial_sql(monkeypatch, dsn):
    monkeypatch.delenv('PGUSER', raising=False)
    monkeypatch.delenv('PGDATABASE', raising=False)
    if dsn is None:
        monkeypatch.delenv('SQL_A', raising=False)
    else:
        monkeypatch.setenv('SQL_A', dsn)
    monkeypatch.setenv('SQL_B', 'host=db.example.test dbname=separate user=reader')
    value = service([Source('a', 'postgres', 'SQL_A'), Source('b', 'postgres', 'SQL_B')])
    with pytest.raises(ProductError, match='sql_source_domain_unverified'):
        validate_sql_source_scope(value, 'data.query', {'source': 'a'}, ('a',))


def test_locked_protected_alias_is_not_bypassed_through_an_unprotected_alias(monkeypatch):
    monkeypatch.setenv('SQL_A', 'host=db.example.test dbname=warehouse user=reader')
    monkeypatch.setenv('SQL_B', 'host=db.example.test dbname=warehouse user=reader')
    value = service([Source('business', 'postgres', 'SQL_A'), Source('protected', 'postgres', 'SQL_B')],
                     {'protected': 'business'})
    with pytest.raises(ProductError, match='sql_source_domain_not_isolated'):
        validate_sql_source_scope(value, 'data.query', {'source': 'business'}, ('business', 'protected'))
    value.access_policy.activate('HERE BE DRAGONS')
    assert validate_sql_source_scope(value, 'data.query', {'source': 'business'}, ('business', 'protected')) is None


def test_sqlite_hardlinks_are_the_same_domain_and_separate_files_are_distinct(tmp_path):
    first, second, alias = tmp_path / 'one.sqlite', tmp_path / 'two.sqlite', tmp_path / 'alias.sqlite'
    first.write_bytes(b'one')
    second.write_bytes(b'two')
    os.link(first, alias)
    a, b, c = Source('a', 'sqlite', str(first)), Source('b', 'sqlite', str(second)), Source('c', 'sqlite', str(alias))
    assert connection_domain(a) == connection_domain(c)
    assert validate_sql_source_scope(service([a, b]), 'data.query', {'source': 'a'}, ('a',)) is None
    with pytest.raises(ProductError, match='sql_source_domain_not_isolated'):
        validate_sql_source_scope(service([a, c]), 'data.query', {'source': 'a'}, ('a',))


def test_scope_guard_never_opens_a_source_connection(monkeypatch):
    monkeypatch.setenv('SQL_A', 'host=db.example.test dbname=allowed user=reader')
    monkeypatch.setenv('SQL_B', 'host=db.example.test dbname=other user=reader')
    def forbidden(*args, **kwargs):
        raise AssertionError('No source connection is authorized by this configuration check')
    monkeypatch.setattr('psycopg2.connect', forbidden)
    value = service([Source('a', 'postgres', 'SQL_A'), Source('b', 'postgres', 'SQL_B')])
    validate_sql_source_scope(value, 'legacy.execute_sql', {'db': 'a'}, ('a',))
