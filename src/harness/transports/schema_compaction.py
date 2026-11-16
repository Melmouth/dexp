"""Exact, acyclic JSON Schema sharing for advertised contracts only."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import json


def _encoding(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _children(schema):
    for name in ('properties', 'patternProperties'):
        value = schema.get(name)
        if isinstance(value, dict):
            yield from (child for child in value.values() if isinstance(child, dict))
    for name in ('items', 'additionalProperties', 'contains', 'not', 'if', 'then', 'else', 'propertyNames'):
        child = schema.get(name)
        if isinstance(child, dict):
            yield child
    for name in ('allOf', 'anyOf', 'oneOf', 'prefixItems'):
        children = schema.get(name)
        if isinstance(children, list):
            yield from (child for child in children if isinstance(child, dict))


def compact_schema(schema):
    """Share identical schema-valued subtrees; never rewrite business arguments.

    References are document-local and always descend into a smaller original
    subtree, so no cycle or external resolution is introduced. Annotation and
    literal values remain untouched, including object enum/default values.
    """
    if not isinstance(schema, dict):
        raise ValueError('MCP input schemas must be objects')
    original = deepcopy(schema)
    counts, nodes = Counter(), {}
    def scan(node):
        if any(key in node for key in ('$ref', '$dynamicRef', '$id', '$anchor', '$defs', 'definitions')):
            raise ValueError('Pre-existing reference scopes are not compacted')
        encoded = _encoding(node)
        counts[encoded] += 1
        nodes[encoded] = node
        for child in _children(node):
            scan(child)
    try:
        scan(original)
    except ValueError:
        # An existing reference/identity has its own scope semantics. Preserve
        # it byte-for-byte rather than moving it to a different resolution base.
        return original
    selected = {}
    for encoded, count in sorted(counts.items()):
        if count < 2:
            continue
        name = 's' + str(len(selected))
        reference = _encoding({'$ref': '#/$defs/' + name})
        if count * (len(encoded.encode()) - len(reference.encode())) > len(encoded.encode()) + len(name) + 5:
            selected[encoded] = name
    if not selected:
        return original

    def rewrite(node, *, definition=None):
        encoded = _encoding(node)
        if encoded in selected and encoded != definition:
            return {'$ref': '#/$defs/' + selected[encoded]}
        value = deepcopy(node)
        for name in ('properties', 'patternProperties'):
            if isinstance(value.get(name), dict):
                value[name] = {key: rewrite(child) if isinstance(child, dict) else child
                    for key, child in value[name].items()}
        for name in ('items', 'additionalProperties', 'contains', 'not', 'if', 'then', 'else', 'propertyNames'):
            if isinstance(value.get(name), dict):
                value[name] = rewrite(value[name])
        for name in ('allOf', 'anyOf', 'oneOf', 'prefixItems'):
            if isinstance(value.get(name), list):
                value[name] = [rewrite(child) if isinstance(child, dict) else child for child in value[name]]
        return value

    result = rewrite(original)
    result['$defs'] = {selected[encoded]: rewrite(nodes[encoded], definition=encoded)
        for encoded in sorted(selected, key=selected.get)}
    # Tiny schemas and single remaining uses can cost more after outer sharing.
    # Returning the original in that case preserves both size and semantics.
    return result if len(_encoding(result).encode()) < len(_encoding(original).encode()) else original


def model_input_schema(schema):
    """Keep every argument constraint; defer descriptive annotations to discovery.

    Walk schema positions, never arbitrary JSON values. In particular, a field
    named ``description`` and such keys inside enum/const/default literals are
    business data and must survive exactly. Local reference identities remain
    unchanged; the authoritative descriptive contract is retained by Runtime.
    """
    if not isinstance(schema, dict):
        raise ValueError('MCP input schemas must be objects')
    value = deepcopy(schema)
    for key in ('title', 'description', 'examples', '$comment'):
        value.pop(key, None)
    for keyword in ('properties', 'patternProperties', '$defs', 'definitions', 'dependentSchemas'):
        children = value.get(keyword)
        if isinstance(children, dict):
            value[keyword] = {name: model_input_schema(child) if isinstance(child, dict) else child
                              for name, child in children.items()}
    for keyword in ('items', 'additionalProperties', 'unevaluatedProperties', 'additionalItems',
                    'unevaluatedItems', 'contains', 'not', 'if', 'then', 'else', 'propertyNames', 'contentSchema'):
        child = value.get(keyword)
        if isinstance(child, dict):
            value[keyword] = model_input_schema(child)
        elif keyword == 'items' and isinstance(child, list):
            value[keyword] = [model_input_schema(item) if isinstance(item, dict) else item for item in child]
    for keyword in ('allOf', 'anyOf', 'oneOf', 'prefixItems'):
        children = value.get(keyword)
        if isinstance(children, list):
            value[keyword] = [model_input_schema(child) if isinstance(child, dict) else child for child in children]
    dependencies = value.get('dependencies')
    if isinstance(dependencies, dict):
        value['dependencies'] = {name: model_input_schema(child) if isinstance(child, dict) else child
                                 for name, child in dependencies.items()}
    return value


def business_input_schema(schema):
    """Remove trusted transport arguments only at the tool-argument boundary.

    A definition can also be referenced by a nested business object. Expand the
    argument-level uses before editing, rather than mutating the shared target.
    Other names, constraints and literal annotation values remain unchanged.
    """
    if not isinstance(schema, dict):
        raise ValueError('MCP input schemas must be objects')
    original = deepcopy(schema)

    def resolve(reference):
        if not isinstance(reference, str) or not reference.startswith('#/$defs/'):
            raise ValueError('Only document-local shared schema references are supported')
        target = original
        for encoded in reference[2:].split('/'):
            if '~' in encoded.replace('~0', '').replace('~1', ''):
                raise ValueError('Invalid local schema reference')
            part = encoded.replace('~1', '/').replace('~0', '~')
            if not isinstance(target, dict) or part not in target:
                raise ValueError('Unresolved local schema reference')
            target = target[part]
        if not isinstance(target, dict):
            raise ValueError('Shared schema references must target schemas')
        return target

    def strip(node, seen=frozenset()):
        node = deepcopy(node)
        reference = node.get('$ref')
        if reference is not None:
            if reference in seen:
                raise ValueError('Cyclic shared schema references are unsupported')
            target = strip(resolve(reference), seen | {reference})
            siblings = {key: value for key, value in node.items() if key != '$ref'}
            # The compactor emits reference-only nodes. Preserve the exact
            # intersection for an otherwise valid local reference with siblings.
            return target if not siblings else {'allOf': [target, strip(siblings, seen)]}
        properties = node.get('properties')
        if isinstance(properties, dict):
            properties.pop('runtime_context', None)
        if isinstance(node.get('required'), list):
            node['required'] = [name for name in node['required'] if name != 'runtime_context']
        for keyword in ('allOf', 'anyOf', 'oneOf'):
            if isinstance(node.get(keyword), list):
                node[keyword] = [strip(child, seen) if isinstance(child, dict) else child
                                 for child in node[keyword]]
        return node

    result = strip(original)
    definitions = result.get('$defs')
    if isinstance(definitions, dict):
        needed = set()
        def references(node):
            reference = node.get('$ref')
            if reference is not None:
                if not isinstance(reference, str) or not reference.startswith('#/$defs/'):
                    raise ValueError('Only document-local shared schema references are supported')
                encoded = reference[len('#/$defs/'):].split('/')[0]
                name = encoded.replace('~1', '/').replace('~0', '~')
                if name not in needed:
                    if name not in definitions:
                        raise ValueError('Unresolved shared schema reference')
                    needed.add(name)
                    references(definitions[name])
            for child in _children(node):
                references(child)
        references(result)
        if needed:
            result['$defs'] = {name: value for name, value in definitions.items() if name in needed}
        else:
            result.pop('$defs', None)
    return result
