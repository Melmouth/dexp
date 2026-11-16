"""Requested writers survive large reviews; exact schema/action pages stay authorized."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest

from harness.context.results import install_result_delivery
from harness.core import Capability, Registry, Result, Runtime
from harness.data import DataService, Source
from harness.graph import Edge, GraphSnapshot, Node, Provenance
from harness.knowledge import KnowledgeContext, install_schema
from harness.product.methodology_limits import bound_review, encoded_size
from harness.product.methodology_observations import build_review
from harness.transports.mcp import make_server

from test_relational_opportunities import REQUEST, freshness, receipt, candidate
from test_methodology_review import MemoryStore, MethodologyReview


def setup(tmp_path):
    path=tmp_path/'source.sqlite3'
    with sqlite3.connect(path) as db:
        extra=','.join(f'field_{i:03} INTEGER' for i in range(198))
        for name,keys in [('events','row_id INTEGER,subject_id INTEGER'),('subjects','id INTEGER,label TEXT'),
                          ('report','row_id INTEGER,other_id INTEGER'),('other','id INTEGER,label TEXT'),
                          ('other_report','row_id INTEGER,other_id INTEGER')]:
            db.execute(f'CREATE TABLE {name}({keys},{extra})')
    data=DataService(tmp_path/'catalogue',[Source('business','sqlite',str(path))])
    data.refresh('business')
    with data._connect() as db:install_schema(db)
    provenance=Provenance('local-fixture',method='observed')
    writer='urn:opaque:A-writer';consumer='urn:opaque:Z-consumer'
    output='data://business/main/report'
    nodes=[Node(writer,'operation','writer',properties={'expression':
        "SELECT e.row_id,s.id FROM main.events e JOIN main.subjects s ON e.subject_id=s.id AND s.label<>'archived'",
        'language':'sql'},provenance=provenance),
        Node(consumer,'operation','consumer',properties={'expression':
        'SELECT r.row_id,o.id FROM main.report r JOIN main.other o ON r.other_id=o.id',
        'language':'sql'},provenance=provenance)]
    with data._connect() as db:
        for row in db.execute("SELECT * FROM resources WHERE source='business' AND kind='dataset'"):
            nodes.append(Node(row['id'],'dataset',row['name'],row['namespace'],
                {'columns':json.loads(row['columns_json'])},provenance))
    edges=[Edge('urn:fixture:edge'+str(i),source,target,kind,provenance=provenance) for i,(source,target,kind) in enumerate([
        ('data://business/main/events',writer,'reads'),('data://business/main/subjects',writer,'reads'),
        (writer,output,'writes'),(output,consumer,'reads'),('data://business/main/other',consumer,'reads'),
        (consumer,'data://business/main/other_report','writes')])]
    data.ingest(GraphSnapshot('business','operations-v1',(datetime.now(timezone.utc)+timedelta(seconds=1)).isoformat(),
        tuple(nodes),tuple(edges),complete=False).to_dict())
    ctx=KnowledgeContext('tenant','workspace','actor',frozenset({'business'}),
        frozenset({'source.sample','knowledge.consult'}),caller='model')
    registry=Registry()
    for name in ['describe_schema','profile_table','check_duplicates','validate_join','km_list']:
        registry.register(Capability('legacy.'+name,'Existing fixture action',lambda a,c:None))
    inspections=[]
    registry.register(Capability('legacy.etl_inspect_processor','Inspect exact opaque operation',
        lambda args,ctx:inspections.append(args['processor_id']) or {'operation_id':args['processor_id']},
        input_schema={'type':'object','properties':{'processor_id':{'type':'string'}},
                      'required':['processor_id'],'additionalProperties':False}))
    runtime=Runtime(registry);runtime.data_service=data
    authority=SimpleNamespace(config=SimpleNamespace(workspace=lambda key:key),
        bridge=SimpleNamespace(runtime=lambda workspace:runtime))
    return data,ctx,runtime,authority,writer,consumer,output,inspections


def observe(fixture, *, source_call_id='b'*32, arguments=None):
    data,ctx,runtime,authority,writer,consumer,output,_=fixture
    return build_review(authority,{'workspace_id':'workspace','current_user_request':REQUEST},
        'legacy.etl_get_sql',arguments or {'table':output},
        Result(data={'recorded':True},methodology={'catalog_freshness':freshness()}),ctx,
        can_propose=False,measured=False,phase='metadata',source_call_id=source_call_id)


def test_requested_output_writer_precedes_consumers_without_being_a_join_endpoint(tmp_path):
    fixture=setup(tmp_path);_,_,runtime,_,writer,consumer,output,_=fixture
    try:
        review=observe(fixture)
        assert review['focus_operations']==[writer]
        target=[item for item in review['relations'] if item['operation']==writer]
        assert target and all(output not in {item['definition']['source'],item['definition']['target']} for item in target)
        assert review['relational_opportunities']['selected'][0]['provenance']['operation']==writer
        assert encoded_size(review)>60000
        bounded=bound_review(review,encoded_size(review)-1,available={'etl_inspect_processor'})
        assert any(item['operation']==writer for item in bounded['relations'])
        assert next(item for item in bounded['relations'] if item['operation']==writer)['definition']==target[0]['definition']
        assert not any(item['operation']==consumer for item in bounded['relations'])
        frontier=next(item for item in bounded['frontier'] if item.get('operation')==consumer)
        assert frontier['next_action']['arguments']=={'processor_id':consumer}
        for relation in bounded['relations']:
            for grain in relation.get('grain_completion',[]):
                assert grain['resource'] in bounded['observed_schemas']
                assert len(grain['observed_columns'])==8 and not grain['observed_columns_complete']
                assert grain['observed_columns_ref']['result_id']=='b'*32
                assert len(bounded['observed_schemas'][grain['resource']]['columns'])==200
    finally:runtime.store.close()


def test_explicit_opaque_processor_focus_is_catalogue_resolved_not_uri_guessed(tmp_path):
    fixture=setup(tmp_path);_,_,runtime,_,writer,_,_,_=fixture
    try:assert observe(fixture,arguments={'processor_id':writer})['focus_operations']==[writer]
    finally:runtime.store.close()


def test_real_mcp_schema_ref_and_opaque_frontier_remain_lossless_without_source_reexecution(tmp_path):
    from mcp.shared.memory import create_connected_server_and_client_session
    fixture=setup(tmp_path);_,_,runtime,_,writer,consumer,output,inspections=fixture
    calls=[];captured=[]
    def handler(arguments,context):
        calls.append(arguments)
        review=observe(fixture,source_call_id=context.call_id)
        review=bound_review(review,encoded_size(review)-1,available={'etl_inspect_processor'})
        captured.append(review)
        return Result(data={'recorded':True},methodology={'phase':'metadata','review':review})
    runtime.registry.register(Capability('legacy.etl_get_sql','Observe local metadata',handler,
        input_schema={'type':'object','properties':{'table':{'type':'string'}},'required':['table']}))
    install_result_delivery(runtime,budget=lambda:16384)
    server=make_server(runtime)
    def decode(value):return value.structuredContent or json.loads(value.content[0].text)
    async def scenario():
        async with create_connected_server_and_client_session(server) as client:
            result=decode(await client.call_tool('etl_get_sql',{'table':output}))
            assert result['ok'];before=deepcopy(runtime.store.get_call(result['call_id']))
            relation=next(item for item in captured[0]['relations'] if item['operation']==writer)
            grain=relation['grain_completion'][0];ref=grain['observed_columns_ref']
            assert ref['result_id']==result['call_id']
            page=decode(await client.call_tool('harness_read_result',{**ref,'fields':['name'],'limit':200}))
            assert page['ok'] and len(page['data']['content'])==200 and page['data']['complete']
            assert page['data']['content'][-1]['name']=='field_197' and page['data']['source_reexecuted'] is False
            action=next(item['next_action'] for item in captured[0]['frontier'] if item.get('operation')==consumer)
            inspected=decode(await client.call_tool(action['name'],action['arguments']))
            assert inspected['ok'] and inspections==[consumer]
            assert runtime.store.get_call(result['call_id'])==before and calls==[{'table':output}]
            runtime.grants=frozenset()
            denied=decode(await client.call_tool('harness_read_result',{**ref,'limit':1}))
            assert not denied['ok'] and denied['error']['code']=='permission_denied'
            assert runtime.store.get_call(result['call_id'])==before and len(calls)==1
    try:asyncio.run(scenario())
    finally:runtime.store.close()


def test_documentary_opportunity_is_actionable_without_blocking_or_claiming_new_evidence():
    from harness.product.investigation_execution import prepared_actions
    item=receipt(candidate())
    controller=MethodologyReview(MemoryStore(),{'session_id':'s','task_id':'t','user_id':'a'},REQUEST)
    first=controller.evaluate([item],permissions={'source.sample'},available_tools={'km_list','harness_read_result'},preflight=True)
    assert first['decision']=='complete' and first['pending']==[]
    actions=list(prepared_actions(first))
    assert actions[0]['name']=='km_list'
    assert actions[0]['arguments']['source']=='data://business/main/encounters'
    second=controller.evaluate([item],permissions={'source.sample'},available_tools={'km_list','harness_read_result'},preflight=True)
    assert second['decision']=='complete'
    assert second['investigation_plan']['fingerprint']==first['investigation_plan']['fingerprint']
    assert not second['state']['business_correctness_certified']


def test_two_opportunities_keep_complete_distinct_server_actions_without_draft_rewrite():
    from harness.product.investigation_execution import prepared_actions
    from test_relational_opportunities import opportunities
    first,second=candidate(),candidate('visits','encounters')
    item=receipt(first)
    item['result']['methodology']['review'].update(relations=[first,second],
        relational_opportunities=opportunities([first,second]))
    controller=MethodologyReview(MemoryStore(),{'session_id':'s','task_id':'t','user_id':'a'},REQUEST)
    verdict=controller.evaluate([item],permissions={'source.sample'},available_tools={'km_list','harness_read_result'},preflight=True)
    actions=list(prepared_actions(verdict))
    assert verdict['decision']=='complete' and verdict['pending']==[]
    assert len(actions)==2 and all(action['name']=='km_list' for action in actions)
    assert {action['arguments']['source'] for action in actions}=={
        'data://business/main/encounters','data://business/main/visits'}
    serialized=json.dumps(actions)
    assert json.loads(serialized)==actions and 'tokens truncated' not in serialized


def test_same_predicate_in_distinct_operations_keeps_the_correct_schema_and_definition_reference():
    from harness.product.relational_opportunities import trim_opportunities
    from test_relational_opportunities import opportunities
    first,second=candidate(),candidate()
    first.update(operation='urn:opaque:first',population_scope_ref='first-scope')
    second.update(operation='urn:opaque:second',population_scope_ref='second-scope')
    value={'relations':[first,second],'relational_opportunities':opportunities([first,second])}
    value['relations']=[second]
    trim_opportunities(value)
    kept=value['relational_opportunities']['candidates']
    assert len(kept)==1 and kept[0]['provenance']['operation']=='urn:opaque:second'
    assert kept[0]['definition_ref']=='/methodology/review/relations/0/definition'


@pytest.mark.parametrize('width',[0,6,12])
def test_exact_focused_opaque_inspection_has_priority_over_an_unrelated_note(width):
    from harness.context.results import _review_excerpt
    operation='urn:opaque:writer'
    value={'focus_subjects':['data://business/main/report'],'focus_operations':[operation],
        'next_actions':[{'name':'doc_lookup','arguments':{'db':'business','schema_name':'main','table_name':'report'}},
                        {'name':'etl_inspect_processor','arguments':{'processor_id':operation}}]}
    preview=_review_excerpt(value,'/methodology/review',width=width)
    if width:assert preview['next_actions'][0]['arguments']=={'processor_id':operation}
    else:assert preview['next_actions_section']['path']=='/methodology/review/next_actions'
