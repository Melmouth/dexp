"""A current retention choice discharges capitalization, never business proof."""
from copy import deepcopy

import pytest

from harness.knowledge import KnowledgeError
from harness.product.methodology_review import MethodologyReview
from test_methodology_review import MemoryStore,TOOLS,record
from test_methodology_relation_completion import _controls


def scenario():
    control=_controls()[1]
    data=control['result']['data']
    data['relation_revision']='a'*64
    data['capitalization']={'status':'prepared','eligible':True,'assistance':{
        'assistance_id':'offer','next_action':{'name':'km_add','arguments':{'assistance_id':'offer'}}}}
    definition=deepcopy(data['definition']);retained=deepcopy(definition)
    retained.update(source_role='known_order',target_role='known_supplier')
    choice={'schema_version':1,'kind':'capitalization_decision','outcome':'retained_existing',
        'status':'retained_existing','decision_id':'d'*64,'assistance_id':'offer',
        'validation_call_id':control['call_id'],'definition_revision':'a'*64,'definition':definition,
        'retained':{'id':'known','version_id':'head','status':'proposed'},'retained_definition':retained,
        'differences':[{'field':field,'candidate':definition[field],'retained':retained[field]}
            for field in ['source_role','target_role']],
        'reason':'Les seuls libellés de rôles diffèrent ; aucune nouvelle définition n’est déposée.',
        'created':False,'new_version':False,'equivalence_established':False,'business_acceptance':False,
        'exploitable':False,'human_decisions_unchanged':True,'scope':'capitalization_only_no_new_business_proof'}
    decision=record('km_add',phase='capitalization_decision',data=choice,call='3'*32)
    return control,decision


def evaluate(records,validator=None):
    binding={'session_id':'session','task_id':'task','user_id':'alice','role':'main'}
    if validator is not None:binding['methodology_retention_validator']=validator
    return MethodologyReview(MemoryStore(),binding,'Vérifie cette jointure.').evaluate(
        records,available_tools=TOOLS,permissions={'knowledge.propose'})


def test_retaining_an_existing_current_version_closes_only_capitalization():
    control,decision=scenario();records=[control,decision];before=deepcopy(records)
    pending=evaluate([control])
    assert any(p['kind']=='relation_proposal' for p in pending['advisory'])
    result=evaluate(records,lambda data:deepcopy(data))
    assert result['decision']=='complete' and result['state']['coverage']['relation_effects']
    assert len(result['state']['relation_capitalization_decisions'])==1
    assert result['state']['relation_proposed_or_known'] is False
    assert result['state']['business_correctness_certified'] is False
    assert records==before


@pytest.mark.parametrize('change',['missing_validator','revoked','call','revision','definition','other_tool'])
def test_old_or_mismatched_choices_cannot_close_a_current_offer(change):
    control,decision=scenario()
    if change=='call':decision['result']['data']['validation_call_id']='different'
    if change=='revision':decision['result']['data']['definition_revision']='b'*64
    if change=='definition':decision['result']['data']['definition']['source_role']='different'
    if change=='other_tool':decision['name']='legacy.execute_sql'
    def validator(data):
        if change=='revoked':raise KnowledgeError('knowledge_permission_denied','Denied',403)
        return deepcopy(data)
    result=evaluate([control,decision],None if change=='missing_validator' else validator)
    assert not result['state']['relation_capitalization_decisions']
    assert any(p['kind']=='relation_proposal' for p in result['advisory'])


def test_a_choice_without_its_measurement_never_establishes_an_observation():
    _,decision=scenario()
    result=evaluate([decision],lambda data:deepcopy(data))
    assert result['decision']!='complete' and result['blocking_business']
    assert result['state']['coverage']=={'observation':False,'relation_effects':False}


def test_a_later_failed_control_is_not_repaired_by_a_retention_receipt():
    control,decision=scenario();failed=deepcopy(control)
    failed['call_id']='4'*32;failed['result'].update(ok=False,error={'code':'permission_denied'})
    result=evaluate([control,decision,failed],lambda data:deepcopy(data))
    assert result['decision']!='complete' and result['blocking_business']
    assert not result['state']['relation_capitalization_decisions']


def test_comparison_followup_offers_the_typed_retention_route():
    control,_=scenario()
    action={'name':'km_add','arguments':{'assistance_id':'offer','retain_existing':{
        'id':'known','version_id':'head'}},'requires_arguments':['retain_existing.reason']}
    compared=record('km_add',data={'kind':'relation','outcome':'comparison_required'},
        args={'assistance_id':'offer'},call='5'*32)
    compared['result']['methodology']['next_actions']=[action]
    result=evaluate([control,compared])
    pending=next(p for p in result['advisory'] if p['kind']=='relation_proposal')
    assert pending['actions'][0]['arguments']['retain_existing']=={'id':'known','version_id':'head'}
    assert pending['actions'][0]['requires_arguments']==['retain_existing.reason']


def test_product_retention_argument_is_an_existing_named_tool_branch():
    from harness.core import Capability
    from harness.core.registry import validate,ValidationError
    from harness.compat.relationships import extended_schema
    from harness.product.knowledge_capabilities import proposal_contract
    base={'type':'object','properties':{'source_table':{'type':'string'}},
        'required':['source_table'],'additionalProperties':False}
    original=Capability('legacy.km_add','Join',lambda *_:None,
        input_schema=extended_schema('km_add',base),permission='legacy.write',read_only=False)
    before=deepcopy(original.input_schema)
    product=proposal_contract(original)
    choice={'assistance_id':'offer','retain_existing':{'id':'known','version_id':'head','reason':'Libellés seuls.'}}
    validate(choice,product.input_schema)
    for invalid in [dict(choice,definition={}),{'retain_existing':choice['retain_existing']},
            {'assistance_id':'offer','retain_existing':{'id':'known','version_id':'head'}}]:
        with pytest.raises(ValidationError):validate(invalid,product.input_schema)
    assert original.input_schema==before and product.name==original.name
