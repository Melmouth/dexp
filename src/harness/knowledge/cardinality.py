"""Read-only cardinality projection from immutable, version-bound observations.

Expected multiplicity is a declared rule. Observed multiplicity describes one
execution snapshot; neither a model-supplied evidence object nor an earlier
version can certify the current rule.
"""
from __future__ import annotations

import json

from harness.relations.models import CARDINALITIES, definition_revision


def accepted_unknown(row, version):
    """Only the current, already accepted unknown relation needs completion."""
    return (row['kind'] == 'relation' and row['lifecycle'] == 'active'
            and version['id'] == row['latest_version_id'] and version['acceptance'] == 'accepted'
            and json.loads(version['content_json']).get('cardinality', 'unknown') == 'unknown')


def preserves_definition(previous, candidate):
    """Completion may declare missing grains, never replace established ones."""
    expected = {key: value for key, value in previous.items() if key != 'cardinality'}
    actual = {key: value for key, value in candidate.items() if key != 'cardinality'}
    for key in ('source_grain', 'target_grain'):
        if not expected.get(key):
            expected.pop(key, None)
            actual.pop(key, None)
    return expected == actual


def _direction(value):
    fields = ('rows', 'unmatched_rows', 'single_match_rows', 'multi_match_rows',
              'joined_rows', 'max_matches')
    if not isinstance(value, dict) or any(type(value.get(key)) is not int or value[key] < 0 for key in fields):
        return None
    rows, unmatched, single, multiple, joined, maximum = (value[key] for key in fields)
    if (rows != unmatched + single + multiple or joined < single + 2 * multiple
            or joined > rows * maximum or multiple > 0 and maximum < 2
            or multiple == 0 and maximum > 1 or rows == 0 and any(value[key] for key in fields)):
        return None
    return {key: value[key] for key in fields}


def _observed(report, state):
    measurements = report.get('measurements', {})
    if not isinstance(measurements, dict):
        return 'unknown', None, None
    source = _direction(measurements.get('source_matches'))
    target = _direction(measurements.get('target_matches'))
    if (not state.get('read_snapshot') or source is None or target is None
            or not source['rows'] or not target['rows'] or not source['joined_rows']
            or source['joined_rows'] != target['joined_rows']):
        return 'unknown', source, target
    source_many, target_many = source['multi_match_rows'] > 0, target['multi_match_rows'] > 0
    observed = 'N:M' if source_many and target_many else '1:N' if source_many else 'N:1' if target_many else '1:1'
    # Historical assistance omitted the derived field. Reconstruct it only from
    # complete, consistent directional counts; never override a contradiction.
    declared = report.get('observed_cardinality', observed)
    if declared != observed:
        return 'unknown', source, target
    return observed, source, target


def _contradicts(expected, observed):
    return (expected in ('1:1', 'N:1') and observed in ('1:N', 'N:M')
            or expected in ('1:1', '1:N') and observed in ('N:1', 'N:M'))


def observed_cardinality(report, state):
    """Shared validation of directional measurements; never infer a business rule."""
    return _observed(report, state)


def cardinality_contradicts(expected, observed):
    """A measurement may refute, but cannot establish a universal expected rule."""
    return _contradicts(expected, observed)


def _assistance(db, row, version):
    from .assistance import _hash
    provenance = json.loads(version['provenance_json'])
    identifier = provenance.get('_harness_assistance') if isinstance(provenance, dict) else None
    if not isinstance(identifier, str) or not identifier or len(identifier) > 128:
        return None
    saved = db.execute('''SELECT * FROM knowledge_assistance
        WHERE id=? AND tenant_id=? AND workspace_id=? AND actor_id=?''',
        (identifier, row['tenant_id'], row['workspace_id'], row['requester_id'])).fetchone()
    if saved is None:
        return None
    definition, report, state, sources = (json.loads(saved[key]) for key in
        ('definition_json', 'validation_json', 'source_state_json', 'sources_json'))
    if (definition != json.loads(version['content_json'])
            or definition_revision(definition) != version['revision']
            or _hash([definition, report, state, sources, saved['session_id']]) != saved['payload_hash']
            or not set(sources) <= set(json.loads(version['sources_json']))):
        return None
    # Expiry fences creating proposals from offers. It does not erase a receipt
    # already attached to an immutable version, nor promise current freshness.
    return {'id': 'assistance:' + identifier, 'report': report, 'state': state,
            'created_at': saved['created_at']}


def _latest(db, row, version):
    saved = db.execute('''SELECT id,report_json,source_state_json,created_at
        FROM knowledge_validations WHERE object_id=? AND version_id=?
        ORDER BY created_at DESC,id DESC LIMIT 1''', (row['id'], version['id'])).fetchone()
    candidates = []
    if saved:
        candidates.append({'id': 'validation:' + saved['id'], 'report': json.loads(saved['report_json']),
            'state': json.loads(saved['source_state_json']), 'created_at': saved['created_at']})
    assistance = _assistance(db, row, version)
    if assistance:
        candidates.append(assistance)
    candidates = [candidate for candidate in candidates
        if isinstance(candidate['report'], dict) and isinstance(candidate['state'], dict)
        and candidate['report'].get('relation_revision') == version['revision']
        and candidate['report'].get('status') in ('valid', 'invalid', 'incomplete')]
    return max(candidates, key=lambda value: (value['created_at'], value['id'])) if candidates else None


def project(service, db, row, version, ctx, *, purpose='consult'):
    """Expose a bounded business scope, never connection or snapshot details."""
    definition = json.loads(version['content_json'])
    result = {'expected': definition.get('cardinality', 'unknown'), 'status': 'unmeasured',
              'observation': None, 'can_complete': False}
    measured_version, seen = version, set()
    while measured_version is not None and measured_version['id'] not in seen:
        seen.add(measured_version['id'])
        if service._can(row, measured_version, service._policy(db, row), ctx, purpose):
            saved = _latest(db, row, measured_version)
            if saved:
                break
        parent = measured_version['parent_version_id']
        measured_version = service._version(db, parent) if parent else None
    else:
        return result
    measured_definition = json.loads(measured_version['content_json'])
    report, state = saved['report'], saved['state']
    observed, source, target = _observed(report, state)
    current = measured_version['id'] == version['id']
    if not current:
        status = 'previous_version'
    elif _contradicts(result['expected'], observed):
        status = 'contradictory'
    elif observed == 'unknown' or report['status'] == 'incomplete':
        status = 'inconclusive'
    else:
        status = 'observed'
    population = ('all_visible_rows_in_execution_snapshot'
        if report.get('scope') == 'all_visible_rows_in_execution_snapshot' or state.get('scope') == 'visible_rows'
        else 'unspecified')
    result.update(status=status, observation={
        'reference': saved['id'], 'cardinality': observed if observed in CARDINALITIES else 'unknown',
        'version_id': measured_version['id'], 'relation_revision': measured_version['revision'],
        'measured_at': saved['created_at'], 'validation_status': report['status'],
        'current_version': current, 'freshness': 'not_assumed',
        'scope': {'population': population, 'source': measured_definition['source'],
            'target': measured_definition['target'], 'source_rows': source['rows'] if source else None,
            'target_rows': target['rows'] if target else None,
            'source_grain': measured_definition.get('source_grain', []),
            'target_grain': measured_definition.get('target_grain', []),
            'keys': measured_definition['keys'],
            'predicate': {key: measured_definition[key] for key in ('conditions', 'temporal')
                          if measured_definition.get(key)} or None}})
    return result
