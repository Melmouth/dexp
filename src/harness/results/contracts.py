"""Versioned, executable backend contracts shared by the existing capabilities.

Schemas describe backend output, before runtime fact references and model delivery.
The wire envelope has a separate schema: a compact/paginated delivery is not a new
backend result. Historical journal entries are read under their original contract.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

from harness.core.registry import ValidationError, validate


FAMILIES = ('query', 'search', 'quality', 'usage', 'cost', 'access', 'assessment',
            'performance', 'knowledge', 'configuration')
STATUSES = ('completed', 'partial', 'unavailable', 'failed')
_TEXT = {'type': 'string'}
_OBJECT = {'type': 'object'}
_COUNT = {'type': 'integer', 'minimum': 0}
_FLAG = {'type': 'boolean'}
_JSON = {'type': ['string', 'number', 'boolean', 'null', 'object', 'array']}


def _array(item):
    return {'type': 'array', 'items': item}


def _object(properties, required=(), *, closed=False):
    return {'type': 'object', 'properties': properties, 'required': list(required),
            'additionalProperties': not closed}


def _record(properties, required=()):
    # Untagged historical records are still typed records. An arbitrary format
    # tag must not make an opaque legacy response satisfy their open schema.
    return _object({'format': {'type': 'null'}, **properties}, required)


ERROR_SCHEMA = _object({'code': {'type': 'string', 'minLength': 1, 'maxLength': 128},
    'message': _TEXT, 'details': _OBJECT}, ('code', 'message'))
BLOCK_SCHEMA = _object({
    'index': _COUNT, 'label': _TEXT,
    'status': {'type': 'string', 'enum': [*STATUSES, 'skipped']},
    'columns': _array(_TEXT), 'column_types': _array({'type': ['string', 'null']}),
    'rows': _array(_array(_JSON)),
    'total': {'type': ['integer', 'null'], 'minimum': 0},
    'truncated': _FLAG, 'error': ERROR_SCHEMA,
    'sql': _TEXT, 'source': _TEXT, 'returned_rows': _COUNT,
}, ('index', 'label', 'status', 'columns', 'rows', 'total', 'truncated'))

_FAMILY_FIELDS = {
    'query': {'conventions': {'type': ['array', 'object']}},
    'search': {'searches': _array(_object({'query': _TEXT, 'matches': _array(_OBJECT),
        'filters': _OBJECT, 'candidate_count': _COUNT, 'limit': _COUNT,
        'truncated': _FLAG, 'ranking_signals': {'type': ['array', 'object']}},
        ('query', 'matches'))), 'index': _OBJECT},
    'quality': {'reports': _array(_OBJECT), 'configuration': _OBJECT},
    'usage': {'aggregate': _OBJECT, 'session_id': _TEXT, 'selection_method': _TEXT,
        'user': _TEXT, 'by_day': {'type': ['array', 'object']},
        'by_project': {'type': ['array', 'object']}, 'sessions': _array(_OBJECT),
        'comparison': _OBJECT, 'cache': _OBJECT},
    'cost': {'prices': _array(_OBJECT), 'price': _OBJECT, 'resolved_model': _TEXT,
        'rse': {'type': ['object', 'array', 'null']},
        'carbon_intensities': {'type': ['array', 'object']}, 'mutation': _OBJECT},
    'access': {'active': _FLAG, 'protected_sources': {'type': ['array', 'object']}},
    'assessment': {'report': _OBJECT},
    'performance': {'report': {'type': ['object', 'array']}, 'hours': {'type': 'number', 'minimum': 0}},
    'knowledge': {'annotations': _array(_OBJECT), 'relations': _array(_OBJECT),
        'mutation': _OBJECT, 'stats': _OBJECT, 'paths': _array(_JSON),
        'records': _array(_OBJECT), 'path_search': _OBJECT, 'searches': _array(_OBJECT),
        'health': _array(_OBJECT)},
    'configuration': {'mutation': _OBJECT},
}


def _family_for(name):
    name = name.removeprefix('legacy.')
    if name in ('search_columns', 'search_columns_batch', 'column_index_stats'):
        return 'search'
    if name == 'demonstrability_score':
        return 'assessment'
    if name == 'perf_report':
        return 'performance'
    for prefix, family in (('usage_', 'usage'), ('cost_', 'cost'), ('preprod_', 'access'),
                           ('quality_', 'quality'), ('km_', 'knowledge'), ('doc_', 'knowledge')):
        if name.startswith(prefix):
            return family
    return 'query'


def tool_result_schema(tool=None):
    """A bounded schema for one declared tool, not a union of the entire roster."""
    families = (_family_for(tool),) if tool else FAMILIES
    branches = []
    for family in families:
        data = _object(deepcopy(_FAMILY_FIELDS[family]))
        complete_data = deepcopy(data)
        if family == 'access':
            complete_data['required'] = ['active', 'protected_sources']
        elif family in ('assessment', 'performance'):
            complete_data['required'] = ['report']
        elif family == 'search':
            complete_data['anyOf'] = [{'required': ['searches']}, {'required': ['index']}]
        elif family in ('quality', 'usage', 'cost', 'knowledge', 'configuration'):
            semantic_keys = {
                'quality': ('reports', 'configuration'),
                'usage': ('aggregate', 'sessions', 'comparison', 'cache'),
                'cost': ('prices', 'price', 'rse', 'carbon_intensities', 'mutation'),
                'knowledge': ('annotations', 'relations', 'mutation', 'stats', 'paths', 'records', 'searches', 'health'),
                'configuration': ('mutation',),
            }[family]
            complete_data['anyOf'] = [{'required': [key]} for key in semantic_keys]
        branch = _object({
            'format': {'type': 'string', 'enum': ['tool_result']},
            'schema_version': {'type': 'integer', 'enum': [1]},
            'tool': {'type': 'string', 'minLength': 1, 'maxLength': 128,
                     **({'enum': [tool.removeprefix('legacy.')]} if tool else {})},
            'family': {'type': 'string', 'enum': [family]},
            'status': {'type': 'string', 'enum': list(STATUSES)},
            'data': data, 'blocks': _array(deepcopy(BLOCK_SCHEMA)),
            'meta': _object({'executed': _FLAG, 'coverage': _OBJECT,
                'claim_availability': _OBJECT, 'source_state': _OBJECT,
                'resources': _array(_TEXT), 'scope': _OBJECT,
                'limitations': _array(_TEXT), 'errors': _array(ERROR_SCHEMA)},
                ('executed', 'coverage', 'claim_availability', 'limitations', 'scope')),
            'text': _TEXT, 'assessment_window': _OBJECT,
        }, ('format', 'schema_version', 'tool', 'family', 'status', 'data', 'blocks', 'meta'))
        if complete_data != data:
            branch['anyOf'] = [
                {'properties': {'status': {'enum': ['failed', 'unavailable']}}},
                {'properties': {'data': complete_data}},
            ]
        if family == 'query':
            branch['allOf'] = [{'anyOf': [
                {'properties': {'status': {'enum': ['failed', 'unavailable']}}},
                {'properties': {'blocks': {'type': 'array', 'minItems': 1},
                    'meta': {'properties': {'executed': {'enum': [True]}}}}},
            ]}]
        branches.append(branch)
    return deepcopy(branches[0] if len(branches) == 1 else {'anyOf': branches})


def is_tool_result(value):
    return isinstance(value, dict) and value.get('format') == 'tool_result'


def validate_tool_result(value, tool=None):
    validate(value, tool_result_schema(tool))
    for block in value['blocks']:
        if any(len(row) != len(block['columns']) for row in block['rows']):
            raise ValidationError('Result row width differs from its declared columns')
        if 'column_types' in block and len(block['column_types']) != len(block['columns']):
            raise ValidationError('Result type hints differ from its declared columns')
        if block['status'] in ('failed', 'unavailable') and not block.get('error'):
            raise ValidationError('An unsuccessful block requires an explicit error')
        if block['total'] is not None and block['total'] < len(block['rows']):
            raise ValidationError('Result total is below the returned row count')
    indices = [block['index'] for block in value['blocks']]
    if len(indices) != len(set(indices)):
        raise ValidationError('Result block indexes must be unique')
    if value['status'] == 'completed' and any(
            block['status'] in ('failed', 'unavailable', 'partial') for block in value['blocks']):
        raise ValidationError('A complete result cannot hide unsuccessful blocks')
    if value['status'] == 'completed' and value['meta'].get('errors'):
        raise ValidationError('A complete result cannot hide reported errors')
    if value['family'] == 'query' and value['meta']['executed'] and not value['blocks']:
        raise ValidationError('An executed query requires its actual result blocks')
    if value['blocks'] and not value['meta']['executed']:
        raise ValidationError('Recorded query blocks require an explicit execution state')
    return value


def _format_schema(formats, properties=None, required=()):
    return _object({'format': {'type': 'string', 'enum': list(formats)},
                    **(properties or {})}, ('format', *required))


def _file_schema(tool):
    return _format_schema(('file_result',), {
        'tool': {'type': 'string', 'enum': [tool]}, 'command': _TEXT,
        'data': _OBJECT, 'meta': _OBJECT, 'source_files': _array(_OBJECT),
    }, ('tool', 'command', 'data', 'meta', 'source_files'))


def _retention_schema():
    """A capitalization choice is neither a new version nor business evidence."""
    token = {'type': 'string', 'minLength': 1, 'maxLength': 128}
    digest = {'type': 'string', 'minLength': 64, 'maxLength': 64}
    false = {'type': 'boolean', 'enum': [False]}
    properties = {
        'format': {'type': 'null'},
        'schema_version': {'type': 'integer', 'enum': [1]},
        'kind': {'enum': ['capitalization_decision']},
        'outcome': {'enum': ['retained_existing']},
        'status': {'enum': ['retained_existing']},
        'decision_id': digest, 'assistance_id': token, 'validation_call_id': token,
        'definition_revision': digest, 'definition': _OBJECT,
        'retained': _object({'id': token, 'version_id': token, 'status': _TEXT},
                            ('id', 'version_id', 'status'), closed=True),
        'retained_definition': _OBJECT,
        'differences': {'type': 'array', 'maxItems': 2, 'items': _object({
            'field': {'enum': ['source_role', 'target_role']},
            'candidate': _TEXT, 'retained': _TEXT},
            ('field', 'candidate', 'retained'), closed=True)},
        'reason': {'type': 'string', 'minLength': 1, 'maxLength': 800},
        'created': false, 'new_version': false, 'equivalence_established': false,
        'business_acceptance': false, 'exploitable': false,
        'human_decisions_unchanged': {'type': 'boolean', 'enum': [True]},
        'scope': {'enum': ['capitalization_only_no_new_business_proof']},
    }
    required = tuple(key for key in properties if key != 'format')
    properties['replayed'] = _FLAG
    return _object(properties, required, closed=True)


def _knowledge_schema(name):
    if name in ('legacy.doc_add', 'legacy.km_add', 'knowledge.propose', 'data.annotate', 'data.relate', 'legacy.quality_set_spof'):
        reference = _object({'id': _TEXT, 'version_id': _TEXT}, ('id', 'version_id'), closed=True)
        candidate = _object({'id': _TEXT, 'version_id': _TEXT,
            'kind': {'enum': ['annotation', 'relation']}, 'status': _TEXT, 'scope': _OBJECT,
            'category': _TEXT, 'usage': {'enum': ['duplicate_prevention_only']},
            'business_acceptance': {'enum': [False]}, 'exploitable': {'enum': [False]},
            'human_review_required': _FLAG, 'title': _TEXT, 'summary': _TEXT, 'definition': _OBJECT},
            ('id', 'version_id', 'kind', 'status', 'scope', 'category', 'usage',
             'business_acceptance', 'exploitable', 'human_review_required'), closed=True)
        # A comparison is a successful, non-creating governance response. It
        # cannot claim a new object or make a draft exploitable. Keep this
        # handshake separate from a committed immutable knowledge version.
        comparison = _object({'format': {'type': 'null'},
            'outcome': {'enum': ['comparison_required']}, 'status': {'enum': ['comparison_required']},
            'created': {'enum': [False]}, 'kind': {'enum': ['annotation', 'relation']},
            'candidates': {'type': 'array', 'items': candidate, 'minItems': 1, 'maxItems': 8},
            'compared_versions': {'type': 'array', 'items': reference, 'minItems': 1, 'maxItems': 8},
            'requires_arguments': {'enum': [['novelty_reason', 'compared_versions']]},
            'human_decisions_unchanged': {'enum': [True]}, 'similarity_is_equivalence': {'enum': [False]}},
            ('outcome', 'status', 'created', 'kind', 'candidates', 'compared_versions',
             'requires_arguments', 'human_decisions_unchanged', 'similarity_is_equivalence'), closed=True)
        variants = [_record({'id': _TEXT, 'version_id': _TEXT,
                                  'status': {'enum': ['proposed', 'personal', 'certified', 'refused',
                                                      'historical', 'withdrawn', 'archived']},
                                  'kind': {'enum': ['annotation', 'relation']},
                                  'outcome': {'enum': [None, 'already_exists', 'proposal_recorded']}},
                                 ('id', 'version_id', 'status')), comparison]
        if name in {'legacy.km_add', 'data.relate'}:
            variants.append(_retention_schema())
        return {'anyOf': variants}
    if name == 'legacy.km_stats':
        return _record({'total': _COUNT, 'by_cardinality': _OBJECT}, ('total', 'by_cardinality'))
    if name == 'legacy.km_find_path':
        return _record({'paths': _array(_JSON)}, ('paths',))
    if name == 'legacy.doc_search_batch':
        return _record({'results': _array(_OBJECT), 'purpose': _TEXT,
                        'business_acceptance': _FLAG}, ('results', 'purpose', 'business_acceptance'))
    return {'anyOf': [
        _record({'items': _array(_OBJECT), 'total': _COUNT, 'next_cursor': _TEXT}, ('items', 'total')),
        _record({'id': _TEXT, 'version_id': _TEXT, 'kind': _TEXT, 'status': _TEXT},
                ('id', 'version_id', 'status')),
    ]}


def _output_schema_for(name, *, product=False, canonical=True):
    """Trusted composition selects contracts; caller arguments never select them."""
    plain = name.removeprefix('legacy.')
    from .canonical_contracts import canonical_schema
    if product:
        from harness.knowledge import PROPOSAL_NAMES, READ_NAMES
        if name in PROPOSAL_NAMES | READ_NAMES and name != 'legacy.doc_search_batch':
            return _knowledge_schema(name)
    if name.startswith('legacy.'):
        from harness.compat.canonical import TOOLS as etl_tools
        from harness.knowledge import PROPOSAL_NAMES, READ_NAMES
        variants = []
        if plain in etl_tools:
            return canonical_schema(plain)
        if plain == 'etl_refresh_snapshot':
            return canonical_schema(plain)
        if plain in ('file_inspect', 'file_read', 'file_search', 'file_write', 'file_join', 'export_query_to_file'):
            variants.append(_file_schema(plain))
            if plain in ('file_inspect', 'file_read', 'file_search'):
                variants.append(_object({'path': _TEXT, 'format': {'type': 'string', 'enum': ['md', 'txt', 'pdf']},
                                        'sha256': {'type': 'string', 'minLength': 64, 'maxLength': 64},
                                        'bytes': _COUNT, 'name': _TEXT},
                                        ('path', 'format', 'sha256', *(
                                            ('bytes', 'name') if plain == 'file_inspect' else ()))))
            if plain == 'file_write':
                variants.append(_format_schema(('text_artifact',), {'path': _TEXT, 'sha256': _TEXT}, ('path', 'sha256')))
            return variants[0] if len(variants) == 1 else {'anyOf': variants}
        if product and name in PROPOSAL_NAMES | READ_NAMES:
            variants.append(_knowledge_schema(name))
            if plain != 'doc_search_batch':
                return variants[0]
        variants.append(tool_result_schema(plain))
        if canonical:
            if plain in ('describe_schema', 'find_columns'):
                variants.append(canonical_schema(plain))
            if plain == 'profile_table':
                variants.append(_format_schema(('connector_profile',), {'row_count': _COUNT,
                    'resource': _TEXT, 'metrics': _array(_OBJECT)}, ('row_count', 'metrics')))
            if plain in ('profile_table', 'profile_column', 'value_distribution', 'check_freshness', 'find_join_columns',
                         'check_nulls', 'check_duplicates', 'check_scd2_consistency', 'check_cardinality', 'check_orphans',
                          'audit_table', 'quality_score'):
                variants.append(_format_schema(('connector_measurement',), {
                    'schema_version': {'type': 'integer', 'enum': [1]}, 'blocks': _array(_OBJECT),
                    'measurements': _OBJECT, 'claim_availability': _OBJECT,
                }, ('schema_version', 'blocks', 'measurements', 'claim_availability')))
            if plain in ('validate_join', 'execute_sql', 'km_add', 'km_delete', 'km_lookup',
                          'km_list', 'km_find_path', 'km_healthcheck', 'km_health_report'):
                variants.append(canonical_schema(plain))
            if plain in ('km_healthcheck', 'km_health_report'):
                variants.append(_format_schema(('governed_relation_health',), {
                    'relations': _array(_OBJECT), 'total': _COUNT}, ('relations', 'total')))
        return variants[0] if len(variants) == 1 else {'anyOf': variants}
    if name == 'repository.list':
        return _object({'files': _array(_object({'path': _TEXT, 'bytes': _COUNT}, ('path', 'bytes'))),
                        'truncated': _FLAG}, ('files', 'truncated'))
    if name == 'repository.search':
        return _object({'hits': _array(_OBJECT), 'scanned': _COUNT, 'truncated': _FLAG},
                        ('hits', 'scanned', 'truncated'))
    if name == 'repository.read':
        return {'anyOf': [
            _object({'resource': _TEXT, 'text': _TEXT, 'start': _COUNT, 'total_lines': _COUNT,
                'sha256': _TEXT, 'bytes': _COUNT, 'truncated': _FLAG},
                ('resource', 'text', 'start', 'total_lines', 'sha256', 'bytes', 'truncated')),
            _object({'path': _TEXT, 'format': {'type': 'string', 'enum': ['md', 'txt', 'csv']},
                     'sha256': {'type': 'string', 'minLength': 64, 'maxLength': 64}}, ('path', 'format', 'sha256')),
        ]}
    if name == 'evidence.assess':
        return _object({'run_id': _TEXT, 'audit_run_id': _TEXT, 'audit_call_id': _TEXT,
            'run_status': _TEXT, 'assessment': _OBJECT, 'assurance': _OBJECT},
            ('run_id', 'audit_run_id', 'audit_call_id', 'run_status', 'assessment', 'assurance'))
    if name == 'catalog.status':
        return _object({'status': _TEXT, 'initialized': _FLAG}, ('status',))
    if name == 'catalog.refresh':
        return canonical_schema(name)
    if name == 'document.render':
        return _object({'path': _TEXT, 'artifact': _OBJECT, 'source_sha256': _TEXT},
                        ('path', 'artifact', 'source_sha256'))
    if name == 'harness.capabilities':
        return _object({'schema_version': {'type': 'integer', 'enum': [1]},
            'catalog_version': _TEXT, 'items': _array(_OBJECT), 'total': _COUNT,
            'selected_total': _COUNT, 'unchanged': _FLAG,
            'next_offset': {'type': ['integer', 'null'], 'minimum': 0}},
            ('schema_version', 'catalog_version', 'items', 'total', 'selected_total', 'unchanged', 'next_offset'))
    if name == 'harness.read_result':
        return _object({'result_id': _TEXT, 'value': _JSON}, ('result_id',))
    if name == 'data.query':
        return _object({'source': _TEXT, 'columns': _array(_TEXT), 'rows': _array(_array(_JSON)),
            'truncated': _FLAG, 'observed_at': _TEXT}, ('source', 'columns', 'rows', 'truncated', 'observed_at'))
    if name == 'data.profile':
        return _object({'resource': _TEXT, 'row_count': _COUNT, 'metrics': _array(_OBJECT),
            'status': {'type': 'string', 'enum': ['measured']}}, ('resource', 'row_count', 'metrics', 'status'))
    if name == 'data.search':
        return _object({'matches': _array(_OBJECT), 'truncated': _FLAG, 'catalog': _OBJECT,
            'retrieval': _OBJECT}, ('matches', 'truncated', 'catalog', 'retrieval'))
    if name == 'data.connectors':
        return _object({'connectors': _array(_OBJECT)}, ('connectors',))
    if name == 'data.snapshots':
        return {'anyOf': [_object({'snapshots': _array(_OBJECT)}, ('snapshots',)),
                          _object({'snapshot': _OBJECT}, ('snapshot',))]}
    if name in ('data.refresh', 'data.ingest'):
        return _object({'source': _TEXT, 'resources': _array(_TEXT), 'count': _COUNT,
            'node_count': _COUNT, 'observed_at': _TEXT}, ('source', 'resources', 'count', 'node_count', 'observed_at'))
    if name == 'data.investigate':
        return _object({'resource': _TEXT, 'metadata': _OBJECT, 'profile': _OBJECT,
            'lineage': _OBJECT, 'graph': _OBJECT, 'annotations': _array(_OBJECT),
            'joins': _array(_OBJECT)}, ('resource', 'metadata', 'profile', 'lineage', 'graph', 'annotations', 'joins'))
    if name == 'data.graph':
        return _object({'nodes': _array(_OBJECT), 'edges': _array(_OBJECT),
            'resources': _array(_TEXT)}, ('nodes', 'edges'))
    if name == 'data.lineage':
        return _object({'resource': _TEXT, 'edges': _array(_OBJECT), 'resources': _array(_TEXT),
            'truncated': _FLAG, 'frontier': _array(_OBJECT)},
            ('resource', 'edges', 'resources', 'truncated', 'frontier'))
    if name in ('data.annotate', 'data.confirm', 'data.relate'):
        return _object({'id': _TEXT, 'status': _TEXT}, ('id',))
    if name == 'data.threshold':
        return _object({'resource': _TEXT, 'column': _TEXT,
            'min_completeness': {'type': 'number'}}, ('resource', 'column', 'min_completeness'))
    if name == 'data.import_legacy':
        return _object({'origin': _TEXT, 'imported': _OBJECT, 'skipped': _OBJECT,
            'resources': _array(_TEXT)}, ('origin', 'imported', 'skipped', 'resources'))
    if name.startswith('access.'):
        return _object({'active': _FLAG}, ('active',))
    return None


def output_schema_for(name, *, product=False, canonical=True):
    """Fresh built-in outputs cannot impersonate an opaque historical receipt."""
    schema = _output_schema_for(name, product=product, canonical=canonical)
    if schema is None:
        return None
    formats = ['tool_result', 'file_result', 'versioned_relation', 'canonical_graph',
               'canonical_metadata', 'connector_profile', 'connector_measurement',
               'governed_relation_health', 'text_artifact', 'md', 'txt', 'pdf', 'csv', None]
    return {'allOf': [schema, {'type': 'object', 'properties': {'format': {'enum': formats}}}]}


def bind_registry(registry):
    """Bind built-in contracts at the composition root; leave plugins explicit."""
    from harness.core import Registry
    bound = Registry()
    for descriptor in registry.describe():
        capability = registry.get(descriptor['name'])
        schema = capability.output_schema or output_schema_for(capability.name)
        bound.register(replace(capability, output_schema=schema) if schema is not None else capability)
    return bound


def result_wire_schema():
    """The delivered Result envelope; complete backend schemas are fetched on demand."""
    return deepcopy(_object({
        'ok': _FLAG, 'data': _JSON, 'error': {'anyOf': [ERROR_SCHEMA, {'type': 'null'}]},
        'evidence_ids': _array(_TEXT), 'run_id': _TEXT, 'call_id': _TEXT,
        'cached': _FLAG, 'replayed': _FLAG, 'warnings': _array(_TEXT),
        'methodology': {'type': ['object', 'null']}, 'delivery': {'type': ['object', 'null']},
    }, ('ok', 'data', 'error', 'evidence_ids', 'run_id', 'call_id', 'cached', 'replayed', 'warnings')))
