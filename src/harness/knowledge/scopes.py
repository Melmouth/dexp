"""Exact annotation populations using the existing closed predicate language.

A population is a stored applicability condition, never an executed query or a
proof that its columns exist. Existing source/schema/table/column identities
remain unchanged; data scopes retain every typed condition in their identity.
"""
from __future__ import annotations

from copy import deepcopy

from .context import KnowledgeError


def normalize_annotation_scope(value):
    if not isinstance(value, dict):
        raise KnowledgeError('knowledge_scope_invalid', 'An annotation scope must be an object.')
    if value.get('scope') != 'data':
        if 'conditions' in value:
            raise KnowledgeError('knowledge_scope_invalid',
                'A population condition requires scope=data; it cannot become a global rule.')
        return deepcopy(value)
    allowed = {'scope', 'resource', 'source', 'namespace', 'column', 'conditions'}
    if set(value) - allowed or not {'resource', 'conditions'} <= set(value):
        raise KnowledgeError('knowledge_scope_invalid',
            'A data scope requires one exact resource and typed population conditions.')
    from harness.data.sources import parse_resource
    from harness.relations.models import RelationError, resource, text, validate_predicate
    try:
        identifier = resource(value['resource'])
        source, namespace, _ = parse_resource(identifier)
        if any(value.get(key, expected) != expected for key, expected in
               (('source', source), ('namespace', namespace))):
            raise ValueError('Conflicting source coordinates')
        predicate = validate_predicate(value['conditions'])
        def source_only(node):
            if isinstance(node, dict):
                if 'side' in node and node['side'] != 'source':
                    raise ValueError('A population can reference only its own resource')
                for child in node.values():
                    source_only(child)
            elif isinstance(node, list):
                for child in node:
                    source_only(child)
        source_only(predicate)
        result = deepcopy(value)
        result['conditions'] = predicate
        if 'column' in result:
            result['column'] = text(result['column'], 'annotation column')
        return result
    except (RelationError, ValueError, TypeError) as error:
        raise KnowledgeError('knowledge_scope_invalid', str(error)) from None


def data_scope_schema():
    """Finite discovery schema; normalization enforces the entire recursive DSL."""
    from harness.relations.schema import predicate_schema, string
    predicate = predicate_schema()
    def source_only(node):
        if isinstance(node, dict):
            if 'side' in node.get('properties', {}):
                node['properties']['side']['enum'] = ['source']
            for child in node.values():
                source_only(child)
        elif isinstance(node, list):
            for child in node:
                source_only(child)
    source_only(predicate)
    return {'type': 'object', 'properties': {'conditions': predicate, 'column': string()},
        'required': ['conditions'], 'additionalProperties': False,
        'description': 'Population ou valeur précise du resource : conditions typées sur side=source uniquement. '
            'Conserver les dates, bornes, valeurs et réserves ; aucune expression SQL. '
            'Le périmètre ne certifie pas la présence des colonnes ni une mesure.'}


def scope_discovery_metadata(value):
    """Shared discovery identifies a population without disclosing its values."""
    scope = {key: value[key] for key in ('scope', 'source', 'namespace', 'resource', 'column', 'target')
        if isinstance(value, dict) and isinstance(value.get(key), str)}
    if scope.get('scope') == 'data':
        normalize_annotation_scope(value)
        # No hash of low-entropy values: even a digest could disclose a boolean
        # or a small enumeration by guessing. The enclosing immutable version
        # already supplies an opaque identity for server-side comparison.
        scope['conditions_requires_authorized_read'] = True
    return scope
