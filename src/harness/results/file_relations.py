"""Pure validation of measured file joins; no filesystem or product authority.

The producer supplies full-population diagnostics. Consumers must separately
bind the committed result and its file references to their current authority.
"""
from __future__ import annotations

from copy import deepcopy
import re


def _text(value, maximum=4096):
    return isinstance(value, str) and 0 < len(value) <= maximum


def _count(value):
    return type(value) is int and 0 <= value <= 2**63 - 1


def _file(value):
    return (isinstance(value, dict) and _text(value.get('path'))
        and isinstance(value.get('sha256'), str)
        and re.fullmatch('[a-f0-9]{64}', value['sha256']) is not None)


def _missing_keys(side):
    status = side.get('key_values')
    if not isinstance(status, dict) or not _count(side.get('rows')):
        return None
    keys = ('formula_key_rows', 'cached_formula_key_rows', 'unavailable_key_rows')
    if any(not _count(status.get(key)) for key in keys):
        return None
    formulas, cached, missing = (status[key] for key in keys)
    assurance = ('stored_cached_formula_values_no_recalculation' if formulas
                 else 'stored_source_values_no_recalculation')
    if (formulas != cached + missing or formulas > side['rows']
            or status.get('assurance') != assurance):
        return None
    return missing


def relationship_observation(data):
    """Return a concordant complete join, or fail closed without guessing facts."""
    if (not isinstance(data, dict) or data.get('format') != 'file_result'
            or data.get('tool') != 'file_join' or data.get('command') != 'join'):
        return None
    meta = data.get('meta')
    if not isinstance(meta, dict):
        return None
    value = meta.get('relationship_observation')
    if (not isinstance(value, dict) or type(value.get('schema_version')) is not int
            or value['schema_version'] != 1 or value.get('kind') != 'relation_effects'
            or value.get('population_complete') is not True
            or value.get('complete') is not True or value.get('full_input_processed') is not True
            or value.get('scope') != 'complete_executed_file_inputs'
            or value.get('business_correctness_certified') is not False):
        return None
    predicate = value.get('predicate')
    if (not isinstance(predicate, dict) or predicate.get('how') not in {'inner', 'left', 'right', 'outer'}
            or predicate.get('comparison') != 'legacy_python_value_equality'
            or predicate.get('null_keys') != 'never_match'):
        return None
    sources = data.get('source_files')
    if not isinstance(sources, list) or len(sources) != 2:
        return None
    for label, argument in (('left', 'path'), ('right', 'right')):
        side = value.get(label)
        if not isinstance(side, dict):
            return None
        source = side.get('source')
        types = side.get('key_types')
        if (not _file(source) or source not in sources or source.get('argument') != argument
                or source.get('resource') != 'urn:harness:file:sha256:' + source['sha256']
                or not _text(side.get('key')) or not isinstance(types, list) or len(types) > 128
                or any(not _text(item, 128) for item in types)
                or len(set(types)) != len(types)
                or side.get('sheet') is not None and not _text(side['sheet'])):
            return None
        names = ('rows', 'null_key_rows', 'distinct_nonnull_keys', 'duplicate_key_rows',
                 'matched_rows', 'unmatched_rows', 'rows_multiplied', 'maximum_matches_per_row')
        if any(not _count(side.get(key)) for key in names):
            return None
        if _missing_keys(side) != 0:
            return None
        if (side['matched_rows'] + side['unmatched_rows'] != side['rows']
                or side['null_key_rows'] > side['unmatched_rows']
                or side['distinct_nonnull_keys'] + side['duplicate_key_rows'] + side['null_key_rows'] != side['rows']
                or (side['distinct_nonnull_keys'] == 0) != (side['rows'] == side['null_key_rows'])
                or side['rows_multiplied'] > side['matched_rows']
                or (side['matched_rows'] == 0) != (side['maximum_matches_per_row'] == 0)
                or (side['maximum_matches_per_row'] <= 1) != (side['rows_multiplied'] == 0)
                or side['rows'] > 0 and not types):
            return None
    left, right = value['left'], value['right']
    if predicate.get('keys') != [{'source': left['key'], 'target': right['key']}]:
        return None
    pairs, output_rows = value.get('matched_pairs'), value.get('output_rows')
    if not _count(pairs) or not _count(output_rows):
        return None
    if (not _count(meta.get('rows_total')) or output_rows != meta['rows_total']
            or (pairs == 0) != (left['matched_rows'] == 0)
            or (pairs == 0) != (right['matched_rows'] == 0)):
        return None
    for side, other in ((left, right), (right, left)):
        if (pairs < side['matched_rows'] + side['rows_multiplied']
                or pairs > side['matched_rows'] * side['maximum_matches_per_row']
                or side['maximum_matches_per_row'] > other['matched_rows']):
            return None
    expected = pairs
    if predicate['how'] in {'left', 'outer'}:
        expected += left['unmatched_rows']
    if predicate['how'] in {'right', 'outer'}:
        expected += right['unmatched_rows']
    if output_rows != expected or not _file(value.get('output')):
        return None
    publication = data.get('publication')
    if publication is not None and (not _file(publication) or any(
            publication.get(key) != value['output'].get(key) for key in ('path', 'sha256'))):
        return None
    return {**deepcopy(value), 'population_complete': True}


def relationship_unavailability(data):
    """Authenticate missing stored formula values without restoring diagnostics.

    This negative result can explain a limit. Its unknown metrics stay unknown
    and must never enter the measured-observation or business-validity paths.
    """
    if (not isinstance(data, dict) or data.get('format') != 'file_result'
            or data.get('tool') != 'file_join' or data.get('command') != 'join'):
        return None
    meta = data.get('meta')
    if not isinstance(meta, dict):
        return None
    value = meta.get('relationship_observation')
    if (not isinstance(value, dict) or type(value.get('schema_version')) is not int
            or value['schema_version'] != 1 or value.get('kind') != 'relation_effects'
            or value.get('complete') is not False or value.get('population_complete') is not False
            or value.get('full_input_processed') is not True
            or value.get('business_correctness_certified') is not False
            or value.get('scope') != 'complete_executed_file_inputs'
            or value.get('limitations') != ['join_key_value_unavailable']
            or value.get('matched_pairs') is not None):
        return None
    predicate = value.get('predicate')
    sources = data.get('source_files')
    if (not isinstance(predicate, dict) or predicate.get('how') not in {'inner', 'left', 'right', 'outer'}
            or predicate.get('comparison') != 'legacy_python_value_equality'
            or predicate.get('null_keys') != 'never_match'
            or not isinstance(sources, list) or len(sources) != 2):
        return None
    missing_total = 0
    unknown = ('null_key_rows', 'distinct_nonnull_keys', 'duplicate_key_rows',
               'matched_rows', 'unmatched_rows', 'rows_multiplied', 'maximum_matches_per_row')
    for label, argument in (('left', 'path'), ('right', 'right')):
        side = value.get(label)
        if not isinstance(side, dict):
            return None
        source, status = side.get('source'), side.get('key_values')
        if (not _file(source) or source not in sources or source.get('argument') != argument
                or source.get('resource') != 'urn:harness:file:sha256:' + source['sha256']
                or not _text(side.get('key')) or not _count(side.get('rows'))
                or not isinstance(status, dict)):
            return None
        missing = _missing_keys(side)
        if missing is None:
            return None
        if missing and any(side.get(key, 'missing') is not None for key in unknown):
            return None
        missing_total += missing
    if (not missing_total or predicate.get('keys') != [
            {'source': value['left']['key'], 'target': value['right']['key']}]
            or not _count(value.get('output_rows')) or not _count(meta.get('rows_total'))
            or value['output_rows'] != meta['rows_total']
            or not _file(value.get('output'))):
        return None
    publication = data.get('publication')
    if publication is not None and (not _file(publication) or any(
            publication.get(key) != value['output'].get(key) for key in ('path', 'sha256'))):
        return None
    return {**deepcopy(value), 'measured': False}
