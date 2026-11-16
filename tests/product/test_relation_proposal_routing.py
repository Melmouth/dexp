"""Measured partial coverage routes relation and note proposals independently."""
import asyncio
from contextlib import closing
from copy import deepcopy
import sqlite3
from types import SimpleNamespace

import pytest

from harness.clients import governed
from harness.core import Result
from harness.knowledge import knowledge_scope
from harness.product.tool_methodology import enrich
from test_join_methodology_mcp import decode, mcp_app  # noqa: F401
from test_tool_methodology import annotation, base_system, context, observed, system  # noqa: F401

CONTEXT={'knowledge_workflow':'governed','permissions':['knowledge.propose'],'role':'main'}
CAPABILITIES={'legacy.km_add':{'mcp_tool_name':'km_add','read_only':False},
              'legacy.validate_join':{'mcp_tool_name':'validate_join','read_only':True}}


@pytest.mark.parametrize('shared',[False,True])
def test_partial_valid_structure_proposes_by_bound_offer_after_independent_annotation(mcp_app,observed,shared):
    from mcp.shared.memory import create_connected_server_and_client_session
    app=mcp_app
    authority,store,data,binding,ctx,report=observed
    with closing(sqlite3.connect(data.sources['business'].location)) as db,db:
        db.execute('INSERT INTO orders VALUES(3)')
    if shared:store.share_session(binding['session_id'],'alice','bob','reader')
    async def scenario():
        async with create_connected_server_and_client_session(app.server) as client:
            measured=decode(await client.call_tool('validate_join',{'definition':report['definition']}))
            assert measured['ok'] is True and measured['data']['ok'] is False
            assert measured['data']['status']=='invalid'
            assert measured['data']['structural_validity']['status']=='valid'
            assert measured['data']['coverage']['status']=='partial'
            cap=measured['data']['capitalization']
            assert cap['eligible'] and cap['proposal_recommended_when_used_in_answer']
            assert cap['independent_of_annotation'] and cap['legacy_coverage_not_structure']
            assert cap['assistance_bound_to_validation']
            assert cap['assistance']['definition_revision']==measured['data']['relation_revision']
            assert measured['methodology']['capitalization']['relation']['eligible']
            action=cap['next_actions'][0]
            assert action['name']=='km_add' and set(action['arguments'])=={'assistance_id'}
            guidance=governed.after_tool(CONTEXT,'legacy.validate_join',{},measured,CAPABILITIES)
            assert 'statut legacy invalid reste inchangé' in guidance
            assert 'couverture reste partielle' in guidance and action['arguments']['assistance_id'] in guidance
            assert 'une note ne remplace pas une relation' in guidance
            assert 'aucun dépôt' not in guidance and 'nouvelle demande de go' in guidance
            # A separate business note does not consume the relation offer.
            current=context(authority,binding)
            note=annotation(authority.service('space'),current,'independent-note',
                'Les lignes sans fournisseur restent dans le reporting de commandes avec une jointure externe.')
            assert note['status']=='proposed'
            assert governed._relation_follow_up(CONTEXT,'legacy.validate_join',measured,CAPABILITIES)
            proposed=decode(await client.call_tool('km_add',{**action['arguments'],
                'runtime_context':{'idempotency_key':'prepared-partial-relation'}}))
            assert proposed['ok'] and proposed['data']['kind']=='relation'
            assert proposed['data']['status']=='proposed'
            saved=authority.service('space').get(proposed['data']['id'],context=context(authority,binding))
            definition=measured['data'].get('definition')
            if not isinstance(definition,dict) or definition.get('schema_version')!=1:
                delivery=measured['delivery']
                assert delivery['mode']=='progressive' and delivery['complete'] is False
                recovered=decode(await client.call_tool('harness_read_result',{
                    **delivery['read_arguments'],'path':'/data/definition'}))
                assert recovered['ok'] and recovered['data']['complete'] is True
                assert recovered['data']['source_reexecuted'] is False
                definition=recovered['data']['content']
            assert saved['content']==definition
            assert app.invocations.count('legacy.validate_join')==1
            assert saved['provenance']['support']['status']=='invalid'
            assert saved['provenance']['support']['coverage']['status']=='partial'
            assert saved['acceptance_status']=='proposed' and saved['certification_status']=='none'
    asyncio.run(scenario())
    with authority.service('space')._db(context(authority,binding)) as db:
        kinds=[row[0] for row in db.execute('SELECT kind FROM knowledge_objects ORDER BY kind')]
        assert kinds==['annotation','relation']
        assert db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0]==2
    assert app.runtime.store._connection.execute('SELECT count(*) FROM action_authorizations').fetchone()[0]==0


@pytest.mark.parametrize('change',['outer_failure','outer_error','data_error','unbound_revision','unbound_offer',
    'not_eligible','not_recommended','not_announced','read_only_tool','no_permission','subagent','wrong_tool'])
def test_client_routes_only_exact_eligible_bound_offer_with_current_permission(observed,change):
    authority,_,_,binding,_,report=observed
    result=enrich(authority,binding,'legacy.validate_join',{},Result(data=report),SimpleNamespace(call_id='offered'))
    value=result.to_dict();ctx=deepcopy(CONTEXT);capabilities=deepcopy(CAPABILITIES);name='legacy.validate_join'
    if change=='outer_failure':value['ok']=False
    elif change=='outer_error':value['error']={'code':'unsupported_condition'}
    elif change=='data_error':value['data']['error']={'code':'unsupported_condition'}
    elif change=='unbound_revision':value['data']['capitalization']['assistance']['definition_revision']='different'
    elif change=='unbound_offer':value['data']['capitalization']['next_actions'][0]['arguments']={'assistance_id':'different'}
    elif change=='not_eligible':value['data']['capitalization']['eligible']=False
    elif change=='not_recommended':value['data']['capitalization']['proposal_recommended_when_used_in_answer']=False
    elif change=='not_announced':capabilities={}
    elif change=='read_only_tool':capabilities['legacy.km_add']['read_only']=True
    elif change=='no_permission':ctx['permissions']=[]
    elif change=='subagent':ctx['role']='subagent'
    else:name='legacy.profile_table'
    assert governed._relation_follow_up(ctx,name,value,capabilities,catalog_complete=True)==''


def test_incomplete_or_failed_measurement_never_becomes_an_eligible_relation(observed):
    authority,_,data,binding,ctx,report=observed
    definition=deepcopy(report['definition']);definition['target_grain']=[]
    with knowledge_scope(ctx):incomplete=data.relationships.validate(definition=definition)
    result=enrich(authority,binding,'legacy.validate_join',{},Result(data=incomplete),SimpleNamespace(call_id='incomplete'))
    assert not result.data['capitalization']['eligible']
    assert not result.data['capitalization']['proposal_recommended_when_used_in_answer']
    assert not result.data['capitalization']['next_actions']
    failed=deepcopy(report);failed['error']={'code':'unsupported_condition'}
    result=enrich(authority,binding,'legacy.validate_join',{},Result(data=failed),SimpleNamespace(call_id='failed'))
    assert not result.data['capitalization']['eligible'] and not result.data['capitalization']['next_actions']
    denied=enrich(authority,{**binding,'role':'subagent'},'legacy.validate_join',{},Result(data=report),SimpleNamespace(call_id='delegated'))
    assert not denied.data['capitalization']['eligible'] and not denied.data['capitalization']['next_actions']


def test_already_known_relation_does_not_recommend_another_proposal(observed):
    authority,_,_,binding,ctx,report=observed
    first=enrich(authority,binding,'legacy.validate_join',{},Result(data=report),SimpleNamespace(call_id='prepared'))
    item=authority.service('space').propose_assisted(first.data['capitalization']['assistance']['assistance_id'],
        idempotency_key='relation',context=ctx)
    assert item['kind']=='relation'
    again=enrich(authority,binding,'legacy.validate_join',{},Result(data=report),SimpleNamespace(call_id='reused-measurement'))
    assert again.data['capitalization']['status']=='already_known'
    assert not again.data['capitalization']['eligible']
    assert not again.data['capitalization']['proposal_recommended_when_used_in_answer']
    assert not again.data['capitalization']['next_actions']


def test_partial_catalogue_requests_only_missing_proposal_contract_for_bound_offer(observed):
    authority,_,_,binding,_,report=observed
    result=enrich(authority,binding,'legacy.validate_join',{},Result(data=report),SimpleNamespace(call_id='offered'))
    guidance=governed._relation_follow_up(CONTEXT,'legacy.validate_join',result.to_dict(),{},catalog_complete=False)
    assert 'harness_capabilities' in guidance and '"names":["km_add"]' in guidance
    assert 'partiellement inspecté' in guidance
    assert 'km_add{' not in guidance
    assert governed._relation_follow_up(CONTEXT,'legacy.validate_join',result.to_dict(),{},catalog_complete=True)==''


def test_prefinal_and_policy_keep_relation_and_annotation_routing_independent():
    for message in (governed.prefinal(CONTEXT),governed.guidance(CONTEXT),governed.policy(CONTEXT)):
        assert 'une note ne remplace pas une relation' in message
        assert 'assistance_id' in message
    assert 'aucun dépôt pour les remplacer' in governed.prefinal(CONTEXT)
    assert 'nouvelle demande de go' not in governed.prefinal({**CONTEXT,'permissions':[]})
