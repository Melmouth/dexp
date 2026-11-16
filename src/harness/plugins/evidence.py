"""Assess journal traceability; this never grades the truth of a business claim."""
from __future__ import annotations

import hashlib
import json
import re

from harness.core import Capability, Registry
from harness.core.store import encode

_ID = re.compile(r'[a-f0-9]{32}\Z')
_CODE = re.compile(r'[A-Za-z][A-Za-z0-9_.-]{0,127}\Z')
MAX_DETAILS = 200


def _identifier(value):
    return value if isinstance(value, str) and _ID.fullmatch(value) else ''


def _code(value, fallback):
    return value if isinstance(value, str) and _CODE.fullmatch(value) else fallback


def _json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate journal JSON key')
            result[key] = value
        return result
    try:
        value = json.loads(raw, object_pairs_hook=unique)
        encode(value)  # Reject non-finite values accepted by Python's JSON decoder.
        return value
    except (TypeError, ValueError, RecursionError):
        return None


def assess_snapshot(snapshot):
    """Evaluate one immutable Store view, returning identifiers and counts only."""
    calls = snapshot['calls']
    call_map = {item['id']: item for item in [*calls, *snapshot['related_calls']]}
    evidence = {item['id']: item for item in snapshot['evidence']}
    results = {key: _json(item['result']) for key, item in call_map.items()}
    issues, failures, replay_details = [], [], []
    issue_count, failure_count = 0, 0
    bad_evidence = set()

    def issue(code, call_id='', evidence_id=''):
        nonlocal issue_count
        issue_count += 1
        if len(issues) < MAX_DETAILS:
            issues.append({'code': code, 'call_id': _identifier(call_id),
                           'evidence_id': _identifier(evidence_id)})

    def failure(call_id, capability, code, status):
        nonlocal failure_count
        failure_count += 1
        if len(failures) < MAX_DETAILS:
            failures.append({'call_id': _identifier(call_id),
                             'capability': _code(capability, 'unknown'),
                             'code': _code(code, 'unrecognized_error'), 'status': status})

    for identifier, item in evidence.items():
        raw = item['data']
        decoded = _json(raw)
        if (not isinstance(raw, str) or hashlib.sha256(raw.encode()).hexdigest() != item['sha256']
                or decoded is None and raw.strip() != 'null'):
            issue('evidence_integrity_invalid', item['call_id'], identifier)
            bad_evidence.add(identifier)
        owner = call_map.get(item['call_id'])
        if owner is None or owner['run_id'] != item['run_id']:
            issue('evidence_owner_invalid', item['call_id'], identifier)
            bad_evidence.add(identifier)
        elif owner['status'] in ('completed', 'failed'):
            result = results.get(owner['id'])
            refs = result.get('evidence_ids') if isinstance(result, dict) else None
            if not isinstance(refs, list) or identifier not in refs:
                issue('evidence_unreferenced', item['call_id'], identifier)
                bad_evidence.add(identifier)

    evaluated = set()
    verified_calls = {}
    checking = set()

    def verify_call(call):
        if call['id'] in verified_calls:
            return verified_calls[call['id']]
        if call['id'] in checking:
            issue('evidence_reference_cycle', call['id'])
            return False
        if len(checking) >= 64:
            issue('evidence_reference_depth_exceeded', call['id'])
            return False
        result = results.get(call['id'])
        if call['status'] not in ('completed', 'failed'):
            return False
        if call['finished_at'] is None:
            issue('call_terminal_state_invalid', call['id'])
            return False
        evaluated.add(call['id'])
        if (not isinstance(result, dict) or type(result.get('ok')) is not bool
                or result.get('call_id') != call['id'] or result.get('run_id') != call['run_id']
                or result.get('ok') != (call['status'] == 'completed')
                or type(result.get('cached')) is not bool or type(result.get('replayed')) is not bool):
            issue('call_result_invalid', call['id'])
            verified_calls[call['id']] = False
            return False
        error = result.get('error')
        if (result['ok'] and error is not None) or (not result['ok'] and not isinstance(error, dict)):
            issue('call_error_invalid', call['id'])
            verified_calls[call['id']] = False
            return False
        refs = result.get('evidence_ids')
        if (not isinstance(refs, list) or not refs or not all(_identifier(ref) for ref in refs)
                or len(set(refs)) != len(refs)):
            issue('call_evidence_links_invalid', call['id'])
            verified_calls[call['id']] = False
            return False
        good, terminal = True, False
        checking.add(call['id'])
        for identifier in refs:
            item = evidence.get(identifier)
            if item is None or identifier in bad_evidence:
                if item is None:
                    issue('evidence_missing', call['id'], identifier)
                good = False
                continue
            if item['call_id'] != call['id'] or item['run_id'] != call['run_id']:
                original = call_map.get(item['call_id'])
                previous = results.get(item['call_id'])
                if (not result['cached'] or original is None or not isinstance(previous, dict)
                        or original['capability'] != call['capability']
                        or original['arguments'] != call['arguments']
                        or previous.get('ok') is not True
                        or encode(previous.get('data')) != encode(result.get('data'))
                        or encode(previous.get('error')) != encode(error)
                        or not verify_call(original)):
                    issue('evidence_cross_call_invalid', call['id'], identifier)
                    good = False
                continue
            data = _json(item['data'])
            if item['source'] == call['capability'] and isinstance(data, dict) and all(
                    key in data for key in ('capability', 'ok', 'data', 'error', 'cached', 'duration_seconds')):
                expected = {'capability': call['capability'], 'ok': result['ok'],
                            'data': result.get('data'), 'error': error, 'cached': result['cached']}
                if encode({key: data[key] for key in expected}) == encode(expected):
                    terminal = True
        if not terminal:
            issue('runtime_result_evidence_missing_or_mismatched', call['id'])
        verified_calls[call['id']] = good and terminal
        checking.discard(call['id'])
        return verified_calls[call['id']]

    completed = failed = pending = cached = uncertain = traceable = 0
    for call in calls:
        result = results.get(call['id'])
        if call['status'] in ('completed', 'failed'):
            traceable += verify_call(call)
            completed += call['status'] == 'completed'
            failed += call['status'] == 'failed'
            if call['status'] == 'failed':
                error = result.get('error') if isinstance(result, dict) else None
                failure(call['id'], call['capability'], error.get('code') if isinstance(error, dict)
                        else 'unrecognized_error', 'failed')
        else:
            pending += 1
            failure(call['id'], call['capability'], 'execution_incomplete', 'pending')
            if call['status'] != 'running':
                issue('call_status_invalid', call['id'])
        cached += isinstance(result, dict) and result.get('cached') is True
        uncertain += call.get('mutation_outcome') == 'uncertain'

    rejected = replayed = 0
    for event in snapshot['events']:
        payload = _json(event['payload'])
        if isinstance(payload, dict) and payload.get('capability') == 'evidence.assess':
            continue
        if not isinstance(payload, dict) or not _code(payload.get('capability'), ''):
            issue('journal_event_invalid', event['call_id'])
            continue
        evaluated.add(event['call_id'])
        if event['topic'] == 'call.rejected':
            rejected += 1
            if (not _identifier(event['call_id']) or not _code(payload.get('code'), '')
                    or event['call_id'] in call_map):
                issue('journal_rejection_invalid', event['call_id'])
            failure(event['call_id'], payload['capability'], payload.get('code'), 'rejected')
        elif event['topic'] == 'call.replayed':
            replayed += 1
            original = call_map.get(payload.get('original_call_id'))
            valid = bool(original and original['capability'] == payload['capability']
                         and original['status'] == 'completed' and event['call_id'] not in call_map
                         and verify_call(original))
            if not valid:
                issue('replay_original_unverifiable', event['call_id'])
                failure(event['call_id'], payload['capability'], 'replay_original_unverifiable', 'replayed')
            if len(replay_details) < MAX_DETAILS:
                replay_details.append({'call_id': _identifier(event['call_id']),
                                       'original_call_id': _identifier(payload.get('original_call_id')),
                                       'original_evidence_verified': valid, 'new_execution': False})

    integrity = not issue_count and not snapshot['truncated']
    score = round(100 * traceable / len(calls), 2) if calls and not snapshot['truncated'] else None
    if snapshot['truncated'] or pending or uncertain:
        status = 'incomplete'
    elif issue_count or traceable < len(calls):
        status = 'incomplete' if traceable else 'untraceable'
    elif not calls and not rejected and not replayed:
        status = 'empty'
    elif failure_count:
        status = 'traceable_with_failures'
    else:
        status = 'traceable'
    return {'traceability_score': score, 'status': status, 'integrity_valid': integrity,
            'counts': {'calls': len(calls), 'completed': completed, 'failed': failed, 'pending': pending,
                       'traceable_calls': traceable, 'cached': cached, 'replayed': replayed,
                       'rejected': rejected, 'uncertain_mutations': uncertain,
                       'evidence': len(evidence), 'valid_evidence': len(evidence) - len(bad_evidence),
                       'integrity_issues': issue_count, 'failures': failure_count},
            'evaluated_call_ids': sorted(_identifier(item) for item in evaluated if _identifier(item)),
            'failures': failures, 'integrity_issues': issues, 'replays': replay_details,
            'truncated': snapshot['truncated'], 'details_truncated': failure_count > len(failures)
            or issue_count > len(issues) or replayed > len(replay_details),
            'limits': [
                'Traceability measures recorded call results linked to valid evidence, not semantic truth or business quality.',
                'The score denominator is observed non-assessment execution records; rejected attempts and replay requests are reported separately.',
                'Cached and replayed evidence is historical and is not a new source measurement.',
                'SHA256 checks stored data integrity, not independent source authenticity; a trusted operator can rewrite the local journal.',
                'Counts describe the bounded snapshot; truncated coverage has no global score.',
            ]}


def register(registry: Registry, *, policy=None) -> None:
    from harness.assessment.contracts import CLAIMS_SCHEMA, validate_policy
    policy = validate_policy(policy)
    def assess(arguments, context):
        run_id = arguments['run_id']
        snapshot = context.store.evidence_snapshot(run_id)
        traceability = assess_snapshot(snapshot)
        from harness.assessment import evaluate
        # Its own reservation is not an outstanding diagnostic. Other audits
        # remain visible without entering the business denominator.
        snapshot['assessment_calls'] = [call for call in snapshot.get('assessment_calls', [])
                                        if call['id'] != context.call_id]
        assurance = evaluate(snapshot, traceability, claims=arguments.get('claims'), policy=policy)
        return {'run_id': run_id, 'audit_run_id': context.run_id, 'audit_call_id': context.call_id,
                'run_status': snapshot['run']['status'], 'assessment': traceability, 'assurance': assurance}

    from harness.core.semantics import standard_semantics
    registry.register(Capability('evidence.assess',
        'Assess contextual evidence and journal integrity for this request; never certify free-form business reasoning', assess,
        input_schema={'type': 'object', 'properties': {'run_id': {'type': 'string', 'minLength': 1,
                                                                'maxLength': 128}, 'claims': CLAIMS_SCHEMA},
                      'required': ['run_id'], 'additionalProperties': False},
        permission='read', read_only=True, execution_role='assessment', semantics=standard_semantics('evidence.assess')))
