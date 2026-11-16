"""Structured next steps from measured relations; never a knowledge writer."""
from __future__ import annotations

from copy import deepcopy


def validation_assistance(definition, report, *, schemas=None):
    """Keep execution, physical validity, usage coverage and human decisions distinct."""
    structure = report['structural_validity']
    actions = []
    for check in report['incomplete_checks']:
        if check['code'] == 'grain_not_declared':
            side = check['side']
            observed = (schemas or {}).get(definition[side], {})
            primary = [column['name'] for column in observed.get('columns', []) if column.get('primary_key')]
            actions.append({'action': 'declare_grain', 'side': side, 'resource': definition[side],
                'observed_primary_key': primary, 'requires': 'Confirm the intended physical/business grain; do not drop another side or condition.'})
        else:
            actions.append({'action': 'resolve_incomplete_check', 'check': deepcopy(check)})
    for violation in structure['violations']:
        actions.append({'action': 'review_structural_violation', 'violation': deepcopy(violation)})
    partial = report['coverage']['status'] == 'partial'
    if partial:
        actions.append({'action': 'choose_join_usage', 'unmatched_source_rows': report['coverage']['unmatched_source_rows'],
            'supported': 'A left join retains unmatched source rows; an inner join excludes them.',
            'requires': 'Establish whether exclusions are intended before using an inner join or claiming population coverage.'})
    candidate = None
    eligible = structure['status'] == 'valid'
    if eligible:
        evidence = {key: deepcopy(report[key]) for key in (
            'relation_revision', 'schema_fingerprint', 'source_state', 'measurements', 'coverage',
            'structural_validity', 'aggregation_safety', 'violations', 'incomplete_checks', 'limits', 'status')}
        evidence.update(business_approval=False, measurement_scope=report['scope'])
        candidate = {'kind': 'relation', 'definition': deepcopy(definition),
            'scope': {side: definition[side] for side in ('source', 'target')}, 'evidence': evidence}
    return {'methodology': {'schema_version': 1, 'execution': 'completed', 'measurement_status': report['status'],
                'structural_status': structure['status'], 'coverage_status': report['coverage']['status'],
                'business_acceptance': False, 'definition_complete': not report['incomplete_checks'],
                'next_actions': actions},
            'capitalization': {'schema_version': 1, 'status': 'candidate' if eligible else 'ineligible',
                'catalogue_checked': False, 'candidate': candidate,
                'next_actions': ([{'name': 'km_add', 'arguments': {'definition': deepcopy(definition)}, 'automatic': False,
                    'supported_usage': 'left_join_with_partial_source_coverage' if partial else 'measured_relation',
                    'requires': ['current_permission', 'server_deduplication', 'human_acceptance']}] if eligible else [])}}
