"""Audited read-only MCP controls over the existing execution runtime."""
from __future__ import annotations

import hashlib
import json

from harness.core import Capability, StoreError
from .schema_compaction import compact_schema
from .tool_names import CATALOG_METADATA_FIELDS, named_input_schema, public_capabilities


CONTROL_NAMES = {'harness_capabilities': 'harness.capabilities', 'harness_read_result': 'harness.read_result'}
PERMISSION = 'runtime.inspect'
CATALOG_PAGE_LIMIT = 8
_TEXT = {'type': 'string', 'minLength': 1, 'maxLength': 128}
CATALOG_SCHEMA = {'type': 'object', 'properties': {
    'names': {'type': 'array', 'minItems': 1, 'maxItems': 16, 'items': _TEXT,
        'description': 'Named MCP tools to inspect; required for complete schemas.'},
    'details': {'type': 'boolean', 'default': False,
        'description': 'With names, include their complete contracts. Without names, return the compact tool index.'},
    'offset': {'type': 'integer', 'minimum': 0, 'default': 0},
    'limit': {'type': 'integer', 'minimum': 1, 'maximum': CATALOG_PAGE_LIMIT, 'default': CATALOG_PAGE_LIMIT,
        'description': 'Contracts per page: 1 through 8, default 8. Follow next_offset with the same names and version=catalog_version.'},
    'version': {'type': 'string', 'minLength': 64, 'maxLength': 64,
        'description': 'catalog_version from an earlier page; detects changes and suppresses repeated indexes.'},
}, 'additionalProperties': False}
READER_SCHEMA = {'type': 'object', 'properties': {
    'result_id': {'type': 'string', 'minLength': 32, 'maxLength': 32,
        'description': 'Exact result reference/call_id returned by this runtime.'},
    'evidence_id': {'type':'string','minLength':32,'maxLength':32,
        'description':'Optional connector observation evidence belonging to this authorized result; reads its original audited snapshot without source IO.'},
    'path': {'type': 'string', 'maxLength': 4096, 'default': '',
        'description': 'JSON pointer into the stored result; empty means the complete Result.'},
    'offset': {'type': 'integer', 'minimum': 0, 'default': 0},
    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 16384, 'default': 200,
        'description': 'Requested characters for strings; server caps arrays/maps at 200 items and applies token budget.'},
    'fields': {'type': 'array', 'maxItems': 32, 'items': {'type':'string','minLength':1,'maxLength':512},
        'description': 'Optional fields already observed in this section or its item_fields_preview/field_coverage. Do not guess names; omit fields and read limit=1 first when their names are unknown.'},
    'view_sha256': {'type': 'string', 'minLength': 64, 'maxLength': 64,
        'description': 'Projected view hash from an earlier page; prevents mixing changed views.'},
}, 'required': ['result_id'], 'additionalProperties': False}


def catalog(runtime):
    items = public_capabilities(runtime.registry.describe())
    for public, internal in CONTROL_NAMES.items():
        capability = runtime.registry.get(internal)
        items.append({**capability.describe(), 'mcp_tool_name': public, 'runtime_context_field': 'runtime_context'})
    return sorted(items, key=lambda item: item['mcp_tool_name'])


def _catalog(arguments, context):
    items = catalog(context.runtime)
    encoded = json.dumps(items, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    version = hashlib.sha256(encoded.encode()).hexdigest()
    names = arguments.get('names')
    details = arguments.get('details', False)
    paged = names is not None or 'offset' in arguments or 'limit' in arguments
    if arguments.get('version') not in (None, version) and (paged or names):
        raise StoreError('catalog_version_changed', 'The tool catalogue changed; request its current index.',
            details={'catalog_version': version})
    if arguments.get('version') == version and not paged and not details:
        return {'schema_version': 1, 'catalog_version': version, 'total': len(items), 'selected_total': len(items),
            'items': [], 'next_offset': None, 'unchanged': True}
    if names:
        requested = set(names)
        available = {item['mcp_tool_name'] for item in items}
        if not requested <= available:
            raise StoreError('unknown_catalog_tool', 'Choose tool names from the current catalogue index.')
        selected = [item for item in items if item['mcp_tool_name'] in requested]
    else:
        selected = items
    offset, limit = arguments.get('offset', 0), arguments.get('limit', CATALOG_PAGE_LIMIT)
    if offset>len(selected):
        raise StoreError('catalog_page_out_of_range','The requested catalogue position is outside the selected index.')
    page = selected[offset:offset + limit] if paged else selected
    fields = CATALOG_METADATA_FIELDS
    if details and names:
        page = [{**item, 'input_schema': compact_schema(named_input_schema(item['input_schema']))} for item in page]
        # Schemas for JSON encoded inside an argument are fetched only for
        # explicitly selected tools, rather than repeated in every declaration.
        for item in page:
            if item['name'] == 'legacy.file_write':
                from harness.spreadsheets import contract_summary, plan_schema
                item['operation_contracts'] = {'ops_json': {**contract_summary(), 'schema': plan_schema()}}
    else:
        page = [{field: item[field] for field in fields} for item in page]
    result = {'schema_version': 1, 'catalog_version': version, 'total': len(items), 'selected_total': len(selected),
        'items': page, 'next_offset': offset + len(page) if paged and offset + len(page) < len(selected) else None,
        'unchanged': False}
    if details and not names:
        result['detail_request_required'] = True
        result['instruction'] = 'Use names with details=true to request selected tool contracts.'
    return result


def _read_result(arguments, context):
    callback = getattr(context.runtime, 'read_result', None)
    if not callable(callback):
        raise StoreError('result_reader_unavailable', 'Stored result reading is unavailable in this runtime.')
    return callback(arguments, context)


def install_controls(runtime):
    """Composition explicitly grants server inspection, never source permissions."""
    specifications = (
        ('harness.capabilities', 'Discover the compact tool index with no arguments. For selected contracts, use names and details=true; pages contain up to 8 tools. Follow next_offset with the same names and version=catalog_version.', _catalog, CATALOG_SCHEMA),
        ('harness.read_result', 'Read a page of an already audited result; executes no analysis or source query.', _read_result, READER_SCHEMA),
    )
    for name, description, handler, schema in specifications:
        try:
            existing = runtime.registry.get(name)
        except KeyError:
            from harness.results import output_schema_for
            runtime.registry.register(Capability(name, description, handler, input_schema=schema,
                permission=PERMISSION, read_only=True, output_schema=output_schema_for(name)))
        else:
            if existing.handler is not handler or existing.permission != PERMISSION or not existing.read_only:
                raise ValueError('Reserved MCP control capability: ' + name)
    runtime.grants = frozenset((*runtime.grants, PERMISSION))
