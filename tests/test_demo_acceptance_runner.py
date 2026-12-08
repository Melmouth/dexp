"""Real HTTP contract orchestration with a mocked product, never a model call."""
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path

import httpx
import pytest


MODULE=Path(__file__).parents[1]/'DEMO'/'acceptance'/'run.py'
spec=importlib.util.spec_from_file_location('demo_acceptance',MODULE)
runner=importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def recipe():
    return {'schema_version':1,'model_id':runner.MODEL,'reasoning_effort':'medium','workspace_id':'atelier-achats',
            'personas':[{'id':f'person_{i}','label':f'Persona {i}','questions':[
                {'id':f'Q{i}_{j}','title':'Analyse','prompt':f'Texte métier {i}-{j}',
                 'expected_tools':['execute_sql'],'checks':['PRIVATE_OPERATOR_ORACLE']} for j in range(3)]} for i in range(5)]}


class Backend:
    def __init__(self, *, failed=False, mismatch=False, stop_once=False, artifacts=False):
        self.sessions=[];self.messages=[];self.tasks={};self.sequence=0
        self.failed=failed;self.mismatch=mismatch;self.stop_once=stop_once;self.artifacts=artifacts
        self.stopped=False;self.calls=[]
        self.redirect_artifact_once=False
        self.lost_post_once=False

    def handle(self,request):
        path=request.url.path
        self.calls.append((request.method,path))
        body=json.loads(request.content) if request.content else {}
        if path=='/auth/local/login':
            assert body=={'username':'admin','password':'1234'}
            return httpx.Response(200,json={'status':'connected'})
        if path=='/api/v1/status':return httpx.Response(200,json={'deployment_mode':'private_local_demo'})
        if path=='/api/v1/about':return httpx.Response(200,json={'version':'0.9.0','public_mcp_tools':77})
        if path=='/api/v1/me':return httpx.Response(200,json={'workspaces':[{'id':'atelier-achats'}]})
        if path=='/api/v1/model-catalog':return httpx.Response(200,json={'catalog_revision':'v1','instances':[
            {'id':'native-provider','driver_kind':'codex','connection_mode':'native_subscription'}]})
        if path=='/api/v1/sessions':
            if request.method=='GET':return httpx.Response(200,json={'sessions':self.sessions})
            sid=f'session{len(self.sessions)+1}'
            self.sessions.append({'id':sid,**body})
            return httpx.Response(201,json={'id':sid})
        if path.endswith('/messages'):
            sid=path.split('/')[4]
            previous=next((item for item in self.messages if item['idempotency_key']==body['idempotency_key']),None)
            if previous:return httpx.Response(202,json={'task_id':previous['task_id']})
            task=f'task{len(self.messages)+1}'
            self.messages.append({**body,'session_id':sid,'task_id':task})
            self.tasks[sid]=task
            if self.lost_post_once:
                self.lost_post_once=False
                raise httpx.ReadTimeout('Response lost after server queued task',request=request)
            return httpx.Response(202,json={'task_id':task})
        if path.endswith('/events'):
            if self.stop_once and not self.stopped:
                self.stopped=True
                raise httpx.ReadTimeout('Interrupted HTTP read',request=request)
            sid=path.split('/')[4];task=self.tasks[sid]
            selection={'driver_kind':'codex','effective':{'status':'confirmed',
                'model_id':'wrong' if self.mismatch else runner.MODEL,'model_options':{'reasoning_effort':'medium'}}}
            data=[('model.selection',selection),('tool.started',{'name':'execute_sql','server':'harness'}),
                  ('tool.failed' if self.failed else 'tool.completed',{'name':'execute_sql','server':'harness',
                    'error':self.failed,**({'code':'source_failure'} if self.failed else {})}),
                  ('assistant.final',{'text':'Réponse observée.','methodology_status':'complete'}),('task.failed' if self.failed else 'task.completed',{})]
            events=[]
            for kind,payload in data:
                self.sequence+=1
                events.append({'type':kind,'payload':payload,'task_id':task,'sequence':self.sequence})
            return httpx.Response(200,json={'events':events,'cursor':self.sequence})
        if path.endswith('/artifacts'):
            artifacts=[{'id':'artifact1','name':'analyse.csv','sha256':hashlib.sha256(b'id,value\n1,42\n').hexdigest(),
                        'bytes':14}] if self.artifacts else []
            return httpx.Response(200,json={'artifacts':artifacts})
        if path=='/api/v1/artifacts/artifact1/content':
            if self.redirect_artifact_once:
                self.redirect_artifact_once=False
                return httpx.Response(307,headers={'Location':'https://external.invalid/private'})
            return httpx.Response(200,content=b'id,value\n1,42\n')
        raise AssertionError(f'Unexpected request {request.method} {path}')


def execute(backend,tmp_path,**kw):
    with httpx.Client(base_url='http://127.0.0.1:8799',transport=httpx.MockTransport(backend.handle)) as client:
        return runner.run(client,recipe(),tmp_path/'report',base='http://127.0.0.1:8799',workspace='atelier-achats',
                          account_id='native-account',provider_instance_id='native-provider',sleep=lambda _:None,**kw)


def test_fifteen_questions_use_five_continuous_sessions_and_exact_prompts(tmp_path):
    backend=Backend()
    report=execute(backend,tmp_path)
    assert len(backend.sessions)==5 and len(backend.messages)==15
    assert all(sum(message['session_id']==session['id'] for message in backend.messages)==3 for session in backend.sessions)
    assert [message['text'] for message in backend.messages]==[q['prompt'] for p in recipe()['personas'] for q in p['questions']]
    assert all(set(message)=={'text','idempotency_key','session_id','task_id'} for message in backend.messages)
    assert 'PRIVATE_OPERATOR_ORACLE' not in json.dumps(backend.messages)
    assert report['automated_behavior_pass'] and report['completed_turns']==15
    assert report['business_checks']=='operator_review_required'
    assert report['tool_coverage']['observed_count']==1
    assert not report['all_77_tools_observed'] and not report['exhaustive_announced_catalog']
    assert report['announced_catalog']['verified'] is False
    assert len(list((tmp_path/'report').rglob('transcript.json')))==15
    assert (tmp_path/'report/report.json').stat().st_mode&0o777==0o600


def test_tool_failures_and_selection_mismatch_are_not_success(tmp_path):
    report=execute(Backend(failed=True,mismatch=True),tmp_path)
    assert report['status']=='collected' and report['completed_turns']==0
    assert not report['automated_behavior_pass']
    first=report['personas']['person_0']['turns'][0]
    assert first['observation']['tool_failures'][0]['code']=='source_failure'
    assert 'native_model_selection_not_confirmed' in first['observation']['automated_errors']
    assert report['tool_coverage']['missing_successes']==['execute_sql']


def test_interrupted_http_resumes_existing_task_and_never_duplicates_prompt(tmp_path):
    backend=Backend(stop_once=True)
    with pytest.raises(httpx.ReadTimeout):execute(backend,tmp_path)
    saved=runner.load(tmp_path/'report/report.json')
    assert saved['status']=='interrupted' and saved['personas']['person_0']['turns'][0]['task_id']=='task1'
    report=execute(backend,tmp_path,resume=True)
    assert report['completed_turns']==15 and len(backend.sessions)==5 and len(backend.messages)==15
    resumed=execute(backend,tmp_path,resume=True)
    assert resumed['completed_turns']==15 and len(backend.messages)==15


def test_lost_queued_response_replays_same_idempotency_key_without_new_model_turn(tmp_path):
    backend=Backend();backend.lost_post_once=True
    with pytest.raises(httpx.ReadTimeout):execute(backend,tmp_path,persona='person_0')
    assert len(backend.messages)==1
    report=execute(backend,tmp_path,resume=True,persona='person_0')
    assert report['completed_turns']==3 and len(backend.messages)==3


def test_artifact_redirect_is_not_followed_and_partial_finalization_resumes(tmp_path):
    backend=Backend(artifacts=True);backend.redirect_artifact_once=True
    with pytest.raises(httpx.HTTPStatusError):execute(backend,tmp_path,persona='person_0')
    first=runner.load(tmp_path/'report/report.json')['personas']['person_0']['turns'][0]
    assert first['status']=='completed' and not first.get('evidence_complete')
    assert len(backend.messages)==1
    report=execute(backend,tmp_path,resume=True,persona='person_0')
    first=report['personas']['person_0']['turns'][0]
    assert first['evidence_complete'] and first['artifacts'][0]['verified']
    assert len(backend.messages)==3
    assert not any(path=='/private' for _,path in backend.calls)


def test_persona_selection_keeps_global_coverage_incomplete_and_resume_detects_contract_change(tmp_path):
    backend=Backend()
    report=execute(backend,tmp_path,persona='person_2')
    assert len(backend.sessions)==1 and len(backend.messages)==3
    assert report['completed_turns']==3 and not report['automated_behavior_pass']
    with httpx.Client(base_url='http://127.0.0.1:8799',transport=httpx.MockTransport(backend.handle)) as client:
        with pytest.raises(runner.AcceptanceError,match='resume_contract_changed'):
            runner.run(client,recipe(),tmp_path/'report',base='http://127.0.0.1:8799',workspace='atelier-achats',
                       account_id='different',provider_instance_id='native-provider',resume=True)


def test_export_download_has_independent_http_bytes_sha_and_length(tmp_path):
    backend=Backend(artifacts=True)
    report=execute(backend,tmp_path,persona='person_0')
    record=report['personas']['person_0']['turns'][0]['artifacts'][0]
    assert record['verified'] and Path(record['file']).read_bytes()==b'id,value\n1,42\n'
    assert ('GET','/api/v1/artifacts/artifact1/content') in backend.calls


def test_matrix_never_counts_names_in_prose_or_plans_as_actual_calls():
    document=recipe()
    document['personas'][0]['questions'][0]['expected_tools']=['execute_sql','etl_lineage']
    report=runner.matrix(document,[{'id':'Q0_0','observation':{'final':'I used etl_lineage','tools':[
        {'name':'execute_sql','type':'tool.started','success':False}]}}])
    assert report['observed_count']==1 and report['successful_count']==0
    assert report['missing_observations']==['etl_lineage']


def test_dry_run_performs_no_http_or_model_calls(tmp_path,monkeypatch,capsys):
    path=tmp_path/'scenarios.json';path.write_text(json.dumps(recipe()))
    monkeypatch.setattr(httpx,'Client',lambda **kw:pytest.fail('Dry run constructed HTTP client'))
    assert runner.main(['--account-id','native','--provider-instance-id','codex','--scenarios',str(path),
                        '--output',str(tmp_path/'report')])==0
    assert json.loads(capsys.readouterr().out)['model_requests_performed']==0
    assert not (tmp_path/'report').exists()


@pytest.mark.parametrize('url',['https://public.example','http://user:pass@127.0.0.1:8799','http://127.0.0.1:8799/api','http://127.0.0.1?token=secret'])
def test_operator_login_is_confined_to_private_demo_url(url):
    with pytest.raises(runner.AcceptanceError):runner.base_url(url)


def test_real_scenarios_have_fifteen_questions_and_seventy_seven_planned_tools():
    document=runner.scenarios(MODULE.with_name('capabilities.json'))
    assert len({name for person in document['personas'] for question in person['questions'] for name in question['expected_tools']})==77
    assert runner.matrix(document,[])['observed_count']==0


def test_announced_names_require_real_validated_discovery_receipts():
    report={}
    runner.observe_catalog(report,[])
    assert 'announced_catalog' not in report
    descriptors=[{'name':'legacy.execute_sql','read_only':True,'mcp_tool_name':'execute_sql'},
                 {'name':'harness.capabilities','read_only':True,'mcp_tool_name':'harness_capabilities'}]
    runner.observe_catalog(report,[{'capability':'harness.capabilities','result':descriptors,'arguments':{}}])
    assert report['announced_catalog']['verified']
    assert report['announced_catalog']['names']==['execute_sql','harness_capabilities']


def test_native_rejections_that_never_reach_public_tools_are_retained():
    frames=[{'type':'response_item','payload':{'type':'function_call_output','call_id':'rejected',
             'output':'Tool call blocked by policy'}},
            {'type':'response_item','payload':{'type':'function_call_output','call_id':'ok','output':'{"ok":true}'}}]
    assert runner.native_rejections(frames)==[{'code':'native_tool_failure','call_id':'rejected'}]


@pytest.mark.parametrize('admission_failure',[False,True])
def test_operator_receipt_reads_only_current_task_and_native_identity(tmp_path,admission_failure):
    import sqlite3
    import time
    from datetime import datetime,timezone,timedelta
    native='12345678-1234-1234-1234-123456789abc'
    product=tmp_path/'product.sqlite3';journal=tmp_path/'runtime.db';hooks=tmp_path/'hooks.sqlite3'
    with sqlite3.connect(product) as db:
        db.executescript('CREATE TABLE tasks(id,session_id,user_id,binding_id); CREATE TABLE sessions(id,workspace_id); '
                         'CREATE TABLE native_session_state(binding_id,native_session_id);')
        db.execute('INSERT INTO tasks VALUES(?,?,?,?)',('task1','session1','actor1','binding1'))
        db.execute('INSERT INTO sessions VALUES(?,?)',('session1','atelier-achats'))
        db.execute('INSERT INTO native_session_state VALUES(?,?)',('binding1',native))
    with sqlite3.connect(journal) as db:
        db.execute('CREATE TABLE calls(id,capability,arguments,result)')
        db.execute('CREATE TABLE events(sequence INTEGER,run_id,call_id,topic,payload)')
        db.executemany('INSERT INTO calls VALUES(?,?,?,?)',[
            ('call1','legacy.execute_sql','{}','{"ok":true,"data":{"value":42}}'),
            ('other-user','legacy.execute_sql','{}','{"ok":true,"data":"PRIVATE_UNRELATED"}')])
        if admission_failure:
            db.execute('INSERT INTO events VALUES(?,?,?,?,?)',(1,'run','b'*32,'call.rejected',
                json.dumps({'code':'authorization_denied','capability':'legacy.etl_refresh_snapshot'})))
    started=time.time()-1
    with sqlite3.connect(hooks) as db:
        db.execute('CREATE TABLE events(id INTEGER,client,session,event,status,created_at)')
        db.execute('INSERT INTO events VALUES(?,?,?,?,?,?)',(1,'codex',hashlib.sha256(native.encode()).hexdigest(),
                                                          'UserPromptSubmit','accepted',time.time()))
        db.execute('INSERT INTO events VALUES(?,?,?,?,?,?)',(2,'codex',hashlib.sha256(native.encode()).hexdigest(),
                                                          'Stop','PRIVATE_LATER_TURN',time.time()+3600))
    home=tmp_path/'native';trace=home/'sessions/2026/11/12'/f'rollout-{native}.jsonl'
    trace.parent.mkdir(parents=True)
    trace.write_text('\n'.join(json.dumps(value) for value in [
        {'timestamp':datetime.now(timezone.utc).isoformat(),'type':'session_meta','payload':{'id':native}},
        {'timestamp':datetime.now(timezone.utc).isoformat(),'type':'response_item',
         'payload':{'type':'message','content':'Observed native response'}},
        {'timestamp':(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat(),'type':'response_item',
         'payload':{'type':'message','content':'PRIVATE_LATER_TURN'}}])+'\n')
    receipt={'product_database':str(product),'runtime_journal':str(journal),'hook_journal':str(hooks),
             'native_home':str(home),'workspace_id':'atelier-achats','actor_user_id':'actor1'}
    events=[{'task_id':'task1','type':'tool.completed','payload':{'origin':'runtime','activity_id':'activity:task1:call1'}},
            {'task_id':'other-task','type':'tool.completed','payload':{'origin':'runtime','activity_id':'activity:other-task:other-user'}},
            {'type':'tool.completed','payload':{'origin':'runtime','activity_id':'activity:other-user'}}]
    events.append({'task_id':'task1','type':'task.completed','payload':{},'created_at':time.time()})
    if admission_failure:
        events.append({'task_id':'task1','type':'tool.failed','payload':{'origin':'runtime',
            'activity_id':'activity:task1:'+'b'*32,'error_code':'authorization_denied'}})
    observed=runner.operator_evidence(receipt,'session1','task1',events,started)
    assert observed['status']=='observed' and observed['raw_native_and_runtime_verified'],observed.get('errors')
    assert len(observed['runtime_calls'])==1
    assert len(observed['runtime_rejections'])==int(admission_failure)
    assert 'PRIVATE_UNRELATED' not in json.dumps(observed)
    assert 'PRIVATE_LATER_TURN' not in json.dumps(observed)
    assert len(observed['native_trace'])==2
    if admission_failure:
        with sqlite3.connect(journal) as db:db.execute('DELETE FROM events')
        missing=runner.operator_evidence(receipt,'session1','task1',events,started)
        assert not missing['raw_native_and_runtime_verified']
        assert missing['native_trace']==observed['native_trace']
        assert 'runtime_receipt_readback_incomplete' in missing['errors']
    bad=deepcopy(receipt);bad['actor_user_id']='other'
    rejected=runner.operator_evidence(bad,'session1','task1',events,started)
    assert rejected['status']=='partial' and not rejected['raw_native_and_runtime_verified']
    assert 'operator_actor_mismatch' in rejected['errors']


def test_other_or_unbound_task_events_cannot_credit_tools_or_poison_the_current_turn():
    selection={'driver_kind':'codex','effective':{'status':'confirmed','model_id':runner.MODEL,
        'model_options':{'reasoning_effort':'medium'}}}
    current=[{'task_id':'current','type':'model.selection','payload':selection},
             {'task_id':'current','type':'assistant.final','payload':{'text':'Current answer','methodology_status':'complete'}}]
    for task in ('other',None):
        for kind,payload in [
                ('tool.completed',{'name':'execute_sql','server':'harness'}),
                ('tool.failed',{'name':'execute_sql','server':'other-server','error':True}),
                ('consent.requested',{}),
                ('assistant.final',{'text':'Another answer'}),
                ('model.selection',{'effective':{'model_id':'unrequested-model'}})]:
            current.append({'task_id':task,'type':kind,'payload':payload})
    observed=runner.observe(current,'current')
    assert observed['model_confirmed'] and observed['final']=='Current answer'
    assert observed['tools']==[] and observed['tool_failures']==[]
    assert observed['automated_errors']==[]


@pytest.mark.parametrize('status',[None,'partial'])
def test_a_successful_native_turn_cannot_credit_an_incomplete_or_unreported_methodology(status):
    events=[{'task_id':'current','type':'model.selection','payload':{'driver_kind':'codex',
        'effective':{'status':'confirmed','model_id':runner.MODEL,
            'model_options':{'reasoning_effort':'medium'}}}},
        {'task_id':'current','type':'assistant.final','payload':{
            'text':'Les contrôles restent incomplets.','methodology_status':status}},
        {'task_id':'current','type':'task.completed','payload':{}}]
    observed=runner.observe(events,'current')
    assert observed['automated_errors']==['methodology_incomplete']
    assert observed['methodology_statuses']==[status] and observed['tool_failures']==[]
