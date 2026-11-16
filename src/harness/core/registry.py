"""Capability registration and deliberately small, explicit schema validation."""
from __future__ import annotations

import json
import math
import re
from typing import Any

from .contracts import Capability


class ValidationError(ValueError):
    def __init__(self, message, *, details=None):
        super().__init__(message)
        self.details = details or {}


_KEYWORDS = {
    'type', 'properties', 'required', 'additionalProperties', 'items', 'enum',
    'minimum', 'maximum', 'minLength', 'maxLength', 'minItems', 'maxItems',
    'description', 'title', 'default', 'examples', 'anyOf', 'oneOf', 'allOf',
}


def check_schema(schema: dict) -> None:
    if not isinstance(schema, dict):
        raise ValidationError('Schemas must be objects')
    unknown = schema.keys() - _KEYWORDS
    if unknown:
        raise ValidationError(f'Unsupported schema keywords: {sorted(unknown)}')
    kind = schema.get('type')
    kinds = kind if isinstance(kind, list) else [kind] if kind else []
    if not all(k in {'object', 'array', 'string', 'integer', 'number', 'boolean', 'null'} for k in kinds):
        raise ValidationError('Invalid schema type')
    for child in schema.get('properties', {}).values():
        check_schema(child)
    if 'items' in schema:
        check_schema(schema['items'])
    if isinstance(schema.get('additionalProperties'), dict):
        check_schema(schema['additionalProperties'])
    for keyword in ('anyOf', 'oneOf', 'allOf'):
        if keyword in schema:
            if not isinstance(schema[keyword], list) or not schema[keyword]:
                raise ValidationError(f'{keyword} must be a nonempty array')
            for child in schema[keyword]:
                check_schema(child)


def _property_path(path, name, *, declared=False):
    # Only names from the public schema are safe to return. An arbitrary object
    # key can be a credential or private data even when it looks like a name.
    return f'{path}.{name}' if declared else f'{path}.[unknown_property]'


def _validate(value: Any, schema: dict, path: str = '$') -> None:
    """Validate the supported JSON Schema subset; never silently accept unknown rules."""
    kinds = schema.get('type')
    if kinds is not None:
        kinds = kinds if isinstance(kinds, list) else [kinds]
        matches = {
            'object': isinstance(value, dict), 'array': isinstance(value, list),
            'string': isinstance(value, str), 'integer': type(value) is int,
            'number': type(value) is int or type(value) is float and math.isfinite(value),
            'boolean': type(value) is bool, 'null': value is None,
        }
        if not any(matches[k] for k in kinds):
            raise ValidationError(f'{path}: expected {" or ".join(kinds)}')
    if 'enum' in schema and not any(type(value) is type(v) and value == v for v in schema['enum']):
        # Choices are part of the public schema. Never echo the rejected value,
        # and never expand arbitrary nested objects or unbounded schema strings.
        choices = schema['enum']
        simple = all(v is None or type(v) in (bool, int, float)
                     or isinstance(v, str) and len(v) <= 80 for v in choices)
        if simple and len(choices) <= 20:
            hint = json.dumps(choices, ensure_ascii=False)
            if len(hint) <= 1000:
                raise ValidationError(f'{path}: value outside enum; allowed choices: {hint}')
        raise ValidationError(f'{path}: value outside enum; see allowed choices in the capability schema')
    if isinstance(value, dict):
        for name in schema.get('required', []):
            if name not in value:
                raise ValidationError(f'{path}.{name}: required')
        props = schema.get('properties', {})
        for name, item in value.items():
            if name in props:
                _validate(item, props[name], _property_path(path, name, declared=True))
            elif schema.get('additionalProperties') is False:
                raise ValidationError(f'{_property_path(path, name)}: unknown property')
            elif isinstance(schema.get('additionalProperties'), dict):
                _validate(item, schema['additionalProperties'], _property_path(path, name))
    if isinstance(value, list):
        if len(value) < schema.get('minItems', 0) or len(value) > schema.get('maxItems', math.inf):
            raise ValidationError(f'{path}: array length outside bounds')
        for index, item in enumerate(value):
            if 'items' in schema:
                _validate(item, schema['items'], f'{path}[{index}]')
    if isinstance(value, str):
        if len(value) < schema.get('minLength', 0) or len(value) > schema.get('maxLength', math.inf):
            raise ValidationError(f'{path}: string length outside bounds')
    if type(value) in (float, int):
        if type(value) is float and not math.isfinite(value):
            raise ValidationError(f'{path}: non-finite number')
        if value < schema.get('minimum', -math.inf) or value > schema.get('maximum', math.inf):
            raise ValidationError(f'{path}: number outside bounds')
    # Validate explicitly advertised fields first. A closed union can then
    # enforce the chosen mode without hiding useful field/enum diagnostics.
    for keyword in ('anyOf', 'oneOf', 'allOf'):
        if keyword in schema:
            matched = 0
            for alternative in schema[keyword]:
                try:
                    _validate(value, alternative, path)
                    matched += 1
                except ValidationError:
                    pass
            expected = len(schema[keyword]) if keyword == 'allOf' else 1
            if (keyword == 'anyOf' and not matched) or (keyword != 'anyOf' and matched != expected):
                raise ValidationError(f'{path}: {keyword} constraint failed')


def _validation_details(value, schema, path):
    """Advisory diagnostics after strict rejection; never an alternative validator."""
    issues, seen = [], set()
    truncated = False

    def emit(location, code, **hints):
        nonlocal truncated
        item = {'path': location[:512], 'code': code, **hints}
        identity = json.dumps(item, sort_keys=True)
        if identity in seen:
            return
        seen.add(identity)
        if len(issues) >= 32:
            truncated = True
            return
        issues.append(item)

    def child_path(location, name, *, declared=False):
        # Unannounced map keys may themselves contain private values, including
        # innocent-looking alphanumeric tokens. Only public schema names belong
        # in a repair path.
        if not declared or not isinstance(name, str):
            return location + '[property]'
        if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,79}', name):
            return location + '.' + name
        return location + '[' + json.dumps(name[:120]) + ']'

    def type_matches(item, current):
        kinds = current.get('type')
        if kinds is None:
            return True
        kinds = kinds if isinstance(kinds, list) else [kinds]
        matches = {'object': isinstance(item, dict), 'array': isinstance(item, list),
            'string': isinstance(item, str), 'integer': type(item) is int,
            'number': type(item) is int or type(item) is float and math.isfinite(item),
            'boolean': type(item) is bool, 'null': item is None}
        return any(matches.get(kind, False) for kind in kinds)

    def passes(item, current):
        try:
            _validate(item, current)
            return True
        except ValidationError:
            return False

    def selected_branch(item, alternatives):
        plausible = [index for index, alternative in enumerate(alternatives) if type_matches(item, alternative)]
        if not isinstance(item, dict):
            return plausible[0] if len(plausible) == 1 else None
        intents = set()
        properties = [alternative.get('properties', {}) for alternative in alternatives]
        for index in plausible:
            props = properties[index]
            other = set().union(*(set(values) for number, values in enumerate(properties) if number != index))
            if set(item) & (set(props) - other):
                intents.add(index)
            if any(name in item and 'enum' in child and passes(item[name], child)
                   for name, child in props.items()):
                intents.add(index)
        # Mixed modes must remain a union error. Never suggest stripping one
        # complete definition in order to satisfy a different argument mode.
        if len(intents) == 1:
            return next(iter(intents))
        return plausible[0] if not intents and len(plausible) == 1 else None

    def visit(item, current, location, depth=0):
        nonlocal truncated
        if len(issues) >= 32:
            truncated = True
            return
        if depth > 48:
            emit(location, 'diagnostic_depth_limit')
            return
        if not type_matches(item, current):
            kinds = current['type']
            emit(location, 'type', expected=kinds if isinstance(kinds, list) else [kinds])
            return
        if 'enum' in current and not any(type(item) is type(choice) and item == choice for choice in current['enum']):
            emit(location, 'enum')
        if isinstance(item, dict):
            props = current.get('properties', {})
            for name in current.get('required', []):
                if name not in item:
                    emit(child_path(location, name, declared=True), 'required')
            for position, (name, nested) in enumerate(item.items()):
                if name in props:
                    visit(nested, props[name], child_path(location, name, declared=True), depth + 1)
                elif current.get('additionalProperties') is False:
                    emit(child_path(location, name), 'unknown_property', property_index=position)
                elif isinstance(current.get('additionalProperties'), dict):
                    visit(nested, current['additionalProperties'], child_path(location, name), depth + 1)
                if len(issues) >= 32:
                    truncated = True
                    break
        if isinstance(item, list):
            if len(item) < current.get('minItems', 0) or len(item) > current.get('maxItems', math.inf):
                emit(location, 'array_length')
            if 'items' in current:
                for index, nested in enumerate(item):
                    visit(nested, current['items'], f'{location}[{index}]', depth + 1)
                    if len(issues) >= 32:
                        truncated = True
                        break
        if isinstance(item, str) and (len(item) < current.get('minLength', 0) or len(item) > current.get('maxLength', math.inf)):
            emit(location, 'string_length')
        if type(item) in (float, int):
            if type(item) is float and not math.isfinite(item):
                emit(location, 'finite_number')
            elif item < current.get('minimum', -math.inf) or item > current.get('maximum', math.inf):
                # These bounds come from the advertised public contract, never
                # from the rejected argument. They allow a caller to repair the
                # field without guessing a second invalid value.
                bounds = {key: current[key] for key in ('minimum', 'maximum') if key in current
                    and (type(current[key]) is int or type(current[key]) is float and math.isfinite(current[key]))}
                emit(location, 'number_bounds', **bounds)
        for keyword in ('anyOf', 'oneOf', 'allOf'):
            if keyword not in current:
                continue
            alternatives = current[keyword]
            matched = [index for index, alternative in enumerate(alternatives) if passes(item, alternative)]
            failed = (not matched if keyword == 'anyOf' else len(matched) !=
                (len(alternatives) if keyword == 'allOf' else 1))
            if not failed:
                continue
            emit(location, {'anyOf': 'any_of', 'oneOf': 'one_of', 'allOf': 'all_of'}[keyword])
            if keyword == 'allOf':
                for alternative in alternatives:
                    visit(item, alternative, location, depth + 1)
            elif not matched:
                selected = selected_branch(item, alternatives)
                if selected is not None:
                    visit(item, alternatives[selected], location, depth + 1)

    visit(value, schema, path)
    return {'issues': issues or [{'path': path, 'code': 'schema_constraint'}],
        'issues_truncated': truncated, 'repair_policy': 'repair_reported_paths_preserve_other_arguments'}


def validate(value: Any, schema: dict, path: str = '$') -> None:
    """Keep the original strict decision/message and add bounded repair diagnostics."""
    try:
        _validate(value, schema, path)
    except ValidationError as error:
        try:
            error.details = _validation_details(value, schema, path)
        except Exception:
            # A diagnostic failure cannot make an invalid call executable or
            # replace the authoritative original error with a secondary error.
            error.details = {'issues': [{'path': path, 'code': 'schema_constraint'}],
                'issues_truncated': True, 'repair_policy': 'repair_reported_paths_preserve_other_arguments'}
        raise


class Registry:
    def __init__(self) -> None:
        self._capabilities: dict[str, Capability] = {}

    def register(self, capability: Capability) -> None:
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,127}', capability.name):
            raise ValueError(f'Invalid capability name: {capability.name!r}')
        if capability.name in self._capabilities:
            raise ValueError(f'Duplicate capability: {capability.name}')
        if not capability.permission or capability.permission == '*':
            raise ValueError('A capability must have an explicit permission')
        if not capability.read_only and capability.permission == 'read':
            raise ValueError('A mutating capability cannot use the default read permission')
        if not math.isfinite(capability.cache_ttl) or capability.cache_ttl < 0:
            raise ValueError('cache_ttl must be finite and nonnegative')
        if capability.cache_ttl and not capability.read_only:
            raise ValueError('Mutating capabilities cannot be cached')
        check_schema(capability.input_schema or {'type': 'object'})
        if capability.output_schema is not None:
            check_schema(capability.output_schema)
        self._capabilities[capability.name] = capability

    def get(self, name: str) -> Capability:
        return self._capabilities[name]

    def describe(self) -> list[dict]:
        return [self._capabilities[name].describe() for name in sorted(self._capabilities)]

    def __len__(self) -> int:
        return len(self._capabilities)
