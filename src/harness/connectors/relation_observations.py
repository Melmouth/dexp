"""Conservative, non-executing translation of SQL join observations.

Only an explicitly supported AST is translated. Unsupported expressions remain
an observation of the original operation; no executable subset is published.
The canonical relation contract, not the SQL parser, is the execution boundary.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import hashlib
import math


MAX_SQL_BYTES = 256 * 1024
MAX_AST_NODES = 10000
MAX_JOINS = 32
DIALECTS = frozenset({'postgres', 'redshift', 'duckdb', 'sqlite', 'snowflake',
                      'bigquery', 'spark', 'databricks', 'trino', 'mysql', 'tsql'})
_DIALECT_ALIASES = {'postgresql': 'postgres', 'sqlserver': 'tsql'}


class UnsupportedRelation(ValueError):
    """The observation cannot be represented without losing source semantics."""


def dialect_name(value):
    return _DIALECT_ALIASES.get(value, value) if isinstance(value, str) else None


def relation_name(value):
    """Bound an observed label without introducing truncation collisions."""
    return value if len(value) <= 160 else value[:95] + ':' + hashlib.sha256(value.encode()).hexdigest()


def _role(value):
    if (value and len(value) <= 64 and value.isascii() and value[0].isalpha()
            and all(character.isalnum() or character == '_' for character in value)):
        return value
    return 'role_' + hashlib.sha256(value.encode()).hexdigest()[:48]


def observe_sql_relations(sql, *, tables, dialect, operation, provenance_ref):
    """Return (definitions, observation) for one complete compiled statement.

    ``tables`` maps exact (database, schema, physical identifier) tuples to
    canonical dataset URIs, restricted by the caller to dbt dependencies.
    Observations describe ON predicates, not measured uniqueness or row counts.
    SQL is never executed and is retained separately on the operation node.
    """
    digest = hashlib.sha256(sql.encode()).hexdigest()
    observation = {'expression_sha256': digest, 'scope': 'join_on',
                   'provenance': {'ref': provenance_ref, 'method': 'observed'},
                   'dialect': dialect_name(dialect)}
    try:
        definitions = _extract(sql, tables=tables, dialect=dialect_name(dialect),
                               operation=operation, provenance_ref=provenance_ref)
    except (UnsupportedRelation, RecursionError) as exc:
        observation.update(status='unsupported', reasons=[str(exc) or 'SQL nesting exceeds supported bounds'])
        return [], observation
    observation.update(status='supported' if definitions else 'no_joins',
                       relation_count=len(definitions))
    return definitions, observation


def _extract(sql, *, tables, dialect, operation, provenance_ref):
    if dialect not in DIALECTS:
        raise UnsupportedRelation('A supported SQL dialect must be declared for relation extraction')
    if len(sql.encode()) > MAX_SQL_BYTES:
        raise UnsupportedRelation('Compiled SQL exceeds the relation extraction byte limit')
    try:
        from sqlglot import exp, parse
        from sqlglot.errors import ParseError, TokenError
        from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
    except ImportError as exc:
        raise ValueError('SQL relation extraction requires the data installation extra') from exc
    try:
        statements = parse(sql, read=dialect)
    except (ParseError, TokenError):
        # Parser errors can echo arbitrarily large or sensitive source fragments.
        raise UnsupportedRelation('Compiled SQL cannot be parsed in its declared dialect') from None
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise UnsupportedRelation('Only a single SELECT statement is supported')
    query = statements[0]
    for index, node in enumerate(query.walk()):
        if index >= MAX_AST_NODES:
            raise UnsupportedRelation('Compiled SQL exceeds the relation extraction AST limit')
        if isinstance(node, (exp.Subquery, exp.With, exp.Union, exp.Intersect, exp.Except)):
            raise UnsupportedRelation('Subqueries, CTEs and set operations require an explicit relation declaration')
    allowed = {'expressions', 'from_', 'joins'}
    if any(value for key, value in query.args.items() if key not in allowed):
        raise UnsupportedRelation('Query filters, grouping or modifiers require an explicit relation declaration')
    joins = query.args.get('joins') or []
    if not joins:
        return []
    if len(joins) > MAX_JOINS:
        raise UnsupportedRelation('Compiled SQL exceeds the relation extraction join limit')
    query = normalize_identifiers(query, dialect=dialect)
    base = query.args.get('from_')
    if base is None or any(value for key, value in base.args.items() if key != 'this'):
        raise UnsupportedRelation('A single physical FROM relation is required')

    def table(node):
        if not isinstance(node, exp.Table) or not isinstance(node.this, exp.Identifier):
            raise UnsupportedRelation('Only physical table references can supply relation endpoints')
        if any(value for key, value in node.args.items() if key not in {'this', 'db', 'catalog', 'alias'}):
            raise UnsupportedRelation('Table modifiers require an explicit relation declaration')
        alias = node.args.get('alias')
        if alias is not None and (not isinstance(alias.this, exp.Identifier) or alias.args.get('columns')):
            raise UnsupportedRelation('Column-renaming table aliases are not supported')
        # Omitted database/schema components are resolved only when exactly one
        # dependency matches. Search-path guesses must never create relations.
        matches = {uri for (database, schema, name), uri in tables.items()
                   if name == node.name and (not node.db or schema == node.db)
                   and (not node.catalog or database == node.catalog)}
        if len(matches) != 1:
            raise UnsupportedRelation('A SQL table does not resolve to exactly one declared physical dependency')
        return node.alias_or_name, matches.pop()

    role, resource = table(base.this)
    roles = {role: resource}
    result = []
    for position, join in enumerate(query.args['joins']):
        if any(value for key, value in join.args.items() if key not in {'this', 'on', 'side', 'kind'}):
            raise UnsupportedRelation('USING, NATURAL or modified joins require an explicit relation declaration')
        side, kind = join.args.get('side', ''), join.args.get('kind', '')
        if side not in ('', 'LEFT') or kind not in ('', 'INNER', 'OUTER') or (kind == 'OUTER' and side != 'LEFT'):
            raise UnsupportedRelation('Only INNER and LEFT joins are supported')
        target_role, target = table(join.this)
        if target_role in roles:
            raise UnsupportedRelation('SQL relation roles must be unambiguous')
        on = join.args.get('on')
        if on is None:
            raise UnsupportedRelation('Each relation requires an explicit ON predicate')
        referenced = {column.table for column in on.find_all(exp.Column)}
        source_roles = referenced - {target_role}
        if len(source_roles) != 1 or not source_roles <= set(roles) or target_role not in referenced:
            raise UnsupportedRelation('An ON predicate must refer to exactly two explicit table roles')
        source_role = source_roles.pop()
        role_sides = {source_role: 'source', target_role: 'target'}
        predicate = _predicate(on, role_sides, exp)
        terms = predicate.get('all', [predicate])
        keys, conditions = [], []
        for term in terms:
            left, right = term.get('left', {}), term.get('right', {})
            if (term.get('op') == 'eq' and left.get('side') == 'target'
                    and right.get('side') == 'source'):
                left, right = right, left
            if (term.get('op') == 'eq' and left.get('side') == 'source'
                    and right.get('side') == 'target'):
                key = {'source': left['column'], 'target': right['column']}
                if key not in keys:
                    keys.append(key)
            else:
                conditions.append(term)
        if not keys:
            raise UnsupportedRelation('A relation requires a mandatory equality key outside alternatives')
        definition = {'schema_version': 1, 'name': relation_name(f'{operation}:join:{position + 1}'),
                      'source': roles[source_role], 'target': target,
                      'source_role': _role(source_role), 'target_role': _role(target_role),
                      'keys': keys, 'cardinality': 'unknown',
                      'provenance': {'ref': f'{provenance_ref}:join:{position + 1}', 'method': 'observed'}}
        if conditions:
            definition['conditions'] = conditions[0] if len(conditions) == 1 else {'all': conditions}
        from harness.relations import validate_definition
        try:
            definition = validate_definition(definition)
        except ValueError:
            raise UnsupportedRelation('The complete predicate exceeds the canonical relation contract') from None
        result.append({'definition': definition, 'join_type': 'left' if side == 'LEFT' else 'inner',
                       'source_alias': source_role, 'target_alias': target_role})
        roles[target_role] = target
    return result


def _predicate(node, roles, exp, depth=0):
    if depth > 24:
        raise UnsupportedRelation('SQL predicate nesting exceeds supported bounds')
    if isinstance(node, exp.Paren):
        return _predicate(node.this, roles, exp, depth + 1)
    if isinstance(node, (exp.And, exp.Or)):
        operator = 'all' if isinstance(node, exp.And) else 'any'
        parts = []
        # Flatten associativity without altering AND/OR precedence.
        stack = [node]
        while stack:
            current = stack.pop()
            if type(current) is type(node):
                stack.extend((current.expression, current.this))
            else:
                value = _predicate(current, roles, exp, depth + 1)
                parts.extend(value[operator] if operator in value else [value])
        return {operator: parts}
    if isinstance(node, exp.Not):
        return {'not': _predicate(node.this, roles, exp, depth + 1)}
    if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
        operand = _operand(node.this, roles, exp)
        if 'column' not in operand:
            raise UnsupportedRelation('NULL tests require a column operand')
        return {'op': 'is_not_null' if node.args.get('negate') else 'is_null', 'operand': operand}
    comparisons = {exp.EQ: 'eq', exp.NEQ: 'ne', exp.LT: 'lt', exp.LTE: 'lte', exp.GT: 'gt', exp.GTE: 'gte'}
    if type(node) in comparisons:
        return {'op': comparisons[type(node)], 'left': _operand(node.this, roles, exp),
                'right': _operand(node.expression, roles, exp)}
    raise UnsupportedRelation('An ON expression is outside the supported predicate language')


def _operand(node, roles, exp):
    if isinstance(node, exp.Column):
        if (node.table not in roles or node.db or node.catalog
                or not isinstance(node.this, exp.Identifier)):
            raise UnsupportedRelation('Predicate columns must use exactly one known table role')
        return {'side': roles[node.table], 'column': node.name}
    if isinstance(node, exp.Boolean):
        return {'type': 'boolean', 'value': node.this}
    negative = isinstance(node, exp.Neg)
    literal = node.this if negative else node
    if isinstance(literal, exp.Literal):
        if literal.is_string:
            if negative:
                raise UnsupportedRelation('A string cannot be used as a negative numeric literal')
            return {'type': 'string', 'value': literal.this}
        # Bound numeric conversion before allocating an exponent-sized integer.
        if len(literal.this) > 128:
            raise UnsupportedRelation('Numeric literal exceeds supported bounds')
        try:
            value = Decimal(literal.this)
        except InvalidOperation:
            raise UnsupportedRelation('Numeric literal cannot be preserved') from None
        if not value.is_finite() or abs(value.adjusted()) > 100:
            raise UnsupportedRelation('Numeric literal exceeds supported bounds')
        if negative:
            value = value.copy_negate()
        if value == value.to_integral_value():
            return {'type': 'integer', 'value': int(value)}
        numeric = float(value)
        if not math.isfinite(numeric) or Decimal.from_float(numeric) != value:
            raise UnsupportedRelation('A numeric literal cannot be preserved exactly by the relation contract')
        return {'type': 'number', 'value': numeric}
    if (isinstance(node, exp.Cast) and isinstance(node.this, exp.Literal) and node.this.is_string
            and isinstance(node.args.get('to'), exp.DataType)):
        kind = str(node.args['to'].this.value).lower()
        if kind in {'date', 'timestamp'} and not any(
                value for key, value in node.args.items() if key not in {'this', 'to'}):
            return {'type': 'date' if kind == 'date' else 'datetime', 'value': node.this.this}
    raise UnsupportedRelation('An ON operand is outside the supported predicate language')
