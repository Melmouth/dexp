"""Set-based checks retain the original per-physical-row comparison semantics."""
import random
import sqlite3

import pytest

from harness.relations import compile_validation
from harness.relations.compiler import SQLBuilder


def measure(db, sql, parameters):
    cursor = db.execute(sql, parameters)
    return dict(zip((item[0] for item in cursor.description), cursor.fetchone()))


def correlated(definition, resolver, side):
    context = SQLBuilder(resolver, 'sqlite')
    on = context.relation(definition)
    source, target = (context.schemas[definition[key]] for key in ('source', 'target'))
    table, other, outer, inner = ((source, target, 's', 't') if side == 'source' else (target, source, 't', 's'))
    sql = (f'WITH m AS (SELECT (SELECT COUNT(*) FROM {other.table} AS "{inner}" WHERE {on}) AS n '
        f'FROM {table.table} AS "{outer}") SELECT COUNT(*) AS rows, '
        'COALESCE(SUM(CASE WHEN n=0 THEN 1 ELSE 0 END),0) AS unmatched_rows, '
        'COALESCE(SUM(CASE WHEN n=1 THEN 1 ELSE 0 END),0) AS single_match_rows, '
        'COALESCE(SUM(CASE WHEN n>1 THEN 1 ELSE 0 END),0) AS multi_match_rows, '
        'COALESCE(SUM(n),0) AS joined_rows, COALESCE(MAX(n),0) AS max_matches FROM m')
    return sql, tuple(context.parameters)


@pytest.fixture
def physical():
    db = sqlite3.connect(':memory:')
    for table in ('orders', 'versions'):
        db.execute(f'''CREATE TABLE {table}(k INTEGER, org TEXT COLLATE NOCASE, amount INTEGER,
            at TEXT, starts TEXT, ends TEXT, deleted BOOLEAN, __harness_relation_row INTEGER)''')
    rng = random.Random(4738)
    values = [(rng.choice([None, 1, 2, 3]), rng.choice([None, 'a', 'A', 'b']), rng.randrange(5),
        rng.choice([None, 'invalid', '2025-01-01', '2025-06-01', '2026-01-01']),
        rng.choice([None, '2024-01-01', '2025-01-01']), rng.choice([None, '2025-01-01', '2026-01-01']),
        rng.choice([None, 0, 1]), 1) for _ in range(25)]
    db.executemany('INSERT INTO orders VALUES(?,?,?,?,?,?,?,?)', [*values, *values[:5]])
    db.executemany('INSERT INTO versions VALUES(?,?,?,?,?,?,?,?)', [*values[::-1], *values[:7]])

    def resolver(uri):
        table = uri.rsplit('/', 1)[1]
        return {'source': 'fixture', 'namespace': 'main', 'name': table,
            'columns': [{'name': row[1], 'type': row[2]} for row in db.execute(f'PRAGMA table_info({table})')]}
    yield db, resolver
    db.close()


def definition():
    return {'schema_version': 1, 'name': 'Physical relation', 'source': 'data://fixture/main/orders',
        'target': 'data://fixture/main/versions', 'keys': [{'source': 'k', 'target': 'k'}],
        'provenance': {'ref': 'fixture', 'method': 'declared'}}


@pytest.mark.parametrize('mode', ['plain', 'composite', 'mixed', 'nulls', 'temporal', 'self', 'reversed_collation'])
def test_set_join_exactly_matches_correlated_physical_row_oracle(physical, mode):
    db, resolver = physical
    value = definition()
    if mode in ('composite', 'temporal'):
        value['keys'].append({'source': 'org', 'target': 'org'})
    if mode == 'mixed':
        value['conditions'] = {'all': [
            {'op': 'gt', 'left': {'side': 'source', 'column': 'amount'}, 'right': {'side': 'target', 'column': 'amount'}},
            {'any': [{'op': 'is_null', 'operand': {'side': 'target', 'column': 'deleted'}},
                     {'not': {'op': 'eq', 'left': {'side': 'target', 'column': 'deleted'},
                              'right': {'type': 'boolean', 'value': True}}}]}]}
    if mode == 'nulls':
        value['conditions'] = {'any': [
            {'op': 'is_null', 'operand': {'side': 'source', 'column': 'org'}},
            {'op': 'is_not_null', 'operand': {'side': 'target', 'column': 'deleted'}}]}
    if mode == 'temporal':
        value['temporal'] = {'at': {'side': 'source', 'column': 'at'},
            'start': {'side': 'target', 'column': 'starts'}, 'end': {'side': 'target', 'column': 'ends'}}
    if mode == 'self':
        value.update(target=value['source'], source_role='buyer', target_role='seller')
    if mode == 'reversed_collation':
        value['conditions'] = {'op': 'eq', 'left': {'side': 'target', 'column': 'org'},
            'right': {'side': 'source', 'column': 'org'}}
    plan = compile_validation(value, resolver)
    for side in ('source', 'target'):
        query = plan.queries[side + '_matches']
        sql, parameters = correlated(plan.definition, resolver, side)
        assert measure(db, query.sql, query.parameters) == measure(db, sql, parameters)


@pytest.mark.parametrize('start_inclusive,end_inclusive,open_start,open_end', [
    (True, False, False, True), (False, True, True, False), (True, True, True, True), (False, False, False, False)])
def test_temporal_boundary_flags_preserve_both_directions(physical, start_inclusive, end_inclusive, open_start, open_end):
    db, resolver = physical
    value = definition()
    value['temporal'] = {'at': {'side': 'source', 'column': 'at'},
        'start': {'side': 'target', 'column': 'starts'}, 'end': {'side': 'target', 'column': 'ends'},
        'start_inclusive': start_inclusive, 'end_inclusive': end_inclusive,
        'open_start': open_start, 'open_end': open_end}
    plan = compile_validation(value, resolver)
    for side in ('source', 'target'):
        query = plan.queries[side + '_matches']
        sql, parameters = correlated(plan.definition, resolver, side)
        assert measure(db, query.sql, query.parameters) == measure(db, sql, parameters)


def test_matching_has_set_scale_instead_of_repeated_table_scans(physical):
    db, resolver = physical
    db.execute('DELETE FROM orders')
    db.execute('DELETE FROM versions')
    db.executemany('INSERT INTO orders(k) VALUES(?)', [(i,) for i in range(800)])
    db.executemany('INSERT INTO versions(k) VALUES(?)', [(i // 2,) for i in range(1600)])
    plan = compile_validation(definition(), resolver)
    query = plan.queries['source_matches']
    sql, parameters = correlated(plan.definition, resolver, 'source')
    counts = []
    for statement, values in ((sql, parameters), (query.sql, query.parameters)):
        steps = []
        db.set_progress_handler(lambda: (steps.append(1), 0)[1], 1000)
        result = measure(db, statement, values)
        db.set_progress_handler(None, 0)
        counts.append(len(steps))
        assert result['joined_rows'] == 1600 and result['multi_match_rows'] == 800
    assert counts[1] * 4 < counts[0]
