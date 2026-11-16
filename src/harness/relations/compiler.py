"""Deterministic SQL compilation against observed schemas, with bound values only."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import hashlib
import re

from harness.data.sources import parse_resource, temporal_timezone
from .models import (RelationError, _object, alias, canonical, definition_revision, relation_id,
                     resource, revision, text, validate_definition, validate_predicate)


def quote(value):
    return '"' + value.replace('"', '""') + '"'


def family(kind):
    kind = kind.lower().strip()
    if re.search(r'\b(bool|boolean)\b', kind):
        return 'boolean'
    if re.search(r'\b(int|integer|bigint|smallint|tinyint|int2|int4|int8|serial|bigserial|numeric|decimal|real|float|double)\b', kind):
        return 'number'
    if 'timestamp' in kind or 'datetime' in kind or kind == 'date':
        return 'temporal'
    if any(word in kind for word in ('text', 'char', 'string', 'uuid')):
        return 'string'
    return 'unknown'


@dataclass(frozen=True)
class ResolvedSchema:
    resource: str
    source: str
    namespace: str
    name: str
    columns: dict
    fingerprint: str
    execution_domain: str = ''
    temporal_timezone: str | None = None

    @property
    def table(self):
        return quote(self.namespace) + '.' + quote(self.name)


@dataclass(frozen=True)
class CompiledQuery:
    sql: str
    parameters: tuple
    resources: tuple
    revisions: tuple = ()
    schema_fingerprint: str = ''
    limit: int = 1000
    limits: tuple = ()
    warnings: tuple = ()


@dataclass(frozen=True)
class CompiledRelation:
    definition: dict
    sql: str
    parameters: tuple
    schemas: dict
    revision: str
    schema_fingerprint: str
    limits: tuple = ()


class SQLBuilder:
    def __init__(self, resolver, dialect):
        if dialect not in ('sqlite', 'postgres', 'postgresql'):
            raise RelationError('unsupported_dialect', 'Relations support SQLite and PostgreSQL execution')
        self.dialect = 'postgres' if dialect == 'postgresql' else dialect
        self.resolver, self.parameters, self.schemas, self.limits = resolver, [], {}, []

    def resolve(self, uri):
        resource(uri)
        if uri in self.schemas:
            return self.schemas[uri]
        observed = self.resolver(uri)
        if not isinstance(observed, dict):
            raise RelationError('schema_unavailable', 'An observed schema is required for each dataset')
        source, namespace, name = parse_resource(uri)
        if tuple(observed.get(key) for key in ('source', 'namespace', 'name')) != (source, namespace, name):
            raise RelationError('schema_mismatch', 'Observed schema does not match its qualified dataset')
        if observed.get('schema_status') not in (None, '', 'observed', 'current', 'available'):
            raise RelationError('schema_unavailable', 'An unavailable or stale schema cannot authorize SQL compilation')
        columns = observed.get('columns')
        if not isinstance(columns, list) or not columns:
            raise RelationError('schema_unavailable', 'Column metadata is required for SQL compilation')
        by_name = {}
        for column in columns:
            if not isinstance(column, dict):
                raise RelationError('schema_unavailable', 'Malformed observed column metadata')
            column_name = text(column.get('name'), 'observed column')
            kind = column.get('type', column.get('data_type', ''))
            if not isinstance(kind, str) or len(kind) > 256 or column_name in by_name:
                raise RelationError('schema_unavailable', 'Column names must be unique and types must be bounded text')
            by_name[column_name] = kind
        execution_domain = observed.get('execution_domain', '')
        if not isinstance(execution_domain, str) or len(execution_domain) > 512:
            raise RelationError('schema_unavailable', 'Invalid execution domain from the schema resolver')
        if self.schemas:
            first = next(iter(self.schemas.values()))
            if source != first.source and not (execution_domain and execution_domain == first.execution_domain):
                raise RelationError('cross_source_relation', 'Execution requires datasets in the same verified database domain')
        signature = {'resource': uri, 'columns': sorted(by_name.items())}
        try:
            zone=temporal_timezone(observed.get('temporal_timezone'))
        except ValueError:
            raise RelationError('schema_unavailable','The schema resolver supplied an invalid temporal timezone') from None
        if zone is not None:
            signature['temporal_timezone']=zone
        resolved = ResolvedSchema(uri, source, namespace, name, by_name,
                                  hashlib.sha256(canonical(signature).encode()).hexdigest(), execution_domain,zone)
        self.schemas[uri] = resolved
        return resolved

    @property
    def fingerprint(self):
        values = sorted((uri, value.fingerprint) for uri, value in self.schemas.items())
        return hashlib.sha256(canonical(values).encode()).hexdigest()

    def bind(self, value):
        self.parameters.append(value)
        return '?' if self.dialect == 'sqlite' else '%s'

    def finish(self, sql):
        # Psycopg's parameter protocol also parses percent signs inside quoted
        # identifiers. Keep real bind markers, escape observed identifier text.
        if self.dialect != 'postgres' or not self.parameters:
            return sql
        quoted, output = False, []
        for character in sql:
            if character == '"':
                quoted = not quoted
            output.append('%%' if character == '%' and quoted else character)
        return ''.join(output)

    def column(self, schema, owner, name):
        if name not in schema.columns:
            raise RelationError('unknown_relation_column', 'A relation references a column absent from the observed schema',
                details={'resource': schema.resource, 'role': owner, 'column': name,
                    'available_columns': sorted(schema.columns)[:200],
                    'available_columns_truncated': len(schema.columns) > 200,
                    'repair': 'correct_observed_column_preserve_complete_definition'})
        return quote(owner) + '.' + quote(name), family(schema.columns[name])

    def operand(self, value, bindings, *, plan=False):
        if 'type' in value:
            kind, item = value['type'], value['value']
            if kind in ('date', 'datetime') and self.dialect == 'postgres':
                item = date.fromisoformat(item) if kind == 'date' else datetime.fromisoformat(item)
            return self.bind(item), {'integer': 'number', 'date': 'temporal', 'datetime': 'temporal'}.get(kind, kind)
        owner = value['alias' if plan else 'side']
        if owner not in bindings:
            raise RelationError('unknown_relation_alias', 'Column references require an already bound role')
        schema, sql_alias = bindings[owner]
        return self.column(schema, sql_alias, value['column'])

    def compatible(self, first, second):
        if first == 'unknown' or second == 'unknown':
            raise RelationError('unknown_relation_type', 'The source must expose supported types for compared columns')
        if first != second:
            raise RelationError('incompatible_relation_types', 'Comparison operands have incompatible observed types')

    def temporal(self, sql, kind):
        if self.dialect == 'sqlite' and kind in ('string', 'temporal'):
            if sql == '?':  # Validated date/datetime literal, bound exactly once.
                return 'julianday(' + sql + ')'
            day = f'substr({sql},1,10)'
            pattern = '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
            # SQLite otherwise accepts 'now', Julian numbers and invalid days
            # normalized into another month. A snapshot must not invent time.
            return (f"(CASE WHEN typeof({sql})='text' AND {day} GLOB '{pattern}' "
                    f"AND date({day},'+0 days')={day} THEN julianday({sql}) END)")
        if kind != 'temporal':
            raise RelationError('incompatible_relation_types', 'Temporal comparisons require observed temporal columns')
        return sql

    def check_temporal_zones(self, values, bindings, *, plan=False):
        """Do not let a PostgreSQL session timezone invent a missing business rule."""
        if self.dialect != 'postgres':
            return
        zones,declared = set(),set()
        for value in values:
            if 'type' in value:
                if value['type'] not in ('date','datetime'):
                    return None
                zones.add('aware' if value['type'] == 'datetime' else 'naive')
            else:
                owner = value['alias' if plan else 'side']
                if owner not in bindings or value['column'] not in bindings[owner][0].columns:
                    return None
                schema = bindings[owner][0]
                kind = schema.columns[value['column']].lower()
                if family(kind)!='temporal':
                    return None
                zones.add('aware' if 'with time zone' in kind or kind == 'timestamptz' else 'naive')
                if schema.temporal_timezone is not None:
                    declared.add(schema.temporal_timezone)
        if zones=={'aware'}:
            return None  # Already absolute instants; no naive value to normalize.
        if len(declared)>1:
            raise RelationError('inconsistent_temporal_timezone',
                                'Compared temporal datasets declare different normalization timezones')
        if len(zones) > 1:
            if len(declared)==1:
                # Every naive column requires its own trusted declaration.
                for value in values:
                    if 'type' not in value:
                        schema=bindings[value['alias' if plan else 'side']][0]
                        kind=schema.columns[value['column']].lower()
                        aware='with time zone' in kind or kind=='timestamptz'
                        if not aware and schema.temporal_timezone is None:
                            break
                else:
                    return next(iter(declared))
            raise RelationError('ambiguous_temporal_timezone',
                                'Timezone-aware and timezone-free temporal values require an explicit connector normalization')
        return None

    def normalized_temporal(self,sql,value,bindings,zone,*,plan=False):
        """Assign a declared zone to a date/naive value; retain aware instants."""
        if zone is None or self.dialect!='postgres':
            return sql
        if 'type' in value:
            aware=value['type']=='datetime'
        else:
            schema=bindings[value['alias' if plan else 'side']][0]
            kind=schema.columns[value['column']].lower()
            aware='with time zone' in kind or kind=='timestamptz'
        if aware:
            return sql
        return '(CAST('+sql+' AS timestamp without time zone) AT TIME ZONE '+self.bind(zone)+')'

    def predicate(self, predicate, bindings, *, plan=False):
        for group, operator in (('all', ' AND '), ('any', ' OR ')):
            if group in predicate:
                return '(' + operator.join(self.predicate(item, bindings, plan=plan) for item in predicate[group]) + ')'
        if 'not' in predicate:
            return '(NOT ' + self.predicate(predicate['not'], bindings, plan=plan) + ')'
        operation = predicate['op']
        if operation in ('is_null', 'is_not_null'):
            value, _ = self.operand(predicate['operand'], bindings, plan=plan)
            return '(' + value + (' IS NULL)' if operation == 'is_null' else ' IS NOT NULL)')
        zone=self.check_temporal_zones([predicate['left'],predicate['right']],bindings,plan=plan)
        left, left_kind = self.operand(predicate['left'], bindings, plan=plan)
        left=self.normalized_temporal(left,predicate['left'],bindings,zone,plan=plan)
        right, right_kind = self.operand(predicate['right'], bindings, plan=plan)
        right=self.normalized_temporal(right,predicate['right'],bindings,zone,plan=plan)
        if self.dialect == 'sqlite' and 'temporal' in (left_kind, right_kind):
            if any('type' in item and item['type'] not in ('date', 'datetime')
                   for item in (predicate['left'], predicate['right'])):
                raise RelationError('incompatible_relation_types', 'Temporal comparisons require typed date or datetime literals')
            left, right = self.temporal(left, left_kind), self.temporal(right, right_kind)
        else:
            self.compatible(left_kind, right_kind)
        operator = {'eq': '=', 'ne': '<>', 'lt': '<', 'lte': '<=', 'gt': '>', 'gte': '>='}[operation]
        return f'({left} {operator} {right})'

    def relation(self, definition, source_alias='s', target_alias='t'):
        source, target = self.resolve(definition['source']), self.resolve(definition['target'])
        bindings = {'source': (source, source_alias), 'target': (target, target_alias)}
        parts = []
        for pair in definition['keys']:
            operands=[{'side':'source','column':pair['source']},{'side':'target','column':pair['target']}]
            zone=self.check_temporal_zones(operands,bindings)
            left, left_kind = self.column(source, source_alias, pair['source'])
            left=self.normalized_temporal(left,operands[0],bindings,zone)
            right, right_kind = self.column(target, target_alias, pair['target'])
            right=self.normalized_temporal(right,operands[1],bindings,zone)
            self.compatible(left_kind, right_kind)
            parts.append(f'({left} = {right})')
        if definition['conditions']:
            parts.append(self.predicate(definition['conditions'], bindings))
        temporal = definition['temporal']
        if temporal:
            zone=self.check_temporal_zones([temporal[key] for key in ('at', 'start', 'end')], bindings)
            if self.dialect == 'sqlite':
                message = 'SQLite temporal comparisons require ISO calendar values and use julianday precision; timezone-free values are interpreted as UTC.'
                if message not in self.limits:
                    self.limits.append(message)
            for edge in ('start', 'end'):
                at,at_kind=self.operand(temporal['at'],bindings)
                at=self.temporal(at,at_kind)
                at=self.normalized_temporal(at,temporal['at'],bindings,zone)
                boundary, kind = self.operand(temporal[edge], bindings)
                normalized = self.temporal(boundary, kind)
                normalized=self.normalized_temporal(normalized,temporal[edge],bindings,zone)
                operation = ('>=' if temporal['start_inclusive'] else '>') if edge == 'start' else ('<=' if temporal['end_inclusive'] else '<')
                condition = f'{at} {operation} {normalized}'
                if temporal['open_' + edge]:
                    condition = f'({boundary} IS NULL OR {condition})'
                parts.append('(' + condition + ')')
            # Even two unbounded boundaries cannot match a missing/invalid source instant.
            at,at_kind=self.operand(temporal['at'],bindings)
            at=self.temporal(at,at_kind)
            parts.append('(' + at + ' IS NOT NULL)')
        for side, schema in (('source', source), ('target', target)):
            for column in definition[side + '_grain']:
                self.column(schema, side, column)
        return '(' + ' AND '.join(parts) + ')'


def compile_relation(definition, schema_resolver, dialect='sqlite'):
    definition = validate_definition(definition)
    builder = SQLBuilder(schema_resolver, dialect)
    sql = builder.relation(definition)
    limits = ('SQL NULL equality does not match missing keys.', *builder.limits)
    return CompiledRelation(definition, builder.finish(sql), tuple(builder.parameters), dict(builder.schemas),
                            definition_revision(definition), builder.fingerprint, limits)


def _array(value, label, maximum):
    if not isinstance(value, list) or len(value) > maximum:
        raise RelationError('invalid_relation_plan', f'{label} must be a list of at most {maximum} entries')
    return value


def compile_plan(plan, relation_resolver, schema_resolver, dialect='sqlite'):
    _object(plan, ('schema_version', 'base', 'joins', 'select', 'measures', 'group_by', 'where', 'order_by', 'limit'),
            ('schema_version', 'base'), 'relation plan')
    if type(plan['schema_version']) is not int or plan['schema_version'] != 1:
        raise RelationError('unsupported_relation_version', 'Unsupported relation plan version')
    base = _object(plan['base'], ('resource', 'alias'), ('resource', 'alias'), 'base dataset')
    builder = SQLBuilder(schema_resolver, dialect)
    base_alias = alias(base['alias'])
    base_schema = builder.resolve(base['resource'])
    bindings = {base_alias: (base_schema, base_alias)}
    joins, revisions = [], []
    for item in _array(plan.get('joins', []), 'joins', 8):
        _object(item, ('relation_id', 'revision', 'source_alias', 'target_alias', 'join_type'),
                ('relation_id', 'revision', 'source_alias', 'target_alias'), 'join')
        identifier, wanted = relation_id(item['relation_id']), revision(item['revision'])
        record = relation_resolver(identifier, wanted)
        if not isinstance(record, dict):
            raise RelationError('relation_not_found', 'The requested immutable relation revision is unavailable')
        definition = validate_definition(record.get('definition', record))
        if definition_revision(definition) != wanted:
            raise RelationError('relation_revision_mismatch', 'Resolved relation differs from the pinned revision')
        if record.get('status') == 'retired':
            raise RelationError('relation_retired', 'A retired relation cannot be executed')
        source_alias, target_alias = alias(item['source_alias']), alias(item['target_alias'])
        if source_alias not in bindings or target_alias in bindings:
            raise RelationError('invalid_relation_plan', 'A join requires an existing source alias and a distinct new target alias')
        if bindings[source_alias][0].resource != definition['source']:
            raise RelationError('invalid_relation_direction', 'A relation must be applied in its declared source-to-target direction')
        join_type = item.get('join_type', 'left')
        if join_type not in ('left', 'inner'):
            raise RelationError('invalid_relation_plan', 'Only explicit left and inner joins are supported')
        on = builder.relation(definition, source_alias, target_alias)
        target_schema = builder.resolve(definition['target'])
        bindings[target_alias] = (target_schema, target_alias)
        joins.append(f'{join_type.upper()} JOIN {target_schema.table} AS {quote(target_alias)} ON {on}')
        revisions.append({'relation_id': identifier, 'revision': wanted})

    def selected_column(value):
        _object(value, ('alias', 'name'), ('alias', 'name'), 'selected column')
        owner = alias(value['alias'])
        if owner not in bindings:
            raise RelationError('unknown_relation_alias', 'Selection references an unbound dataset')
        return builder.column(bindings[owner][0], owner, text(value['name'], 'column'))

    outputs, selected, projection = set(), [], []

    def output_name(item):
        name = alias(item.get('as'))
        if name in outputs:
            raise RelationError('invalid_relation_plan', 'Output names must be unique')
        outputs.add(name)
        return name

    for item in _array(plan.get('select', []), 'select', 100):
        _object(item, ('column', 'as'), ('column', 'as'), 'selection')
        sql, _ = selected_column(item['column'])
        selected.append(sql)
        projection.append(sql + ' AS ' + quote(output_name(item)))
    measures = _array(plan.get('measures', []), 'measures', 32)
    for item in measures:
        _object(item, ('function', 'column', 'distinct', 'as'), ('function', 'as'), 'measure')
        function, distinct = item['function'], item.get('distinct', False)
        if function not in ('count', 'sum', 'avg', 'min', 'max') or type(distinct) is not bool:
            raise RelationError('invalid_relation_plan', 'Unsupported aggregate function or distinct flag')
        if 'column' not in item:
            if function != 'count' or distinct:
                raise RelationError('invalid_relation_plan', 'Only non-distinct count may omit a column')
            expression = '*'
        else:
            expression, kind = selected_column(item['column'])
            if function in ('sum', 'avg') and kind != 'number':
                raise RelationError('incompatible_relation_types', 'Numeric measures require observed numeric columns')
            if function in ('min', 'max') and kind in ('unknown', 'boolean'):
                raise RelationError('incompatible_relation_types', 'Min/max requires an ordered supported column type')
        expression = ('DISTINCT ' if distinct else '') + expression
        projection.append(function.upper() + '(' + expression + ') AS ' + quote(output_name(item)))
    if not projection:
        raise RelationError('invalid_relation_plan', 'At least one explicit selection or measure is required')
    groups = [selected_column(item)[0] for item in _array(plan.get('group_by', []), 'group_by', 32)]
    if len(groups) != len(set(groups)):
        raise RelationError('invalid_relation_plan', 'Grouping columns must be unique')
    if (measures or groups) and not set(selected).issubset(groups):
        raise RelationError('invalid_relation_plan', 'All non-aggregated selections must be explicitly grouped')
    where = ''
    if plan.get('where') is not None:
        where = ' WHERE ' + builder.predicate(validate_predicate(plan['where'], plan=True), bindings, plan=True)
    ordering = []
    for item in _array(plan.get('order_by', []), 'order_by', 32):
        _object(item, ('column', 'direction'), ('column',), 'ordering')
        name, direction = item['column'], item.get('direction', 'asc')
        if name not in outputs or direction not in ('asc', 'desc'):
            raise RelationError('invalid_relation_plan', 'Ordering uses named outputs and an explicit direction')
        ordering.append(quote(name) + ' ' + direction.upper())
    limit = plan.get('limit', 100)
    if type(limit) is not int or not 1 <= limit <= 10000:
        raise RelationError('invalid_relation_plan', 'Result limit must be between 1 and 10000')
    sql = ('SELECT ' + ', '.join(projection) + ' FROM ' + base_schema.table + ' AS ' + quote(base_alias)
           + (' ' + ' '.join(joins) if joins else '') + where
           + (' GROUP BY ' + ', '.join(groups) if groups else '')
           + (' ORDER BY ' + ', '.join(ordering) if ordering else '') + ' LIMIT ' + builder.bind(limit + 1))
    limits = ('Results require a fresh validation in the same source snapshot before interpretation.', *builder.limits)
    if not ordering:
        limits += ('Result ordering is unspecified because the plan declares no ordering.',)
    return CompiledQuery(builder.finish(sql), tuple(builder.parameters), tuple(builder.schemas), tuple(revisions),
                         builder.fingerprint, limit, limits,
                         ('Aggregate fan-out must be checked by the execution policy.',) if measures and joins else ())
