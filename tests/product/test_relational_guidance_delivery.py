"""Relevant, authorized opportunities and real freshness survive progressive delivery."""
from copy import deepcopy
import json

import pytest

from harness.context import ContextPolicy, TurnBudget
from harness.context.results import _review_excerpt, install_result_delivery
from harness.core import Capability, Registry, Result, Runtime, StoreError


def guidance(alias='warehouse',namespace='app'):
    source=f'data://{alias}/{namespace}/records'
    target=f'data://{alias}/{namespace}/entities'
    compare={'name':'km_list','arguments':{'source':source,'target':target,'for_proposal':True,'format':'versioned'},
             'purpose':'compare_existing_relation','automatic':False}
    profile={'name':'profile_table','arguments':{'db':alias,'schema':namespace,'table':'records'},
             'purpose':'observe_candidate_grain','automatic':False,'source_reexecution_required':True}
    unrelated={'name':'validate_join','arguments':{'definition':{'source':'data://other/app/other','target':'data://other/app/more'}},
               'purpose':'unrelated','automatic':False}
    annotation={'name':'doc_lookup','arguments':{'db':'other','schema_name':'app','table_name':'other'},
                'purpose':'compare_existing_annotations','automatic':False}
    opportunity={'predicate_key':'a'*64,'relation_id':'b'*64,'relation_index':17,
        'source':source,'target':target,'keys':[{'source':'entity_id','target':'identifier'}],
        'source_role':'record','target_role':'entity',
        'relevance':{'basis':'exact_requested_subject','matched_resources':[source]},
        'feasibility':{'supported':True,'ready':False,'reason':'grain_hypothesis_required',
            'missing_grains':['source','target'],'catalog_state':'verified','data_freshness':'not_measured',
            'recheck_on_execution':True},
        'scope':{'semantic_scope':'binary_join_predicate_only','population_status':'unresolved',
                 'assurance':'binary_predicate_only'},
        'provenance':{'operation':'etl://observed/operations/related','provenance_ref':'artifact:bound'},
        'next_actions':[compare,profile],
        'definition_ref':{'path':'/methodology/review/relations/17/definition'}}
    opportunities={'schema_version':1,'status':'available','selection_basis':'authenticated_relational_request',
        'authority':'authenticated_request_and_authorized_catalogue','selected':[opportunity],
        'candidates':[opportunity],'deferred_count':0}
    review={'schema_version':1,'phase':'metadata','intent':{'kind':'documentation','empirical_required':False},
        'focus_subjects':[source],'relations':[], 'empirical_checks':[],
        'next_actions':[annotation,unrelated,compare,profile], 'relational_opportunities':opportunities}
    freshness={'schema_version':1,'state':'verified','evaluated_at':'2026-11-12T20:15:00Z',
        'data_freshness':'not_measured','source_scope_complete':True,'maintenance_enabled':True,
        'sources':[{'source':alias,'state':'verified','observations':[{'connector':alias,'state':'verified',
            'source_observed_at':'2025-01-01T00:00:00Z','authoritative_checked_at':'2026-11-12T20:10:00Z',
            'snapshot_id':'physical-snapshot','content_version':'c'*64,'max_age_seconds':900,
            'data_freshness':'not_measured'}]}]}
    return review,freshness


@pytest.mark.parametrize('ceiling',[4096,16384,32768])
@pytest.mark.parametrize('alias,namespace',[('warehouse','app'),('lakehouse','customer%20domain')])
def test_relevant_opportunities_freshness_and_exact_refs_remain_bounded_and_readable(ceiling,alias,namespace):
    review,freshness=guidance(alias,namespace)
    registry=Registry();calls=[]
    registry.register(Capability('source.observe','Observe metadata',lambda a,c:calls.append(a) or
        Result(data={'blob':'é漢字'*15000},methodology={'phase':'metadata','review':review,'catalog_freshness':freshness})))
    runtime=Runtime(registry)
    policy=ContextPolicy(max_single_tool_tokens=ceiling,unknown_context_tool_tokens=min(ceiling,16384))
    delivery=install_result_delivery(runtime,budget=TurnBudget(total=258400,policy=policy))
    try:
        raw=runtime.call('source.observe',{});before=deepcopy(runtime.store.get_call(raw.call_id))
        projected=delivery.project('source.observe',{},raw)
        assert delivery._wire_count(projected.to_dict()).value<=ceiling
        assert projected.delivery['complete'] is False
        method=projected.methodology
        assert method['catalog_freshness']['state']=='verified'
        assert method['catalog_freshness']['data_freshness']=='not_measured'
        assert method['catalog_freshness']['section']['path']=='/methodology/catalog_freshness'
        offered=method['review']['relational_opportunities']
        assert offered['status']=='available'
        assert offered['section']['path']=='/methodology/review/relational_opportunities'
        if ceiling>=16384:
            assert offered['selected_section']['path']=='/methodology/review/relational_opportunities/selected'
            chosen=offered['selected'][0]
            assert chosen['source']==review['focus_subjects'][0]
            assert chosen['keys']==review['relational_opportunities']['selected'][0]['keys']
            assert chosen['feasibility']['ready'] is False and chosen['feasibility']['recheck_on_execution'] is True
            assert chosen['feasibility']['reason']=='grain_hypothesis_required'
            assert method['review']['next_actions'][0]['name']=='km_list'
            assert method['review']['next_actions'][0]['section']['path']=='/methodology/review/next_actions/2'
        page=delivery.read({'result_id':raw.call_id,'view_sha256':projected.delivery['view_sha256'],
            'path':'/methodology/review/relational_opportunities/selected/0/keys'})
        assert page['content']==[{'source':'entity_id','target':'identifier'}]
        clocks=[delivery.read({'result_id':raw.call_id,
            'path':'/methodology/catalog_freshness/sources/0/observations/0/'+field})['content']
            for field in ('source_observed_at','authoritative_checked_at')]
        assert clocks[0]!=clocks[1]
        assert runtime.store.get_call(raw.call_id)==before and calls==[{}]
        runtime.grants=frozenset()
        with pytest.raises(StoreError) as denied:
            delivery.read({'result_id':raw.call_id,'path':'/methodology/review/relational_opportunities'})
        assert denied.value.code=='permission_denied'
    finally:runtime.store.close()


def test_action_order_uses_exact_requested_coordinates_without_global_tool_name_priority():
    review,_=guidance()
    review.pop('relational_opportunities')
    review['next_actions'].append({'name':'doc_lookup','arguments':{
        'db':'warehouse','schema_name':'app','table_name':'records'},'purpose':'current_subject'})
    preview=_review_excerpt(review,'/methodology/review',width=12)
    # Stable original order among relevant actions; no unrequested validation
    # or unrelated annotation can outrank the actual requested resource.
    assert [action['name'] for action in preview['next_actions']]==['km_list','profile_table']
    review['next_actions']=[review['next_actions'][0],review['next_actions'][-1]]
    assert _review_excerpt(review,'/methodology/review',width=6)['next_actions'][0]['purpose']=='current_subject'


def test_large_arguments_and_candidate_lists_keep_lossless_paths_without_executable_fragments():
    review,_=guidance()
    selected=review['relational_opportunities']['selected'][0]
    selected['next_actions'][0]['arguments']['definition']={'literal':'x'*10000}
    selected['keys']=[{'source':'s'*600,'target':'t'*600}]
    selected['feasibility']['large_receipt']={'payload':'y'*10000}
    before=deepcopy(review)
    preview=_review_excerpt(review,'/methodology/review',width=6)['relational_opportunities']['selected'][0]
    assert 'keys' not in preview and preview['keys_section']['path'].endswith('/selected/0/keys')
    assert preview['feasibility']['reason']=='grain_hypothesis_required'
    action=preview['next_actions'][0]
    assert 'arguments' not in action and action['requires_read_before_execution'] is True
    assert action['arguments_section']['path'].endswith('/selected/0/next_actions/0/arguments')
    assert 'xxxx' not in json.dumps(preview)
    assert review==before
