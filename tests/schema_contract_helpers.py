"""Test-only expansion and witness generation for finite public contracts."""
from copy import deepcopy

from jsonschema import Draft202012Validator


def expand_schema(schema):
    definitions = schema.get('$defs', {})
    def expand(node, ancestors=()):
        if '$ref' in node:
            assert set(node) == {'$ref'} and node['$ref'].startswith('#/$defs/')
            name = node['$ref'].removeprefix('#/$defs/')
            assert name in definitions and name not in ancestors
            return expand(definitions[name], (*ancestors, name))
        value = deepcopy(node)
        value.pop('$defs', None)
        for name in ('properties', 'patternProperties'):
            if isinstance(value.get(name), dict):
                value[name] = {key: expand(child, ancestors) if isinstance(child, dict) else child
                    for key, child in value[name].items()}
        for name in ('items', 'additionalProperties', 'contains', 'not', 'if', 'then', 'else', 'propertyNames'):
            if isinstance(value.get(name), dict): value[name] = expand(value[name], ancestors)
        for name in ('allOf', 'anyOf', 'oneOf', 'prefixItems'):
            if isinstance(value.get(name), list):
                value[name] = [expand(child, ancestors) if isinstance(child, dict) else child for child in value[name]]
        return value
    return expand(schema)


def witness(schema):
    if 'enum' in schema: return deepcopy(schema['enum'][0])
    kind = schema.get('type', 'object' if 'properties' in schema else None)
    if isinstance(kind, list): kind = kind[0]
    if kind == 'object':
        base = {name: witness(schema.get('properties', {}).get(name, {})) for name in schema.get('required', [])}
    elif kind == 'array': base = [witness(schema.get('items', {})) for _ in range(schema.get('minItems', 0))]
    elif kind == 'string': base = 'x' * max(1, schema.get('minLength', 0))
    elif kind in ('integer', 'number'): base = max(0, schema.get('minimum', 0))
    elif kind == 'boolean': base = False
    else: base = None
    for keyword in ('oneOf', 'anyOf'):
        if keyword in schema:
            for branch in schema[keyword]:
                candidate = witness(branch)
                if isinstance(base, dict) and isinstance(candidate, dict): candidate = {**base, **candidate}
                if Draft202012Validator(schema).is_valid(candidate): return candidate
    if 'allOf' in schema:
        for branch in schema['allOf']:
            extra = witness(branch)
            if isinstance(base, dict) and isinstance(extra, dict): base.update(extra)
    return base
