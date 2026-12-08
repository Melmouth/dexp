"""Current-authority projection at the model boundary, never a journal rewrite."""
from __future__ import annotations

from dataclasses import replace

from harness.core import StoreError
from harness.knowledge import KnowledgeError, PROPOSAL_NAMES, READ_NAMES
from .store import ProductError


def _context(authority, binding, name, arguments):
    ctx = authority.context(binding['user_id'], binding['workspace_id'], binding['session_id'],
        binding.get('task_id', ''), 'model')
    discovery = name in READ_NAMES and arguments.get('for_proposal') is True
    if name in PROPOSAL_NAMES or discovery:
        authority.service(ctx.workspace_id)._require(ctx, 'knowledge.propose', caller='model')
    if name in PROPOSAL_NAMES and binding.get('role', 'main') != 'main':
        raise KnowledgeError('knowledge_delegation_denied', 'Cette proposition est réservée au traitement principal.', 403)
    return ctx, discovery


def _canonical_item(authority, ctx, value, *, purpose):
    if not isinstance(value, dict) or not all(isinstance(value.get(key), str) and value[key]
                                             for key in ('id', 'version_id')):
        raise StoreError('knowledge_delivery_invalid', 'La référence de connaissance ne peut pas être vérifiée.')
    return authority.service(ctx.workspace_id).get(value['id'], version_id=value['version_id'],
        purpose=purpose, context=ctx)


def _metadata(item):
    # Scope is an explicit port too: arbitrary inherited scope keys are not public metadata.
    from harness.knowledge.scopes import scope_discovery_metadata
    scope = scope_discovery_metadata(item.get('scope'))
    return {**{key: item[key] for key in ('id', 'version_id', 'kind', 'status', 'category')},
        'scope': scope, 'usage': 'duplicate_prevention_only', 'business_acceptance': False,
        'exploitable': False, 'human_review_required': item['status'] == 'proposed'}


def _read(authority, ctx, data, *, minimal, purpose):
    """Reauthorize each exact immutable version; an old DTO is not current permission."""
    if isinstance(data, dict) and 'items' in data:
        if not isinstance(data['items'], list):
            raise StoreError('knowledge_delivery_invalid', 'La liste de connaissances ne peut pas être vérifiée.')
        items = [_canonical_item(authority, ctx, item, purpose=purpose) for item in data['items']]
        if not minimal:
            return data
        return {'items': [_metadata(item) for item in items], 'total': len(items), 'total_scope': 'delivered_items',
            'next_cursor': data.get('next_cursor') if isinstance(data.get('next_cursor'), str) else None,
            'purpose': 'duplicate_prevention_only', 'exploitable': False, 'business_acceptance': False}
    if isinstance(data, dict) and 'results' in data:
        if (not isinstance(data['results'], list) or any(not isinstance(item, dict) or 'result' not in item
                                                       for item in data['results'])):
            raise StoreError('knowledge_delivery_invalid', 'La recherche de connaissances ne peut pas être vérifiée.')
        rows = [_read(authority, ctx, item.get('result'), minimal=minimal, purpose=purpose)
                for item in data['results']]
        return {'results': [{'result': item} for item in rows], 'purpose': 'duplicate_prevention_only',
                'business_acceptance': False} if minimal else data
    if isinstance(data, dict) and 'version_id' in data:
        item = _canonical_item(authority, ctx, data, purpose=purpose)
        return _metadata(item) if minimal else data
    if minimal:
        raise StoreError('knowledge_delivery_invalid', 'Le résultat de recherche ne peut pas être vérifié.')
    return data


def _proposal(authority, ctx, data):
    if not isinstance(data, dict):
        raise StoreError('knowledge_delivery_invalid', 'La proposition ne peut pas être vérifiée.')
    if data.get('outcome') == 'comparison_required':
        candidates = [_metadata(_canonical_item(authority, ctx, item, purpose='consult'))
                      for item in data.get('candidates', [])]
        return {'outcome': 'comparison_required', 'status': 'comparison_required', 'created': False,
            'kind': data.get('kind') if data.get('kind') in ('annotation', 'relation') else 'annotation',
            'candidates': candidates,
            'compared_versions': [{'id': item['id'], 'version_id': item['version_id']} for item in candidates],
            'requires_arguments': ['novelty_reason', 'compared_versions'],
            'human_decisions_unchanged': True, 'similarity_is_equivalence': False}
    result = _metadata(_canonical_item(authority, ctx, data, purpose='consult'))
    if data.get('outcome') == 'already_exists':
        result.update(outcome='already_exists', created=False,
            deduplication={'schema_version': 1, 'exact_match': True, 'new_object': False,
                'new_version': False, 'new_notification': False, 'human_decision_unchanged': True})
    if data.get('replayed') is True:
        result['replayed'] = True
    return result


def _project(authority, ctx, name, data, discovery, *, presentation=False):
    if name in {'legacy.km_add','data.relate'} and isinstance(data,dict) and data.get('kind')=='capitalization_decision':
        current=authority.service(ctx.workspace_id).check_retention(data.get('decision_id'),context=ctx)
        if data.get('replayed') is True:current=dict(current,replayed=True)
        if ctx.shared or presentation:
            current={**current,'definition':{},'retained_definition':{},'differences':[],
                'reason':'Choix de capitalisation enregistré ; définitions privées masquées.'}
        return current
    if name in PROPOSAL_NAMES and (ctx.shared or presentation):
        return _proposal(authority, ctx, data)
    if name in READ_NAMES:
        return _read(authority, ctx, data, minimal=(ctx.shared or presentation) and discovery,
                     purpose='exploit' if ctx.shared or not discovery else 'consult')
    return data


def _recheck(authority, binding, name, arguments, ctx):
    if _context(authority, binding, name, arguments)[0] != ctx:
        raise KnowledgeError('knowledge_authority_changed',
            'Les droits de cette conversation ont changé ; actualisez-la avant une nouvelle demande.', 409)


# Only server-owned envelopes are traversed. SQL cells, definitions, prose,
# parameters and evidence are business payloads, never metadata to interpret.
_ENVELOPES = frozenset({'data','result','results','items','entries','validations','relations','knowledge','methodology'})


def _envelopes(value):
    if isinstance(value,dict):
        yield value
        for key in _ENVELOPES:
            nested=value.get(key)
            if isinstance(nested,dict):yield from _envelopes(nested)
            elif isinstance(nested,list):
                for item in nested:
                    if isinstance(item,dict):yield from _envelopes(item)


def _refresh_cardinalities(authority, ctx, value, *, purpose):
    """A cached DTO cannot retain an observation of a now-private ancestor.

    Refresh only this authority-dependent projection in known server envelopes;
    immutable source rows, definitions and the original runtime receipt stay intact.
    """
    if not isinstance(value, dict):
        return value
    result = dict(value)
    if value.get('kind') == 'relation' and 'relation_cardinality' in value:
        current = _canonical_item(authority, ctx, value, purpose=purpose)
        if current['kind'] != 'relation':
            raise StoreError('knowledge_delivery_invalid', 'La relation ne peut pas être vérifiée.')
        result['relation_cardinality'] = current['relation_cardinality']
    for key in _ENVELOPES:
        nested = value.get(key)
        if isinstance(nested, dict):
            result[key] = _refresh_cardinalities(authority, ctx, nested, purpose=purpose)
        elif isinstance(nested, list):
            result[key] = [_refresh_cardinalities(authority, ctx, item, purpose=purpose)
                if isinstance(item, dict) else item for item in nested]
    return result


def _embedded_dependencies(authority,binding,ctx,*values):
    references={}
    for value in values:
        for node in _envelopes(value):
            dependencies=node.get('knowledge_dependencies',[])
            if not isinstance(dependencies,list):
                raise StoreError('knowledge_delivery_invalid','Les dépendances de connaissance ne peuvent pas être vérifiées.')
            if node.get('kind') in ('annotation','relation') and node.get('status') in ('personal','certified','historical') and isinstance(node.get('dependency'),dict):
                dependencies=[*dependencies,node['dependency']]
            for reference in dependencies:
                item=_canonical_item(authority,ctx,reference,purpose='exploit')
                references[(item['id'],item['version_id'])]=item['dependency']
    if references:
        # A cache hit bypasses the handler's dependency tracking. This existing
        # idempotent technical binding prevents later sharing of a private use.
        authority.record_dependencies(binding,{'knowledge_dependencies':list(references.values())})


def _comparison_metadata(authority,ctx,value):
    if not isinstance(value,dict):
        raise StoreError('knowledge_delivery_invalid','La comparaison ne peut pas être vérifiée.')
    result={'schema_version':1,'checked':value.get('checked') is True,
        'purpose':'duplicate_prevention_only','human_decision_unchanged':True,
        'current_authority_checked':True,'similarity_is_equivalence':False}
    for key in ('exact','similar'):
        items=value.get(key,[])
        if not isinstance(items,list):
            raise StoreError('knowledge_delivery_invalid','La comparaison ne peut pas être vérifiée.')
        result[key]=[_metadata(_canonical_item(authority,ctx,item,purpose='consult')) for item in items]
    return result


_STALE_ASSISTANCE = frozenset({'knowledge_assistance_expired','knowledge_assistance_schema_changed',
                              'knowledge_assistance_source_changed','knowledge_assistance_normalization_changed',
                              'knowledge_assistance_normalization_unavailable'})


def _resolve_current_offer(authority,ctx,value):
    """An expired/stale write offer cannot invalidate an old source observation."""
    from harness.knowledge.assistance import resolve
    service=authority.service(ctx.workspace_id)
    try:
        with service._db(ctx) as db:
            return resolve(service,db,value.get('assistance_id'),ctx),None
    except KnowledgeError as error:
        if error.code not in _STALE_ASSISTANCE:
            # Missing authority, source grants and integrity are security errors,
            # not an invitation to deliver the old offer or its private content.
            raise
        return None,error.code


def _retire_offer(value,reason):
    result=dict(value)
    result.pop('assistance',None)
    result.update(status='assistance_expired' if reason=='knowledge_assistance_expired' else
        'not_authorized' if reason=='knowledge_proposal_denied' else 'assistance_stale',
        assistance_unavailable_reason=reason,eligible=False,assistance_bound_to_validation=False,
        proposal_recommended_when_used_in_answer=False,next_actions=[],
        historical_observation_preserved=True)
    return result


def _refresh_capitalization(authority,binding,ctx,value):
    if not isinstance(value,dict):
        raise StoreError('knowledge_delivery_invalid','La préparation de connaissance ne peut pas être vérifiée.')
    result,retired=dict(value),set()
    if isinstance(value.get('relation'),dict):
        result['relation'],retired=_refresh_capitalization(authority,binding,ctx,value['relation'])
    offer=value.get('assistance')
    if isinstance(offer,dict):
        if 'knowledge.propose' not in ctx.permissions or binding.get('role','main')!='main':
            reason='knowledge_proposal_denied'
        else:
            _,reason=_resolve_current_offer(authority,ctx,offer)
        if reason:
            result=_retire_offer(result,reason)
            identifier=offer.get('assistance_id')
            if isinstance(identifier,str):retired.add(identifier)
    return result,retired


def _refresh_embedded_offers(authority,binding,ctx,value):
    """Private views keep authorized definitions/comparisons and retire only CTAs.

    As with privacy projection, source SQL cells and relation definitions are
    opaque. No data query, catalog refresh or TTL renewal occurs on this read.
    """
    if not isinstance(value,dict):return value
    result=dict(value)
    if 'capitalization' in value:
        result['capitalization'],retired=_refresh_capitalization(authority,binding,ctx,value['capitalization'])
        if retired and isinstance(value.get('next_actions'),list):
            result['next_actions']=[action for action in value['next_actions'] if not (
                isinstance(action,dict) and isinstance(action.get('arguments'),dict)
                and action['arguments'].get('assistance_id') in retired)]
    for key in _ENVELOPES:
        nested=value.get(key)
        if isinstance(nested,dict):
            result[key]=_refresh_embedded_offers(authority,binding,ctx,nested)
        elif isinstance(nested,list):
            result[key]=[_refresh_embedded_offers(authority,binding,ctx,item)
                if isinstance(item,dict) else item for item in nested]
    return result


def _capitalization_metadata(authority,binding,ctx,value):
    if not isinstance(value,dict):
        raise StoreError('knowledge_delivery_invalid','La préparation de connaissance ne peut pas être vérifiée.')
    if 'knowledge.propose' not in ctx.permissions or binding.get('role','main')!='main':
        return {'schema_version':1,'status':'not_authorized','candidate':None,'next_actions':[],
                'eligible':False,'proposal_recommended_when_used_in_answer':False,'independent_of_annotation':True}
    if 'relation' in value:
        return {'annotation':{'state':'reusable_conclusion_required','proposal_tool':'doc_add'},
            'relation':_capitalization_metadata(authority,binding,ctx,value['relation']),
            'automatic_business_write':False}
    if 'state' in value and 'status' not in value:
        return {'state':'complete_definition_and_controls_required','proposal_tool':'km_add'}
    statuses={'candidate','prepared','already_known','ineligible','assistance_unavailable','not_authorized',
              'assistance_expired','assistance_stale'}
    result={'schema_version':1,'status':value.get('status') if value.get('status') in statuses else 'ineligible',
            'catalogue_checked':value.get('catalogue_checked') is True,'candidate':None,'next_actions':[]}
    if 'comparison' in value:
        result['comparison']=_comparison_metadata(authority,ctx,value['comparison'])
    if isinstance(value.get('assistance'),dict):
        saved,reason=_resolve_current_offer(authority,ctx,value['assistance'])
        if reason:
            result=_retire_offer(result,reason)
        else:
            action={'name':'km_add','arguments':{'assistance_id':saved['id']},'automatic':False,
                'permission':'knowledge.propose','human_review_required':True,'performed_by_tool':False,
                'execution_policy':'proactive_proposal_if_useful','new_user_request_required':False}
            result.update(assistance={'schema_version':1,'assistance_id':saved['id'],
                'definition_revision':saved['validation']['relation_revision'],
                'business_acceptance':False,'next_action':action},next_actions=[action])
    if value.get('eligibility_basis')=='structural_validity':
        eligible=result.get('status')=='prepared' and bool(result.get('assistance')) and value.get('eligible') is True
        bound=eligible and value.get('assistance_bound_to_validation') is True and value['assistance'].get(
            'definition_revision')==result['assistance']['definition_revision']
        eligible=eligible and bound
        result.update(eligible=eligible,proposal_recommended_when_used_in_answer=eligible
                and value.get('proposal_recommended_when_used_in_answer') is True,
            assistance_bound_to_validation=bound,
            independent_of_annotation=True,eligibility_basis='structural_validity',decision='agent_choice',
            legacy_coverage_not_structure=value.get('legacy_coverage_not_structure') is True,
            legacy_status=value.get('legacy_status') if value.get('legacy_status') in ('valid','invalid','incomplete') else None,
            coverage_status=value.get('coverage_status') if value.get('coverage_status') in ('complete','partial','empty','unmeasured') else None,
            skip_if=['not_reusable_or_not_used_in_answer','already_known','not_authorized'])
    return result


def _capitalization_actions(value):
    if 'relation' in value:return _capitalization_actions(value['relation'])
    return value.get('next_actions',[])


def _project_embedded_metadata(authority,binding,ctx,value):
    if not isinstance(value,dict):return value
    result=dict(value)
    if 'capitalization' in value:
        result['capitalization']=_capitalization_metadata(authority,binding,ctx,value['capitalization'])
        if 'next_actions' in value:
            result['next_actions']=_capitalization_actions(result['capitalization'])
    for key in _ENVELOPES:
        nested=value.get(key)
        if isinstance(nested,dict):
            result[key]=_project_embedded_metadata(authority,binding,ctx,nested)
        elif isinstance(nested,list):
            result[key]=[_project_embedded_metadata(authority,binding,ctx,item) if isinstance(item,dict) else item for item in nested]
    return result


def project_intercept(authority, binding, name, arguments, data):
    """Cover direct trusted adapter calls as well as the final MCP boundary."""
    ctx, discovery = _context(authority, binding, name, arguments)
    if name in {'legacy.km_add','data.relate'} and isinstance(data,dict) and data.get('kind')=='capitalization_decision':authority.bind_retention_validator(binding)
    data = _project(authority, ctx, name, data, discovery)
    purpose = 'consult' if name in PROPOSAL_NAMES or discovery and not ctx.shared else 'exploit'
    data = _refresh_cardinalities(authority, ctx, data, purpose=purpose)
    _recheck(authority, binding, name, arguments, ctx)
    return data


def project_delivery(authority, binding, name, arguments, result, *, presentation=False):
    """Called after runtime receipt/caching paths; never rerun the original handler."""
    try:
        ctx, discovery = _context(authority, binding, name, arguments)
        if name in {'legacy.km_add','data.relate'} and isinstance(result.data,dict) and result.data.get('kind')=='capitalization_decision':authority.bind_retention_validator(binding)
        if result.ok:
            _embedded_dependencies(authority,binding,ctx,result.data,result.methodology)
        minimal = (ctx.shared or presentation) and (name in PROPOSAL_NAMES or discovery)
        data = _project(authority, ctx, name, result.data, discovery,presentation=presentation) if result.ok else (None if minimal else result.data)
        methodology=result.methodology
        if (ctx.shared or presentation) and not minimal and result.ok:
            data=_project_embedded_metadata(authority,binding,ctx,data)
            methodology=_project_embedded_metadata(authority,binding,ctx,methodology)
        elif not minimal and result.ok:
            data=_refresh_embedded_offers(authority,binding,ctx,data)
            methodology=_refresh_embedded_offers(authority,binding,ctx,methodology)
        if result.ok:
            purpose = 'consult' if name in PROPOSAL_NAMES or discovery and not ctx.shared else 'exploit'
            data = _refresh_cardinalities(authority, ctx, data, purpose=purpose)
            methodology = _refresh_cardinalities(authority, ctx, methodology, purpose=purpose)
        _recheck(authority, binding, name, arguments, ctx)
        if not minimal:
            return replace(result, data=data,methodology=methodology)
        phase = ('capitalization_decision' if isinstance(data,dict) and data.get('kind')=='capitalization_decision'
                 else 'knowledge_discovery' if discovery else 'comparison_required'
                 if isinstance(data, dict) and data.get('outcome') == 'comparison_required' else 'proposal')
        return replace(result, data=data, warnings=[], evidence_ids=[], methodology={'schema_version': 1, 'phase': phase,
            'shared_metadata_only': True, 'business_correctness_certified': False,
            'human_decisions_unchanged': True, 'next_actions': []})
    except (KnowledgeError, ProductError) as error:
        raise StoreError(error.code, str(error)) from None
