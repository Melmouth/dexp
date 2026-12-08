"""One durable continuation for a proved unexecuted, rebased context refusal."""
from __future__ import annotations

import json
import re
from copy import deepcopy


def claim_recovery(store, binding, candidate):
    """A crash consumes the allowance; recovery never replays an executed effect."""
    from harness.context.results import MINIMUM_DELIVERY_TOKENS
    if (not isinstance(candidate, dict)
            or candidate.get('handler_executed') is not False or candidate.get('call_allocated') is not False
            or not isinstance(candidate.get('refusal_id'), str)
            or not re.fullmatch('[a-f0-9]{32}', candidate['refusal_id'])
            or not isinstance(candidate.get('tool_name'), str)
            or not re.fullmatch('[A-Za-z0-9_-]{1,128}', candidate['tool_name'])
            or not isinstance(candidate.get('arguments'), dict)
            or type(candidate.get('observation_revision')) is not int or candidate['observation_revision'] < 0
            or type(candidate.get('current_observation_revision')) is not int
            or candidate['current_observation_revision'] <= candidate['observation_revision']
            or type(candidate.get('result_limit')) is not int
            or candidate['result_limit'] < MINIMUM_DELIVERY_TOKENS):
        return False
    from .task_leases import check_lease_in_tx
    with store.db() as db:
        if store.is_postgres:
            db.lock_resources([('conversation', binding['session_id'])])
        check_lease_in_tx(db, store)
        if db.execute('''SELECT 1 FROM events WHERE task_id=? AND session_id=?
                AND type='internal.context.recovery' LIMIT 1''',
                (binding['task_id'], binding['session_id'])).fetchone():
            return False
        store._event(db, binding['session_id'], 'internal.context.recovery',
            {'schema_version': 1, 'refusal_id': candidate['refusal_id'], 'status': 'consumed',
             'handler_executed': False, 'call_allocated': False}, binding['task_id'],
            audience=binding['user_id'])
    return True


def continuation(verdict, candidate):
    arguments = deepcopy(candidate['arguments'])
    runtime = {key: candidate[key] for key in ('run_id', 'idempotency_key') if candidate.get(key)}
    if runtime:
        arguments['runtime_context'] = {**arguments.get('runtime_context', {}), **runtime}
    action = {'name': candidate['tool_name'], 'arguments': arguments}
    item = {'kind': 'context_recovery', 'key': candidate['refusal_id'], 'blocked': False,
        'blocking_business': True, 'actions': [action], 'available_tools': [action['name']],
        'reasons': ['unexecuted_context_refusal_rebased'],
        'message': 'La capacité de contexte a été recalée sur une observation du moteur.'}
    return {**verdict, 'decision': 'continue', 'blocking_business': True,
        'pending_count': len(verdict.get('pending', ())) + 1,
        'pending': [item, *verdict.get('pending', ())],
        'instruction': 'Le serveur confirme que cet appel a été refusé AVANT toute exécution et que '
            'le budget de contexte a été corrigé. Une seule reprise est admise. Exécuter exactement '
            'cet appel, puis poursuivre les contrôles ciblés et produire une seule réponse finale. '
            'Si cet appel échoue encore, expliquer la limite sans recommencer. Appel : '
            + json.dumps(action, ensure_ascii=False, separators=(',', ':'))}
