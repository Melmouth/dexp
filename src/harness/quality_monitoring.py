"""Operator-owned mapping from a PostgreSQL monitoring table to quality inputs.

Configuration describes existing observations. It neither creates monitoring
data nor chooses a date column in a business table. No connection is opened by
validation or query construction; the shared SQL executor owns access policy.
"""
from __future__ import annotations

from copy import deepcopy
import math


FIELDS = ('object_name', 'schema_name', 'table_name', 'frequency', 'verdict', 'delay_hours',
          'row_count', 'previous_row_count')
MAX_OVERVIEW_ROWS = 500


def _identifier(value: object) -> str:
    if (not isinstance(value, str) or not value.strip() or '\x00' in value
            or len(value.encode('utf-8')) > 63):
        raise ValueError('Quality monitoring identifiers must be nonempty PostgreSQL names (63 bytes maximum)')
    return value


def normalize_monitoring(value: object) -> dict:
    """Validate one mapping, independently of the configured source registry."""
    if not isinstance(value, dict) or set(value) - {'source', 'schema', 'table', 'columns', 'filters'}:
        raise ValueError('Quality monitoring expects source, schema, table, columns and optional filters')
    if not {'source', 'schema', 'table', 'columns'} <= set(value):
        raise ValueError('Quality monitoring requires source, schema, table and columns')
    if not isinstance(value['source'], str) or not value['source'].strip():
        raise ValueError('Quality monitoring source must be a configured source alias')
    _identifier(value['schema'])
    _identifier(value['table'])
    columns = value['columns']
    allowed = {'object_name', 'schema_name', 'table_name', 'updated_at', 'frequency', 'verdict',
               'row_count', 'previous_row_count'}
    if not isinstance(columns, dict) or set(columns) - allowed or 'updated_at' not in columns:
        raise ValueError('Quality monitoring columns require updated_at and a table identity')
    if 'object_name' in columns:
        if 'schema_name' in columns or 'table_name' in columns:
            raise ValueError('Use object_name or schema_name/table_name, never both')
    elif not {'schema_name', 'table_name'} <= set(columns):
        raise ValueError('Quality monitoring requires object_name or both schema_name and table_name')
    if 'previous_row_count' in columns and 'row_count' not in columns:
        raise ValueError('Quality monitoring previous_row_count requires row_count')
    for name in columns.values():
        _identifier(name)
    filters = value.get('filters', {})
    if not isinstance(filters, dict):
        raise ValueError('Quality monitoring filters must map column names to scalar values')
    for key, scalar in filters.items():
        _identifier(key)
        if type(scalar) not in (str, int, bool) or (isinstance(scalar, str) and '\x00' in scalar):
            raise ValueError('Quality monitoring filter values must be strings, integers or booleans')
    result = deepcopy(value)
    result['filters'] = deepcopy(filters)
    return result


def validate_quality_monitoring(value: object, sources: dict) -> dict[str, dict]:
    """Validate the TOML contract without source I/O or environment access."""
    if not isinstance(value, dict):
        raise ValueError('harness.quality_monitoring must be a table keyed by source alias')
    result = {}
    for target, settings in value.items():
        normalized = normalize_monitoring(settings)
        for alias in (target, normalized['source']):
            source = sources.get(alias)
            if not isinstance(source, dict) or source.get('driver') != 'postgres':
                raise ValueError('Quality monitoring target and source must be declared PostgreSQL source aliases')
        result[target] = normalized
    return result


def _quoted(value: str) -> str:
    return '"' + _identifier(value).replace('"', '""') + '"'


def _literal(value: str | int | bool) -> str:
    if isinstance(value, bool):
        return 'TRUE' if value else 'FALSE'
    if isinstance(value, int):
        return str(value)
    # Explicit escape-string syntax is independent of standard_conforming_strings.
    return "E'" + value.replace('\\', '\\\\').replace("'", "''") + "'"


def monitoring_query(settings: dict, *, target: tuple[str, str] | None = None) -> str:
    """Build a bounded SELECT, never accepting SQL expressions from configuration.

    PostgreSQL computes elapsed hours using its own clock and timestamp rules,
    avoiding text/date parsing and application-local timezone assumptions.
    """
    settings = normalize_monitoring(settings)
    columns = settings['columns']
    expressions = {key: _quoted(columns[key]) if key in columns else 'NULL' for key in FIELDS}
    expressions['delay_hours'] = (
        f'(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - {_quoted(columns["updated_at"])})) / 3600.0)')
    select = ', '.join(f'{expressions[key]} AS {_quoted(key)}' for key in FIELDS)
    predicates = [f'{_quoted(key)} = {_literal(value)}' for key, value in sorted(settings['filters'].items())]
    if target is not None:
        schema, table = target
        _identifier(schema)
        _identifier(table)
        if 'object_name' in columns:
            predicates.append(f'{expressions["object_name"]} = {_literal(schema + "." + table)}')
        else:
            predicates.extend((f'{expressions["schema_name"]} = {_literal(schema)}',
                               f'{expressions["table_name"]} = {_literal(table)}'))
    query = f'SELECT {select} FROM {_quoted(settings["schema"])}.{_quoted(settings["table"])}'
    if predicates:
        query += ' WHERE ' + ' AND '.join(predicates)
    if target is None:
        # A bounded overview must not imply a global severity ranking.
        order = 'object_name' if 'object_name' in columns else 'schema_name, table_name'
        query += f' ORDER BY {order}'
    return query + f' LIMIT {2 if target is not None else MAX_OVERVIEW_ROWS + 1}'


def monitoring_rows(columns: list[str], rows: list[tuple]) -> list[dict]:
    """Reject ambiguous/malformed observations; absent measurements stay absent."""
    if tuple(columns) != FIELDS:
        raise ValueError('Quality monitoring returned an unexpected projection')
    result, seen = [], set()
    for row in rows:
        if len(row) != len(FIELDS):
            raise ValueError('Quality monitoring returned an incomplete observation')
        item = dict(zip(FIELDS, row))
        if item['object_name'] is not None:
            identity = str(item['object_name']).split('.', 1)
            if len(identity) != 2:
                raise ValueError('Quality monitoring object_name must identify schema.table')
            item['schema_name'], item['table_name'] = identity
        _identifier(item['schema_name'])
        _identifier(item['table_name'])
        identity = (item['schema_name'], item['table_name'])
        if identity in seen:
            raise ValueError('Quality monitoring contains duplicate current observations for a table')
        seen.add(identity)
        if item['delay_hours'] is not None:
            try:
                delay = float(item['delay_hours'])
            except (TypeError, ValueError, OverflowError):
                raise ValueError('Quality monitoring delay must be a finite number') from None
            if isinstance(item['delay_hours'], bool) or not math.isfinite(delay) or delay < 0:
                raise ValueError('Quality monitoring delay must be finite and nonnegative; check future timestamps')
            item['delay_hours'] = delay
        for key in ('row_count', 'previous_row_count'):
            if item[key] is not None:
                try:
                    count = int(item[key])
                except (TypeError, ValueError, OverflowError):
                    raise ValueError('Quality monitoring row counts must be nonnegative integers') from None
                if isinstance(item[key], bool) or count < 0 or count != item[key]:
                    raise ValueError('Quality monitoring row counts must be nonnegative integers')
                item[key] = count
        for key in ('frequency', 'verdict'):
            item[key] = '' if item[key] is None else str(item[key])
        result.append(item)
    return result
