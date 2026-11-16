from copy import deepcopy
import sqlite3

import pytest

from harness.relations import (RelationError, RelationStore, assess_validation, compile_plan,
                              compile_relation, compile_validation, definition_revision, validate_definition)


def definition():
    return {'schema_version': 1, 'name': 'supplier_at_order',
            'source': 'data://warehouse/main/orders', 'target': 'data://warehouse/main/suppliers',
            'keys': [{'source': 'supplier_id', 'target': 'supplier_id'}, {'source': 'org', 'target': 'org'}],
            'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'deleted'},
                           'right': {'type': 'boolean', 'value': False}},
            'temporal': {'at': {'side': 'source', 'column': 'ordered_at'},
                         'start': {'side': 'target', 'column': 'valid_from'},
                         'end': {'side': 'target', 'column': 'valid_to'},
                         'start_inclusive': True, 'end_inclusive': False, 'open_start': False, 'open_end': True},
            'source_grain': ['id'], 'target_grain': ['version_id'], 'cardinality': 'N:1',
            'provenance': {'ref': 'fixture:test', 'method': 'declared'}}


@pytest.fixture
def data():
    connection = sqlite3.connect(':memory:')
    connection.executescript('''
        CREATE TABLE orders(id INTEGER, supplier_id INTEGER, org TEXT, ordered_at TEXT, amount REAL);
        CREATE TABLE suppliers(version_id INTEGER, supplier_id INTEGER, org TEXT, valid_from TEXT,
                               valid_to TEXT, deleted BOOLEAN, name TEXT);
        INSERT INTO orders VALUES(1,10,'X','2024-06-01',10),(2,10,'X','2025-01-01',20),(3,10,'Y','2025-06-01',30);
        INSERT INTO suppliers VALUES
          (1,10,'X','2024-01-01','2025-01-01',0,'old X'),
          (2,10,'X','2025-01-01',NULL,0,'new X'),
          (3,10,'Y','2024-01-01',NULL,0,'Y'),
          (4,10,'X','2024-01-01',NULL,1,'deleted');
    ''')

    def resolver(uri):
        from harness.data.sources import parse_resource
        source, namespace, name = parse_resource(uri)
        columns = [{'name': row[1], 'type': row[2]} for row in connection.execute('PRAGMA table_info("' + name + '")')]
        return {'source': source, 'namespace': namespace, 'name': name, 'columns': columns}

    yield connection, resolver
    connection.close()


def execute_validation(connection, resolver, value=None):
    plan = compile_validation(value or definition(), resolver)
    results = {}
    for name, query in plan.queries.items():
        cursor = connection.execute(query.sql, query.parameters)
        results[name] = {'columns': [item[0] for item in cursor.description],
                         'rows': [list(row) for row in cursor.fetchall()], 'truncated': False}
    return plan, results, assess_validation(plan, results)


def plan_for(value=None):
    value = value or definition()
    return {'schema_version': 1, 'base': {'resource': value['source'], 'alias': 'orders'},
            'joins': [{'relation_id': 'business_supplier', 'revision': definition_revision(value),
                       'source_alias': 'orders', 'target_alias': 'suppliers'}],
            'select': [{'column': {'alias': 'orders', 'name': 'id'}, 'as': 'order_id'},
                       {'column': {'alias': 'suppliers', 'name': 'name'}, 'as': 'supplier_name'}],
            'order_by': [{'column': 'order_id'}], 'limit': 100}


def test_composite_temporal_deletion_rule_executes_without_projection_loss(data):
    connection, resolver = data
    query = compile_plan(plan_for(), lambda *args: definition(), resolver)
    assert connection.execute(query.sql, query.parameters).fetchall() == [(1, 'old X'), (2, 'new X'), (3, 'Y')]
    assert query.parameters == (False, 101)
    _, _, report = execute_validation(connection, resolver)
    assert report['ok'], report
    assert report['measurements']['source_matches']['joined_rows'] == 3
    assert report['measurements']['target_overlaps']['overlapping_pairs'] == 0
    assert report['freshness'] == 'not_assumed'


def test_full_definition_is_identity_and_history_is_immutable():
    connection = sqlite3.connect(':memory:')
    store = RelationStore(connection)
    store.install()
    first = store.put(definition(), status='approved')
    changed = definition()
    changed['temporal']['end_inclusive'] = True
    separate = store.put(changed)
    assert separate['id'] != first['id']
    assert store.list()['total'] == 2
    with pytest.raises(RelationError, match='expected_revision'):
        store.put(changed, relation_id=first['id'])
    next_version = store.put(changed, relation_id=first['id'], expected_revision=first['revision'], status='approved')
    assert next_version['revision'] != first['revision']
    assert next_version['status'] == 'proposed'
    assert store.get(first['id'], first['revision'])['definition']['temporal']['end_inclusive'] is False
    assert store.get(first['id'], first['revision'])['status'] == 'historical'
    with pytest.raises(RelationError, match='changed'):
        store.put(definition(), relation_id=first['id'], expected_revision=first['revision'])
    with pytest.raises(sqlite3.IntegrityError, match='immutable'):
        connection.execute('UPDATE relation_revisions SET definition_json=?', ('{}',))


def test_put_obeys_outer_rollback_and_idempotent_repeat_does_not_approve():
    connection = sqlite3.connect(':memory:')
    store = RelationStore(connection)
    store.install()
    connection.execute('BEGIN')
    record = store.put(definition())
    assert store.put(definition(), status='approved')['status'] == 'proposed'
    connection.rollback()
    assert store.list()['total'] == 0
    with pytest.raises(RelationError):
        store.get(record['id'])


def test_definition_canonical_order_and_strict_bounds():
    first = definition()
    other = deepcopy(first)
    other['keys'].reverse()
    assert definition_revision(first) == definition_revision(other)
    invalid = deepcopy(first)
    invalid['sql'] = 'DROP TABLE orders'
    with pytest.raises(RelationError):
        validate_definition(invalid)
    for bad in [True, 2**10000, float('inf'), float('nan')]:
        invalid = deepcopy(first)
        invalid['conditions']['right'] = {'type': 'number', 'value': bad}
        with pytest.raises(RelationError):
            validate_definition(invalid)
    invalid = deepcopy(first)
    invalid['temporal']['at']['side'] = 'target'
    with pytest.raises(RelationError):
        validate_definition(invalid)


def test_overlaps_nulls_duplicates_and_orphans_are_measured(data):
    connection, resolver = data
    connection.execute("INSERT INTO suppliers VALUES(5,10,'X','2024-07-01',NULL,0,'overlap')")
    connection.execute("INSERT INTO orders VALUES(4,999,'X','2025-01-01',40)")
    connection.execute("INSERT INTO orders VALUES(4,999,'X','invalid date',40)")
    connection.execute("INSERT INTO orders VALUES(NULL,NULL,'X',NULL,40)")
    _, _, report = execute_validation(connection, resolver)
    assert report['status'] == 'invalid'
    codes = {item['code'] for item in report['violations']}
    assert {'overlapping_intervals', 'cardinality_exceeded', 'null_grain_rows', 'duplicate_groups',
            'unmatched_source_rows', 'invalid_temporal_rows'} <= codes
    assert report['measurements']['source_matches']['multi_match_rows'] == 1
    assert report['measurements']['source_matches']['unmatched_rows'] == 3


@pytest.mark.parametrize('damage', ['missing', 'truncated', 'empty', 'decimal_float', 'inconsistent', 'duplicate_columns'])
def test_partial_or_malformed_measurements_never_pass(data, damage):
    connection, resolver = data
    plan, results, _ = execute_validation(connection, resolver)
    current = results['source_matches']
    if damage == 'missing':
        del results['source_matches']
    elif damage == 'truncated':
        current['truncated'] = True
    elif damage == 'empty':
        current['rows'] = []
    elif damage == 'decimal_float':
        current['rows'][0][0] = 3.5
    elif damage == 'inconsistent':
        current['rows'][0][0] = 99
    else:
        current['columns'][1] = current['columns'][0]
    report = assess_validation(plan, results)
    assert not report['ok'] and report['status'] == 'incomplete'


def test_empty_data_missing_grain_and_source_dependent_overlap_are_not_certified(data):
    connection, resolver = data
    value = definition()
    value['source_grain'] = []
    _, _, report = execute_validation(connection, resolver, value)
    assert report['status'] == 'incomplete'
    connection.execute('DELETE FROM orders')
    _, _, report = execute_validation(connection, resolver)
    assert {'code': 'empty_dataset', 'side': 'source'} in report['incomplete_checks']
    value = definition()
    value['conditions'] = {'op': 'gt', 'left': {'side': 'source', 'column': 'amount'},
                           'right': {'type': 'integer', 'value': 0}}
    compiled = compile_validation(value, resolver)
    assert 'target_overlaps' not in compiled.queries
    assert 'overlap_requires_source_context' in compiled.limits


def test_literal_injection_bound_and_identifiers_are_observed(data):
    connection, resolver = data
    value = definition()
    payload = "a'; DROP TABLE suppliers; --"
    value['conditions'] = {'op': 'eq', 'left': {'side': 'target', 'column': 'name'},
                           'right': {'type': 'string', 'value': payload}}
    query = compile_plan(plan_for(value), lambda *args: value, resolver)
    assert payload not in query.sql and payload in query.parameters
    assert len(connection.execute(query.sql, query.parameters).fetchall()) == 3
    value['keys'][0]['source'] = 'supplier_id) OR 1=1 --'
    with pytest.raises(RelationError, match='absent'):
        compile_relation(value, resolver)


def test_timezone_normalization_half_open_and_open_null_instant(data):
    connection, resolver = data
    connection.execute("UPDATE orders SET ordered_at='2025-01-01T01:00:00+01:00' WHERE id=2")
    query = compile_plan(plan_for(), lambda *args: definition(), resolver)
    assert connection.execute(query.sql, query.parameters).fetchall()[1] == (2, 'new X')
    value = definition()
    value['temporal']['open_start'] = True
    connection.execute("UPDATE suppliers SET valid_from=NULL WHERE version_id=2")
    connection.execute("UPDATE orders SET ordered_at=NULL WHERE id=2")
    query = compile_plan(plan_for(value), lambda *args: value, resolver)
    assert [row for row in connection.execute(query.sql, query.parameters).fetchall() if row[0] == 2] == [(2, None)]


def test_multi_hop_exact_revisions_aggregation_and_direction(data):
    connection, resolver = data
    connection.executescript("CREATE TABLE orgs(id TEXT, label TEXT); INSERT INTO orgs VALUES('X','Org X'),('Y','Org Y');")
    second = {'schema_version': 1, 'name': 'supplier_org', 'source': definition()['target'],
              'target': 'data://warehouse/main/orgs', 'keys': [{'source': 'org', 'target': 'id'}],
              'provenance': {'ref': 'test'}}
    plan = plan_for()
    plan['joins'].append({'relation_id': 'org', 'revision': definition_revision(second),
                          'source_alias': 'suppliers', 'target_alias': 'orgs'})
    plan['select'] = [{'column': {'alias': 'orgs', 'name': 'label'}, 'as': 'org_name'}]
    plan['measures'] = [{'function': 'sum', 'column': {'alias': 'orders', 'name': 'amount'}, 'as': 'total'}]
    plan['group_by'] = [{'alias': 'orgs', 'name': 'label'}]
    plan['order_by'] = [{'column': 'org_name'}]
    query = compile_plan(plan, lambda identifier, _: second if identifier == 'org' else definition(), resolver)
    assert connection.execute(query.sql, query.parameters).fetchall() == [('Org X', 30), ('Org Y', 30)]
    assert len(query.revisions) == 2 and query.warnings
    invalid = deepcopy(plan)
    invalid['joins'][0]['revision'] = 'f' * 64
    with pytest.raises(RelationError, match='pinned revision'):
        compile_plan(invalid, lambda *args: definition(), resolver)
    invalid = plan_for()
    invalid['base']['resource'] = definition()['target']
    with pytest.raises(RelationError, match='direction'):
        compile_plan(invalid, lambda *args: definition(), resolver)


def test_cross_source_requires_trusted_execution_domain(data):
    _, resolver = data
    value = definition()
    value['target'] = value['target'].replace('warehouse', 'another_alias')
    with pytest.raises(RelationError, match='database domain'):
        compile_relation(value, resolver)
    trusted = lambda uri: dict(resolver(uri), execution_domain='same-trusted-database')
    assert compile_relation(value, trusted).sql
    assert compile_validation(value, trusted).queries


def test_postgres_compilation_keeps_placeholders_and_never_opens_connection(data):
    _, resolver = data

    def pg_schema(uri):
        schema = resolver(uri)
        schema['columns'] = [dict(column, type='timestamp with time zone') if column['name'] in
                             ('ordered_at', 'valid_from', 'valid_to') else column for column in schema['columns']]
        return schema

    query = compile_plan(plan_for(), lambda *args: definition(), pg_schema, dialect='postgres')
    assert '%s' in query.sql and '?' not in query.sql and 'julianday' not in query.sql
    assert query.parameters == (False, 101)
    assert len(compile_validation(definition(), pg_schema, 'postgres').queries) == 7


def test_directed_path_preserves_full_conditions_and_validation_history(data):
    connection, resolver = data
    store = RelationStore(connection)
    store.install()
    record = store.put(definition())
    paths = store.paths(definition()['source'], definition()['target'])
    assert paths['paths'][0][0]['definition']['temporal']['end_inclusive'] is False
    assert store.paths(definition()['target'], definition()['source'])['paths'] == []
    _, _, report = execute_validation(connection, resolver)
    result = store.record_validation(record['id'], record['revision'], report,
                                     scope={'all_rows': True}, source_state={'snapshot': 'opaque-fixture'})
    assert result['freshness'] == 'not_assumed'
    saved = store.validations(record['id'], record['revision'])['validations'][0]
    assert saved['report'] == report and saved['source_state'] == {'snapshot': 'opaque-fixture'}
    with pytest.raises(RelationError):
        store.record_validation(record['id'], record['revision'], dict(report, ok=False))
    with pytest.raises(RelationError):
        store.record_validation(record['id'], record['revision'], report, scope=[])


def test_public_schemas_fit_registry_and_contract_examples():
    import json
    from harness.core.registry import check_schema, validate
    from harness.relations import DEFINITION_SCHEMA, PLAN_SCHEMA
    for schema, value in ((DEFINITION_SCHEMA, definition()), (PLAN_SCHEMA, plan_for())):
        check_schema(schema)
        validate(value, schema)
        assert len(json.dumps(schema)) < 65000


def test_postgres_serialized_numeric_counts_are_normalized(data):
    connection, resolver = data
    plan, results, _ = execute_validation(connection, resolver)
    for result in results.values():
        result['rows'][0] = [str(value) for value in result['rows'][0]]
    assert assess_validation(plan, results)['ok']


def test_postgres_mixed_timezone_semantics_require_connector_normalization(data):
    _, resolver = data

    def mixed_schema(uri):
        schema = resolver(uri)
        for column in schema['columns']:
            if column['name'] == 'ordered_at':
                column['type'] = 'timestamp without time zone'
            elif column['name'] in ('valid_from', 'valid_to'):
                column['type'] = 'timestamp with time zone'
        return schema

    with pytest.raises(RelationError, match='connector normalization'):
        compile_relation(definition(), mixed_schema, 'postgres')


def test_postgres_parameter_protocol_escapes_percent_only_inside_observed_identifiers(data):
    _, resolver = data
    value = definition()
    value['temporal'] = None
    value['conditions']['left']['column'] = 'deleted%s"flag'

    def odd_schema(uri):
        observed = resolver(uri)
        for column in observed['columns']:
            if column['name'] == 'deleted':
                column['name'] = 'deleted%s"flag'
        return observed

    relation = compile_relation(value, odd_schema, 'postgres')
    assert '"deleted%%s""flag" = %s' in relation.sql
    validation = compile_validation(value, odd_schema, 'postgres')
    assert '"deleted%%s""flag" = %s' in validation.queries['source_matches'].sql
    query = compile_plan(plan_for(value), lambda *args: value, odd_schema, 'postgres')
    assert query.sql.endswith('LIMIT %s') and '"deleted%%s""flag" = %s' in query.sql


@pytest.mark.parametrize('instant', ['now', '2025', '2451545', '2025-02-30', '2025-13-01'])
def test_sqlite_temporal_values_cannot_invent_clock_or_normalize_invalid_dates(data, instant):
    connection, resolver = data
    connection.execute('UPDATE orders SET ordered_at=? WHERE id=2', (instant,))
    _, _, report = execute_validation(connection, resolver)
    assert report['measurements']['source_temporal']['invalid_rows'] == 1
    assert not report['ok']


def test_explicit_cas_can_restore_immutable_definition_without_reusing_approval():
    connection = sqlite3.connect(':memory:')
    store = RelationStore(connection)
    store.install()
    first = store.put(definition(), relation_id='supplier', status='approved')
    changed = definition()
    changed['conditions']['right']['value'] = True
    second = store.put(changed, relation_id='supplier', expected_revision=first['revision'])
    store.set_status('supplier', second['revision'], 'approved')
    with pytest.raises(RelationError) as stale:
        store.put(definition(), relation_id='supplier', expected_revision=first['revision'])
    assert stale.value.code == 'relation_conflict'
    restored = store.put(definition(), relation_id='supplier', expected_revision=second['revision'], status='approved')
    assert restored['restored'] is True and restored['status'] == 'proposed'
    assert restored['revision'] == first['revision'] and restored['parent_revision'] is None
    assert store.get('supplier', second['revision'])['status'] == 'historical'
    assert connection.execute('SELECT count(*) FROM relation_revisions').fetchone()[0] == 2
