"""Recipe gates cannot turn synthetic provider responses into live qualification."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
import time
import tools.qualify_methodology_behavior as recipe

import pytest

from tools.qualify_methodology_behavior import (
    GateError, hook_denials, inspect_knowledge, inspect_turn, isolation_receipt, matches_observation, native_failures,
    native_session_from_task,prepare_fixture,
)


def event(kind,**payload):
    return {'type':kind,'payload':payload}


def turn():
    return [event('model.selection',effective={'status':'confirmed','model_id':'gpt-6.1-sol',
            'model_options':{'reasoning_effort':'medium'}}),
        event('tool.completed',name='execute_sql',server='harness'),
        event('assistant.final',text='Le montant est de 95.')]


@pytest.mark.parametrize('change,code',[
    ('no_final','final_answer_missing'),('wrong_model','effective_model_not_confirmed'),
    ('wrong_effort','effective_effort_not_confirmed'),('unexpected_failure','unexpected_tool_failure'),
    ('transport_failure','unexpected_tool_failure'),('extra_server','second_mcp_server_observed'),
    ('consent','unexpected_approval_request'),
])
def test_turn_gate_rejects_actual_contract_failures(change,code):
    values=turn()
    if change=='no_final':values.pop()
    elif change=='wrong_model':values[0]['payload']['effective']['model_id']='different'
    elif change=='wrong_effort':values[0]['payload']['effective']['model_options']['reasoning_effort']='low'
    elif change=='unexpected_failure':values.append(event('tool.failed',code='execution_failed'))
    elif change=='transport_failure':values.append(event('tool.completed',error=True,status='failed'))
    elif change=='extra_server':values[1]['payload']['server']='second-server'
    else:values.append(event('consent.requested'))
    with pytest.raises(GateError,match=code):inspect_turn(values,requested_model='gpt-6.1-sol',effort='medium')


def test_explicit_recoverable_failure_is_bounded_and_never_hidden():
    values=turn()+[event('tool.failed',code='invalid_arguments')]
    result=inspect_turn(values,requested_model='gpt-6.1-sol',effort='medium',expected_error_codes=['invalid_arguments'])
    assert result['tool_failure_codes']=={'invalid_arguments':1}
    values.append(event('tool.failed',code='invalid_arguments'))
    with pytest.raises(GateError,match='unexpected_tool_failure'):
        inspect_turn(values,requested_model='gpt-6.1-sol',effort='medium',expected_error_codes=['invalid_arguments'])


def test_offline_fixture_has_a_separate_reconciled_oracle_and_no_model(tmp_path):
    root=tmp_path/'fixture'
    observed=prepare_fixture(root)
    assert observed=={'before':[4,95],'left_complete':[4,95,2],'key_only':[7,190]}
    oracle=json.loads((root/'operator-oracle.json').read_text())
    assert oracle['scope']=='deterministic_source_fixture_only_no_native_inference'
    assert oracle['provenance']['fixture_sha256']==hashlib.sha256((root/'source.sqlite3').read_bytes()).hexdigest()
    with pytest.raises(GateError,match='fixture_target_must_be_new'):prepare_fixture(root)


def test_neutral_source_fixture_is_queryable_through_actual_unique_mcp(tmp_path):
    import asyncio
    from mcp.shared.memory import create_connected_server_and_client_session
    from harness.compat import LegacyBridge
    from harness.core import Registry,Runtime
    from harness.data import DataService,Source
    from harness.transports.mcp import make_server
    root=tmp_path/'fixture';expected=prepare_fixture(root)
    source=root/'source.sqlite3';before=hashlib.sha256(source.read_bytes()).hexdigest()
    service=DataService(tmp_path/'catalog',[Source('qa','sqlite',str(source))]);service.refresh('qa')
    registry=Registry();LegacyBridge(tmp_path/'workspace',data_service=service).register(registry)
    runtime=Runtime(registry,tmp_path/'runtime.sqlite3',grants=('legacy',))
    sql=json.loads((root/'operator-oracle.json').read_text())['oracle_queries']
    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime)) as client:
            for label,query in sql.items():
                response=await client.call_tool('execute_sql',{'db':'qa','sql':query})
                result=response.structuredContent or json.loads(response.content[0].text)
                assert result['ok'] is True and result['evidence_ids']
                data=result['data']
                assert data['format']=='tool_result' and data['tool']=='execute_sql'
                assert data['status']=='completed' and len(data['blocks'])==1
                block=data['blocks'][0]
                assert block['status']=='completed' and block['total']==1 and block['truncated'] is False
                assert len(block['columns'])==len(expected[label])
                assert block['rows']==[expected[label]]
    try:asyncio.run(scenario())
    finally:runtime.store.close()
    assert hashlib.sha256(source.read_bytes()).hexdigest()==before


def test_equivalent_announced_tools_can_satisfy_a_source_oracle_without_prescribing_a_path():
    observations=[{'capability':'data.query','result':{'ok':True,'data':{'rows':[[4,95]]}}}]
    claim={'alternatives':[
        {'capability':'legacy.execute_sql','path':['data','text'],'pattern':r'4\t95'},
        {'capability':'data.query','path':['data','rows'],'equals':[[4,95]]}]}
    assert matches_observation(observations,claim)
    observations[0]['result']['data']['rows']=[[4,190]]
    assert not matches_observation(observations,claim)


@pytest.mark.parametrize("value,kind,valid", [(95, "int", True), ("95.00", "Decimal", True),
    ("95.00", "str", False), ("95 in the presentation", "str", False), (True, "bool", False),
    ("NaN", "Decimal", False)])
def test_typed_source_oracle_requires_real_scalar_and_backend_numeric_type(value, kind, valid):
    observation = [{"capability": "legacy.execute_sql", "result": {"ok": True, "data": {
        "format": "tool_result", "family": "query", "blocks": [{"status": "completed", "truncated": False,
            "columns": ["amount"], "column_types": [kind], "rows": [[value]]}],
        "text": "The answer is95 but prose must not satisfy the oracle.",
    }}}]
    expected = {"capability": "legacy.execute_sql", "typed_table_fact": {"value": 95, "column_pattern": "amount"}}
    assert matches_observation(observation, expected) is valid
    observation[0]["result"]["data"]["blocks"][0]["truncated"] = True
    assert not matches_observation(observation, expected)


def test_hook_denials_and_catalog_failures_are_counted_even_without_runtime_call(tmp_path):
    journal=tmp_path/'hooks.sqlite3';native='01a1c526-3aa9-7100-9cb0-8bcb25744233'
    session=hashlib.sha256(native.encode()).hexdigest()
    with sqlite3.connect(journal) as db:
        db.execute('CREATE TABLE events(id INTEGER,client TEXT,session TEXT,event TEXT,status TEXT,created_at REAL)')
        db.executemany('INSERT INTO events VALUES(?,?,?,?,?,?)',[
            (1,'codex',session,'UserPromptSubmit','observed',5),
            (2,'codex',session,'PreToolUse','denied',6),
            (3,'codex',session,'PostToolUse','mcp_failed',7),
            (4,'codex',session,'PostToolUse','mcp_catalog_pending',8)])
    assert hook_denials(journal,native,4)==[{'event':'PreToolUse','status':'denied'},
        {'event':'PostToolUse','status':'mcp_failed'}]
    with pytest.raises(GateError,match='native_hook_observation_missing'):hook_denials(journal,native,9)


def test_native_rejects_are_diagnosed_without_copying_their_private_body(tmp_path):
    native='01a1c526-3aa9-7100-9cb0-8bcb25744233';root=tmp_path/'native'
    folder=root/'sessions/2026/11/10';folder.mkdir(parents=True)
    trace=folder/f'rollout-2026-11-10T12-09-39-{native}.jsonl'
    rows=[{'timestamp':'2026-11-10T12:00:00Z','type':'response_item','payload':{'type':'function_call','name':'search_columns','call_id':'a'}},
        {'timestamp':'2026-11-10T12:00:01Z','type':'response_item','payload':{'type':'function_call_output','call_id':'a',
            'output':'Tool call blocked by PreToolUse hook: PRIVATE-MESSAGE'}}]
    trace.write_text(''.join(json.dumps(row)+'\n' for row in rows))
    result=native_failures(root,native,0)
    assert result==[{'code':'native_tool_rejected','tool':'search_columns'}]
    assert 'PRIVATE-' not in json.dumps(result)
    with pytest.raises(GateError,match='native_trace_unavailable'):native_failures(root,'different',0)


def test_native_continuity_without_new_tools_is_valid_and_never_forces_ritual_calls(tmp_path):
    native='01a1c526-3aa9-7100-9cb0-8bcb25744233';root=tmp_path/'native'
    folder=root/'sessions/2026/11/10';folder.mkdir(parents=True)
    trace=folder/f'rollout-2026-11-10T12-09-39-{native}.jsonl'
    trace.write_text(json.dumps({'timestamp':'2026-11-10T12:00:00Z','type':'response_item',
        'payload':{'type':'message','role':'assistant','content':[]}})+'\n')
    assert native_failures(root,native,0)==[]


def test_native_timing_envelope_does_not_hide_typed_runtime_errors(tmp_path):
    native='01a1c526-3aa9-7100-9cb0-8bcb25744233';root=tmp_path/'native'
    folder=root/'sessions/2026/11/10';folder.mkdir(parents=True)
    rows=[{'timestamp':'2026-11-10T12:00:00Z','type':'response_item','payload':{
        'type':'function_call','name':'validate_join','call_id':'a'}},
        {'timestamp':'2026-11-10T12:00:01Z','type':'response_item','payload':{
            'type':'function_call_output','call_id':'a','output':'Wall time: 0.1 seconds\nOutput:\n'+json.dumps({
                'ok':False,'error':{'code':'invalid_arguments','message':'PRIVATE-DIAGNOSTIC'}})}}]
    (folder/f'rollout-2026-11-10T12-09-39-{native}.jsonl').write_text(''.join(json.dumps(row)+'\n' for row in rows))
    assert native_failures(root,native,0)==[{'code':'invalid_arguments','tool':'validate_join'}]


def test_isolation_is_bound_to_config_and_cannot_overlap_production(tmp_path):
    root=tmp_path/'qa';root.mkdir();config=root/'server.json';state=root/'state';state.mkdir()
    config.write_text(json.dumps({'state':str(state)}))
    receipt={'schema_version':1,'kind':'methodology_behavior_isolation','state_root':str(root),
        'config_path':str(config),'config_sha256':hashlib.sha256(config.read_bytes()).hexdigest(),
        'runtime_journal':str(root/'runtime.sqlite3'),'production_state_roots':[str(tmp_path/'production')],
        'expires_at':time.time()+60,'base_url':'http://127.0.0.1:18790','workspace_id':'qa',
        'actor_user_id':'qa-actor','account_id':'account','provider_instance_id':'native'}
    marker=root/'methodology-isolation.json';marker.write_text(json.dumps(receipt))
    assert isolation_receipt(marker)['workspace_id']=='qa'
    receipt['production_state_roots']=[str(tmp_path)];marker.write_text(json.dumps(receipt))
    with pytest.raises(GateError,match='qualification_overlaps_production'):isolation_receipt(marker)
    receipt['production_state_roots']=[str(tmp_path/'production')];marker.write_text(json.dumps(receipt))
    config.write_text(json.dumps({'state':'changed'}))
    with pytest.raises(GateError,match='isolation_configuration_changed'):isolation_receipt(marker)


def test_proposal_gate_requires_complete_relation_not_just_an_annotation():
    note={'kind':'annotation','status':'proposed','certification_status':'none','category':'warning',
        'content':'Le rapprochement par identifiant seul multiplie les montants.','scope':{'resource':'data://qa/main/orders'}}
    oracle={'annotations':[{'category':'warning','scope':note['scope'],'patterns':['identifiant seul','multiplie']}],
        'relations':[{'schema_version':1,'source':'data://qa/main/orders','target':'data://qa/main/suppliers',
            'keys':[{'source':'supplier_id','target':'supplier_id'},{'source':'organization_id','target':'organization_id'}],
            'source_grain':['order_id'],'target_grain':['supplier_sk'],'cardinality':'N:1',
            'conditions':{'deleted':False},'temporal':{'end_inclusive':False}}]}
    with pytest.raises(GateError,match='complete_reusable_relation_missing'):inspect_knowledge([note],oracle)
    relation={'kind':'relation','status':'proposed','certification_status':'none','content':deepcopy(oracle['relations'][0])}
    inspect_knowledge([note,relation],oracle)
    relation['content']['keys'].pop()
    with pytest.raises(GateError,match='complete_reusable_relation_missing'):inspect_knowledge([note,relation],oracle)


def test_native_identity_is_read_only_from_exact_qa_task_binding(tmp_path):
    state=tmp_path/'state';state.mkdir();config=tmp_path/'server.json';config.write_text(json.dumps({'state':str(state)}))
    path=state/'product.sqlite3';native='01a1c526-3aa9-7100-9cb0-8bcb25744233'
    with sqlite3.connect(path) as db:
        db.executescript('CREATE TABLE tasks(id,session_id,user_id,binding_id);CREATE TABLE sessions(id,workspace_id);'
            'CREATE TABLE native_session_state(binding_id,native_session_id);')
        db.execute('INSERT INTO sessions VALUES(?,?)',('s','qa'))
        db.execute('INSERT INTO tasks VALUES(?,?,?,?)',('t','s','alice','b'))
        db.execute('INSERT INTO native_session_state VALUES(?,?)',('b',native))
    receipt={'config_path':str(config),'state_root':str(tmp_path),'actor_user_id':'alice','workspace_id':'qa'}
    before=path.read_bytes()
    assert native_session_from_task(receipt,'t','s')==native
    for field,value in [('actor_user_id','bob'),('workspace_id','other')]:
        with pytest.raises(GateError,match='native_session_observation_missing'):
            native_session_from_task({**receipt,field:value},'t','s')
    assert path.read_bytes()==before


@pytest.mark.parametrize('collect_all,submitted',[(False,1),(True,2)])
def test_recipe_collects_independent_failures_and_never_whitens_failed_first_turn(tmp_path,monkeypatch,collect_all,submitted):
    class Response:
        def __init__(self,value):self.value=value
        def json(self):return self.value
        def raise_for_status(self):pass
    class Client:
        count=0
        def get(self,path,params=None):
            if path.endswith('/status'):return Response({'deployment_mode':'private_local_demo'})
            if path.endswith('/me'):return Response({'user_id':'alice','workspaces':[{'id':'qa','permissions':['knowledge.propose']}]})
            if path.endswith('/model-catalog'):return Response({'catalog_revision':'r'})
            if path.endswith('/sessions'):return Response({'sessions':[]})
            values=turn()+[event('task.completed')]
            if self.count==1:values.append(event('tool.failed',code='execution_failed'))
            return Response({'cursor':1,'events':[{**value,'task_id':f't{self.count}'} for value in values]})
        def post(self,path,json):
            if path.endswith('/sessions'):return Response({'id':'session'})
            self.count+=1;return Response({'task_id':f't{self.count}'})
    client=Client()
    note={'id':'note','version_id':'v1','kind':'annotation','category':'tip','content':'Une conclusion concise.',
        'status':'proposed','certification_status':'none','scope':{'resource':'data://qa/main/orders'},
        'requester_id':'alice','capabilities':{'can_accept':True,'can_certify':False}}
    monkeypatch.setattr(recipe,'knowledge',lambda *args:[] if client.count==0 else [note])
    monkeypatch.setattr(recipe,'native_session_from_task',lambda receipt,task,session:task)
    monkeypatch.setattr(recipe,'hook_denials',lambda journal,native,started:[{'event':'PreToolUse','status':'denied'}] if native=='t1' else [])
    monkeypatch.setattr(recipe,'native_failures',lambda home,native,started:[{'code':'native_tool_rejected','tool':'harness_read_result'}] if native=='t1' else [])
    monkeypatch.setattr(recipe,'query_receipts',lambda *args:[])
    marker={'workspace_id':'qa','actor_user_id':'alice','account_id':'native','provider_instance_id':'codex',
        'hook_journal':str(tmp_path/'a/b/c/hooks.sqlite3'),'native_home':str(tmp_path/'native'),
        'runtime_journal':str(tmp_path/'runtime.sqlite3')}
    oracle={'provenance':{'method':'independent_read_only_source_query'},
        'observations':{'1':[{'capability':'legacy.execute_sql','path':['data','rows'],'equals':[[42]]}]},
        'annotations':[{'category':'rule','scope':note['scope'],'patterns':['conclusion']}]}
    output=tmp_path/'report.json'
    if collect_all:
        result=recipe.run(client,marker,oracle,['Analyse les données.','Résume les conclusions précédentes.'],output,10,collect_all_turns=True)
        assert result['status']=='failed' and result['continuity_turns']==2
    else:
        with pytest.raises(GateError,match='unexpected_tool_failure'):
            recipe.run(client,marker,oracle,['Analyse les données.','Résume les conclusions précédentes.'],output,10)
    result=json.loads(output.read_text())
    assert client.count==submitted and result['status']=='failed'
    assert {error['code'] for error in result['gate_errors']}=={
        'unexpected_tool_failure','unexpected_native_hook_denial','unexpected_native_tool_failure',
        'independent_source_oracle_mismatch','reusable_annotation_missing'}
    assert result['turns'][0]['native_hook_denials'] and result['turns'][0]['native_tool_failures']
    assert result['turns'][0]['effective_selection_observed']['model_id']=='gpt-6.1-sol'
    assert result['turns'][0]['tool_failure_codes']=={'execution_failed':1}
    assert all(error['turn']==1 for error in result['gate_errors'])
    assert 'PRIVATE' not in output.read_text()
