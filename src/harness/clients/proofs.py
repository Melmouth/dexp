"""Request a server-ledger assessment after substantive data analysis.

Only execution identifiers and receipt status are retained locally. The score is
computed by the runtime's evidence.assess capability, never by this client hook.
"""
from __future__ import annotations

import math
import re

ASSESSMENT_CAPABILITY = 'evidence.assess'
LEGACY_ASSESSMENT_CAPABILITY = 'legacy.demonstrability_score'
MAX_OBSERVED_RUNS = 100
COMPLETE_RESPONSE_REMINDER = (
    'Après les vérifications demandées, réémets une réponse finale complète et autonome à la demande métier : '
    'résultats, conclusions, sources et objets vérifiés, ainsi que les limites qui changent leur interprétation. '
    'Présente les preuves par la table, les colonnes, le document ou la mesure consultés. '
    'Conserve les limites et échecs déjà identifiés. Les identifiants techniques d’exécution et de preuve '
    'restent dans les outils et le registre interne ; ne les affiche pas dans la réponse métier. '
    'L’utilisateur doit retrouver sa réponse métier dans ce dernier message.'
)
_ID = re.compile(r'[a-f0-9]{32}\Z')
_ASSESSMENT_STATUSES = frozenset({'traceable', 'traceable_with_failures', 'incomplete',
                                  'untraceable', 'empty'})
_ASSURANCE_STATUSES = frozenset({'ready', 'in_progress', 'unavailable'})
_HASH = re.compile(r'[a-f0-9]{64}\Z')


def _identifier(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _state(state):
    return state.setdefault('proofs', {'runs': {}, 'reminder_requested': False,
                                      'overflow': False, 'assessment_available': None})


def begin_turn(state, *, fresh_run=False):
    """Freeze each historical cursor for a new user request, not an audit retry."""
    if fresh_run:
        # Modern clients isolate a user request in new runtime runs. A previous
        # parent's local cursor cannot delimit late work from another agent.
        state.pop('proofs', None)
        state.pop('legacy_windows', None)
        return
    history = state.get('legacy_windows', {})
    if history:
        history['start'] = dict(history['latest'])
    proofs = state.get('proofs')
    if not isinstance(proofs, dict):
        return
    proofs['reminder_requested'] = False
    for run_id, record in proofs['runs'].items():
        record['legacy_window_start'] = history.get('start', {}).get(run_id, record.get('legacy_cursor', ''))


def _remember_legacy_call(state, result):
    """Keep observed metadata/mutation cursors without requiring a measurement score."""
    if not isinstance(result, dict) or not _identifier(result.get('run_id')) or not _identifier(result.get('call_id')):
        return
    if result.get('cached') is True or result.get('replayed') is True:
        return
    evidence = result.get('evidence_ids')
    if not isinstance(evidence, list) or not evidence or not all(_identifier(item) for item in evidence):
        return  # Rejected attempts have no historical execution receipt.
    history = state.setdefault('legacy_windows', {'latest': {}, 'start': {}, 'overflow': False})
    run_id = result['run_id']
    if run_id not in history['latest'] and len(history['latest']) >= MAX_OBSERVED_RUNS:
        history['overflow'] = True
        return
    history['latest'][run_id] = result['call_id']


def substantive(capability, arguments, result):
    """Identify an actual SQL/profile result or an explicitly requested attempt."""
    from harness.compat.semantics import resolve
    semantic=resolve(capability,(result.get('methodology') or {}).get('capability_semantics') if isinstance(result,dict) else None)
    if isinstance(result, dict) and result.get('ok') is True:
        from harness.core.observations import claim_availability
        availability = claim_availability(result.get('data'))
        if availability is not None and availability['claims'].get('observation') is not True:
            return False
    if capability != 'data.investigate':
        if 'observation' not in semantic.supports or semantic.role not in {'measurement','artifact'}:return False
        if semantic.observation_adapter in {'structured','document'}:
            return (isinstance(result,dict) and (result.get('methodology') or {}).get('phase')=='observation')
        return semantic.family in {'data','document'}
    arguments = arguments if isinstance(arguments, dict) else {}
    if arguments.get('measure') == 'never':
        return False
    if isinstance(result, dict) and result.get('ok') is True:
        data = result.get('data')
        profile = data.get('profile') if isinstance(data, dict) else None
        return isinstance(profile, dict) and profile.get('status') == 'measured'
    return arguments.get('measure') == 'required'


def _assurance_receipt(data, target, assessment, arguments):
    """Check the contextual envelope without turning its availability into truth.

    Older servers remain usable: their traceability-only receipt is explicitly
    marked not_provided, never upgraded into contextual assurance by this hook.
    """
    if 'assurance' not in data:
        return {'status': 'not_provided', 'evaluated_call_ids': set(assessment['evaluated_call_ids']),
                'observed_call_ids': set(assessment['evaluated_call_ids'])}
    value = data['assurance']
    if (not isinstance(value, dict) or type(value.get('schema_version')) is not int
            or value['schema_version'] != 1 or value.get('status') not in _ASSURANCE_STATUSES
            or not isinstance(value.get('policy_version'), str) or not 1 <= len(value['policy_version']) <= 128
            or not isinstance(value.get('report_id'), str) or not _HASH.fullmatch(value['report_id'])):
        return None
    scope = value.get('scope')
    if not isinstance(scope, dict) or scope.get('run_id') != target:
        return None
    watermark = scope.get('watermark')
    if (not isinstance(watermark, dict) or set(watermark) != {'call_sequence', 'event_sequence'}
            or any(type(item) is not int or item < 0 for item in watermark.values())):
        return None
    observed, evaluated = scope.get('call_ids'), value.get('evaluated_call_ids')
    attempts = scope.get('attempt_ids', [])
    for ids in (observed, evaluated, attempts):
        if (not isinstance(ids, list) or not all(_identifier(item) for item in ids)
                or len(set(ids)) != len(ids)):
            return None
    if (not set(evaluated) <= set(assessment['evaluated_call_ids'])
            or not set(evaluated) <= set(observed) | set(attempts)
            or any(not isinstance(value.get(key), dict) for key in ('business_summary', 'diagnostics', 'operation_summary'))
            or any(not isinstance(value.get(key), list) or not all(isinstance(item, dict) for item in value[key])
                   for key in ('checks', 'claims'))):
        return None
    # Match the exact submitted assertions without retaining their business
    # values or labels in the hook journal. The server and client share the
    # closed canonical contract; a report cannot silently omit a claim.
    from harness.assessment.contracts import assertion_hash, validate_claims
    try:
        submitted = validate_claims(arguments.get('claims'))
    except (TypeError, ValueError):
        return None
    expected = {claim['id']: claim for claim in submitted}
    received = value['claims']
    if (len(received) != len(expected) or any(not isinstance(item.get('id'), str) for item in received)
            or {item['id'] for item in received} != set(expected)):
        return None
    for item in received:
        claim = expected[item['id']]
        if (item.get('assertion_sha256') != assertion_hash(claim)
                or any(item.get(key) != claim[key] for key in ('kind', 'call_id', 'evidence_id'))
                or item.get('status') not in {'supported', 'partially_supported', 'unsupported', 'contradicted'}):
            return None
    if value['status'] == 'ready' and (not assessment['integrity_valid']
                                     or assessment['counts'].get('pending') != 0):
        return None
    return {'status': value['status'], 'policy_version': value['policy_version'],
            'report_id': value['report_id'], 'watermark': dict(watermark),
            'evaluated_call_ids': set(evaluated), 'observed_call_ids': set(observed) | set(attempts)}


def _assessment_receipt(arguments, result):
    if not isinstance(arguments, dict) or not isinstance(result, dict) or result.get('ok') is not True:
        return None
    if result.get('cached') is True or result.get('replayed') is True:
        return None
    target = arguments.get('run_id')
    if not _identifier(target) or not _identifier(result.get('run_id')) or not _identifier(result.get('call_id')):
        return None
    evidence = result.get('evidence_ids')
    if not isinstance(evidence, list) or not evidence or not all(_identifier(item) for item in evidence):
        return None
    data = result.get('data')
    if not isinstance(data, dict) or data.get('run_id') != target:
        return None
    if data.get('audit_run_id') != result['run_id'] or data.get('audit_call_id') != result['call_id']:
        return None
    assessment = data.get('assessment')
    if (not isinstance(assessment, dict) or 'traceability_score' not in assessment
            or assessment.get('status') not in _ASSESSMENT_STATUSES):
        return None
    score = assessment.get('traceability_score')
    if score is not None and (type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 100):
        return None
    if type(assessment.get('integrity_valid')) is not bool:
        return None
    counts = assessment.get('counts')
    if not isinstance(counts, dict) or not {'calls', 'evidence', 'valid_evidence'} <= counts.keys() \
            or any(type(value) is not int or value < 0 for value in counts.values()):
        return None
    if (not isinstance(assessment.get('failures'), list)
            or not all(isinstance(item, dict) for item in assessment['failures'])
            or not isinstance(assessment.get('limits'), list)
            or not all(isinstance(item, str) for item in assessment['limits'])):
        return None
    evaluated = assessment.get('evaluated_call_ids')
    if (not isinstance(evaluated, list) or not all(_identifier(item) for item in evaluated)
            or len(set(evaluated)) != len(evaluated)):
        return None
    assurance = _assurance_receipt(data, target, assessment, arguments)
    if assurance is None:
        return None
    return target, result['call_id'], assessment['status'], assessment['integrity_valid'], set(evaluated), assurance


def _observe_execution(state, capability, arguments, result):
    """Observe a decoded named or compatibility response; return a journal status.

    A successful audit with failures or invalid integrity is still an audit,
    never a successful business conclusion. Later analysis invalidates it again.
    """
    if capability == LEGACY_ASSESSMENT_CAPABILITY:
        proofs = _state(state)
        arguments = arguments if isinstance(arguments, dict) else {}
        data = result.get('data') if isinstance(result, dict) else None
        from harness.core.observations import result_observation_view
        typed = result_observation_view(data)
        legacy_report = (isinstance(data, dict) and data.get('format') == 'legacy_text'
            and isinstance(data.get('text'), str))
        typed_report = (typed is not None and typed['format'] == 'tool_result'
            and typed['family'] == 'assessment' and typed['status'] == 'completed'
            and isinstance(typed['payload'].get('report'), dict))
        target = arguments.get('session_id') or (result.get('run_id') if isinstance(result, dict) else None)
        if (not _identifier(target) or not isinstance(result, dict) or result.get('ok') is not True
                or not _identifier(result.get('run_id')) or not _identifier(result.get('call_id'))
                or result.get('cached') is True or result.get('replayed') is True
                or not isinstance(result.get('evidence_ids'), list) or not result['evidence_ids']
                or not all(_identifier(item) for item in result['evidence_ids'])
                or not isinstance(data, dict) or not (legacy_report or typed_report)
                or data.get('tool') != 'demonstrability_score'):
            return 'legacy_assessment_unverified'
        window = data.get('assessment_window')
        if (not isinstance(window, dict) or window.get('session_id') != target
                or window.get('since_call_id_resolved') is not True
                or type(window.get('calls_in_window')) is not int or window['calls_in_window'] < 0
                or not (window.get('since_call_id') == '' or _identifier(window.get('since_call_id')))
                or not (window.get('last_call_id') == '' or _identifier(window.get('last_call_id')))
                or window['since_call_id'] != arguments.get('since_call_id', '')):
            return 'legacy_assessment_unverified'
        if target in proofs['runs']:
            record = proofs['runs'][target]
            if record.get('legacy_window_unknown'):
                return 'legacy_assessment_unverified'
            if window['since_call_id'] != record.get('legacy_window_start', ''):
                return 'legacy_assessment_wrong_window'
            if record.get('legacy_pending') and (window['calls_in_window'] == 0
                    or window['last_call_id'] != record.get('last_legacy_call_id')):
                return 'legacy_assessment_outdated'
            record.update(legacy_pending=False, legacy_assessment_call_id=result['call_id'],
                          legacy_cursor=window['last_call_id'])
        # This observes execution and its exact window, not business correctness
        # or agreement with the historical report's numerical score.
        return 'legacy_assessment_observed'
    if capability == ASSESSMENT_CAPABILITY:
        proofs = _state(state)
        receipt = _assessment_receipt(arguments, result)
        if receipt is None:
            return 'assessment_unverified'
        run_id, call_id, status, integrity, evaluated, assurance = receipt
        if run_id in proofs['runs']:
            record = proofs['runs'][run_id]
            expected = set(record.get('pending_call_ids') or [record['last_call_id']])
            if not expected <= assurance['observed_call_ids']:
                return 'assessment_outdated'
            if assurance['status'] == 'in_progress':
                record['assurance_status'] = assurance['status']
                return 'assessment_in_progress'
            if not expected <= evaluated or not expected <= assurance['evaluated_call_ids']:
                return 'assessment_outdated'
            record.update(pending=False, pending_call_ids=[], assessment_call_id=call_id,
                          assessment_status=status, integrity_valid=integrity,
                          assurance_status=assurance['status'],
                          assurance_receipt={key: value for key, value in assurance.items()
                                             if key not in ('evaluated_call_ids', 'observed_call_ids')})
        return 'assessment_observed'
    if isinstance(capability, str) and capability.startswith('legacy.'):
        _remember_legacy_call(state, result)
    if not substantive(capability, arguments, result):
        if isinstance(capability, str) and capability.startswith('legacy.') and isinstance(result, dict):
            record = state.get('proofs', {}).get('runs', {}).get(result.get('run_id'))
            if (record is not None and _identifier(result.get('call_id'))
                    and result.get('cached') is not True and result.get('replayed') is not True):
                record['last_legacy_call_id'] = result['call_id']
        return None
    proofs = _state(state)
    run_id = result.get('run_id') if isinstance(result, dict) else None
    call_id = result.get('call_id') if isinstance(result, dict) else None
    if not _identifier(run_id) or not _identifier(call_id):
        return 'analysis_unverified'
    if run_id not in proofs['runs'] and len(proofs['runs']) >= MAX_OBSERVED_RUNS:
        proofs['overflow'] = True
        return 'assessment_scope_truncated'
    record = proofs['runs'].setdefault(run_id, {})
    # Keep every unfinished receipt in the scope, including concurrent results
    # and rejected attempts. A last-call-only cursor could credit an audit that
    # silently omitted an earlier operation in the same request.
    pending_calls = record.setdefault('pending_call_ids', [record['last_call_id']]
                                      if record.get('pending') and record.get('last_call_id') else [])
    if call_id not in pending_calls:
        pending_calls.append(call_id)
    record.update(pending=True, last_call_id=call_id, last_capability=capability, assessment_call_id=None,
                  assessment_attempt_status=None, assurance_status=None, assurance_receipt=None)
    if capability.startswith('legacy.'):
        history = state.get('legacy_windows', {})
        record.setdefault('legacy_window_start', history.get('start', {}).get(run_id, ''))
        record['legacy_window_unknown'] = bool(history.get('overflow') and run_id not in history.get('start', {}))
        record.update(legacy_pending=True, legacy_assessment_call_id=None, last_legacy_call_id=call_id,
                      legacy_assessment_attempt_status=None)
    return 'assessment_due'


def observe_execution(state, capability, arguments, result):
    """Observe receipts without treating a failed audit attempt as an assessment."""
    status = _observe_execution(state, capability, arguments, result)
    if capability in (ASSESSMENT_CAPABILITY, LEGACY_ASSESSMENT_CAPABILITY):
        arguments = arguments if isinstance(arguments, dict) else {}
        legacy = capability == LEGACY_ASSESSMENT_CAPABILITY
        target = arguments.get('session_id' if legacy else 'run_id')
        if legacy and not target and isinstance(result, dict):
            target = result.get('run_id')
        if _identifier(target):
            record = state.get('proofs', {}).get('runs', {}).get(target)
            if record is not None:
                record['legacy_assessment_attempt_status' if legacy else 'assessment_attempt_status'] = status
    return status


def assessment_status(state):
    """Return a pure snapshot of outstanding receipts, never a fabricated score."""
    proofs = state.get('proofs', {})
    runs = proofs.get('runs', {})
    pending = sorted(run_id for run_id, item in runs.items() if item.get('pending'))
    legacy_pending = sorted(run_id for run_id, item in runs.items() if item.get('legacy_pending'))
    capabilities = state.get('capabilities', {})
    return {
        'pending': pending,
        # Retain old journal cursors and dirty diagnostic state. They no longer
        # impose a second routine assessment or create a Stop finding.
        'legacy_pending': [],
        'legacy_diagnostic_pending': legacy_pending,
        'failed_attempts': [run_id for run_id in pending if runs[run_id].get('assessment_attempt_status')],
        'legacy_failed_attempts': [],
        'legacy_diagnostic_failed_attempts': [run_id for run_id in legacy_pending
                                              if runs[run_id].get('legacy_assessment_attempt_status')],
        'assessment_available': ASSESSMENT_CAPABILITY in capabilities,
        'legacy_assessment_available': LEGACY_ASSESSMENT_CAPABILITY in capabilities,
        'overflow': bool(proofs.get('overflow')),
    }


def before_final(state):
    """Guide one contextual assessment without creating work or visible feedback."""
    snapshot = assessment_status(state)
    if not snapshot['pending'] and not snapshot['overflow']:
        return None
    parts = ['[VÉRIFICATIONS AVANT LA RÉPONSE FINALE — CONTEXTE INTERNE]\n'
             'Après les dernières mesures et le retour des sous-agents, avant de rédiger la réponse finale, '
             'tiens compte de l’état des évaluations ci-dessous. Ce rappel ne prouve aucune évaluation. '
             'Un profil ou un compte seul ne démontre pas un montant, une multiplicité ou une exclusion '
             'effective ; termine seulement les contrôles discriminants utiles à l’énoncé, en réutilisant '
             'les observations encore applicables. Aucun contrôle supplémentaire pour obtenir un grade.']
    native_due = sorted(set(snapshot['pending']) - set(snapshot['failed_attempts']))
    if native_due and snapshot['assessment_available']:
        parts.append('Appelle evidence_assess une seule fois pour chacun de ces run_id : ' + ', '.join(native_due)
                     + '. Attends le retour de toutes les opérations que ce rapport doit couvrir ; '
                     'ne lance pas cet audit en parallèle avec elles. L’argument run_id cible le run évalué ; '
                     'runtime_context.run_id désigne séparément le run exécutant l’audit. '
                     'Lis assurance pour les contrôles applicables et l’étayage des conclusions, '
                     'assessment pour l’intégrité du journal. Un rapport ready ne valide pas toutes ses conclusions. '
                     'Un reçu ancien sans assurance reste une évaluation de traçabilité seule. '
                     'Le diagnostic historique n’est pas un second appel obligatoire.')
    if snapshot['pending'] and not snapshot['assessment_available']:
        parts.append('Une capacité d’évaluation nécessaire n’est pas annoncée : signale cette limite '
                     'sans inventer de score ni utiliser un autre accès aux sources.')
    records = state.get('proofs', {}).get('runs', {})
    waiting = [run_id for run_id in snapshot['failed_attempts']
               if records[run_id].get('assessment_attempt_status') == 'assessment_in_progress']
    failed = set(snapshot['failed_attempts']) - set(waiting)
    if waiting:
        parts.append('Une opération attendue est encore en cours dans le périmètre évalué. '
                     'Attends son retour avant de conclure ; sa nouvelle observation appellera une nouvelle '
                     'évaluation. Ne relance pas l’audit en boucle et ne rejoue aucune mesure.')
    if failed:
        parts.append('Une évaluation tentée a échoué ou son reçu ne valide pas les dernières analyses. '
                     'Ne la relance pas automatiquement : explique la limite pour les conclusions concernées.')
    if snapshot['overflow']:
        parts.append('Le suivi local est tronqué : ne présente pas la liste des analyses comme exhaustive.')
    parts.append('Si une évaluation échoue, signale-le sans réessai automatique et sans rejouer les analyses. '
                 'Présente les résultats, les sources lisibles, les échecs et les limites utiles en vocabulaire métier. '
                 'Ne récite pas les grades internes ni les dimensions sans objet. Distingue l’âge des métadonnées '
                 'de la date des mesures et de la période métier. Aucun score ne mesure la justesse du raisonnement. '
                 'Garde tous les identifiants techniques et ce rappel dans le contexte interne.')
    return '\n\n'.join(parts)


def stop_assessment(state, payload):
    """Return a single continuation reason per session, or ``None``.

    Caller combines this with its other Stop reasons and honors the shared
    continuation limit. The caller preserves proofs on resume/compaction.
    """
    proofs = state.get('proofs')
    if not isinstance(proofs, dict) or proofs['reminder_requested'] or payload.get('stop_hook_active') is True:
        return None
    pending = sorted(run_id for run_id, item in proofs['runs'].items() if item['pending'])
    if not pending and not proofs['overflow']:
        return None
    capabilities = state.get('capabilities', {})
    proofs['assessment_available'] = ASSESSMENT_CAPABILITY in capabilities
    proofs['legacy_assessment_available'] = LEGACY_ASSESSMENT_CAPABILITY in capabilities
    # As in the reference hook, unavailable evidence infrastructure does not
    # trap a session at Stop. Availability remains explicit in the local receipt.
    native_due = (pending or proofs['overflow']) and proofs['assessment_available']
    if not native_due:
        return None
    proofs['reminder_requested'] = True
    reason = before_final(state) or 'L’évaluation demandée reste indisponible ; indique sa portée réelle.'
    return reason + '\n\n' + COMPLETE_RESPONSE_REMINDER
