"""Control outcomes and prepared offers precede ancillary progressive review."""
from copy import deepcopy

import pytest

from harness.clients import governed
from harness.context import ContextPolicy, TurnBudget
from harness.context.results import _review_excerpt, install_result_delivery
from harness.core import Capability, Registry, Result, Runtime, StoreError
from test_review_progressive_delivery import review_fixture


CONTEXT={'knowledge_workflow':'governed','permissions':['knowledge.propose'],'role':'main'}
CAPABILITIES={'legacy.km_add':{'mcp_tool_name':'km_add','read_only':False}}


def control_fixture():
    offer={'assistance_id':'b'*32,'definition_revision':'a'*64,'business_acceptance':False,
        'next_action':{'name':'km_add','arguments':{'assistance_id':'b'*32},'human_review_required':True}}
    cap={'status':'prepared','eligible':True,'catalogue_checked':True,
        'proposal_recommended_when_used_in_answer':True,'assistance_bound_to_validation':True,
        'eligibility_basis':'structural_validity','legacy_coverage_not_structure':True,
        'next_actions':[offer['next_action']],'assistance':offer,
        'comparison':{'similar':[{'private':'fixture comparison '*4000}]}}
    review=review_fixture()
    review['relational_opportunities']={'status':'not_applicable','selected':[],'candidates':[]}
    return Result(data={'ok':False,'status':'invalid','relation_revision':'a'*64,
        'structural_validity':{'status':'valid'},'coverage':{'status':'partial'},
        'aggregation_safety':{'source_rows_multiplied':False},'capitalization':cap,
        'definition':{'source':'data://arbitrary/app/records','target':'data://arbitrary/app/entities'},
        'measurements':{'rows':3},'blob':'control details '*12000},
        methodology={'phase':'observation','human_decisions_unchanged':True,
            'capitalization_permission':True,'capitalization':{'relation':cap},'review':review})


@pytest.mark.parametrize('ceiling',[4096,16384])
@pytest.mark.parametrize('state',['prepared','absent','source_error'])
def test_measurement_summary_preserves_offer_or_exact_address_without_authority_or_source_replay(ceiling,state):
    value=control_fixture()
    if state=='absent':
        value.data.pop('capitalization')
        value.methodology.pop('capitalization')
    elif state=='source_error':value.data['error']={'code':'actual_source_failure'}
    registry=Registry();calls=[]
    registry.register(Capability('fixture.measure','Measure fixture',lambda a,c:calls.append(a) or deepcopy(value)))
    runtime=Runtime(registry)
    policy=ContextPolicy(max_single_tool_tokens=ceiling,unknown_context_tool_tokens=ceiling)
    delivery=install_result_delivery(runtime,budget=TurnBudget(total=258400,policy=policy))
    try:
        raw=runtime.call('fixture.measure',{});retained=deepcopy(runtime.store.get_call(raw.call_id))
        view=delivery.project('fixture.measure',{},raw)
        assert delivery._wire_count(view.to_dict()).value<=ceiling
        assert view.delivery['complete'] is False
        assert view.data['ok'] is False and view.data['status']=='invalid'
        assert view.data['structural_validity']['status']=='valid'
        assert view.data['coverage']['status']=='partial'
        assert view.data['aggregation_safety']['source_rows_multiplied'] is False
        if state=='absent':assert 'capitalization' not in view.data
        else:
            assert view.data['capitalization']['eligible'] is True
            if ceiling==16384:
                assert view.data['capitalization']['assistance']==raw.data['capitalization']['assistance']
                follow=governed.after_tool(CONTEXT,'legacy.validate_join',{},view.to_dict(),CAPABILITIES)
                assert ('km_add' in follow) is (state=='prepared')
            else:
                assert view.data['capitalization']['assistance_section']['path']=='/data/capitalization/assistance'
        if state=='source_error':assert view.data['error']['code']=='actual_source_failure'
        page=delivery.read({**view.delivery['read_arguments'],'path':'/data/measurements/rows'})
        assert page['content']==3 and page['source_reexecuted'] is False
        assert runtime.store.get_call(raw.call_id)==retained and calls==[{}]
        runtime.grants=frozenset()
        with pytest.raises(StoreError) as denied:
            delivery.read({**view.delivery['read_arguments'],'path':'/data/capitalization'})
        assert denied.value.code=='permission_denied'
    finally:runtime.store.close()


def test_non_applicable_opportunities_do_not_hide_a_controls_own_next_step_address():
    review={'phase':'observation','intent':{'empirical_required':True},
        'next_actions':[{'name':'km_add','arguments':{'assistance_id':'a'*32}}],
        'relational_opportunities':{'status':'not_applicable','selected':[]}}
    preview=_review_excerpt(review,'/methodology/review',width=0)
    assert preview['next_actions_section']['path']=='/methodology/review/next_actions'
    assert 'relational_opportunities' not in preview


@pytest.mark.parametrize('ceiling',[4096,10000,16384])
@pytest.mark.parametrize('reservation',[False,True])
def test_negative_analytical_state_survives_each_budget_without_becoming_an_offer_or_amount(ceiling,reservation):
    value=control_fixture()
    disposition={'kind':'aggregate_counterevidence','basis':'measured_bidirectional_row_multiplicity',
        'measurement_scope':'physical_datasets_complete_on_predicate','relation_proposal_eligible':False,
        'amount_or_requested_period_verified':False,'business_correctness_certified':False}
    value.data['capitalization']={'status':'counterevidence','eligible':False,'next_actions':[]}
    value.data['analytical_disposition']=disposition
    value.methodology['analytical_disposition']=disposition
    value.methodology['capitalization']={'relation':value.data['capitalization']}
    registry=Registry();calls=[]
    registry.register(Capability('fixture.negative','Observe a negative control',lambda a,c:calls.append(a)or deepcopy(value)))
    runtime=Runtime(registry)
    policy=ContextPolicy(max_single_tool_tokens=ceiling,unknown_context_tool_tokens=ceiling)
    budget=TurnBudget(total=258400,policy=policy) if reservation else lambda:ceiling
    delivery=install_result_delivery(runtime,budget=budget)
    try:
        raw=runtime.call('fixture.negative',{});before=deepcopy(runtime.store.get_call(raw.call_id))
        projected=delivery.project('fixture.negative',{},raw)
        assert delivery._wire_count(projected.to_dict()).value<=ceiling
        for summary in (projected.data['analytical_disposition'],projected.methodology['analytical_disposition']):
            assert summary['kind']=='aggregate_counterevidence'
            assert summary['relation_proposal_eligible'] is False
            assert summary['amount_or_requested_period_verified'] is False
        assert not governed._relation_follow_up(CONTEXT,'legacy.validate_join',projected.to_dict(),CAPABILITIES)
        assert runtime.store.get_call(raw.call_id)==before and calls==[{}]
    finally:runtime.store.close()
