"""A measured finding is independent from its table and its execution count."""
from copy import deepcopy
import sqlite3
from types import SimpleNamespace

import pytest

from harness.core import Result
from harness.knowledge import knowledge_scope
from harness.product.methodology_annotations import observed_facts, reusable_facts, same_annotation
from harness.product.tool_methodology import enrich

from test_tool_methodology import base_system, system  # noqa: F401
from test_methodology_observations import buyer_system, review  # noqa: F401
from test_methodology_review import rig, record  # noqa: F401


def measured(buyer_system):
    authority, _, data, binding, _ = buyer_system
    with sqlite3.connect(data.sources['business'].location) as db:
        db.execute("INSERT INTO purchase_order VALUES(2,10,'2026-01-02')")
    candidate = next(item['definition'] for item in review(buyer_system,'Vérifie les attributions.')['relations']
        if item.get('definition',{}).get('target','').endswith('/d_user'))
    candidate['description'] = 'Attribution utilisateur mesurée.'
    ctx = authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    with knowledge_scope(ctx):report = data.relationships.validate(definition=candidate)
    value = enrich(authority,binding,'legacy.validate_join',{'definition':candidate},Result(data=report),
        SimpleNamespace(call_id='c'*32,run_id='d'*32))
    return value


def test_real_temporal_control_prepares_separate_analytical_consequence(buyer_system):
    value = measured(buyer_system)
    facts = value.methodology['review']['annotation_review']['candidates']
    assert {fact['kind'] for fact in facts} == {'temporal_attribution','target_measure_non_additivity'}
    warning = next(fact for fact in facts if fact['kind']=='target_measure_non_additivity')
    assert warning['scope'] == {'scope':'data','resource':'data://business/main/d_user',
        'conditions':{'op':'eq','left':{'side':'source','column':'is_deleted'},'right':{'type':'boolean','value':False}}}
    args = warning['proposal']['arguments']
    assert args['scope']=='data' and args['conditions']==warning['scope']['conditions']
    assert args['evidence']['fact_id']==warning['fact_id']
    assert args['evidence']['source_call_id']=='c'*32
    assert 'user_sk' in args['content'] and 'mesures' in args['content']
    assert all(value not in args['content'] for value in ('snapshot','c'*32,'2026-01-02'))


def test_fact_identity_does_not_change_with_snapshot_or_row_counts(buyer_system):
    value = measured(buyer_system)
    first = next(fact for fact in reusable_facts(value.data) if fact['kind']=='target_measure_non_additivity')
    changed = deepcopy(value.data)
    changed['source_state']['read_snapshot']='a-later-snapshot'
    changed['measurements']['target_matches']['multi_match_rows'] += 10
    second = next(fact for fact in reusable_facts(changed) if fact['kind']=='target_measure_non_additivity')
    assert second['fact_id']==first['fact_id'] and second['conclusion']==first['conclusion']


def test_fact_review_prepares_closed_deposit_after_scoped_comparison(buyer_system,rig):
    value = measured(buyer_system)
    observation = {'call_id':'c'*32,'name':'legacy.validate_join','arguments':{},'result':value.to_dict()}
    available=['validate_join','doc_lookup','doc_add','km_add','execute_sql','harness_read_result']
    comparison = record('doc_lookup',args={'db':'business','schema_name':'main','table_name':'d_user','for_proposal':True},data={'items':[]})
    controller = rig.controller('Vérifie le rapprochement.')
    result = controller.evaluate([observation,comparison],permissions=['knowledge.propose'],available_tools=available)
    offers = [item for item in result['advisory'] if item['kind']=='annotation_proposal' and item.get('actions')]
    assert len(offers)==1
    offer=offers[0];action=offer['actions'][0]
    assert offer['key']==offer['fact_id']==action['arguments']['evidence']['fact_id']
    assert action['name']=='doc_add'
    assert action['_source_reference']['arguments']['path']==offer['candidate_reference']['arguments']['path']+'/proposal'


def test_note_on_same_table_does_not_hide_another_fact(buyer_system,rig):
    value = measured(buyer_system)
    observation = {'call_id':'c'*32,'name':'legacy.validate_join','arguments':{},'result':value.to_dict()}
    warning=next(item for item in value.methodology['review']['annotation_review']['candidates']
        if item['kind']=='target_measure_non_additivity')
    comparison = record('doc_lookup',args={'db':'business','schema_name':'main','table_name':'d_user','for_proposal':True},data={'items':[]})
    note = record('doc_add',phase='private_proposal',data={'id':'another','kind':'annotation','status':'proposed',
        'scope':warning['scope'],'category':warning['suggested_category'],'content':'Une autre conclusion déjà enregistrée.'})
    result=rig.controller('Vérifie le rapprochement.').evaluate([observation,comparison,note],
        permissions=['knowledge.propose'],available_tools=['validate_join','doc_lookup','doc_add','km_add','execute_sql','harness_read_result'])
    assert any(item.get('fact_id')==warning['fact_id'] for item in result['advisory'])
    exact=deepcopy(note);exact['result']['data']['content']=warning['conclusion']
    result=rig.controller('Vérifie le rapprochement.').evaluate([observation,comparison,exact],
        permissions=['knowledge.propose'],available_tools=['validate_join','doc_lookup','doc_add','km_add','execute_sql','harness_read_result'])
    assert not any(item.get('fact_id')==warning['fact_id'] for item in result['advisory'])


def control(kind='check_duplicates'):
    return {'format':'connector_measurement','schema_version':1,'tool':kind,'resource':'data://qa/main/events',
        'claim_availability':{'claims':{'observation':True}},'source_state':{'read_snapshot':'measured'},
        'scope':{'rows':'all_visible_rows','current_filter_applied':False},
        'measurements':{'duplicates':{'duplicate_groups':2,'total_rows':10},
            'completeness':{'row_count':10,'fill_pct':{'reference':80}}}}


def test_duplicate_control_proposes_data_use_warning_not_a_transient_count():
    facts=observed_facts('legacy.check_duplicates',{'columns':'reference,organisation'},control())
    assert len(facts)==1 and facts[0]['kind']=='non_unique_key'
    assert facts[0]['columns']==['organisation','reference']
    assert '2' not in facts[0]['conclusion'] and '10' not in facts[0]['conclusion']
    assert 'référence' not in facts[0]['conclusion']  # exact observed identifiers are retained
    value=control();value['measurements']['duplicates']['duplicate_groups']=0
    assert observed_facts('legacy.check_duplicates',{'columns':'reference'},value)==[]


def test_null_control_keeps_actual_null_population_and_column_scope():
    value=control('check_nulls')
    facts=observed_facts('legacy.check_nulls',{'columns':'reference'},value)
    assert len(facts)==1
    assert facts[0]['scope']=={'scope':'data','resource':'data://qa/main/events','column':'reference',
        'conditions':{'op':'is_null','operand':{'side':'source','column':'reference'}}}
    assert '80' not in facts[0]['conclusion']


@pytest.mark.parametrize('change',['snapshot','unmeasured','filtered_unknown','unknown_scope','count_only'])
def test_uncertain_controls_do_not_create_a_global_annotation(change):
    value=control()
    if change=='snapshot':value['source_state']={}
    elif change=='unmeasured':value['claim_availability']['claims']['observation']=False
    elif change=='filtered_unknown':value['scope']={'rows':'conventional_current_rows','current_filter_applied':True}
    elif change=='unknown_scope':value['scope']['rows']='sample'
    else:value['measurements']={'count':10}
    assert observed_facts('legacy.check_duplicates',{'columns':'reference'},value)==[]


def test_exact_annotation_comparison_preserves_population_conditions():
    candidate=observed_facts('legacy.check_nulls',{'columns':'reference'},control('check_nulls'))[0]
    note={'status':'proposed','scope':deepcopy(candidate['scope']),'category':'warning','summary':candidate['conclusion']}
    assert same_annotation(candidate,note)
    note['scope']['conditions']['op']='is_not_null'
    assert not same_annotation(candidate,note)


def test_prepared_warning_reaches_existing_governed_annotation_service(buyer_system):
    from harness.knowledge.adapters import intercept_model_call
    value=measured(buyer_system)
    authority,_,_,binding,_=buyer_system
    warning=next(item for item in value.methodology['review']['annotation_review']['candidates']
        if item['kind']=='target_measure_non_additivity')
    from harness.compat.contracts import input_schema
    from harness.core.registry import validate
    from pathlib import Path
    import json
    import harness.compat
    tool=next(item for item in json.loads(Path(harness.compat.__file__).with_name('tool-manifest.json').read_text())
        if item['name']=='doc_add')
    from harness.product.knowledge_capabilities import proposal_contract
    from harness.core import Capability
    capability=proposal_contract(Capability('legacy.doc_add','Prepared controlled finding',lambda args,ctx:None,
        input_schema=input_schema(tool),read_only=False))
    validate(warning['proposal']['arguments'],capability.input_schema)
    ctx=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    with knowledge_scope(ctx):
        handled,item=intercept_model_call(authority.service('space'),'legacy.doc_add',
            deepcopy(warning['proposal']['arguments']),idempotency_key='measured-warning',context=ctx)
    assert handled and item['status']=='proposed' and item['certification_status']=='none'
    assert same_annotation(warning,item)
    assert item['provenance']['support']['source_call_id']=='c'*32


def test_mixed_disjunction_never_becomes_a_unilateral_population(buyer_system):
    value=measured(buyer_system)
    changed=deepcopy(value.data)
    changed['definition']['conditions']={'any':[
        {'op':'eq','left':{'side':'source','column':'flag'},'right':{'type':'boolean','value':True}},
        {'op':'eq','left':{'side':'target','column':'flag'},'right':{'type':'boolean','value':True}}]}
    warning=next(item for item in reusable_facts(changed) if item['kind']=='target_measure_non_additivity')
    assert warning['scope']=={'scope':'table','resource':changed['definition']['target']}
    assert warning['definition']['conditions']==changed['definition']['conditions']
    assert '(source.flag = true ou target.flag = true)' in warning['conclusion']


def test_non_temporal_attribution_is_a_real_capitalization_candidate(buyer_system):
    authority,_,data,binding,_=buyer_system
    definition=next(item['definition'] for item in review(buyer_system,'Vérifie les attributions.')['relations']
        if item.get('definition',{}).get('target','').endswith('/purchase_order'))
    definition['description']='Attribution de la ligne à son en-tête.'
    ctx=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    with knowledge_scope(ctx):report=data.relationships.validate(definition=definition)
    facts=reusable_facts(report)
    assert facts and facts[0]['kind']=='measured_attribution'
    assert facts[0]['business_correctness_certified'] is False
    assert 'proposal' not in facts[0]  # its complete relation already records this fact


@pytest.mark.parametrize('change',['missing_grain','duplicate_grain','null_grain','partial_coverage','invalid_structure'])
def test_unproved_or_refuted_target_grain_never_becomes_an_entity_counting_rule(buyer_system,change):
    value=measured(buyer_system)
    report=deepcopy(value.data)
    if change=='missing_grain':report['measurements'].pop('target_grain')
    elif change=='duplicate_grain':report['measurements']['target_grain']['duplicate_groups']=1
    elif change=='null_grain':report['measurements']['target_grain']['null_grain_rows']=1
    elif change=='partial_coverage':report['coverage']['status']='partial'
    else:report['structural_validity']['status']='invalid'
    assert not any(fact['kind']=='target_measure_non_additivity' for fact in reusable_facts(report))


def test_compound_key_order_does_not_create_another_annotation():
    left=observed_facts('legacy.check_duplicates',{'columns':'reference,organisation'},control())[0]
    right=observed_facts('legacy.check_duplicates',{'columns':'organisation,reference'},control())[0]
    assert left['fact_id']==right['fact_id'] and left['conclusion']==right['conclusion']


@pytest.mark.parametrize('name,args',[
    ('doc_lookup',{'column_name':'unrelated'}),('doc_lookup',{'category':'rule'}),
    ('doc_search_batch',{'queries':['something unrelated']}),('doc_search',{'query':'unrelated'}),
])
def test_filtered_lookup_is_not_a_complete_fact_comparison(buyer_system,rig,name,args):
    value=measured(buyer_system)
    observation={'call_id':'c'*32,'name':'legacy.validate_join','arguments':{},'result':value.to_dict()}
    warning=next(item for item in value.methodology['review']['annotation_review']['candidates']
        if item['kind']=='target_measure_non_additivity')
    comparison=record(name,args={'db':'business','schema_name':'main','table_name':'d_user',
        'for_proposal':True,**args},data={'items':[]})
    result=rig.controller('Vérifie le rapprochement.').evaluate([observation,comparison],
        permissions=['knowledge.propose'],available_tools=['validate_join','doc_lookup','doc_add','km_add','execute_sql','harness_read_result'])
    item=next(item for item in result['advisory'] if item.get('fact_id')==warning['fact_id'])
    assert item['kind']=='annotation_review'
    assert result['state']['annotation_reviewed'] is False


def test_different_foreign_population_conditions_remain_distinct_notes(buyer_system):
    value=measured(buyer_system)
    reports=[]
    for currency in ('EUR','GBP'):
        report=deepcopy(value.data)
        report['definition']['conditions']={'all':[report['definition']['conditions'],
            {'op':'eq','left':{'side':'source','column':'currency'},'right':{'type':'string','value':currency}}]}
        reports.append(report)
    facts=[next(item for item in reusable_facts(report) if item['kind']=='target_measure_non_additivity') for report in reports]
    assert facts[0]['scope']==facts[1]['scope']
    assert facts[0]['fact_id']!=facts[1]['fact_id']
    assert facts[0]['conclusion']!=facts[1]['conclusion']
