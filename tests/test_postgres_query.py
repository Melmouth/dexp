"""Raw SQL must not acquire DB-API placeholder semantics from the row bound.

These local tests execute the PostgreSQL adapter's bounded, portable SELECTs
against SQLite. The cursor explicitly rejects implicit parameter interpolation;
live psycopg2 regression is qualified separately, never by this test suite.
"""
from contextlib import contextmanager
import sqlite3

import pytest

from harness.data.sources import Source


@pytest.fixture
def raw_source(monkeypatch):
    connection = sqlite3.connect(':memory:')
    connection.executescript("CREATE TABLE suppliers(code TEXT); "
                             "INSERT INTO suppliers VALUES ('supplier_one'), ('vendor_two'), ('other');")
    observed = []

    class Cursor:
        def execute(self, sql, *parameters):
            # Supplying even an empty tuple activates psycopg2's % parser.
            assert not parameters, 'Raw SQL must be sent without a parameter argument'
            observed.append(sql)
            self.cursor = connection.execute(sql)

        @property
        def description(self):
            return self.cursor.description

        def fetchmany(self, count):
            return self.cursor.fetchmany(count)

    class Connection:
        def cursor(self):
            return Cursor()

    @contextmanager
    def connect(source):
        yield Connection()

    monkeypatch.setattr(Source, 'connect', connect)
    try:
        yield Source('fixture', 'postgres', 'UNSET_TEST_DSN'), observed
    finally:
        connection.close()


@pytest.mark.parametrize(('sql', 'rows'), [
    ("SELECT code FROM suppliers WHERE lower(code) LIKE '%supplier%' OR lower(code) LIKE '%vendor%' ORDER BY code",
     [['supplier_one'], ['vendor_two']]),
    ("SELECT 'supplier' LIKE '%s%' AS matches", [[1]]),
    ("SELECT 7 % 3 AS remainder", [[1]]),
    ("SELECT '100%%' AS \"completion%\"", [['100%%']]),
    ("SELECT '%(customer)s' AS literal", [['%(customer)s']]),
    ("SELECT '90% complete' AS label -- raw % comment", [['90% complete']]),
])
def test_raw_percent_expressions_remain_sql_without_parameter_interpolation(raw_source, sql, rows):
    source, _ = raw_source
    result = source.query(sql)
    assert result['rows'] == rows
    assert result['truncated'] is False


def test_raw_sql_keeps_server_row_bound_and_explicit_truncation(raw_source):
    source, observed = raw_source
    result = source.query("SELECT code FROM suppliers WHERE code LIKE '%' ORDER BY code", limit=1)
    assert result['rows'] == [['other']]
    assert result['truncated'] is True and result['limit'] == 1
    assert observed[0].endswith('LIMIT 2')


@pytest.mark.parametrize('limit', [True, False, 0, -1, 10001, 1.5, '1; SELECT 2'])
def test_non_integer_or_out_of_range_bound_is_rejected_before_sql(raw_source, limit):
    source, observed = raw_source
    with pytest.raises(ValueError, match='limit'):
        source.query('SELECT 1', limit=limit)
    assert not observed
