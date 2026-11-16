"""Lossless boundary for the historical, single-column join contract."""
from __future__ import annotations

# These fields have an exact representation in join_catalog. Anything else can
# carry semantics: preserve it in the native store, never silently project it.
PAIR_FIELDS = frozenset({
    'columns', 'source_column', 'target_column', 'cardinality', 'confidence',
    'is_scd2', 'context', 'notes', 'healthy', 'last_checked_at', 'health_details',
    'legacy_id',
})


def is_simple_pair(details):
    if not isinstance(details, dict) or set(details) - PAIR_FIELDS:
        return False
    pair = details.get('columns')
    if pair is not None:
        if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(x, str) and x for x in pair):
            return False
        if any(key in details and details[key] != pair[index]
               for index, key in enumerate(('source_column', 'target_column'))):
            return False
    return all(key not in details or isinstance(details[key], str) and bool(details[key])
               for key in ('source_column', 'target_column'))


def projection_predicate(alias='x'):
    """SQL equivalent; fixed internal alias, never supplied by an MCP argument."""
    fields = ','.join("'" + key + "'" for key in sorted(PAIR_FIELDS))
    return f"""NOT EXISTS(SELECT 1 FROM json_each({alias}.details_json) f WHERE f.key NOT IN ({fields}))
      AND (json_type({alias}.details_json,'$.source_column') IS NULL OR
           (json_type({alias}.details_json,'$.source_column')='text' AND json_extract({alias}.details_json,'$.source_column')<>''))
      AND (json_type({alias}.details_json,'$.target_column') IS NULL OR
           (json_type({alias}.details_json,'$.target_column')='text' AND json_extract({alias}.details_json,'$.target_column')<>''))
      AND (json_type({alias}.details_json,'$.columns') IS NULL OR
           (json_type({alias}.details_json,'$.columns')='array'
            AND json_array_length({alias}.details_json,'$.columns')=2
            AND json_type({alias}.details_json,'$.columns[0]')='text'
            AND json_type({alias}.details_json,'$.columns[1]')='text'
            AND json_extract({alias}.details_json,'$.columns[0]')<>''
            AND json_extract({alias}.details_json,'$.columns[1]')<>''
            AND (json_type({alias}.details_json,'$.source_column') IS NULL OR
                 json_extract({alias}.details_json,'$.source_column')=json_extract({alias}.details_json,'$.columns[0]'))
            AND (json_type({alias}.details_json,'$.target_column') IS NULL OR
                 json_extract({alias}.details_json,'$.target_column')=json_extract({alias}.details_json,'$.columns[1]'))))"""
