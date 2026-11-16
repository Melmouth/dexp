"""Requested choices and observed native echoes have separate provenance."""
from __future__ import annotations

from .native_policy import ProviderAdmissionError


async def observe_selection(binding,profile,emit,*,source,model=None,effort=None,previous=None):
    requested=dict((binding.get('selection') or {}).get('requested') or {})
    requested.update(model_id=profile.model,model_options=dict(getattr(profile,'model_options',{})))
    provider=getattr(profile,'provider',binding.get('provider'))
    key='reasoning_effort' if provider=='codex' else 'effort'
    previous=previous or {}
    observed_options=dict(previous.get('model_options',{}))
    if isinstance(effort,str) and effort:
        observed_options[key]=effort
    effective={'model_options':observed_options,'confirmed_fields':list(previous.get('confirmed_fields',[])),
               'status':'submitted_not_confirmed'}
    if previous.get('model_id'):
        effective['model_id']=previous['model_id']
    field_sources=dict(previous.get('field_sources',{}))
    mismatch=False
    if isinstance(model,str) and model:
        effective['model_id']=model
        if 'model_id' not in effective['confirmed_fields']:
            effective['confirmed_fields'].append('model_id')
        field_sources['model_id']=source
        mismatch=model!=profile.model
    if isinstance(effort,str) and effort:
        if 'model_options.'+key not in effective['confirmed_fields']:
            effective['confirmed_fields'].append('model_options.'+key)
        field_sources['model_options.'+key]=source
        if key in requested['model_options'] and effort!=requested['model_options'][key]:
            mismatch=True
    if mismatch:
        effective['status']='rejected'
    elif effective.get('model_id')==profile.model and all(observed_options.get(k)==v for k,v in requested['model_options'].items()):
        effective['status']='confirmed'
    if field_sources:
        effective['field_sources']=field_sources
    await emit('model.selection',{'requested':requested,'effective':effective,
                                 'driver_kind':provider,'source':source})
    if mismatch:
        raise ProviderAdmissionError('model_selection_mismatch',
            'Le moteur n’a pas appliqué le modèle ou l’effort demandé. Le travail est arrêté sans changement automatique.')
    return effective
