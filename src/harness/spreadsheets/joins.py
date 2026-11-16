"""Measured effects of the existing file join, without business-grain assertions."""
from __future__ import annotations

from collections import Counter

from harness.results.file_relations import relationship_observation as relationship_observation


def key_value_status(path, sheet, index, cached_rows):
    """Distinguish unavailable formula values from literal NULL keys; never calculate."""
    from pathlib import Path
    status = {'assurance': 'stored_source_values_no_recalculation', 'formula_key_rows': 0,
        'cached_formula_key_rows': 0, 'unavailable_key_rows': 0}
    if Path(path).suffix.lower() != '.xlsx':
        return status
    from openpyxl import load_workbook
    book = load_workbook(path, read_only=True, data_only=False)
    try:
        worksheet = book[sheet or book.sheetnames[0]]
        for row_index, row in enumerate(worksheet.iter_rows(min_row=2, min_col=index + 1, max_col=index + 1)):
            if row[0].data_type != 'f':continue
            status['formula_key_rows'] += 1
            value = cached_rows[row_index][index] if row_index < len(cached_rows) and index < len(cached_rows[row_index]) else None
            status['cached_formula_key_rows' if value is not None else 'unavailable_key_rows'] += 1
    finally:
        book.close()
    if status['formula_key_rows']:
        status['assurance'] = 'stored_cached_formula_values_no_recalculation'
    return status


def bind_key_values(observation, left, right):
    """Missing cached keys leave raw diagnostics but no complete relationship proof."""
    for label, status in [('left', left), ('right', right)]:
        side = observation[label]
        side['key_values'] = status
        if status['unavailable_key_rows']:
            fields = ('null_key_rows', 'distinct_nonnull_keys', 'duplicate_key_rows',
                'matched_rows', 'unmatched_rows', 'rows_multiplied', 'maximum_matches_per_row')
            side['stored_value_diagnostics'] = {key: side[key] for key in fields}
            side.update({key: None for key in fields})
    if left['unavailable_key_rows'] or right['unavailable_key_rows']:
        observation.update(complete=False, population_complete=False,
            limitations=['join_key_value_unavailable'])
        observation['stored_value_matched_pairs'] = observation['matched_pairs']
        observation['matched_pairs'] = None
    return observation

def measure_join(left, right, left_index, right_index, *, left_key, right_key, how, output_rows):
    """Count the complete input values using the worker's unchanged equality rule."""
    def keys(rows, index):
        return [row[index] if index < len(row) else None for row in rows]
    left_values, right_values = keys(left, left_index), keys(right, right_index)
    def nonnull(value):
        return value is not None and value != ''
    lc, rc = Counter(v for v in left_values if nonnull(v)), Counter(v for v in right_values if nonnull(v))
    pairs = sum(count * rc.get(key, 0) for key, count in lc.items())
    def side(values, counts, other, column):
        matched = sum(count for key, count in counts.items() if key in other)
        return {'key': column, 'key_types': sorted({type(value).__name__ for value in values}),
            'rows': len(values), 'null_key_rows': sum(not nonnull(value) for value in values),
            'distinct_nonnull_keys': len(counts), 'duplicate_key_rows': sum(n - 1 for n in counts.values()),
            'matched_rows': matched, 'unmatched_rows': len(values) - matched,
            'rows_multiplied': sum(count for key, count in counts.items() if other.get(key, 0) > 1),
            'maximum_matches_per_row': max((other.get(key, 0) for key in counts), default=0)}
    ls, rs = side(left_values, lc, rc, left_key), side(right_values, rc, lc, right_key)
    expected = pairs + (ls['unmatched_rows'] if how in {'left', 'outer'} else 0)
    expected += rs['unmatched_rows'] if how in {'right', 'outer'} else 0
    if expected != output_rows:
        raise ValueError('The executed join output does not agree with its complete input counts')
    return {'schema_version': 1, 'kind': 'relation_effects', 'complete': True,
        'full_input_processed': True, 'population_complete': True,
        'predicate': {'keys': [{'source': left_key, 'target': right_key}], 'how': how,
            'comparison': 'legacy_python_value_equality', 'null_keys': 'never_match'},
        'left': ls, 'right': rs, 'matched_pairs': pairs, 'output_rows': output_rows,
        'scope': 'complete_executed_file_inputs', 'business_correctness_certified': False}

