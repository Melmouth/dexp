"""Provider-neutral finalization decisions; provider adapters only carry context."""
from __future__ import annotations

import inspect
import hashlib
import json
import re
import time
from copy import deepcopy

from .native_policy import ProviderAdmissionError


def confirm_final_channel(binding, message_id):
    """Record transport-confirmed final intent outside all provider payloads.

    API and Claude text remains ambiguous until their completed message excludes
    tool calls. Codex can provide an explicit final-answer phase before deltas.
    """
    if isinstance(binding, dict) and isinstance(message_id, str) and message_id:
        binding['candidate_final_channel'] = message_id


def _analytical_receipt(result, semantic, now=None, *, authority_recheck=None):
    """Remove mutable write offers, retaining candidate definitions and evidence.

    Only server envelopes are interpreted. SQL cells, expressions, definitions
    and unknown plugin payloads remain opaque and participate in the seal.
    """
    from .knowledge_delivery import _ENVELOPES
    if now is None:now=time.time()
    transient = {'assistance', 'status', 'eligible', 'next_actions',
        'assistance_unavailable_reason', 'assistance_bound_to_validation',
        'proposal_recommended_when_used_in_answer', 'historical_observation_preserved'}

    def capitalization(value):
        if not isinstance(value, dict):return value
        stable = {key: nested for key, nested in value.items() if key not in transient}
        if 'relation' in stable:stable['relation'] = capitalization(stable['relation'])
        return stable

    def envelopes(value):
        if not isinstance(value, dict):return value
        stable = dict(value)
        stable.pop('next_actions', None)
        freshness=stable.get('catalog_freshness')
        if isinstance(freshness,dict):
            authoritative = (freshness.get('state') == 'verified'
                and freshness.get('source_scope_complete') is True)
            def clock_metadata(proof):
                if isinstance(proof,list):return [clock_metadata(item) for item in proof]
                if not isinstance(proof,dict):return proof
                stable_proof={key:clock_metadata(item) for key,item in proof.items()
                    if key not in {'evaluated_at','successful_check_age_seconds','age_seconds'}}
                if 'authoritative_checked_at' in proof or 'source_observed_at' in proof:
                    from harness.data.catalog_freshness import clock_freshness
                    stable_proof['_clock_state'] = clock_freshness(proof, now)[0] if authoritative else 'unknown'
                    if (stable_proof['_clock_state'] != 'fresh' and authority_recheck is not None
                            and authoritative
                            and authority_recheck(proof, now, parent_proof=freshness)):
                        stable_proof['_clock_state'] = 'fresh'
                return stable_proof
            stable['catalog_freshness']=clock_metadata(freshness)
        if 'capitalization' in stable:stable['capitalization'] = capitalization(stable['capitalization'])
        for key in _ENVELOPES:
            nested = stable.get(key)
            if isinstance(nested, dict):stable[key] = envelopes(nested)
            elif isinstance(nested, list):stable[key] = [envelopes(item) for item in nested]
        return stable

    stable = deepcopy(result)
    stable.pop('delivery', None)
    if isinstance(stable.get('methodology'), dict):stable['methodology'] = envelopes(stable['methodology'])
    if semantic.output_contract in {'harness.relation@1', 'harness.quality@1'}:
        stable['data'] = envelopes(stable.get('data'))
    return stable


def business_evidence_fingerprint(records, declarations, permissions, *, clock=None, authority_recheck=None):
    """Seal analytical receipts and consumed knowledge under current authority.

    Capitalization and transport calls do not replace analytical observations.
    Their consumed knowledge dependencies still invalidate an earlier draft.
    Unknown capability semantics remain in the seal conservatively.
    """
    from harness.compat.semantics import resolve
    from harness.transports.tool_names import INTERNAL_CONTROLS
    from .knowledge_authority import ProductKnowledge
    evidence, dependencies = [], set()
    now=(clock or time.time)()
    for record in records:
        result = record.get('result') or {}
        dependencies.update(json.dumps(value, sort_keys=True, ensure_ascii=False)
            for value in ProductKnowledge._dependencies(result))
        name = record.get('name', '')
        public_name = name.removeprefix('legacy.').replace('.', '_')
        semantic = resolve(name, declarations.get(public_name, declarations.get(name)))
        if (name in INTERNAL_CONTROLS or semantic.role in {'knowledge_read', 'proposal'}
                or semantic.role == 'assessment' and 'observation' not in semantic.supports):
            continue
        eligible_recheck = (authority_recheck if result.get('ok') is True and not result.get('error')
            and not record.get('reuse_context') and result.get('cached') is not True
            and result.get('replayed') is not True else None)
        evidence.append({**record, 'result': _analytical_receipt(result, semantic, now,
            authority_recheck=eligible_recheck)})
    if not evidence:
        return None
    raw = json.dumps({'receipts': evidence, 'dependencies': sorted(dependencies),
        'permissions': sorted(permissions)}, sort_keys=True, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


class BusinessAnswerDraft:
    """One composition after the necessary work, never a capitalization loop.

    Older checkpoints are read as interrupted control work, not restored prose.
    A changing evidence set during composition produces a limited result rather
    than starting another full answer. The publisher still checks current IAM.
    """

    def __init__(self, saved=None):
        self.needs_composition = False
        self.composing = False
        self.publication_started = False
        self.fingerprint = None
        if saved is None:
            return
        if not isinstance(saved, dict):
            raise ProviderAdmissionError('methodology_draft_invalid')
        checkpoint_keys = {'schema_version', 'needs_composition', 'composing', 'fingerprint'}
        if saved.get('schema_version') == 3:
            checkpoint_keys.add('publication_started')
        if saved.get('schema_version') in (2, 3) and set(saved) == checkpoint_keys:
            if (type(saved['needs_composition']) is not bool or type(saved['composing']) is not bool
                    or type(saved.get('publication_started', False)) is not bool
                    or saved['composing'] and (not saved['needs_composition'] or not self._seal(saved['fingerprint']))
                    or not saved['composing'] and saved['fingerprint'] is not None):
                raise ProviderAdmissionError('methodology_draft_invalid')
            self.needs_composition = saved['needs_composition']
            self.composing = saved['composing']
            self.publication_started = saved.get('publication_started', False)
            self.fingerprint = saved['fingerprint']
            return
        # Released checkpoint shapes remain readable, but an interrupted old
        # draft is never made current merely by loading it.
        archived = (set(saved) == {'text', 'fingerprint'} and isinstance(saved['text'], str)
            and self._seal(saved['fingerprint']))
        pending = saved.get('standalone')
        old_control = (set(saved) == {'text', 'fingerprint', 'standalone'}
            and saved['text'] is None and saved['fingerprint'] is None and isinstance(pending, dict)
            and set(pending) == {'requested', 'fingerprint', 'attempts'}
            and type(pending['requested']) is bool and type(pending['attempts']) is int
            and 0 <= pending['attempts'] <= 2
            and (pending['requested'] and pending['attempts'] >= 1 and self._seal(pending['fingerprint'])
                 or not pending['requested'] and pending['fingerprint'] is None))
        if not archived and not old_control:
            raise ProviderAdmissionError('methodology_draft_invalid')
        self.needs_composition = True

    @staticmethod
    def _seal(value):
        return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None

    def checkpoint(self):
        if not self.needs_composition and not self.composing and not self.publication_started:
            return None
        return {'schema_version': 3, 'needs_composition': self.needs_composition,
            'composing': self.composing, 'fingerprint': self.fingerprint,
            'publication_started': self.publication_started}

    def admit_publication(self, binding):
        """Only the server emission boundary can admit a visible composition.

        Readiness can subsequently be revoked by a final review. That cannot
        erase the fact that this task already streamed its business answer.
        """
        if binding.get('answer_composition_started') is True:
            self.publication_started = True

    @staticmethod
    def _partial(verdict, reason):
        pending = [*verdict.get('pending', ()), {'kind': 'answer_finalization',
            'message': 'Les éléments nécessaires à la réponse ont changé ou restent incomplets.'}]
        return {**verdict, 'decision': 'partial', 'blocking_business': True,
            'pending': pending, 'pending_count': len(pending),
            'answer_finalization': {'status': 'unavailable', 'reason': reason}}

    def observe(self, text, verdict):
        if not isinstance(verdict, dict) or verdict.get('decision') not in {'continue', 'complete', 'partial'}:
            raise ProviderAdmissionError('methodology_review_invalid')
        fingerprint = verdict.get('business_evidence_fingerprint')
        if verdict['decision'] == 'continue':
            if self.composing or self.publication_started:
                self.needs_composition = self.composing = False
                self.fingerprint = None
                return self._partial(verdict, 'evidence_changed_during_composition')
            self.needs_composition = True
            return {**verdict, 'instruction': verdict.get('instruction', '') +
                '\nEffectue les seules opérations nécessaires indiquées. Donne un bref avancement factuel ; '
                'ne rédige ni réponse complète, ni tableau ou diagramme intermédiaire. '
                'La synthèse sera composée une seule fois après ces contrôles.'}
        if self.composing and fingerprint != self.fingerprint:
            self.needs_composition = self.composing = False
            self.fingerprint = None
            return self._partial(verdict, 'evidence_changed_during_composition')
        if verdict['decision'] == 'partial':
            self.needs_composition = self.composing = False
            self.fingerprint = None
            return verdict
        if self.needs_composition and not self.composing and not self.publication_started:
            if not self._seal(fingerprint):
                self.needs_composition = False
                return self._partial(verdict, 'current_evidence_seal_unavailable')
            self.composing = True
            self.fingerprint = fingerprint
            return {**verdict, 'decision': 'continue', 'pending_count': 0,
                'instruction': 'Les contrôles nécessaires sont terminés. Rédige maintenant une seule réponse '
                    'complète et autonome à la demande initiale : conclusions étayées, livrables demandés '
                    'et seules limites affectant cette réponse. Ne relance pas de contrôle ou de capitalisation.',
                'answer_finalization': {'status': 'required', 'review_decision': verdict['decision']}}
        self.needs_composition = self.composing = False
        self.fingerprint = None
        if not isinstance(text, str) or not text.strip():
            return self._partial(verdict, 'empty_final_answer')
        return verdict

    def answer(self, text, verdict):
        # Capitalization changes its own state in the KM, not business prose.
        return text


async def review_candidate(binding, text):
    callback=binding.get('review_final')
    if not callable(callback):
        return {'decision':'complete','instruction':'','pending':[],'pending_count':0}
    verdict=callback(text)
    if inspect.isawaitable(verdict):
        verdict=await verdict
    if (not isinstance(verdict,dict) or verdict.get('decision') not in {'continue','complete','partial'}
            or not isinstance(verdict.get('instruction',''),str)):
        raise ProviderAdmissionError('methodology_review_invalid')
    return verdict


def partial_answer(text, verdict):
    pending=[item for item in verdict.get('pending',[]) if isinstance(item,dict)]
    missing=[item.get('message') for item in pending
             if isinstance(item,dict) and isinstance(item.get('message'),str)]
    if not missing:
        return 'Cette analyse ne peut pas encore être confirmée. Les vérifications nécessaires sont indisponibles ; les résultats obtenus restent conservés.'
    capitalizing=(verdict.get('blocking_business') is False or all(item.get('kind') in
        {'annotation_review','annotation_proposal','relation_proposal'} for item in pending))
    notice=('\n\n**Connaissances à compléter**\n\n' if capitalizing else
        '\n\n**Vérifications restant ouvertes**\n\n')+'\n'.join('- '+message for message in missing[:8])
    if capitalizing:
        return text if text.endswith(notice) else text+notice
    # Do not publish an unverified assertion and hope a trailing reservation
    # cancels it. Technical evidence remains in the actual tool observations.
    return ('Je ne peux pas encore confirmer les conclusions de cette analyse. '
        'Les observations déjà obtenues sont conservées, mais les contrôles suivants restent nécessaires.'+notice)
