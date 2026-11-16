"""Negative controls stay evidence; genuine relationships keep the normal KM path."""
from contextlib import closing
from copy import deepcopy
from types import SimpleNamespace
import json
import sqlite3

import pytest

from harness.core import Capability, Registry, Result
from harness.knowledge import knowledge_scope
from harness.product.methodology_intent import classify_intent
from harness.product.methodology_review import MethodologyReview
from harness.product.methodology_sql import inspect_statement, predicate_key
from harness.product.tool_methodology import enrich
from harness.relations.analytical_use import analytical_disposition, source_multiplicity_observed

from test_tool_methodology import system, observed  # noqa: F401
from test_knowledge_authority import system as base_system  # noqa: F401
from test_methodology_review import rig, record, TOOLS  # noqa: F401


SUM='Quel montant total retenir en juin 2026 et quels risques de jointure ?'


@pytest.fixture
def fanout(observed):
    authority,store,data,binding,ctx,old=observed
    with closing(sqlite3.connect(data.sources['business'].location)) as db,db:
        db.execute('ALTER TABLE orders ADD COLUMN join_key INTEGER DEFAULT 1')
        db.execute('ALTER TABLE suppliers ADD COLUMN join_key INTEGER DEFAULT 1')
    data.refresh('business')
    registry=Registry()
    for name in ('doc_lookup','doc_add','validate_join','km_add'):
        registry.register(Capability('legacy.'+name,'Declared local test capability',lambda _a,_c:None))
    authority.bridge.runtime=lambda _workspace:SimpleNamespace(data_service=data,registry=registry)
    definition={**old['definition'],'keys':[{'source':'join_key','target':'join_key'}],
        'cardinality':'N:M'}
    with knowledge_scope(ctx):report=data.relationships.validate(definition=definition)
    assert report['status']=='valid' and report['observed_cardinality']=='N:M'
    assert report['measurements']['source_matches']['max_matches']==2
    return authority,store,data,binding,ctx,report


def measured_record(report, *, status='validated', cap=None):
    definition=report['definition']
    return record('validate_join',phase='observation',data={**deepcopy(report),
        'capitalization':cap or {'status':'prepared','eligible':True,'assistance':{
            'next_action':{'name':'km_add','arguments':{'assistance_id':'old-offer'}}}}},
        args={'definition':definition},review={'focus_subjects':[definition['source']],
            'relations':[{'predicate_key':predicate_key(definition),'status':status,
                'definition':definition,'next_actions':[{'name':'validate_join','arguments':{'definition':definition}}]}]})


@pytest.mark.parametrize('missing_grains',[True,False])
def test_sum_countercontrol_keeps_measurements_without_grain_repair_or_relation_offer(fanout,missing_grains):
    authority,_,data,binding,ctx,report=fanout
    definition=deepcopy(report['definition']);definition['cardinality']='unknown'
    if missing_grains:definition.update(source_grain=[],target_grain=[])
    with knowledge_scope(ctx):report=data.relationships.validate(definition=definition)
    original=deepcopy(report)
    current={**binding,'methodology_intent':classify_intent(SUM)}
    result=enrich(authority,current,'legacy.validate_join',{'definition':definition},Result(data=report),
        SimpleNamespace(call_id='c'*32,run_id='d'*32))
    assert result.ok is True and result.data['status']==original['status']
    assert result.data['measurements']==original['measurements']
    assert result.methodology['phase']=='observation'
    assert result.data['analytical_disposition']['kind']=='aggregate_counterevidence'
    assert result.methodology['analytical_disposition']['relation_proposal_eligible'] is False
    assert result.data['capitalization']['eligible'] is False
    assert result.data['capitalization']['next_actions']==[]
    relations=result.methodology['review']['relations']
    assert relations and all(x['status']=='counterevidence' and x['next_actions']==[] for x in relations)
    assert not any(x.get('action')=='declare_grain' for x in result.methodology['next_actions'])
    warning=result.methodology['review']['annotation_review']
    assert warning['candidate']['kind']=='measured_row_multiplicity'
    assert warning['candidate']['suggested_category']=='warning'
    assert any(x['name']=='doc_lookup' and x['arguments']['for_proposal'] for x in warning['next_actions'])
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_assistance').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==0


def test_genuine_many_to_many_still_has_assisted_and_direct_km_paths(fanout):
    authority,_,_,binding,ctx,report=fanout
    question=classify_intent('Vérifie les jointures entre commandes et fournisseurs.')
    result=enrich(authority,{**binding,'methodology_intent':question},'legacy.validate_join',
        {'definition':report['definition']},Result(data=report),SimpleNamespace(call_id='e'*32,run_id='f'*32))
    assert 'analytical_disposition' not in result.data  # No added positive-safety claim.
    offer=result.data['capitalization']['assistance']
    _,item=authority.intercept(binding,'legacy.km_add',{'assistance_id':offer['assistance_id']},'legitimate-nm')
    assert item['kind']=='relation' and item['content']['cardinality']=='N:M' and item['status']=='proposed'
    direct=deepcopy(report['definition']);direct['name']='Autre relation multiple explicitement documentée'
    handled,other=authority.intercept(binding,'legacy.km_add',{'definition':direct},'direct-nm')
    assert handled and other['kind']=='relation'


@pytest.mark.parametrize('missing_grains',[True,False])
def test_review_recomputes_negative_use_from_receipt_even_with_old_prepared_offer(rig,fanout,missing_grains):
    _,_,_,_,_,report=fanout
    report=deepcopy(report)
    if missing_grains:report['definition'].update(source_grain=[],target_grain=[])
    negative=measured_record(report,status='unresolved' if missing_grains else 'validated')
    first=rig.controller(SUM).evaluate([negative],permissions=['knowledge.propose'],available_tools=TOOLS)
    kinds={x['kind'] for x in first['pending']}
    assert not kinds & {'grain_completion','relation_check','relation_proposal'}
    assert 'empirical' in kinds  # Physical fan-out alone does not measure June amounts.
    assert first['state']['coverage']['amount'] is False
    assert first['state']['empirical_observed'] is False
    assert any(x['kind']=='aggregate_counterevidence' for x in first['state']['analytical_dispositions'].values())
    # New controller after a restart, same authorized journal, changed user context.
    frozen=json.loads(json.dumps([negative]))
    documentary=rig.controller('Décris la structure documentaire des relations.').evaluate(
        frozen,permissions=['knowledge.propose'],available_tools=TOOLS)
    assert documentary['state']['empirical_required'] is False
    assert all(x['kind']!='aggregate_counterevidence' for x in documentary['state']['analytical_dispositions'].values())
    if not missing_grains:
        assert any(x['kind']=='relation_proposal' for x in documentary['advisory'])
        assert documentary['decision'] == 'complete'


def test_counterevidence_does_not_discharge_period_or_an_unrelated_source(rig,fanout):
    *_,report=fanout
    negative=measured_record(report)
    unrelated=record('execute_sql',phase='observation',args={'db':'elsewhere','sql':
        "SELECT SUM(amount) FROM main.orders WHERE order_date >= '2026-06-01' AND order_date < '2026-07-01'"},
        review={'focus_subjects':['data://elsewhere/main/orders'],'statement_observations':[
            inspect_statement("SELECT SUM(amount) FROM main.orders WHERE order_date >= '2026-06-01' AND order_date < '2026-07-01'",
                tables={('','main','orders'):'data://elsewhere/main/orders'},dialect='sqlite')]})
    result=rig.controller(SUM).evaluate([negative,unrelated],available_tools=TOOLS)
    # The real negative report remains bound to its own datasets and entire snapshot.
    assert all(x['amount_or_requested_period_verified'] is False for x in result['state']['analytical_dispositions'].values())
    assert not any(x['kind'] in {'grain_completion','relation_proposal'} for x in result['pending'])


@pytest.mark.parametrize('changed',['no_snapshot','no_counts','only_target','zero_rows','flag_only'])
def test_multiplicity_requires_actual_directional_source_measurement(fanout,changed):
    *_,report=fanout
    report=deepcopy(report)
    if changed=='no_snapshot':report['source_state'].pop('read_snapshot')
    elif changed=='no_counts':report['measurements']['source_matches'].pop('multi_match_rows')
    elif changed=='only_target':report['aggregation_safety']['source_rows_multiplied']=False
    elif changed=='zero_rows':report['measurements']['source_matches']['rows']=0
    else:report['measurements']={}
    assert source_multiplicity_observed(report) is False
    assert analytical_disposition(report,classify_intent(SUM))['kind']!='aggregate_counterevidence'


@pytest.mark.parametrize('reverse',[False,True])
def test_one_to_many_and_many_to_one_keep_sum_capitalization(fanout,rig,reverse):
    authority,_,data,binding,ctx,report=fanout
    # Two invoices may share one dimension key; sums on the fact endpoint
    # remain a legitimate question in either orientation of the same relation.
    with closing(sqlite3.connect(data.sources['business'].location)) as db,db:
        db.execute('UPDATE orders SET join_key=id')
    data.refresh('business')
    definition=deepcopy(report['definition']);definition['cardinality']='unknown'
    if reverse:
        definition['source'],definition['target']=definition['target'],definition['source']
    with knowledge_scope(ctx):report=data.relationships.validate(definition=definition)
    assert report['aggregation_safety']['source_rows_multiplied'] is (not reverse)
    assert report['aggregation_safety']['target_rows_repeated'] is reverse
    result=enrich(authority,{**binding,'methodology_intent':classify_intent(SUM)},'legacy.validate_join',
        {'definition':definition},Result(data=report),SimpleNamespace(call_id='a'*32,run_id='b'*32))
    assert 'analytical_disposition' not in result.data
    assert result.data['capitalization']['status']=='prepared'
    assert result.data['capitalization']['proposal_recommended_when_used_in_answer'] is True
    current=measured_record(result.data)
    current['result']['methodology']['review']=result.methodology['review']
    decision=rig.controller(SUM).evaluate([current],permissions=['knowledge.propose'],available_tools=TOOLS)
    assert any(x['kind']=='relation_proposal' for x in decision['pending'])


def test_counterevidence_survives_ten_thousand_token_delivery_without_reexecution(fanout,tmp_path):
    from harness.core import Runtime
    from harness.context.results import install_result_delivery
    authority,_,_,binding,_,report=fanout
    value=enrich(authority,{**binding,'methodology_intent':classify_intent(SUM)},'legacy.validate_join',
        {'definition':report['definition']},Result(data=report),SimpleNamespace(call_id='c'*32,run_id='d'*32))
    value.data['large_sample']='diagnostic mesuré '*10000
    registry=Registry();calls=[]
    registry.register(Capability('local.relation','Measured local receipt',lambda _a,_c:calls.append(1) or value))
    runtime=Runtime(registry,':memory:')
    try:
        raw=runtime.call('local.relation',{})
        delivery=install_result_delivery(runtime,budget=lambda:10000)
        before=runtime.store.get_call(raw.call_id)
        projected=delivery.project('local.relation',{},raw)
        assert delivery._wire_count(projected.to_dict()).value<=10000
        assert projected.methodology['analytical_disposition']['kind']=='aggregate_counterevidence'
        assert projected.methodology['analytical_disposition']['relation_proposal_eligible'] is False
        assert 'declare_grain' not in json.dumps(projected.to_dict())
        assert runtime.store.get_call(raw.call_id)==before
        assert calls==[1]
    finally:runtime.store.close()


def test_no_advertised_tool_does_not_invent_an_annotation_action(fanout):
    authority,_,data,binding,_,report=fanout
    authority.bridge.runtime=lambda _workspace:SimpleNamespace(data_service=data,registry=Registry())
    result=enrich(authority,{**binding,'methodology_intent':classify_intent(SUM)},'legacy.validate_join',
        {'definition':report['definition']},Result(data=report),SimpleNamespace(call_id='c'*32,run_id='d'*32))
    assert result.methodology['next_actions']==[]
    assert result.methodology['review']['annotation_review']['candidate']['suggested_category']=='warning'
    assert result.methodology['review']['annotation_review']['next_actions']==[]


def test_legacy_column_pair_negative_control_does_not_need_an_entity_grain(fanout,tmp_path):
    from harness.compat.relationships import CanonicalRelationships
    authority,_,data,binding,ctx,_=fanout
    arguments={'db':'business','source_schema':'main','source_table':'orders','source_column':'join_key',
        'target_schema':'main','target_table':'suppliers','target_column':'join_key'}
    with knowledge_scope(ctx):
        raw=CanonicalRelationships(data,tmp_path/'public',tmp_path/'state').call('validate_join',arguments)
    assert raw.ok and raw.data['structural_validity']['status']=='incomplete'
    assert raw.data['definition']['provenance']['ref']=='legacy.validate_join:column_pair'
    result=enrich(authority,{**binding,'methodology_intent':classify_intent(SUM)},'legacy.validate_join',
        arguments,raw,SimpleNamespace(call_id='1'*32,run_id='2'*32))
    assert result.data['status']=='incomplete' and result.ok
    assert result.data['analytical_disposition']['kind']=='aggregate_counterevidence'
    assert result.methodology['review']['relations'][0]['next_actions']==[]
    assert result.data['methodology']['next_actions'][0]['name']=='doc_lookup'


def test_cardinality_violation_remains_an_observed_negative_measurement(fanout):
    authority,_,data,binding,ctx,report=fanout
    definition={**report['definition'],'cardinality':'N:1'}
    with knowledge_scope(ctx):report=data.relationships.validate(definition=definition)
    assert report['structural_validity']['status']=='invalid'
    assert any(x['code']=='cardinality_exceeded' for x in report['violations'])
    result=enrich(authority,{**binding,'methodology_intent':classify_intent(SUM)},'legacy.validate_join',
        {'definition':definition},Result(data=report),SimpleNamespace(call_id='3'*32,run_id='4'*32))
    assert result.ok and result.data['status']=='invalid' and result.data['ok'] is False
    assert result.data['analytical_disposition']['kind']=='aggregate_counterevidence'
    assert result.data['capitalization']['eligible'] is False


def test_empty_or_zero_match_population_does_not_manufacture_counterevidence(fanout):
    *_,report=fanout
    report=deepcopy(report)
    for side in ('source_matches','target_matches'):
        report['measurements'][side].update(rows=0,multi_match_rows=0,max_matches=0,joined_rows=0)
    assert analytical_disposition(report,classify_intent(SUM))['kind']!='aggregate_counterevidence'
