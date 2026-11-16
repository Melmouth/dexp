"""Public, finite tool schemas; recursive semantic limits live in the domain validator."""
from .models import CARDINALITY_INPUTS, COMPARISONS


def obj(properties, required=(), **extra):
    return {'type': 'object', 'properties': properties, 'required': list(required),
            'additionalProperties': False, **extra}


def string(maximum=256):
    return {'type': 'string', 'minLength': 1, 'maxLength': maximum}


def array(items, maximum, minimum=0):
    return {'type': 'array', 'items': items, 'minItems': minimum, 'maxItems': maximum}


def enum(*values):
    return {'type': 'string', 'enum': list(values)}


RESOURCE = dict(string(4096), description='Canonical qualified dataset URI from the catalog; no credentials.')
ALIAS = dict(string(64), description='ASCII role name: starts with a letter, then letters, digits or underscore.')
REVISION = dict(string(64), minLength=64, description='Exact immutable lowercase SHA-256 revision returned by KM.')
RELATION_ID = string(128)
GRAIN = dict(array(string(), 16), description='All columns composing a declared row identity; no concatenation.')
LITERAL = {'oneOf': [obj({'type': enum(kind), 'value': value}, ('type', 'value')) for kind, value in (
    ('string', {'type': 'string', 'maxLength': 4096}),
    ('integer', {'type': 'integer', 'minimum': -(2**63), 'maximum': 2**63 - 1}),
    ('number', {'type': 'number', 'minimum': -1e100, 'maximum': 1e100}),
    ('boolean', {'type': 'boolean'}), ('date', string(64)), ('datetime', string(64)))]}


def column_operand(plan=False):
    owner = 'alias' if plan else 'side'
    return obj({owner: ALIAS if plan else enum('source', 'target'), 'column': string()}, (owner, 'column'))


def predicate_schema(plan=False, depth=1):
    """Expose useful recursive examples without exponentially expanding tool context.

    Containers beyond the displayed level are checked strictly by validate_predicate
    (depth <=8, nodes <=128), rather than relying on unsupported schema references.
    """
    column = column_operand(plan)
    operand = {'oneOf': [column, LITERAL]}
    child = predicate_schema(plan, depth-1) if depth else {
        'type': 'object', 'description': 'Recursive predicate using the same closed DSL. Maximum depth 8 and 128 nodes.'}
    return {'oneOf': [
        obj({'op': enum(*COMPARISONS), 'left': operand, 'right': operand}, ('op', 'left', 'right')),
        obj({'op': enum('is_null', 'is_not_null'), 'operand': column}, ('op', 'operand')),
        obj({'all': array(child, 32, 1)}, ('all',)),
        obj({'any': array(child, 32, 1)}, ('any',)),
        obj({'not': child}, ('not',)),
    ], 'description': 'Typed comparisons and null tests combined with all/any/not. No SQL expressions or code.'}


DEFINITION_SCHEMA = obj({
    'schema_version': {'type': 'integer', 'enum': [1]}, 'name': string(160),
    'source': RESOURCE, 'target': RESOURCE, 'source_role': ALIAS, 'target_role': ALIAS,
    'keys': array(obj({'source': string(), 'target': string()}, ('source', 'target')), 16, 1),
    'conditions': {'anyOf': [predicate_schema(), {'type': 'null'}]},
    'temporal': {'anyOf': [obj({
        'at': column_operand(), 'start': column_operand(), 'end': column_operand(),
        'start_inclusive': {'type': 'boolean'}, 'end_inclusive': {'type': 'boolean'},
        'open_start': {'type': 'boolean'}, 'open_end': {'type': 'boolean'},
    }, ('at', 'start', 'end'), description='Source instant within target validity interval; inclusive/open boundaries are explicit.'), {'type': 'null'}]},
    'cardinality': dict(enum(*CARDINALITY_INPUTS),
        description='Expected cardinality. Word forms are accepted on input; all stored and returned definitions use unknown, 1:1, 1:N, N:1 or N:M.'),
    'source_grain': GRAIN, 'target_grain': GRAIN,
    'description': {'type': 'string', 'maxLength': 4096},
    'provenance': obj({'ref': string(2048), 'method': enum('observed', 'declared', 'inferred')}, ('ref',)),
}, ('schema_version', 'name', 'source', 'target', 'keys', 'provenance'),
    description='Complete portable relation. Registration preserves meaning; measurement and business approval are separate.')

SELECTED_COLUMN = obj({'alias': ALIAS, 'name': string()}, ('alias', 'name'))
PLAN_SCHEMA = obj({
    'schema_version': {'type': 'integer', 'enum': [1]},
    'base': obj({'resource': RESOURCE, 'alias': ALIAS}, ('resource', 'alias')),
    'joins': array(obj({'relation_id': RELATION_ID, 'revision': REVISION, 'source_alias': ALIAS,
                       'target_alias': ALIAS, 'join_type': enum('left', 'inner')},
                      ('relation_id', 'revision', 'source_alias', 'target_alias')), 8),
    'select': array(obj({'column': SELECTED_COLUMN, 'as': ALIAS}, ('column', 'as')), 100),
    'measures': array(obj({'function': enum('count', 'sum', 'avg', 'min', 'max'), 'column': SELECTED_COLUMN,
                          'distinct': {'type': 'boolean'}, 'as': ALIAS}, ('function', 'as')), 32),
    'group_by': array(SELECTED_COLUMN, 32),
    'where': {'anyOf': [predicate_schema(plan=True), {'type': 'null'}]},
    'order_by': array(obj({'column': ALIAS, 'direction': enum('asc', 'desc')}, ('column',)), 32),
    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 10000},
}, ('schema_version', 'base'), description='Declarative selections, measures and directed joins pinned to exact relation revisions. No SQL or executable code.')
