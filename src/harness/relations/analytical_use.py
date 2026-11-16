"""Versioned analytical use of a measured relation, separate from its structure.

Multiplicity is a useful negative control for an additive source measure. It
does not make an observed many-to-many relationship globally invalid and never
changes the caller's right to propose a relationship through the normal KM.
"""
from __future__ import annotations


def _multiplicity_observed(report,side,flag):
    if not isinstance(report, dict) or report.get('error'):
        return False
    state = report.get('source_state')
    measurements = report.get('measurements')
    if (not isinstance(state, dict) or not state.get('read_snapshot')
            or not isinstance(measurements, dict)):
        return False
    source = measurements.get(side+'_matches')
    safety = report.get('aggregation_safety')
    return (isinstance(source, dict) and isinstance(safety, dict)
        and safety.get(flag) is True
        and all(type(source.get(key)) is int for key in ('rows', 'multi_match_rows', 'max_matches'))
        and 0 < source['multi_match_rows'] <= source['rows'] and source['max_matches'] > 1)


def source_multiplicity_observed(report):
    return _multiplicity_observed(report,'source','source_rows_multiplied')


def analytical_disposition(report, intent):
    """Derive from the current server intent and the original measured receipt.

Do not trust a disposition saved under an earlier turn's request. No SQL is
executed here, no period/amount is inferred, and a missing grain cannot erase
an already observed physical fan-out.
"""
    intent = intent if isinstance(intent, dict) else {}
    additive = ('amount' in intent.get('requested_claims', ())
        and intent.get('amount_operation', 'sum') == 'sum'
        and intent.get('measurement_family', 'data') == 'data'
        and intent.get('empirical_required') is True)
    source_many=source_multiplicity_observed(report)
    target_many=_multiplicity_observed(report,'target','target_rows_repeated')
    # Without an independently bound metric affiliation, one direction alone
    # may be a legitimate dimension-to-fact SUM on the opposite endpoint.
    negative = additive and source_many and target_many
    orientation_unknown=additive and source_many != target_many
    report = report if isinstance(report, dict) else {}
    grain_missing = any(isinstance(item,dict) and item.get('code')=='grain_not_declared'
                        for item in report.get('incomplete_checks') or ())
    return {
        'schema_version': 1,
        'contract': 'harness.relation-analytical-use@1',
        'kind': 'aggregate_counterevidence' if negative else
            'aggregation_orientation_unresolved' if orientation_unknown else 'relation_observation',
        'basis': 'measured_bidirectional_row_multiplicity' if negative else 'relation_controls',
        'claim_scope': 'unqualified_amount_sum' if additive else 'current_request',
        'measurement_scope': report.get('scope') if isinstance(report, dict) else None,
        'relation_proposal_eligible': False if negative else None,
        'relation_proposal_required': False if negative else None,
        'grain_repair_required': not negative and grain_missing,
        'amount_or_requested_period_verified': False,
        'business_correctness_certified': False,
        'interpretation': (
            'Observed row multiplication in both directions is counterevidence for an unqualified SUM. '
            'Retain the measurement and a useful warning; do not repair its grain or propose '
            'this relation merely to complete this analysis. The physical control does not '
            'establish an amount or the requested period.' if negative else
            'One-sided multiplicity does not identify which endpoint supplies the amount. '
            'Keep the complete relationship controls and governed capitalization path.' if orientation_unknown else
            'Structural completeness, analytical suitability and human acceptance remain distinct.'),
    }


def is_counterevidence(disposition):
    return isinstance(disposition, dict) and disposition.get('kind') == 'aggregate_counterevidence'
