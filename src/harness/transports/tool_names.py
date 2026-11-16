"""Public MCP names and transport metadata, independent of a client or model.

Business arguments stay flat and retain their capability schema. Transport
metadata uses one reserved field, so an argument such as evidence.assess.run_id
is never mistaken for the run executing that assessment.
"""
from __future__ import annotations

from copy import deepcopy
from collections.abc import Collection
import re

from harness.core.registry import ValidationError, validate

RUNTIME_CONTEXT_FIELD = 'runtime_context'
CATALOG_METADATA_FIELDS = ('name', 'mcp_tool_name', 'permission', 'read_only', 'runtime_context_field')
COMPATIBILITY_TOOLS = frozenset({'harness_capabilities', 'harness_execute', 'harness_read_result'})
PUBLIC_EXCLUDED = frozenset({
    'data.connectors', 'data.refresh', 'data.ingest', 'data.import_legacy', 'data.snapshots',
})
INTERNAL_CONTROLS = frozenset({'harness.capabilities', 'harness.read_result'})
# A composed business facade supersedes implementation-level entry points.
# Require every named replacement for aggregates: a partial trusted registry
# must not lose metadata coverage merely because one historical tool is present.
PUBLIC_REPLACEMENTS = {
    'data.query': frozenset({'legacy.execute_sql'}),
    'data.profile': frozenset({'legacy.profile_table'}),
    'data.search': frozenset({'legacy.search_columns', 'legacy.etl_search'}),
    'data.graph': frozenset({'legacy.etl_lineage', 'legacy.etl_inspect_flow'}),
    'data.lineage': frozenset({'legacy.etl_lineage'}),
    'data.investigate': frozenset({'legacy.describe_schema', 'legacy.doc_lookup',
                                  'legacy.km_lookup', 'legacy.etl_lineage', 'legacy.profile_table'}),
    'data.annotate': frozenset({'legacy.doc_add'}),
    'data.confirm': frozenset({'legacy.doc_confirm'}),
    'data.relate': frozenset({'legacy.km_add'}),
    'data.threshold': frozenset({'legacy.quality_set_threshold'}),
    'catalog.refresh': frozenset({'legacy.etl_refresh_snapshot'}),
}
RUNTIME_CONTEXT_SCHEMA = {
    'type': 'object',
    'properties': {
        'run_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
        'idempotency_key': {'type': 'string', 'minLength': 1, 'maxLength': 256},
    },
    'additionalProperties': False,
}


def is_public_capability(name: str, available: Collection[str] | None = None) -> bool:
    """Select one public entry point per business function in this registry.

    With no registry context this answers only the invariant operator exclusion.
    Transports and model adapters must pass the registry or use public_capabilities.
    A standalone registry retains native capabilities when their facade is absent.
    """
    if name in PUBLIC_EXCLUDED or name in INTERNAL_CONTROLS:
        return False
    replacements = PUBLIC_REPLACEMENTS.get(name)
    return not (available is not None and replacements and replacements <= set(available))


def tool_name(capability_name: str) -> str:
    """Keep historical names verbatim; namespace the other public capabilities."""
    if not isinstance(capability_name, str):
        raise ValueError('Expected a capability name')
    name = ('refresh_catalog' if capability_name == 'catalog.refresh' else
            capability_name.removeprefix('legacy.') if capability_name.startswith('legacy.')
            else capability_name.replace('.', '_'))
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', name):
        raise ValueError(f'Capability cannot be represented as a portable MCP tool name: {capability_name}')
    if name in COMPATIBILITY_TOOLS:
        raise ValueError(f'Capability collides with a compatibility MCP tool: {capability_name}')
    return name


def named_input_schema(schema: dict | None) -> dict:
    """Add optional metadata without loosening the business argument contract."""
    result = deepcopy(schema or {'type': 'object'})
    kind = result.get('type')
    if kind is not None and kind != 'object' and not (isinstance(kind, list) and 'object' in kind):
        raise ValueError('Named MCP tools require an object argument schema')

    def add_context(node):
        if (RUNTIME_CONTEXT_FIELD in node.get('properties', {})
                or RUNTIME_CONTEXT_FIELD in node.get('required', [])):
            raise ValueError('Capability business schema uses the reserved runtime_context field')
        # An object enumeration constrains every byte of the argument object.
        # Do not advertise a silently weakened or impossible metadata extension.
        if 'enum' in node and any(isinstance(value, dict) for value in node['enum']):
            raise ValueError('Named MCP metadata cannot extend an enumerated argument object')
        node.setdefault('properties', {})[RUNTIME_CONTEXT_FIELD] = deepcopy(RUNTIME_CONTEXT_SCHEMA)
        for keyword in ('allOf', 'anyOf', 'oneOf'):
            for branch in node.get(keyword, []):
                add_context(branch)

    add_context(result)
    result['type'] = 'object'
    return result


def split_arguments(arguments: dict) -> tuple[dict, dict]:
    """Validate and separate metadata without modifying the caller's payload."""
    if not isinstance(arguments, dict):
        raise ValidationError('MCP arguments must be an object')
    business = dict(arguments)
    context = business.pop(RUNTIME_CONTEXT_FIELD, {})
    validate(context, RUNTIME_CONTEXT_SCHEMA, '$.runtime_context')
    return business, context


def public_capabilities(capabilities: list[dict]) -> list[dict]:
    """Describe a complete, unambiguous public tool map before serving requests."""
    result, seen = [], set()
    available = frozenset(capability['name'] for capability in capabilities)
    for capability in capabilities:
        if not is_public_capability(capability['name'], available):
            continue
        name = tool_name(capability['name'])
        if name in seen:
            raise ValueError(f'Ambiguous public MCP tool name: {name}')
        seen.add(name)
        named_input_schema(capability['input_schema'])
        result.append({**capability, 'mcp_tool_name': name,
                       'runtime_context_field': RUNTIME_CONTEXT_FIELD})
    return result


def public_tool_names(capabilities: list[dict]) -> list[str]:
    """One exact named surface for transports and generated native profiles."""
    from .controls import CONTROL_NAMES
    return [*[item['mcp_tool_name'] for item in public_capabilities(capabilities)], *CONTROL_NAMES]
