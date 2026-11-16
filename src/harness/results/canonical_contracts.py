"""Operation-specific shapes of existing graph, metadata and relation results.

These schemas describe current producer output. They do not infer coverage,
measurements or business approval from the presence of a format marker.
"""
from __future__ import annotations


def canonical_schema(name):
    """Return a fresh schema for a canonical operation, or ``None``."""
    # The composition registry imports this module lazily. Keep shared schema
    # helpers in its existing module without a second validation framework.
    from .contracts import _array, _object, _record, _TEXT, _OBJECT, _COUNT, _FLAG

    plain = name.removeprefix('legacy.')
    nullable_text = {'type': ['string', 'null']}
    nullable_count = {'type': ['integer', 'null'], 'minimum': 0}
    texts = _array(_TEXT)
    objects = _array(_OBJECT)
    node = _object({'id': _TEXT, 'kind': _TEXT, 'name': _TEXT, 'namespace': _TEXT},
                   ('id', 'kind', 'name', 'namespace'))
    edge = _object({'id': _TEXT, 'source': _TEXT, 'target': _TEXT, 'kind': _TEXT},
                   ('id', 'source', 'target', 'kind'))
    graph = _object({'resource': _TEXT, 'direction': _TEXT, 'depth': _COUNT,
        'nodes': _array(node), 'edges': _array(edge), 'truncated': _FLAG,
        'frontier': objects, 'source_coverage': _OBJECT, 'complete_within_depth': _FLAG},
        ('resource', 'direction', 'depth', 'nodes', 'edges', 'truncated',
         'frontier', 'source_coverage', 'complete_within_depth'))

    def tagged(form, fields, required):
        common = {'format': {'type': 'string', 'enum': [form]},
            'schema_version': {'type': 'integer', 'enum': [1]},
            'tool': {'type': 'string', 'enum': [plain]}}
        return _object({**common, **fields}, ('format', 'schema_version', 'tool', *required))

    graph_fields = {
        'etl_lineage': {'table': _TEXT, 'upstream': graph, 'downstream': graph,
            'mermaid': _TEXT, 'truncated': _FLAG},
        'etl_impact': {'table': _TEXT, 'direction': _TEXT, 'impacted_tables': objects,
            'graphs': _array(graph), 'truncated': _FLAG, 'criticality': _OBJECT},
        'etl_search': {'query': _TEXT, 'matches': objects, 'connections': _array(edge),
            'connections_truncated': _FLAG, 'truncated': _FLAG, 'search_method': _TEXT},
        'etl_inspect_flow': {'flow': node, 'operations': objects, 'subflows': _array(node),
            'signal_observations': objects, 'execution': _OBJECT, 'source_coverage': _OBJECT,
            'connections': _array(edge), 'connections_truncated': _FLAG,
            'depth': _COUNT, 'filter': _TEXT, 'truncated': _FLAG},
        'etl_flow_status': {'flows': objects, 'truncated': _FLAG, 'is_live': _FLAG,
            'aggregation_scope': _TEXT, 'status_scope': _TEXT},
        'etl_get_sql': {'table': node, 'column': nullable_text, 'expressions': objects,
            'operations_without_sql': texts, 'scope_sql': _OBJECT, 'upstream_inputs': _OBJECT,
            'writer_flows': objects, 'sql_records_truncated': _FLAG,
            'truncated': _FLAG, 'column_mapping_status': _TEXT},
        # sql_selection intentionally returns one pinned expression and omits
        # live/execution and dependency inventories present in the normal mode.
        'etl_inspect_processor': {'operation': node, 'expressions': objects,
            'truncated': _FLAG, 'configuration_scope': _TEXT},
        'etl_search_sql': {'pattern': _TEXT, 'table_filter': nullable_text,
            'matches': objects, 'truncated': _FLAG, 'search_scope': _TEXT},
        'etl_trace_column': {'table': node, 'column': _TEXT, 'column_observed': _FLAG,
            'column_observations': objects, 'column_lineage_status': _TEXT,
            'column_lineage_methods': texts, 'column_derivation_scope': _TEXT,
            'column_lineage': {'anyOf': [graph, {'type': 'null'}]},
            'table_dependencies': graph, 'transformations': objects, 'truncated': _FLAG},
        'etl_trace_data': {'table': _TEXT, 'upstream': graph, 'downstream': graph,
            'mermaid': _TEXT, 'truncated': _FLAG,
            'mode': {'type': 'string', 'enum': ['summary', 'detail']}},
        'etl_snapshot_info': {'snapshots': objects, 'active_objects': _OBJECT,
            'latest_observed_at': nullable_text, 'age_seconds': {'type': ['number', 'null']},
            'timestamp_in_future': _FLAG, 'ttl_seconds': {'type': 'null'},
            'freshness_policy': _TEXT, 'status': _TEXT, 'truncated': _FLAG},
    }
    if plain in graph_fields:
        fields = graph_fields[plain]
        return tagged('canonical_graph', {**fields, 'scan_truncated': _FLAG,
            'provenance_scope': _TEXT, 'limitations': texts, 'summary_details': _OBJECT},
            (*fields, 'scan_truncated', 'provenance_scope', 'limitations', 'summary_details'))
    if plain == 'etl_refresh_snapshot' or name == 'catalog.refresh':
        return _record({'catalog': _OBJECT, 'published': _FLAG}, ('catalog', 'published'))

    if plain == 'describe_schema':
        table = _object({'resource': _TEXT, 'db': _TEXT, 'schema': _TEXT, 'table': _TEXT,
            'relation_type': _TEXT, 'status': _TEXT, 'schema_status': _TEXT,
            'column_count': nullable_count},
            ('resource', 'db', 'schema', 'table', 'relation_type', 'status', 'schema_status', 'column_count'))
        fields = {'schema': _TEXT, 'tables': _array(table), 'dataset_count': _COUNT,
            'returned_datasets': _COUNT, 'returned_columns': _COUNT,
            'detail_mode': {'type': 'string', 'enum': ['detailed', 'schema_overview', 'table_detail']},
            'truncated': _FLAG, 'bounds': _OBJECT, 'count_scope': _TEXT,
            'limitations': texts, 'provenance_scope': _TEXT}
        return tagged('canonical_metadata', fields, tuple(fields))
    if plain == 'find_columns':
        match = _object({'table_schema': _TEXT, 'table_name': _TEXT, 'column_name': _TEXT,
            'name': _TEXT, 'ordinal_position': _COUNT, 'dataset': _OBJECT},
            ('table_schema', 'table_name', 'column_name', 'name', 'ordinal_position', 'dataset'))
        fields = {'pattern': _TEXT, 'matches': _array(match), 'returned_columns': _COUNT,
            'inspected_columns': _COUNT, 'truncated': _FLAG, 'bounds': _OBJECT,
            'unavailable_schemas': objects, 'unavailable_schema_count_in_scan': _COUNT,
            'unavailable_schemas_truncated': _FLAG, 'matching': _OBJECT, 'count_scope': _TEXT,
            'limitations': texts, 'provenance_scope': _TEXT}
        return tagged('canonical_metadata', fields, tuple(fields))

    if plain not in {'validate_join', 'execute_sql', 'km_add', 'km_delete', 'km_lookup',
                     'km_list', 'km_find_path', 'km_healthcheck', 'km_health_report'}:
        return None
    from harness.relations import DEFINITION_SCHEMA

    relation_format = {'type': 'string', 'enum': ['versioned_relation']}

    def relation(fields, required):
        return _object({'format': relation_format, **fields}, ('format', *required))

    record_fields = {'id': _TEXT, 'revision': _TEXT, 'current_revision': _TEXT,
        'definition': DEFINITION_SCHEMA, 'status': _TEXT, 'is_current': _FLAG}
    record = _object(record_fields, tuple(record_fields))
    if plain in {'km_add', 'km_delete', 'km_lookup', 'km_health_report'}:
        fields = dict(record_fields)
        if plain in {'km_lookup', 'km_health_report'}:
            fields['validation_history'] = _object({'validations': objects, 'truncated': _FLAG},
                                                  ('validations', 'truncated'))
        return relation(fields, tuple(fields))
    if plain == 'km_list':
        fields = {'relations': _array(record), 'total': _COUNT,
            'limit': _COUNT, 'offset': _COUNT, 'truncated': _FLAG}
        return relation(fields, tuple(fields))
    if plain == 'km_find_path':
        fields = {'paths': _array(_array(record)), 'truncated': _FLAG,
            'direction': _TEXT, 'max_depth': _COUNT, 'limits': texts}
        return relation(fields, tuple(fields))
    if plain == 'execute_sql':
        fields = {'columns': texts, 'rows': _array(_array({'type': ['string', 'number', 'boolean', 'null', 'object', 'array']})),
            'truncated': _FLAG, 'limit': _COUNT, 'executed': {'type': 'boolean', 'enum': [True]},
            'status': {'type': 'string', 'enum': ['complete', 'with_relation_limits']},
            'resources': texts, 'validations': objects, 'relations': objects,
            'schema_fingerprint': _TEXT, 'read_snapshot': _TEXT}
        return relation(fields, tuple(fields))
    fields = {'relation_revision': _TEXT, 'schema_fingerprint': _TEXT, 'ok': _FLAG,
        'status': {'type': 'string', 'enum': ['valid', 'invalid', 'incomplete']},
        'measurements': _OBJECT, 'observed_cardinality': _TEXT, 'expected_cardinality': _TEXT,
        'violations': objects, 'incomplete_checks': objects, 'limits': texts,
        'structural_validity': _OBJECT, 'coverage': _OBJECT, 'aggregation_safety': _OBJECT,
        'scope': _TEXT, 'freshness': _TEXT, 'business_approval': {'type': 'boolean', 'enum': [False]},
        'source_state': _object({'read_snapshot': _TEXT}, ('read_snapshot',)),
        'definition': DEFINITION_SCHEMA}
    return {'allOf': [relation(fields, tuple(fields)), {'anyOf': [
        _object({'status': {'enum': ['valid']}, 'ok': {'enum': [True]}}, ('status', 'ok')),
        _object({'status': {'enum': ['invalid', 'incomplete']}, 'ok': {'enum': [False]}}, ('status', 'ok')),
    ]}]}
