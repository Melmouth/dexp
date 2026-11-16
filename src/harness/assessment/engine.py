"""Pure contextual checks over an immutable ledger view; never query a source."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import hashlib
import json
import math
import re

from .contracts import ENGINE_VERSION, assertion_hash, validate_claims, validate_policy

_ID = re.compile(r'[a-f0-9]{32}\Z')
_CODE = re.compile(r'[A-Za-z][A-Za-z0-9_.:-]{0,127}\Z')
_KINDS = frozenset({'metadata', 'sql', 'profile', 'relation', 'knowledge', 'artifact', 'document',
                    'usage', 'configuration', 'access', 'performance', 'assessment', 'unknown'})
_AUDITS = frozenset({'evidence.assess', 'legacy.demonstrability_score'})


def _id(value):
    return value if isinstance(value, str) and _ID.fullmatch(value) else ''


def _code(value, fallback='unspecified'):
    return value if isinstance(value, str) and _CODE.fullmatch(value) else fallback


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _decoded(value):
    try:
        value = json.loads(value) if isinstance(value, str) else value
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError, RecursionError):
        return {}


def _check(name, call_id, *, outcome, reason, execution='completed', applicability='applicable', required=True):
    return {'name': name, 'call_id': _id(call_id), 'execution': execution,
            'applicability': applicability, 'outcome': outcome,
            'reason': _code(reason), 'required': required}


def _timestamp(value):
    if not isinstance(value, str) or len(value) > 128:
        return None
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return result.timestamp() if result.utcoffset() is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _freshness(observation, policy, captured_at):
    checks = []
    fields = (('catalog_observed_at', 'catalog_max_age_hours', 'metadata_freshness'),
              ('etl_generated_at', 'etl_max_age_hours', 'etl_metadata_freshness'),
              ('measurement_at', 'measurement_max_age_hours', 'measurement_freshness'))
    for field, threshold, name in fields:
        catalog=observation.get('catalog_freshness') if name=='metadata_freshness' else None
        if observation['kind']=='metadata' and isinstance(catalog,dict):
            state=catalog.get('state');age=catalog.get('age_seconds')
            maximum=policy['freshness'][threshold]
            expired=state=='stale' or state=='verified' and maximum is not None and (
                type(age) in (int,float) and age>maximum*3600)
            checks.append(_check(name,observation['call_id'],
                outcome='violation' if expired else 'pass' if state=='verified' else 'unknown',
                reason='catalog_head_age_exceeded' if expired else catalog.get('reason','catalog_clock_missing'),
                execution='completed' if state in ('verified','stale') else 'not_run',
                applicability='applicable',required=state in ('verified','stale') or maximum is not None))
            continue
        present = field in observation.get('freshness', {})
        if name == 'etl_metadata_freshness':
            applicable = (observation['kind'] == 'metadata'
                          and (present or observation.get('capability', '').startswith('legacy.etl_')))
        else:
            applicable = (observation['kind'] == 'metadata' if name == 'metadata_freshness'
                          else observation['kind'] in {'sql', 'profile', 'relation', 'document', 'usage', 'performance'})
        if not present and not applicable:
            continue
        if not present and policy['freshness'][threshold] is None:
            continue
        maximum = policy['freshness'][threshold]
        observed = _timestamp(observation.get('freshness', {}).get(field))
        if maximum is None:
            checks.append(_check(name, observation['call_id'], outcome='unknown',
                reason='freshness_policy_not_configured', execution='not_run', applicability='unknown', required=False))
        elif observed is None or captured_at is None:
            checks.append(_check(name, observation['call_id'], outcome='unknown', reason='freshness_timestamp_unknown',
                                 required=applicable))
        elif observed > captured_at + policy['future_tolerance_seconds']:
            checks.append(_check(name, observation['call_id'], outcome='unknown', reason='freshness_clock_inconsistent',
                                 required=applicable))
        else:
            expired = max(0, captured_at - observed) / 3600 > maximum
            checks.append(_check(name, observation['call_id'], outcome='violation' if expired else 'pass',
                reason='metadata_age_exceeded' if expired and name != 'measurement_freshness'
                else 'measurement_age_exceeded' if expired else 'within_configured_age', required=applicable))
    return checks


def _observation_checks(observation, verified, trace_integral, policy, captured_at):
    cid = observation['call_id']
    checks = []
    state = observation['execution_status']
    if state == 'running':
        return [_check('operation_completion', cid, outcome='unknown', reason='operation_in_progress', execution='in_progress')]
    scopes = observation.get('scopes', [])
    if state != 'completed':
        checks.append(_check('operation_completion', cid, outcome='unknown', reason='operation_failed',
                             execution='failed', required=not bool(scopes)))
    checks.append(_check('record_integrity', cid,
        outcome='pass' if cid in verified and trace_integral else 'unknown',
        reason='recorded_evidence_verified' if cid in verified and trace_integral else 'recorded_evidence_unverified'))
    if observation.get('cached') or observation.get('replayed'):
        checks.append(_check('measurement_recency', cid, outcome='unknown',
            reason='historical_evidence_reused', execution='not_run', applicability='unknown'))
    kind = observation['kind']
    coverage_scopes = scopes if scopes else [observation]
    for scope in coverage_scopes:
        prefix = scope.get('fact_prefix', '')
        if scope.get('execution_status', state) != 'completed':
            check = _check('query_completion', cid, outcome='unknown', reason='query_execution_failed', execution='failed')
            check['fact_prefix'] = prefix
            checks.append(check)
            continue
        if kind not in {'sql', 'profile', 'relation', 'metadata', 'document', 'usage', 'performance'}:
            continue
        coverage = scope.get('coverage', {})
        truncated, receipt = coverage.get('truncated'), coverage.get('receipt_truncated')
        outcome = 'violation' if truncated is True or receipt is True else 'pass' if truncated is False and receipt is False else 'unknown'
        check = _check('metadata_coverage' if kind == 'metadata' else 'result_coverage', cid, outcome=outcome,
            reason='result_truncated' if outcome == 'violation' else 'result_coverage_recorded' if outcome == 'pass'
            else 'result_coverage_unknown')
        check['fact_prefix'] = prefix
        checks.append(check)
        if kind != 'metadata':
            population = coverage.get('source_population')
            known = type(population) is int and population >= 0
            check = _check('source_population', cid, outcome='pass' if known else 'unknown',
                reason='source_population_recorded' if known else 'source_population_unknown', required=False)
            check['fact_prefix'] = prefix
            checks.append(check)
        if scopes:
            fresh = _freshness({**observation, 'freshness': scope.get('freshness', {})}, policy, captured_at)
            checks.extend({**item, 'fact_prefix': prefix} for item in fresh)
    if kind == 'unknown':
        checks.append(_check('operation_instrumentation', cid, outcome='unknown', reason='operation_not_instrumented'))
    for item in observation.get('checks', []):
        if not isinstance(item, dict) or item.get('status') not in {'pass', 'violation', 'unknown', 'not_applicable'}:
            checks.append(_check('connector_check', cid, outcome='unknown', reason='invalid_connector_check'))
            continue
        status = item['status']
        check = _check(_code(item.get('name'), 'connector_check'), cid, outcome=status,
            reason=_code(item.get('reason'), 'connector_check_recorded'),
            applicability='not_applicable' if status == 'not_applicable' else 'applicable',
            required=not (status == 'unknown' and item.get('reason') == 'quality_threshold_not_configured'
                          and item.get('required') is False))
        if item.get('fact_prefix'):
            check['fact_prefix'] = item['fact_prefix']
        checks.append(check)
    if not scopes:
        checks.extend(_freshness(observation, policy, captured_at))
    return checks


def _scalar(value):
    return (value is None or type(value) in (str, bool, int)
            or type(value) is float and math.isfinite(value))


def _compare(actual, expected, operator):
    numeric = type(actual) in (int, float) and type(expected) in (int, float)
    compatible = numeric or type(actual) is type(expected)
    if not compatible or not _scalar(actual) or not _scalar(expected):
        return None
    if operator == 'eq':
        return actual == expected
    if operator == 'ne':
        return actual != expected
    if not numeric:
        return None
    return {'lt': lambda: actual < expected, 'le': lambda: actual <= expected,
            'gt': lambda: actual > expected, 'ge': lambda: actual >= expected}[operator]()


def _claim(claim, observations, calls, evidence, verified, integral, checks):
    cid, eid = claim['call_id'], claim['evidence_id']
    output = {'id': claim['id'], 'kind': claim['kind'], 'call_id': cid, 'evidence_id': eid,
              'assertion_sha256': assertion_hash(claim),
              'status': 'unsupported', 'reason': 'claim_evidence_unavailable',
              'scope': 'Recorded scalar assertions only; free-text business interpretation is not certified.'}
    observation, call, proof = observations.get(cid), calls.get(cid), evidence.get(eid)
    direct = (proof is not None and call is not None and proof.get('run_id') == call.get('run_id')
              and proof.get('call_id') == cid)
    cached = (observation is not None and observation.get('cached') is True
              and call is not None and eid in _decoded(call.get('result')).get('evidence_ids', []))
    if (observation is None or call is None or proof is None or cid not in verified or not integral
            or not (direct or cached)):
        return output
    scopes = [scope for scope in observation.get('scopes', [])
              if claim['fact'].startswith(scope.get('fact_prefix', ''))]
    selected = max(scopes, key=lambda scope: len(scope.get('fact_prefix', ''))) if scopes else observation
    if selected.get('execution_status') != 'completed':
        output['reason'] = 'claim_operation_not_completed'
        return output
    fact = claim['fact']
    facts, refs = observation.get('facts', {}), observation.get('fact_evidence', {})
    if fact not in facts or refs.get(fact) != eid:
        output['reason'] = 'claim_fact_not_recorded'
        return output
    value = facts[fact]
    if claim['kind'] == 'no_violations':
        key = claim['population_fact']
        population = facts.get(key)
        if (refs.get(key) != eid or type(value) is not int or type(population) is not int
                or not 0 <= value <= population or population <= 0):
            output['reason'] = 'claim_population_unestablished'
            return output
        matches = value == 0
    else:
        matches = _compare(value, claim['expected'], claim['operator'])
        if matches is None:
            output['reason'] = 'claim_value_type_mismatch'
            return output
    if not matches:
        output.update(status='contradicted', reason='recorded_value_contradicts_assertion')
        return output
    relevant = [check for check in checks if check['call_id'] == cid and check['required']
                and (not check.get('fact_prefix') or claim['fact'].startswith(check['fact_prefix']))]
    limited = (observation.get('cached') or observation.get('replayed')
               or any(check['outcome'] != 'pass' and check['applicability'] != 'not_applicable' for check in relevant))
    output.update(status='partially_supported' if limited else 'supported',
                  reason='assertion_has_recorded_limits' if limited else 'recorded_values_satisfy_assertion')
    return output


def evaluate(snapshot, traceability, *, claims=None, policy=None):
    """Evaluate recorded work only, preserving audit failures as separate diagnostics."""
    from .collectors import collect_observations

    policy, claims = validate_policy(policy), validate_claims(claims)
    calls = [call for call in snapshot['calls'] if call.get('capability') not in _AUDITS
             and call.get('execution_role') != 'assessment']
    call_map = {call['id']: call for call in calls}
    collected = collect_observations({**snapshot, 'calls': calls})
    observations = collected['observations']
    normalized = []
    collector_issues = []
    seen = set()
    for observation in observations:
        if not isinstance(observation, dict) or observation.get('call_id') not in call_map:
            collector_issues.append('collector_observation_owner_invalid')
            continue
        if observation['call_id'] in seen:
            collector_issues.append('collector_observation_duplicate')
            continue
        seen.add(observation['call_id'])
        if (not isinstance(observation.get('facts', {}), dict)
                or not isinstance(observation.get('fact_evidence', {}), dict)
                or not isinstance(observation.get('coverage', {}), dict)
                or not isinstance(observation.get('freshness', {}), dict)
                or not isinstance(observation.get('checks', []), list)
                or not isinstance(observation.get('scopes', []), list)):
            collector_issues.append('collector_observation_invalid')
            continue
        scopes = observation.get('scopes', [])
        prefixes = []
        for scope in scopes:
            if (not isinstance(scope, dict) or not isinstance(scope.get('fact_prefix'), str)
                    or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,255}\.', scope['fact_prefix'])
                    or scope.get('execution_status') not in {'completed', 'failed', 'running'}
                    or not isinstance(scope.get('coverage', {}), dict)
                    or not isinstance(scope.get('freshness', {}), dict)):
                collector_issues.append('collector_scope_invalid')
                break
            prefixes.append(scope['fact_prefix'])
        if len(prefixes) != len(set(prefixes)) or len(prefixes) != len(scopes):
            collector_issues.append('collector_scope_ambiguous')
            continue
        item = dict(observation)
        item['kind'] = item.get('kind') if item.get('kind') in _KINDS else 'unknown'
        item['execution_status'] = call_map[item['call_id']]['status']
        result = _decoded(call_map[item['call_id']].get('result'))
        item['cached'], item['replayed'] = result.get('cached') is True, result.get('replayed') is True
        normalized.append(item)
    observation_map = {item['call_id']: item for item in normalized}
    for call in calls:
        if call['id'] not in observation_map:
            item = {'call_id': call['id'], 'capability': call['capability'], 'kind': 'unknown',
                    'execution_status': call['status'], 'facts': {}, 'fact_evidence': {}}
            normalized.append(item)
            observation_map[call['id']] = item
    attempts = {_id(event.get('call_id')) for event in snapshot.get('events', [])
                if _decoded(event.get('payload')).get('capability') not in _AUDITS}
    attempts.discard('')
    observed = set(call_map) | attempts
    verified = set(traceability.get('evaluated_call_ids', [])) & observed
    integral = (traceability.get('integrity_valid') is True and not snapshot.get('truncated')
                and not collector_issues)
    captured = snapshot.get('captured_at')
    captured = captured if type(captured) in (int, float) and math.isfinite(captured) else None
    checks = []
    for item in normalized:
        checks.extend(_observation_checks(item, verified, integral, policy, captured))
    proofs = {item['id']: item for item in snapshot['evidence']}
    results = [_claim(claim, observation_map, call_map, proofs, verified, integral, checks) for claim in claims]
    pending = (any(call['status'] not in {'completed', 'failed'} for call in calls)
               or any(scope.get('execution_status') == 'running' for item in normalized for scope in item.get('scopes', [])))
    status = 'in_progress' if pending else 'unavailable' if not integral else 'ready'
    watermark = snapshot.get('watermark', {'call_sequence': 0, 'event_sequence': 0})
    if (not isinstance(watermark, dict) or set(watermark) != {'call_sequence', 'event_sequence'}
            or any(type(value) is not int or value < 0 for value in watermark.values())):
        raise ValueError('Invalid assessment snapshot watermark')
    diagnostics = []
    for item in snapshot.get('assessment_calls', []):
        if item.get('status') == 'failed':
            diagnostics.append({'call_id': _id(item.get('id')), 'status': 'failed',
                                'code': 'assessment_execution_failed'})
        elif item.get('status') == 'running':
            diagnostics.append({'call_id': _id(item.get('id')), 'status': 'running',
                                'code': 'assessment_in_progress_separate_from_business_work'})
    for event in snapshot.get('assessment_events', []):
        payload = _decoded(event.get('payload'))
        if event.get('topic') == 'call.rejected':
            diagnostics.append({'call_id': _id(event.get('call_id')), 'status': 'rejected',
                                'code': _code(payload.get('code'), 'assessment_rejected')})
        elif event.get('topic') == 'call.replayed':
            diagnostics.append({'call_id': _id(event.get('call_id')), 'status': 'replayed',
                                'code': 'historical_assessment_replayed'})
    detail = policy['max_details']
    counts = Counter(item['status'] for item in results)
    report = {'schema_version': 1, 'engine_version': ENGINE_VERSION, 'policy_version': policy['version'],
        'policy_id': _hash(policy),
        'status': status, 'scope': {'run_id': _id(snapshot['run']['id']), 'watermark': dict(watermark),
            'call_ids': sorted(_id(cid) for cid in call_map if _id(cid)), 'attempt_ids': sorted(attempts)},
        'evaluated_call_ids': sorted(_id(cid) for cid in verified if _id(cid)),
        'operation_summary': {'total': len(calls), 'kinds': dict(sorted(Counter(item['kind'] for item in normalized).items())),
            'completed': sum(call['status'] == 'completed' for call in calls),
            'failed': sum(call['status'] == 'failed' for call in calls), 'pending': sum(call['status'] not in {'completed', 'failed'} for call in calls),
            'rejected_attempts': traceability.get('counts', {}).get('rejected', 0),
            'replayed_attempts': traceability.get('counts', {}).get('replayed', 0)},
        'checks': checks[:detail], 'claims': results,
        'business_summary': {'claim_counts': {key: counts.get(key, 0) for key in
            ('supported', 'partially_supported', 'unsupported', 'contradicted')},
            'claims_requested': bool(claims), 'scope': 'recorded_assertions_only',
            'business_correctness_certified': False, 'source_queries_performed': False,
            'operation_failures_observed': any(call['status'] == 'failed' for call in calls)
                or any(scope.get('execution_status') == 'failed' for item in normalized for scope in item.get('scopes', []))
                or traceability.get('counts', {}).get('rejected', 0) > 0},
        'diagnostics': {'assessments': diagnostics[:detail], 'assessment_details_truncated': len(diagnostics) > detail
                       or snapshot.get('assessment_diagnostics_truncated') is True,
            'checks_total': len(checks), 'check_outcomes': dict(sorted(Counter(item['outcome'] for item in checks).items())),
            'details_truncated': len(checks) > detail, 'snapshot_truncated': bool(snapshot.get('truncated')),
            'collector_limits': sorted({_code(item) for item in collected.get('limits', [])} | set(collector_issues))[:detail]},
        'limits': ['No global correctness score is produced.',
            'Assertions concern recorded scalar facts, not arbitrary SQL semantics or free-text reasoning.',
            'Stored hashes establish ledger integrity, not independent source authenticity.',
            'No source service, ETL, model or additional measurement is started by evaluation.']}
    business_identity = {key: value for key, value in report.items() if key not in {'diagnostics', 'limits'}}
    business_identity['policy'] = policy
    # Bind facts/results and proof bytes, not only their mutable database IDs.
    business_identity['proofs'] = sorted((item['id'], item.get('sha256')) for item in snapshot['evidence'])
    report['scope_id'] = _hash(business_identity)
    report['report_id'] = _hash(report)
    return report
