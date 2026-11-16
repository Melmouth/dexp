"""File relationship groups and receipt-bound lineage, without executing work."""
from __future__ import annotations

import hashlib
import json

from harness.results.file_relations import relationship_observation, relationship_unavailability


def _key_before_write(data, key):
    """Only complete, recorded transformations can carry an original input key."""
    meta = data.get('meta') or {}
    operations = meta.get('executed_operations')
    if not isinstance(operations, list) or not operations:
        return None
    try:
        digest = hashlib.sha256(json.dumps(operations, ensure_ascii=False, sort_keys=True,
            separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    except (ValueError, TypeError):
        return None
    if digest != meta.get('executed_plan_sha256'):
        return None
    for operation in reversed(operations):
        name = operation.get('op') if isinstance(operation, dict) else None
        if name == 'rename_column':
            if key == operation.get('to'):key = operation.get('from')
        elif name == 'aggregate_rows':
            if key not in operation.get('group_by', []):return None
        elif name == 'select_columns':
            if key not in operation.get('columns', []):return None
        elif name not in {'cast_columns', 'sort_rows', 'reorder_columns', 'freeze_panes',
                          'set_column_width', 'apply_style', 'set_number_format'}:
            # Literals, filters, deduplication, appended rows and arbitrary sheet
            # composition cannot establish a complete original input population.
            return None
    return key if isinstance(key, str) and key else None


def relationship_targets(scope, record, records=()):
    """Bind both measured sides to current requested inputs, including safe exports.

    Per-side row counts remain counts of the actual joined tables. A provenance
    chain does not turn those counts into counts of the original ungrouped file.
    """
    result = record.get('result') or {}
    if result.get('ok') is not True or result.get('error'):
        return set()
    observed = relationship_observation(result.get('data'))
    if observed is None:
        return set()
    return _bound_targets(scope, record, records, observed)


def _bound_targets(scope, record, records, observed):
    targets = [target for target in scope['targets'] if target.get('role') != 'destination']
    publications = {}
    for previous in records:
        if previous is record or record.get('call_id') and previous.get('call_id') == record['call_id']:
            break
        value = previous.get('result') or {}
        data = value.get('data') or {}
        publication = data.get('publication') if isinstance(data, dict) else None
        if (value.get('ok') is True and not value.get('error') and value.get('cached') is not True
                and value.get('replayed') is not True and isinstance(publication, dict)
                and data.get('format') == 'file_result' and data.get('command') == 'write'):
            publications[(publication.get('path'), publication.get('sha256'))] = data

    def ancestors(source, key, visited):
        identity = source.get('path'), source.get('sha256')
        matched = {target['key'] for target in targets if target['path'] == identity[0]
            and (not target.get('sha256') or target['sha256'] == identity[1])}
        if matched:return matched
        if identity in visited or len(visited) >= 16:return set()
        parent = publications.get(identity)
        if parent is None:return set()
        key = _key_before_write(parent, key)
        sources = parent.get('source_files')
        if key is None or not isinstance(sources, list) or len(sources) != 1:return set()
        return ancestors(sources[0], key, visited | {identity})

    left = ancestors(observed['left']['source'], observed['left']['key'], set())
    right = ancestors(observed['right']['source'], observed['right']['key'], set())
    return left | right if left and right else set()


def relationship_limitations(scope, record, records=()):
    """Bind an observed unavailable-key limit; diagnostics never become evidence."""
    result = record.get('result') or {}
    if (result.get('ok') is not True or result.get('error') or result.get('cached') is True
            or result.get('replayed') is True):
        return []
    checked = relationship_unavailability(result.get('data'))
    if checked is None:return []
    inputs = {target['key'] for target in scope['targets'] if target.get('role') != 'destination'}
    if len(inputs) not in {1, 2} or _bound_targets(scope, record, records, checked) != inputs:return []
    return ['join_key_value_unavailable']
