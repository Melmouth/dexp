"""Closed, portable relation definitions: data, never executable expressions."""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import math
import re
from urllib.parse import urlsplit

from harness.data.sources import parse_resource, resource_id

SCHEMA_VERSION = 1
MAX_PREDICATE_DEPTH = 8
MAX_PREDICATE_NODES = 128
MAX_DEFINITION_BYTES = 65536
CARDINALITIES = ('unknown', '1:1', '1:N', 'N:1', 'N:M')
CARDINALITY_ALIASES = {'one_to_one':'1:1','one_to_many':'1:N',
                       'many_to_one':'N:1','many_to_many':'N:M'}
CARDINALITY_INPUTS = (*CARDINALITIES,*CARDINALITY_ALIASES)
LITERAL_TYPES = ('string', 'integer', 'number', 'boolean', 'date', 'datetime')
COMPARISONS = ('eq', 'ne', 'lt', 'lte', 'gt', 'gte')
_ALIAS = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,63}\Z')
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z')
_REVISION = re.compile(r'[a-f0-9]{64}\Z')


class RelationError(ValueError):
    """An explicit, safe contract or semantic error."""

    def __init__(self, code, message, *, details=None):
        self.code = code
        self.details = details or {}
        super().__init__(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def _object(value, allowed, required=(), label='object'):
    if not isinstance(value, dict) or set(value) - set(allowed) or set(required) - set(value):
        raise RelationError('invalid_relation', f'Invalid {label} fields; use the published contract')
    return value


def text(value, label, maximum=256, *, empty=False):
    if (not isinstance(value, str) or len(value) > maximum or (not empty and not value.strip())
            or any(ord(character) < 32 for character in value)):
        raise RelationError('invalid_relation', f'{label} must be bounded text without control characters')
    return value


def alias(value):
    if not isinstance(value, str) or not _ALIAS.fullmatch(value):
        raise RelationError('invalid_relation', 'Roles and aliases must be ASCII names of at most 64 characters')
    return value


def relation_id(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise RelationError('invalid_relation', 'Invalid relation identifier')
    return value


def revision(value):
    if not isinstance(value, str) or not _REVISION.fullmatch(value):
        raise RelationError('invalid_relation', 'A precise 64-character revision is required')
    return value


def resource(value):
    text(value, 'resource', 4096)
    try:
        parsed = urlsplit(value)
        coordinates = parse_resource(value)
        if parsed.username or parsed.password or resource_id(*coordinates) != value:
            raise ValueError()
    except ValueError:
        raise RelationError('invalid_relation', 'Endpoints must be canonical credential-free dataset URIs') from None
    return value


def _literal(value):
    _object(value, ('type', 'value'), ('type', 'value'), 'literal')
    kind, item = value['type'], value['value']
    if kind not in LITERAL_TYPES:
        raise RelationError('invalid_relation', 'Unsupported literal type')
    if kind == 'string':
        # Literal values remain parameters. Newlines are useful data and allowed.
        if not isinstance(item, str) or len(item) > 4096 or '\x00' in item:
            raise RelationError('invalid_relation', 'String literal must contain at most 4096 characters and no NUL')
    elif kind == 'integer':
        if type(item) is not int or not -(2**63) <= item < 2**63:
            raise RelationError('invalid_relation', 'Integer literal must fit a signed 64-bit value')
    elif kind == 'number':
        if type(item) not in (float, int) or abs(item) > 1e100 or not math.isfinite(item):
            raise RelationError('invalid_relation', 'Numeric literal must be finite and bounded')
        if type(item) is int and not -(2**63) <= item < 2**63:
            raise RelationError('invalid_relation', 'Integral numeric literals must fit a signed 64-bit value')
    elif kind == 'boolean':
        if type(item) is not bool:
            raise RelationError('invalid_relation', 'Boolean literal must be true or false')
    elif kind in ('date', 'datetime'):
        if not isinstance(item, str) or len(item) > 64:
            raise RelationError('invalid_relation', 'Temporal literal must be ISO text')
        try:
            if kind == 'date':
                if date.fromisoformat(item).isoformat() != item:
                    raise ValueError()
            else:
                parsed = datetime.fromisoformat(item.replace('Z', '+00:00'))
                if parsed.tzinfo is None or parsed.utcoffset() is None:
                    raise ValueError()
                item = parsed.isoformat()
        except (ValueError, OverflowError):
            raise RelationError('invalid_relation', 'Date literals use ISO dates; datetime literals require an explicit timezone') from None
    return {'type': kind, 'value': item}


def operand(value, *, plan=False, literal=True):
    if isinstance(value, dict) and 'type' in value:
        if not literal:
            raise RelationError('invalid_relation', 'A column reference is required')
        return _literal(value)
    scope = 'alias' if plan else 'side'
    _object(value, (scope, 'column'), (scope, 'column'), 'column operand')
    owner = alias(value[scope]) if plan else value[scope]
    if not plan and owner not in ('source', 'target'):
        raise RelationError('invalid_relation', 'Relation column side must be source or target')
    return {scope: owner, 'column': text(value['column'], 'column')}


def validate_predicate(value, *, plan=False):
    """Normalize a bounded boolean expression with an explicit operator vocabulary."""
    remaining = [MAX_PREDICATE_NODES]

    def visit(node, depth):
        remaining[0] -= 1
        if remaining[0] < 0 or depth > MAX_PREDICATE_DEPTH:
            raise RelationError('invalid_relation', 'Predicate exceeds supported complexity')
        if not isinstance(node, dict):
            raise RelationError('invalid_relation', 'Predicate must be an object')
        for boolean in ('all', 'any'):
            if boolean in node:
                _object(node, (boolean,), (boolean,), 'boolean predicate')
                children = node[boolean]
                if not isinstance(children, list) or not 1 <= len(children) <= 32:
                    raise RelationError('invalid_relation', 'Boolean predicate requires 1–32 children')
                normalized = [visit(child, depth + 1) for child in children]
                # AND/OR are commutative. Ordering does not create a fake revision.
                unique = {canonical(child): child for child in normalized}
                return {boolean: [unique[key] for key in sorted(unique)]}
        if 'not' in node:
            _object(node, ('not',), ('not',), 'negative predicate')
            return {'not': visit(node['not'], depth + 1)}
        operation = node.get('op')
        if operation in ('is_null', 'is_not_null'):
            _object(node, ('op', 'operand'), ('op', 'operand'), 'null predicate')
            return {'op': operation, 'operand': operand(node['operand'], plan=plan, literal=False)}
        if operation not in COMPARISONS:
            raise RelationError('invalid_relation', 'Unsupported predicate operator; SQL expressions are not accepted')
        _object(node, ('op', 'left', 'right'), ('op', 'left', 'right'), 'comparison')
        left, right = operand(node['left'], plan=plan), operand(node['right'], plan=plan)
        if 'type' in left and 'type' in right:
            raise RelationError('invalid_relation', 'A comparison must reference an observed column')
        return {'op': operation, 'left': left, 'right': right}

    return visit(value, 0)


def columns(value, label):
    if not isinstance(value, list) or len(value) > 16:
        raise RelationError('invalid_relation', f'{label} must be a list of at most 16 columns')
    result = [text(column, label) for column in value]
    if len(result) != len(set(result)):
        raise RelationError('invalid_relation', f'{label} contains duplicate columns')
    return result


def validate_definition(value):
    """Return an independent canonical definition; no claims of measurement/approval."""
    allowed = ('schema_version', 'name', 'source', 'target', 'source_role', 'target_role',
               'keys', 'conditions', 'temporal', 'cardinality', 'source_grain', 'target_grain',
               'description', 'provenance')
    _object(value, allowed, ('schema_version', 'name', 'source', 'target', 'keys', 'provenance'), 'relation')
    if type(value['schema_version']) is not int or value['schema_version'] != SCHEMA_VERSION:
        raise RelationError('unsupported_relation_version', 'Unsupported relation schema version')
    result = {'schema_version': SCHEMA_VERSION, 'name': text(value['name'], 'name', 160),
              'source': resource(value['source']), 'target': resource(value['target']),
              'source_role': alias(value.get('source_role', 'source')),
              'target_role': alias(value.get('target_role', 'target'))}
    if result['source_role'] == result['target_role']:
        raise RelationError('invalid_relation', 'Source and target roles must be distinct')
    keys = value['keys']
    if not isinstance(keys, list) or not 1 <= len(keys) <= 16:
        raise RelationError('invalid_relation', 'A relation requires 1–16 simultaneous equality keys')
    normalized = []
    for pair in keys:
        _object(pair, ('source', 'target'), ('source', 'target'), 'key pair')
        normalized.append({'source': text(pair['source'], 'source key'), 'target': text(pair['target'], 'target key')})
    if len({canonical(pair) for pair in normalized}) != len(normalized):
        raise RelationError('invalid_relation', 'Equality keys must not be duplicated')
    result['keys'] = sorted(normalized, key=canonical)
    result['conditions'] = validate_predicate(value['conditions']) if value.get('conditions') is not None else None
    temporal = value.get('temporal')
    if temporal is not None:
        flags = ('start_inclusive', 'end_inclusive', 'open_start', 'open_end')
        _object(temporal, ('at', 'start', 'end', *flags), ('at', 'start', 'end'), 'temporal rule')
        normalized = {key: operand(temporal[key], literal=False) for key in ('at', 'start', 'end')}
        if (normalized['at']['side'] != 'source' or normalized['start']['side'] != 'target'
                or normalized['end']['side'] != 'target'):
            raise RelationError('invalid_relation', 'Temporal joins require a source date and target validity interval')
        if normalized['start'] == normalized['end']:
            raise RelationError('invalid_relation', 'Validity start and end columns must be distinct')
        defaults = {'start_inclusive': True, 'end_inclusive': False, 'open_start': False, 'open_end': True}
        for key in flags:
            flag = temporal.get(key, defaults[key])
            if type(flag) is not bool:
                raise RelationError('invalid_relation', 'Temporal boundary options must be booleans')
            normalized[key] = flag
        temporal = normalized
    result['temporal'] = temporal
    cardinality = value.get('cardinality', 'unknown')
    if isinstance(cardinality,str):
        cardinality = CARDINALITY_ALIASES.get(cardinality,cardinality)
    if cardinality not in CARDINALITIES:
        raise RelationError('invalid_relation', 'Unsupported expected cardinality')
    result['cardinality'] = cardinality
    for key in ('source_grain', 'target_grain'):
        result[key] = columns(value.get(key, []), key)
    result['description'] = text(value.get('description', ''), 'description', 4096, empty=True)
    provenance = _object(value['provenance'], ('ref', 'method'), ('ref',), 'provenance')
    method = provenance.get('method', 'declared')
    if method not in ('observed', 'declared', 'inferred'):
        raise RelationError('invalid_relation', 'Provenance method must be observed, declared or inferred')
    result['provenance'] = {'ref': text(provenance['ref'], 'provenance ref', 2048), 'method': method}
    if len(canonical(result).encode()) > MAX_DEFINITION_BYTES:
        raise RelationError('invalid_relation', 'Relation definition exceeds the size limit')
    return result


def definition_revision(value):
    return hashlib.sha256(canonical(validate_definition(value)).encode()).hexdigest()


def semantic_identity(value):
    definition = validate_definition(value)
    definition.pop('description')
    definition.pop('provenance')
    return hashlib.sha256(canonical(definition).encode()).hexdigest()[:32]


def predicate_sides(predicate):
    if predicate is None:
        return set()
    if 'all' in predicate or 'any' in predicate:
        return set().union(*(predicate_sides(child) for child in predicate.get('all', predicate.get('any'))))
    if 'not' in predicate:
        return predicate_sides(predicate['not'])
    return {item['side'] for key in ('left', 'right', 'operand')
            if isinstance(item := predicate.get(key), dict) and 'side' in item}
