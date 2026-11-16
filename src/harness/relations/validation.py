"""Exhaustive relation measurements and honest interpretation of incomplete results."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import re

from .compiler import CompiledQuery, SQLBuilder, quote
from .models import RelationError, definition_revision, predicate_sides, validate_definition


@dataclass(frozen=True)
class ValidationPlan:
    queries: dict
    revision: str
    schema_fingerprint: str
    definition: dict
    limits: tuple = ()


def compile_validation(definition, schema_resolver, dialect='sqlite'):
    definition = validate_definition(definition)
    wanted = definition_revision(definition)
    initial = SQLBuilder(schema_resolver, dialect)
    try:
        initial.relation(definition)
    except RelationError as error:
        if error.code == 'unknown_relation_column':
            error.details.update(submitted_definition=definition,
                observed_schemas=[{'resource': uri,
                    'columns': [{'name': name, 'type': kind} for name, kind in list(schema.columns.items())[:200]],
                    'columns_truncated': len(schema.columns) > 200}
                    for uri, schema in initial.schemas.items()])
        raise
    source, target = initial.schemas[definition['source']], initial.schemas[definition['target']]
    queries, limits = {}, []

    def builder():
        return SQLBuilder(lambda uri: {'source': initial.schemas[uri].source,
            'namespace': initial.schemas[uri].namespace, 'name': initial.schemas[uri].name,
            'execution_domain': initial.schemas[uri].execution_domain,
            'temporal_timezone':initial.schemas[uri].temporal_timezone,
            'columns': [{'name': name, 'type': kind} for name, kind in initial.schemas[uri].columns.items()]}, dialect)

    def add(name, sql, context):
        queries[name] = CompiledQuery(context.finish(sql), tuple(context.parameters), tuple(initial.schemas), (),
                                     initial.fingerprint, 1)

    # A row number is an internal physical identity, never an asserted business
    # key. Grouping on declared keys would silently merge duplicate physical rows.
    marker = '__harness_relation_row'
    while marker in source.columns or marker in target.columns:
        marker += '_'
    referenced = {side: {pair[side] for pair in definition['keys']} for side in ('source', 'target')}

    def collect(value):
        if isinstance(value, dict):
            if value.get('side') in referenced and 'column' in value:
                referenced[value['side']].add(value['column'])
            for nested in value.values():
                collect(nested)
        elif isinstance(value, list):
            for nested in value:
                collect(nested)
    collect(definition['conditions'])
    collect(definition['temporal'])

    def physical_rows(side, table, owner):
        projection = ', '.join(quote(owner) + '.' + quote(name) for name in sorted(referenced[side]))
        return (f'{quote("relation_" + side)} AS (SELECT ROW_NUMBER() OVER () AS {quote(marker)}, '
                f'{projection} FROM {table.table} AS {quote(owner)})')

    physical = physical_rows('source', source, 's') + ', ' + physical_rows('target', target, 't')

    for side, table, other in (('source', source, target), ('target', target, source)):
        context = builder()
        on = context.relation(definition)
        outer, inner = ('s', 't') if side == 'source' else ('t', 's')
        other_side = 'target' if side == 'source' else 'source'
        sql = (f'WITH {physical}, "relation_matches" AS ('
               f'SELECT COUNT({quote(inner)}.{quote(marker)}) AS "matches" '
               f'FROM {quote("relation_" + side)} AS {quote(outer)} '
               f'LEFT JOIN {quote("relation_" + other_side)} AS {quote(inner)} ON {on} '
               f'GROUP BY {quote(outer)}.{quote(marker)}) '
               'SELECT COUNT(*) AS "rows", '
               'COALESCE(SUM(CASE WHEN "matches" = 0 THEN 1 ELSE 0 END),0) AS "unmatched_rows", '
               'COALESCE(SUM(CASE WHEN "matches" = 1 THEN 1 ELSE 0 END),0) AS "single_match_rows", '
               'COALESCE(SUM(CASE WHEN "matches" > 1 THEN 1 ELSE 0 END),0) AS "multi_match_rows", '
               'COALESCE(SUM("matches"),0) AS "joined_rows", COALESCE(MAX("matches"),0) AS "max_matches" '
               'FROM "relation_matches"')
        add(side + '_matches', sql, context)
        grain = definition[side + '_grain']
        if not grain:
            limits.append(side + '_grain_not_declared')
            continue
        context = builder()
        names = ', '.join(quote(column) for column in grain)
        nulls = ' OR '.join(quote(column) + ' IS NULL' for column in grain)
        sql = (f'WITH "relation_grains" AS (SELECT COUNT(*) AS "n" FROM {table.table} '
               f'GROUP BY {names}) SELECT '
               f'(SELECT COUNT(*) FROM {table.table} WHERE {nulls}) AS "null_grain_rows", '
               'COALESCE(SUM(CASE WHEN "n">1 THEN 1 ELSE 0 END),0) AS "duplicate_groups", '
               'COALESCE(SUM(CASE WHEN "n">1 THEN "n" ELSE 0 END),0) AS "duplicate_rows" '
               'FROM "relation_grains"')
        add(side + '_grain', sql, context)

    temporal = definition['temporal']
    if temporal:
        context = builder()
        context.relation(definition)
        # Relation params are not present in this query: use a separate context.
        context.parameters.clear()
        at, at_kind = context.column(source, 's', temporal['at']['column'])
        normalized_at = context.temporal(at, at_kind)
        sql = f'SELECT COUNT(*) AS "invalid_rows" FROM {source.table} AS "s" WHERE {normalized_at} IS NULL'
        add('source_temporal', sql, context)

        start, start_kind = context.column(target, 't', temporal['start']['column'])
        end, end_kind = context.column(target, 't', temporal['end']['column'])
        bindings={'target':(target,'t')}
        zone=context.check_temporal_zones([temporal['start'],temporal['end']],bindings)
        invalid = []
        for edge, raw, kind in (('start', start, start_kind), ('end', end, end_kind)):
            if context.dialect=='sqlite':
                invalid.append(f'({raw} IS NOT NULL AND {context.temporal(raw,kind)} IS NULL)')
            if not temporal['open_' + edge]:
                invalid.append(raw + ' IS NULL')
        operation = '>' if temporal['start_inclusive'] and temporal['end_inclusive'] else '>='
        start_time=context.normalized_temporal(context.temporal(start,start_kind),temporal['start'],bindings,zone)
        end_time=context.normalized_temporal(context.temporal(end,end_kind),temporal['end'],bindings,zone)
        invalid.append(f'({start_time} {operation} {end_time})')
        sql = f'SELECT COUNT(*) AS "invalid_rows" FROM {target.table} AS "t" WHERE ' + ' OR '.join(invalid)
        add('target_temporal', sql, context)

        conditions = definition['conditions']
        if predicate_sides(conditions) - {'target'}:
            limits.append('overlap_requires_source_context')
        else:
            context = builder()
            context.resolve(definition['target'])
            selected = sorted(set([pair['target'] for pair in definition['keys']]
                                  + [temporal['start']['column'], temporal['end']['column']]))
            # Internal names cannot collide with client columns (the CTE remaps every selected column).
            remapped = {name: 'c' + str(index) for index, name in enumerate(selected)}
            projection = ', '.join('"t".' + quote(name) + ' AS ' + quote(remapped[name]) for name in selected)
            where = ' WHERE ' + context.predicate(conditions, {'target': (target, 't')}) if conditions else ''
            on = [f'"a".{quote(remapped[pair["target"]])} = "b".{quote(remapped[pair["target"]])}'
                  for pair in definition['keys']]
            for first, second in (('a', 'b'), ('b', 'a')):
                first_start = quote(first) + '.' + quote(remapped[temporal['start']['column']])
                second_end = quote(second) + '.' + quote(remapped[temporal['end']['column']])
                comparison = '<=' if temporal['start_inclusive'] and temporal['end_inclusive'] else '<'
                start_time=context.normalized_temporal(context.temporal(first_start,start_kind),temporal['start'],bindings,zone)
                end_time=context.normalized_temporal(context.temporal(second_end,end_kind),temporal['end'],bindings,zone)
                expression = start_time + ' ' + comparison + ' ' + end_time
                if temporal['open_start']:
                    expression = f'{first_start} IS NULL OR ({expression})'
                if temporal['open_end']:
                    expression = f'{second_end} IS NULL OR ({expression})'
                on.append('(' + expression + ')')
            on.append('"a"."relation_row_number" < "b"."relation_row_number"')
            sql = (f'WITH "relation_intervals" AS (SELECT ROW_NUMBER() OVER () AS "relation_row_number", '
                   f'{projection} FROM {target.table} AS "t"{where}) '
                   'SELECT COUNT(*) AS "overlapping_pairs" FROM "relation_intervals" AS "a" '
                   'JOIN "relation_intervals" AS "b" ON ' + ' AND '.join(on))
            add('target_overlaps', sql, context)
        if initial.dialect == 'sqlite':
            limits.append('sqlite_temporal_julianday_precision')
    return ValidationPlan(queries, wanted, initial.fingerprint, definition, tuple(limits))


_METRICS = {
    'source_matches': ('rows', 'unmatched_rows', 'single_match_rows', 'multi_match_rows', 'joined_rows', 'max_matches'),
    'target_matches': ('rows', 'unmatched_rows', 'single_match_rows', 'multi_match_rows', 'joined_rows', 'max_matches'),
    'source_grain': ('null_grain_rows', 'duplicate_groups', 'duplicate_rows'),
    'target_grain': ('null_grain_rows', 'duplicate_groups', 'duplicate_rows'),
    'source_temporal': ('invalid_rows',), 'target_temporal': ('invalid_rows',),
    'target_overlaps': ('overlapping_pairs',),
}


def _measurement(value, expected):
    if (not isinstance(value, dict) or value.get('truncated') is not False
            or value.get('error') or value.get('status') in ('failed', 'error')):
        raise ValueError('missing_failed_or_truncated')
    columns, rows = value.get('columns'), value.get('rows')
    if not isinstance(columns, list) or not isinstance(rows, list) or len(rows) != 1:
        raise ValueError('malformed_measurement')
    if len(columns) != len(set(columns)) or set(columns) != set(expected):
        raise ValueError('malformed_measurement')
    row = rows[0]
    if isinstance(row, dict):
        if set(row) != set(columns):
            raise ValueError('malformed_measurement')
        values = row
    elif isinstance(row, (list, tuple)) and len(row) == len(columns):
        values = dict(zip(columns, row))
    else:
        raise ValueError('malformed_measurement')
    normalized = {}
    for key, item in values.items():
        # The shared source serializer represents PostgreSQL NUMERIC SUM(count)
        # as decimal text. Accept integral canonical counts, never floats or NaN.
        if isinstance(item, str) and re.fullmatch(r'[0-9]{1,40}', item):
            item = int(item)
        if isinstance(item, Decimal) and item.is_finite() and item == item.to_integral_value():
            item = int(item)
        if type(item) is not int or item < 0:
            raise ValueError('malformed_measurement')
        normalized[key] = item
    if 'joined_rows' in normalized:
        if (normalized['rows'] != sum(normalized[key] for key in ('unmatched_rows', 'single_match_rows', 'multi_match_rows'))
                or normalized['joined_rows'] < normalized['single_match_rows'] + 2 * normalized['multi_match_rows']
                or (normalized['rows'] == 0 and any(normalized.values()))
                or (normalized['multi_match_rows'] > 0 and normalized['max_matches'] < 2)
                or (normalized['multi_match_rows'] == 0 and normalized['max_matches'] > 1)
                or normalized['joined_rows'] > normalized['rows'] * normalized['max_matches']):
            raise ValueError('inconsistent_measurement')
    if 'duplicate_groups' in normalized and normalized['duplicate_rows'] < 2 * normalized['duplicate_groups']:
        raise ValueError('inconsistent_measurement')
    return normalized


def assess_validation(plan, results):
    """A complete measurement is not an approval, nor a promise about a later snapshot."""
    measurements, violations, limits, incomplete = {}, [], list(plan.limits), []
    results = results if isinstance(results, dict) else {}
    for name in plan.queries:
        try:
            measurements[name] = _measurement(results.get(name), _METRICS[name])
        except (ValueError, TypeError) as error:
            incomplete.append({'code': 'measurement_incomplete', 'measurement': name, 'reason': str(error)})
    for side in ('source', 'target'):
        matched = measurements.get(side + '_matches')
        grain = measurements.get(side + '_grain')
        if not plan.definition[side + '_grain']:
            incomplete.append({'code': 'grain_not_declared', 'side': side})
        if matched and matched['rows'] == 0:
            incomplete.append({'code': 'empty_dataset', 'side': side})
        if grain:
            for metric in ('null_grain_rows', 'duplicate_groups'):
                if grain[metric]:
                    violations.append({'code': metric, 'side': side, 'count': grain[metric]})
        temporal = measurements.get(side + '_temporal')
        if temporal and temporal['invalid_rows']:
            violations.append({'code': 'invalid_temporal_rows', 'side': side, 'count': temporal['invalid_rows']})
    source, target = measurements.get('source_matches'), measurements.get('target_matches')
    if source and target and source['joined_rows'] != target['joined_rows']:
        incomplete.append({'code': 'inconsistent_snapshot', 'reason': 'Directional match totals differ'})
    if source and source['unmatched_rows']:
        violations.append({'code': 'unmatched_source_rows', 'count': source['unmatched_rows']})
    expected = plan.definition['cardinality']
    for side, matched, constrained in (('source', source, expected in ('1:1', 'N:1')),
                                      ('target', target, expected in ('1:1', '1:N'))):
        if matched and matched['multi_match_rows'] and constrained:
            violations.append({'code': 'cardinality_exceeded', 'side': side, 'count': matched['multi_match_rows']})
    overlaps = measurements.get('target_overlaps')
    if overlaps and overlaps['overlapping_pairs']:
        violations.append({'code': 'overlapping_intervals', 'count': overlaps['overlapping_pairs']})
    if 'overlap_requires_source_context' in plan.limits:
        incomplete.append({'code': 'overlap_not_exhaustive', 'reason': 'Conditions depend on a source row'})
    observed = 'unknown'
    if source and target and source['joined_rows'] > 0:
        source_many, target_many = bool(source['multi_match_rows']), bool(target['multi_match_rows'])
        observed = 'N:M' if source_many and target_many else '1:N' if source_many else 'N:1' if target_many else '1:1'
    # Violations remain visible even when another check is incomplete.
    status = 'incomplete' if incomplete else 'invalid' if violations else 'valid'
    structural = [item for item in violations if item['code'] != 'unmatched_source_rows']
    structure_status = 'incomplete' if incomplete else 'invalid' if structural else 'valid'
    coverage = {'status': 'unmeasured' if source is None else 'empty' if source['rows'] == 0
        else 'partial' if source['unmatched_rows'] else 'complete',
        'source_rows': source['rows'] if source is not None else None,
        'unmatched_source_rows': source['unmatched_rows'] if source is not None else None,
        'interpretation': 'Unmatched source rows are lost by an inner join and retained by a left join; this alone does not invalidate the relation.'}
    aggregation = {'source_rows_multiplied': bool(source['multi_match_rows']) if source is not None else None,
        'target_rows_repeated': bool(target['multi_match_rows']) if target is not None else None,
        'inner_join_loses_source_rows': bool(source['unmatched_rows']) if source is not None else None,
        'left_join_preserves_source_rows': source['multi_match_rows'] == 0 if source is not None else None,
        'scope': 'Physical row multiplicity only; no amount reconciliation or business acceptance is implied.'}
    return {'relation_revision': plan.revision, 'schema_fingerprint': plan.schema_fingerprint,
            'ok': status == 'valid', 'status': status, 'measurements': measurements,
            'observed_cardinality': observed, 'expected_cardinality': expected,
            'violations': violations, 'incomplete_checks': incomplete, 'limits': limits,
            'structural_validity': {'status': structure_status, 'violations': structural, 'incomplete_checks': incomplete},
            'coverage': coverage, 'aggregation_safety': aggregation,
            'scope': 'all_visible_rows_in_execution_snapshot',
            'freshness': 'not_assumed', 'business_approval': False}
