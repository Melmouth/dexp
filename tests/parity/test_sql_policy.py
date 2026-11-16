"""SQL safety changes must preserve ordinary text and read-only expressions."""
from contextlib import contextmanager
import sqlite3

import pytest

from harness.data.sources import Source
from harness.sql_policy import validate_readonly_sql

from .helpers import load_module


@pytest.mark.parametrize('sql', [
    'SELECT 1',
    "SELECT 'a;b'",
    "SELECT 'it''s; SELECT 2'",
    'WITH sample AS (SELECT 1 AS value) SELECT value FROM sample',
    'SELECT 1 /* ordinary comment */ + 2',
    'SELECT start, reset FROM events',
])
def test_safe_sql_matches_reference(sql):
    old = load_module('sql_generators', 'reference')
    assert old._validate_readonly_sql(sql, 'dwh') == validate_readonly_sql(sql) == sql


@pytest.mark.parametrize(('sql', 'expected'), [
    ('-- read a scalar\nSELECT 1;', 'SELECT 1'),
    ('/* intro /* nested */ safe */ SELECT 1; -- trailing', 'SELECT 1'),
    ("SELECT 'DELETE; SET_CONFIG DROP TABLE'", "SELECT 'DELETE; SET_CONFIG DROP TABLE'"),
    ("SELECT 'it''s; DROP'", "SELECT 'it''s; DROP'"),
    ("SELECT E'it\\'s; DELETE'", "SELECT E'it\\'s; DELETE'"),
    ("SELECT $$; DELETE 'quoted'$$", "SELECT $$; DELETE 'quoted'$$"),
    ('SELECT $body$; DROP $other$ TABLE$body$', 'SELECT $body$; DROP $other$ TABLE$body$'),
    ('SELECT "delete" FROM "drop"', 'SELECT "delete" FROM "drop"'),
    ('SELECT "a;delete" FROM "table"; /* end */', 'SELECT "a;delete" FROM "table"'),
    ('SELECT 1 -- trailing comment', 'SELECT 1'),
    ('SELECT 1 /* DELETE */ + 2', 'SELECT 1 /* DELETE */ + 2'),
])
def test_sql_literals_comments_and_identifiers_are_not_commands(sql, expected):
    assert validate_readonly_sql(sql) == expected


@pytest.mark.parametrize('sql', [
    'SELECT 1; SELECT 2',
    'SELECT 1;;',
    'SELECT 1; -- hide next line\nDELETE FROM orders',
    'WITH gone AS (DELETE FROM orders RETURNING *) SELECT * FROM gone',
    'WITH changed AS (UPDATE orders SET id=2 RETURNING *) SELECT * FROM changed',
    'WITH changed AS (INSERT INTO orders VALUES (1) RETURNING *) SELECT * FROM changed',
    'WITH changed AS (MERGE INTO orders USING other ON true WHEN MATCHED THEN DELETE RETURNING *) SELECT * FROM changed',
    'SELECT * INTO saved FROM orders',
    "SELECT set_config('default_transaction_read_only','off',false)",
    '''SELECT "pg_catalog"."set_config"('x','y',false)''',
    '''SELECT "set_config" /* disguise */ ('x','y',false)''',
    '''SELECT U&"s\\0065t_config"('x','y',false)''',
    "SELECT pg_advisory_lock_shared(1)",
    "SELECT dblink_connect('connection')",
    "SELECT lo_unlink(42)",
    "SELECT load_extension('/tmp/fixture')",
    "SELECT 'unterminated",
    'SELECT $$unterminated',
    'SELECT 1 /* unterminated',
    'SELECT 1\x00',
    'BEGIN',
    '-- empty',
])
def test_gate_rejects_write_or_session_effects_without_connecting(sql):
    with pytest.raises(ValueError):
        validate_readonly_sql(sql)


@pytest.mark.parametrize('where', [
    'id > 0; SELECT 2; --',
    "set_config('default_transaction_read_only','off',false) IS NOT NULL",
])
def test_sample_filter_cannot_escape_readonly_gate(where):
    arguments = {'schema': 'dwh_core', 'table': 'orders', 'seed': 'fixture', 'where': where}
    # The export composed these inputs verbatim; rejection is intentional.
    assert where in load_module('sql_generators', 'reference').generate_smart_sample(**arguments).sql_blocks[0][1]
    with pytest.raises(ValueError):
        from harness.data.sampling import sample_statement
        sample_statement(arguments['schema'], arguments['table'], ['id'], dialect='postgres',
            seed=arguments['seed'], where=where)


def test_sample_accepts_semicolons_and_write_names_inside_values():
    arguments = {'schema': 'dwh_core', 'table': 'orders', 'seed': 'fixture', 'where': "name = 'DELETE; old label'"}
    from harness.data.sampling import sample_statement
    statement = sample_statement(arguments['schema'], arguments['table'], ['id', 'name'],
        dialect='postgres', seed=arguments['seed'], where=arguments['where'])
    assert arguments['where'] in statement
    assert 'ctid' not in statement and 'row_to_json' in statement


@pytest.mark.parametrize('sql', [
    "SELECT 'DELETE; old label' AS label",
    "-- introduction\nSELECT 'DELETE; old label' AS label; -- comment",
    "WITH sample AS (SELECT 'DELETE; old label' AS label) SELECT label FROM sample",
    "SELECT 'DELETE; old label' AS [delete]",
    "SELECT 'DELETE; old label' AS `delete`",
])
def test_native_sqlite_executes_valid_read_queries(tmp_path, sql):
    path = tmp_path / 'fixture.db'
    sqlite3.connect(path).close()
    result = Source('fixture', 'sqlite', str(path)).query(sql)
    assert result['rows'] == [['DELETE; old label']]
    assert result['truncated'] is False


def test_native_sqlite_unquoted_columns_are_not_transaction_commands(tmp_path):
    path = tmp_path / 'events.db'
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE events (start INTEGER, reset INTEGER)')
        connection.execute('INSERT INTO events VALUES (1, 2)')
    assert Source('fixture', 'sqlite', str(path)).query('SELECT start, reset FROM events')['rows'] == [[1, 2]]


def test_postgres_bounded_wrapper_preserves_cte_and_text(monkeypatch):
    statements = []

    class Cursor:
        description = [('value',)]

        def execute(self, sql, params):
            statements.append((sql, params))

        def fetchmany(self, count):
            return [('DELETE; literal',)]

    class Connection:
        def cursor(self):
            return Cursor()

    @contextmanager
    def fake_connect(self):
        yield Connection()

    monkeypatch.setattr(Source, 'connect', fake_connect)
    source = Source('fixture', 'postgres', 'OFFLINE_FIXTURE_DSN')
    result = source.query("/* intro */ WITH sample AS (SELECT %s AS value) SELECT value FROM sample -- end", ('DELETE; literal',), limit=3)
    assert result['rows'] == [['DELETE; literal']]
    assert statements == [('SELECT * FROM (WITH sample AS (SELECT %s AS value) SELECT value FROM sample\n) AS harness_result LIMIT 4', ('DELETE; literal',))]


def test_postgres_connection_fixes_string_lexing_mode(monkeypatch):
    import psycopg2

    observed = []

    class Connection:
        def set_session(self, **kwargs):
            observed.append(kwargs)

        @contextmanager
        def cursor(self):
            yield self

        def execute(self, sql):
            observed.append(sql)

        def close(self):
            observed.append('closed')

    def fake_connect(dsn, **kwargs):
        assert dsn == 'fixture-only'
        observed.append(kwargs)
        return Connection()

    monkeypatch.setenv('OFFLINE_FIXTURE_DSN', 'fixture-only')
    monkeypatch.setattr(psycopg2, 'connect', fake_connect)
    with Source('fixture', 'postgres', 'OFFLINE_FIXTURE_DSN').connect():
        pass
    assert observed == [
        {'connect_timeout': 5, 'options': '-c standard_conforming_strings=on'},
        {'readonly': True, 'autocommit': False},
        'SET LOCAL statement_timeout = 15000', 'closed',
    ]
