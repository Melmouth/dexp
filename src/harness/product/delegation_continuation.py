"""Resume delegated work without requesting an answer before necessary checks.

Child reports remain untrusted data. Only the authenticated server review can
select composition; this helper never grants authority or infers evidence from
an agent's prose.
"""
from __future__ import annotations

import inspect

from .native_policy import ProviderAdmissionError


async def after_delegation(binding, draft):
    prepare = binding.get('prepare_answer')
    verdict = prepare() if callable(prepare) else None
    if inspect.isawaitable(verdict):
        verdict = await verdict
    if verdict is not None and (not isinstance(verdict, dict)
            or verdict.get('decision') not in {'complete', 'continue', 'partial'}
            or not isinstance(verdict.get('instruction', ''), str)):
        raise ProviderAdmissionError('methodology_review_invalid')
    decision = verdict.get('decision') if verdict else 'continue'
    draft.needs_composition = decision == 'continue'
    draft.composing = False
    draft.fingerprint = None
    binding['answer_publication_ready'] = decision == 'complete'
    if decision == 'complete':
        instruction = (
            'Les délégations et les contrôles nécessaires disponibles sont terminés. '
            'Compose une seule réponse complète à la demande initiale avec leurs résultats '
            'et les seules limites pertinentes. Ne relance pas de contrôle ou de capitalisation.')
    elif decision == 'partial':
        instruction = (
            'Les délégations sont terminées mais certains contrôles nécessaires sont indisponibles. '
            'Compose une seule réponse avec les résultats établis et ces limites précises. '
            'Ne rejoue pas les mesures et ne transforme pas une absence de preuve en succès.')
    else:
        instruction = (
            'Les délégations sont terminées. Intègre leurs observations puis résous uniquement '
            'les contrôles nécessaires encore ouverts. Donne de courts avancements factuels ; '
            'ne rédige ni synthèse complète ni diagramme intermédiaire. '
            'La réponse sera composée une seule fois après ces contrôles.')
    if verdict and decision != 'complete' and verdict.get('instruction'):
        instruction += '\n' + verdict['instruction']
    return {'decision': decision, 'instruction': instruction,
        'pending_count': verdict.get('pending_count', 0) if verdict else None}
