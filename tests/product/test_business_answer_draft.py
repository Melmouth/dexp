"""Capitalization must not erase an answer or restore stale analytical claims."""
from copy import deepcopy

import pytest

from harness.product.methodology_continuation import (
    BusinessAnswerDraft, business_evidence_fingerprint, partial_answer,
)
from harness.product.native_policy import ProviderAdmissionError


ANSWER = 'Les factures sont historisées.\n\n```mermaid\nflowchart LR\n A-->B\n```\n\nMontant contrôlé : 123 EUR.'


def measurement(total=123):
    return {'call_id':'1'*32,'name':'legacy.execute_sql',
        'arguments':{'db':'warehouse','sql':'SELECT SUM(amount) AS total FROM invoices'},
        'result':{'ok':True,'data':{'rows':[{'total':total}]}}}


def verdict(records, *, decision='continue', blocking=False, permissions=('read',)):
    return {'decision':decision,'instruction':'Terminer la comparaison au KM.',
        'pending':[{'kind':'annotation_review','message':'Comparer la règle.'}] if decision!='complete' else [],
        'pending_count':0 if decision=='complete' else 1,'blocking_business':blocking,
        'business_evidence_fingerprint':business_evidence_fingerprint(records,{},permissions)}


def knowledge(name='legacy.doc_lookup', dependencies=()):
    return {'call_id':'2'*32,'name':name,'arguments':{},'result':{'ok':True,
        'data':{'knowledge_dependencies':list(dependencies),'matches':[]}}}


def test_capitalization_is_advisory_and_does_not_start_another_composition():
    draft = BusinessAnswerDraft()
    current = verdict([measurement()], decision='complete')
    current['advisory'] = [{'kind': 'annotation_review', 'message': 'Comparer la règle.'}]
    assert draft.observe(ANSWER, current)['decision'] == 'complete'
    assert draft.answer(ANSWER, current) == ANSWER
    assert draft.checkpoint() is None


@pytest.mark.parametrize('change', ['new_measurement','changed_receipt','rule_version','authority','unknown_capability'])
def test_new_analytical_or_authority_information_during_composition_never_restarts_it(change):
    records=[measurement()];draft=BusinessAnswerDraft()
    draft.observe('Contrôle en cours.', verdict(records, blocking=True))
    assert draft.observe('Contrôle terminé.', verdict(records, decision='complete'))['decision'] == 'continue'
    draft = BusinessAnswerDraft(draft.checkpoint())
    permissions=('read',)
    if change=='new_measurement':records.append({**measurement(999),'call_id':'3'*32})
    elif change=='changed_receipt':records=[measurement(999)]
    elif change=='rule_version':records.append(knowledge(dependencies=[{'id':'rule','version_id':'new-version'}]))
    elif change=='authority':permissions=('read','source.sample')
    else:records.append({'name':'custom.new_receipt','result':{'ok':True,'data':{'changed':True}}})
    current=verdict(records,decision='complete',permissions=permissions)
    result=draft.observe(ANSWER,current)
    assert result['decision']=='partial'
    assert result['answer_finalization']['reason']=='evidence_changed_during_composition'
    assert '123' not in partial_answer(ANSWER,result)
    assert draft.checkpoint() is None


def test_a_new_business_gap_never_restores_previously_checked_claims_even_with_the_same_seal():
    records=[measurement()];draft=BusinessAnswerDraft();draft.observe(ANSWER,verdict(records))
    current=verdict(records,decision='partial',blocking=True)
    current['pending']=[{'kind':'population_scope','message':'Contrôler la population.'}]
    draft.observe('Vérification incomplète.',current)
    final=partial_answer(draft.answer('Vérification incomplète.',current),current)
    assert '123' not in final and 'historisées' not in final
    assert draft.checkpoint() is None


def test_a_failed_advisory_deposit_does_not_replace_the_business_answer():
    draft=BusinessAnswerDraft()
    current=verdict([measurement()],decision='complete')
    current['advisory']=[{'kind':'annotation_proposal','status':'failed'}]
    assert draft.observe(ANSWER,current)['decision']=='complete'
    assert draft.answer(ANSWER,current)==ANSWER


def test_repeated_consumption_of_the_same_rule_is_stable_but_a_new_version_is_not():
    original=[measurement(),knowledge(dependencies=[{'id':'rule','version_id':'v1'}])]
    first=business_evidence_fingerprint(original,{},('read',))
    repeated=deepcopy(original);repeated.append(knowledge(dependencies=[{'id':'rule','version_id':'v1'}]))
    assert business_evidence_fingerprint(repeated,{},('read',))==first
    repeated[-1]['result']['data']['knowledge_dependencies'][0]['version_id']='v2'
    assert business_evidence_fingerprint(repeated,{},('read',))!=first


def test_registered_plugin_semantics_are_used_without_a_second_tool_name_list():
    declaration={'role':'proposal','family':'data','supports':['capitalization']}
    original=[measurement()]
    added=[*original,{'name':'client.propose_rule','result':{'ok':True,'data':{'status':'proposed'}}}]
    declarations={'client_propose_rule':declaration}
    assert business_evidence_fingerprint(original,declarations,('read',))==business_evidence_fingerprint(added,declarations,('read',))


def test_traceability_assessment_does_not_erase_the_business_answer_but_a_declared_measurement_does():
    original=[measurement()]
    audit={'name':'evidence.assess','result':{'ok':True,'data':{'score':100}}}
    assert business_evidence_fingerprint(original,{},('read',))==business_evidence_fingerprint([*original,audit],{},('read',))
    measured={'evidence_assess':{'role':'assessment','supports':['observation']}}
    assert business_evidence_fingerprint(original,measured,('read',))!=business_evidence_fingerprint([*original,audit],measured,('read',))


def test_expired_server_write_offers_do_not_erase_the_historical_measurement():
    from harness.product.knowledge_delivery import _retire_offer
    offer={'schema_version':1,'status':'eligible','eligible':True,
        'assistance':{'assistance_id':'a'*32},'assistance_bound_to_validation':True,
        'proposal_recommended_when_used_in_answer':True,'next_actions':[{'name':'km_add'}],
        'candidate':{'definition':{'source':'orders','target':'suppliers'},
            'evidence':{'status':'valid','measurements':{'source_rows':123}}}}
    record={'call_id':'4'*32,'name':'legacy.validate_join','arguments':{},'result':{'ok':True,
        'data':{'rows':123,'capitalization':offer,'next_actions':[{'name':'km_add'}]},
        'methodology':{'schema_version':1,'capitalization':{'relation':deepcopy(offer)},
            'next_actions':[{'name':'km_add'}]}}}
    current=deepcopy(record)
    current['result']['data']['capitalization']=_retire_offer(offer,'knowledge_assistance_expired')
    current['result']['data']['next_actions']=[]
    current['result']['methodology']['capitalization']['relation']=_retire_offer(offer,'knowledge_assistance_expired')
    current['result']['methodology']['next_actions']=[]
    initial=business_evidence_fingerprint([record],{},('read',))
    assert business_evidence_fingerprint([current],{},('read',))==initial
    draft=BusinessAnswerDraft()
    final=verdict([current],decision='complete')
    final['advisory']=[{'kind':'relation_proposal','status':'expired'}]
    assert draft.observe(ANSWER,final)['decision']=='complete'
    assert draft.answer(ANSWER,final)==ANSWER
    current['result']['data']['capitalization']['candidate']['evidence']['measurements']['source_rows']=999
    assert business_evidence_fingerprint([current],{},('read',))!=initial


@pytest.mark.parametrize('name',['legacy.execute_sql','client.unknown_payload'])
def test_business_cells_and_unknown_plugin_payloads_are_never_reinterpreted_as_offers(name):
    original={'name':name,'result':{'ok':True,'data':{'rows':[{'capitalization':{'status':'one'},'next_actions':'one'}]}}}
    changed=deepcopy(original)
    changed['result']['data']['rows'][0]['capitalization']['status']='two'
    assert business_evidence_fingerprint([original],{},('read',))!=business_evidence_fingerprint([changed],{},('read',))
    if name=='client.unknown_payload':
        direct={'name':name,'result':{'ok':True,'data':{'capitalization':{'status':'one'}}}}
        changed=deepcopy(direct);changed['result']['data']['capitalization']['status']='two'
        assert business_evidence_fingerprint([direct],{},('read',))!=business_evidence_fingerprint([changed],{},('read',))


@pytest.mark.parametrize('seal', [None,'invalid','A'*64,True])
def test_no_preservation_without_an_application_evidence_seal(seal):
    draft=BusinessAnswerDraft();initial=verdict([measurement()]);initial['business_evidence_fingerprint']=seal
    draft.observe(ANSWER,initial)
    terminal={**initial,'decision':'complete'};draft.observe('Bilan.',terminal)
    assert draft.answer('Bilan.',terminal)=='Bilan.'


@pytest.mark.parametrize('saved', [{},{'text':ANSWER,'fingerprint':'invalid'},
    {'text':ANSWER,'fingerprint':'a'*64,'extra':'not admitted'}])
def test_invalid_resume_state_is_refused(saved):
    with pytest.raises(ProviderAdmissionError) as caught:BusinessAnswerDraft(saved)
    assert caught.value.code=='methodology_draft_invalid'
