#!/usr/bin/env python3
"""Operator-only collection of real native acceptance conversations over HTTP.

Only question.prompt is sent to the model. Expected tools, readable checks and
local journal receipts remain private operator evidence. No source operation,
provider API key or model call is made without --run. A completed collection is
not a claim that every business check or every announced tool has passed.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from urllib.parse import quote, urlsplit
from uuid import UUID, uuid4

import httpx


MODEL = 'gpt-6.1-sol'
EFFORT = 'medium'
MAX_DOCUMENT = 2 * 1024 * 1024
MAX_ARTIFACT = 64 * 1024 * 1024
TERMINAL = frozenset({'task.completed','task.failed','task.interrupted'})
NAME = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,127}\Z')


class AcceptanceError(RuntimeError):
    pass


def require(condition, code):
    if not condition:
        raise AcceptanceError(code)


def now():
    return datetime.now(timezone.utc).isoformat()


def load(path, maximum=MAX_DOCUMENT):
    path=Path(path)
    require(not path.is_symlink() and path.is_file() and path.stat().st_size<=maximum,'operator_document_invalid')
    with path.open('rb') as stream:
        payload=stream.read(maximum+1)
    require(len(payload)<=maximum,'operator_document_too_large')
    return json.loads(payload)


def atomic_json(path,value):
    path=Path(path)
    require(not path.is_symlink(),'output_symlink_refused')
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    descriptor,temporary=tempfile.mkstemp(prefix='.acceptance-',dir=path.parent)
    try:
        os.fchmod(descriptor,0o600)
        with os.fdopen(descriptor,'w') as stream:
            json.dump(value,stream,ensure_ascii=False,indent=2,allow_nan=False)
            stream.write('\n')
            stream.flush()
        os.replace(temporary,path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def normalize_tool(value):
    if not isinstance(value,str):return None
    value=value.removeprefix('mcp__harness__').removeprefix('legacy.').replace('.','_')
    return value if NAME.fullmatch(value) else None


def scenarios(path):
    document=load(path)
    require(isinstance(document,dict) and document.get('schema_version')==1,'scenario_contract_invalid')
    require(document.get('model_id')==MODEL and document.get('reasoning_effort')==EFFORT,'scenario_model_mismatch')
    people=document.get('personas')
    require(isinstance(people,list) and len(people)==5,'five_personas_required')
    ids,questions=set(),set()
    for person in people:
        require(isinstance(person,dict) and isinstance(person.get('id'),str)
                and NAME.fullmatch(person['id']) and person['id'] not in ids,'persona_identity_invalid')
        ids.add(person['id'])
        require(isinstance(person.get('questions'),list) and len(person['questions'])==3,'three_questions_required')
        for question in person['questions']:
            require(isinstance(question,dict) and isinstance(question.get('id'),str)
                    and NAME.fullmatch(question['id']) and question['id'] not in questions,'question_identity_invalid')
            questions.add(question['id'])
            require(isinstance(question.get('prompt'),str) and 0<len(question['prompt'])<=20000,'question_prompt_invalid')
            tools=question.get('expected_tools',[])
            require(isinstance(tools,list) and all(normalize_tool(tool)==tool for tool in tools),'expected_tools_invalid')
            require(isinstance(question.get('checks',[]),list),'operator_checks_invalid')
    return document


def base_url(value):
    parsed=urlsplit(value)
    require(parsed.scheme=='http' and parsed.hostname in {'localhost','127.0.0.1','::1'}
            and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment
            and parsed.path in {'','/'},'backend_must_be_private_loopback')
    return value.rstrip('/')


def observe(events, task_id):
    events=[event for event in events if event.get('task_id')==task_id]
    tools,failures,selections=[],[],[]
    final=[];methodology=[]
    servers=set()
    for event in events:
        payload=event.get('payload',{})
        if not isinstance(payload,dict):continue
        kind=event.get('type','')
        if kind.startswith('tool.'):
            name=normalize_tool(payload.get('name'))
            if name:
                tools.append({'name':name,'type':kind,'activity_id':payload.get('activity_id'),
                              'sequence':event.get('sequence'),'origin':payload.get('origin'),
                              'success':kind=='tool.completed' and payload.get('error') is not True
                                        and payload.get('status')!='failed'})
            servers.add(payload.get('server','harness'))
            if kind=='tool.failed' or payload.get('error') is True or payload.get('status')=='failed':
                failures.append({'tool':name,'code':payload.get('error_code',payload.get('code','unknown_failure')),
                                 'sequence':event.get('sequence')})
        if kind=='assistant.final':
            final.append(payload.get('text',''));methodology.append(payload.get('methodology_status'))
        if kind=='model.selection':selections.append(payload)
    confirmed=bool(selections) and all(selection.get('driver_kind')=='codex'
        and selection.get('effective',{}).get('status')=='confirmed'
        and selection.get('effective',{}).get('model_id')==MODEL
        and selection.get('effective',{}).get('model_options',{}).get('reasoning_effort')==EFFORT
        for selection in selections if selection.get('effective',{}).get('status')!='submitted_not_confirmed')
    # At least one actual confirmed native echo is required; a submitted request
    # alone must never satisfy the filter above vacuously.
    confirmed=confirmed and any(item.get('effective',{}).get('status')=='confirmed' for item in selections)
    errors=[]
    if not final or not any(isinstance(text,str) and text.strip() for text in final):errors.append('final_answer_missing')
    if final and any(value!='complete' for value in methodology):errors.append('methodology_incomplete')
    if not confirmed:errors.append('native_model_selection_not_confirmed')
    if servers-{'harness'}:errors.append('second_mcp_server_observed')
    if failures:errors.append('tool_failures_observed')
    if any(event.get('type')=='consent.requested' for event in events):errors.append('approval_requires_operator')
    return {'final':'\n'.join(text for text in final if isinstance(text,str)),
            'model_selections':selections,'model_confirmed':confirmed,'methodology_statuses':methodology,'tools':tools,
            'tool_failures':failures,'automated_errors':errors}


def matrix(document, records):
    expected={tool for person in document['personas'] for question in person['questions'] for tool in question['expected_tools']}
    result={name:{'expected_in':[],'observed_in':[],'successful_in':[],'failed_in':[],'event_counts':{}} for name in sorted(expected)}
    for person in document['personas']:
        for question in person['questions']:
            for name in question['expected_tools']:result[name]['expected_in'].append(question['id'])
    for record in records:
        for tool in record.get('observation',{}).get('tools',[]):
            name=tool['name']
            row=result.setdefault(name,{'expected_in':[],'observed_in':[],'successful_in':[],'failed_in':[],'event_counts':{}})
            row['event_counts'][tool['type']]=row['event_counts'].get(tool['type'],0)+1
            for field,condition in (('observed_in',True),('successful_in',tool['success']),
                                    ('failed_in',tool['type']=='tool.failed')):
                if condition and record['id'] not in row[field]:row[field].append(record['id'])
    observed={name for name,row in result.items() if row['observed_in']}
    successful={name for name,row in result.items() if row['successful_in']}
    return {'planned_count':len(expected),'observed_count':len(observed&expected),
            'successful_count':len(successful&expected),'missing_observations':sorted(expected-observed),
            'total_observed_count':len(observed),'total_successful_count':len(successful),
            'missing_successes':sorted(expected-successful),'all_planned_observed':expected<=observed,
            'all_planned_successful':expected<=successful,'tools':result}


def _read_only_database(path):
    path=Path(path)
    require(path.is_file() and not path.is_symlink(),'operator_database_unavailable')
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)


def operator_evidence(receipt, session_id, task_id, events, started):
    """Bound local readback to the actual HTTP session/task, never all users."""
    events=[event for event in events if event.get('task_id')==task_id]
    terminal_times=[event['created_at'] for event in events if event.get('type') in TERMINAL
        and type(event.get('created_at')) in (int,float)]
    finished=min(terminal_times) if terminal_times else float('inf')
    if receipt is None:return {'status':'not_supplied','raw_native_and_runtime_verified':False}
    result={'status':'partial','raw_native_and_runtime_verified':False,'errors':[]}
    try:
        config=load(receipt['config_path']) if receipt.get('config_path') else {}
        database=receipt.get('product_database') or str(Path(config['state'])/'product.sqlite3')
        with closing(_read_only_database(database)) as db:
            row=db.execute('''SELECT n.native_session_id,s.workspace_id,t.user_id
                FROM tasks t JOIN sessions s ON s.id=t.session_id
                JOIN native_session_state n ON n.binding_id=t.binding_id
                WHERE t.id=? AND t.session_id=?''',(task_id,session_id)).fetchone()
        require(row is not None and isinstance(row[0],str),'native_session_readback_missing')
        if receipt.get('workspace_id'):require(row[1]==receipt['workspace_id'],'operator_workspace_mismatch')
        if receipt.get('actor_user_id'):require(row[2]==receipt['actor_user_id'],'operator_actor_mismatch')
        UUID(row[0])
        result['native_session_id']=row[0]
        call_ids={event.get('payload',{}).get('activity_id','').rsplit(':',1)[-1] for event in events
                  if event.get('type') in {'tool.completed','tool.failed'} and event.get('payload',{}).get('origin')=='runtime'}
        calls=[];rejections=[]
        with closing(_read_only_database(receipt['runtime_journal'])) as db:
            db.row_factory=sqlite3.Row
            for identifier in sorted(call_ids):
                found=db.execute('SELECT * FROM calls WHERE id=?',(identifier,)).fetchone()
                if found:
                    record=dict(found)
                    for field in ('arguments','result'):
                        if isinstance(record.get(field),str):
                            try:record[field]=json.loads(record[field])
                            except ValueError:pass
                    calls.append(record)
                else:
                    rejected=db.execute('''SELECT run_id,call_id,payload FROM events
                        WHERE call_id=? AND topic='call.rejected' ORDER BY sequence DESC LIMIT 2''',
                        (identifier,)).fetchall()
                    if len(rejected)==1:
                        rejected_row=dict(rejected[0]);payload=json.loads(rejected_row.pop('payload'))
                        require(isinstance(payload,dict) and isinstance(payload.get('code'),str)
                            and re.fullmatch('[a-z][a-z0-9_]{0,127}',payload['code'])
                            and isinstance(payload.get('capability'),str)
                            and 1<=len(payload['capability'])<=128,'runtime_rejection_invalid')
                        rejections.append({**rejected_row,'code':payload['code'],'capability':payload['capability'],
                            'handler_executed':False})
        result['runtime_calls']=calls
        result['runtime_rejections']=rejections
        if len(calls)+len(rejections)!=len(call_ids):result['errors'].append('runtime_receipt_readback_incomplete')
        hooks=[]
        with closing(_read_only_database(receipt['hook_journal'])) as db:
            db.row_factory=sqlite3.Row
            hooks=[dict(record) for record in db.execute(
                'SELECT * FROM events WHERE client=? AND session=? AND created_at>=? AND created_at<=? ORDER BY id',
                ('codex',hashlib.sha256(row[0].encode()).hexdigest(),started,finished))]
        result['hook_events']=hooks
        require(any(event['event']=='UserPromptSubmit' for event in hooks),'native_prompt_hook_missing')
        if receipt.get('native_home'):
            traces=list((Path(receipt['native_home'])/'sessions').glob(f'*/*/*/*{row[0]}.jsonl'))
            require(len(traces)==1 and not traces[0].is_symlink(),'native_trace_unavailable_or_ambiguous')
            frames=[];size=0;header=False;trace_digest=hashlib.sha256()
            with traces[0].open('rb') as stream:
                for line in stream:
                    size+=len(line)
                    require(size<=128*1024*1024 and len(line)<=8*1024*1024,'native_trace_bound_exceeded')
                    trace_digest.update(line)
                    value=json.loads(line)
                    if value.get('type')=='session_meta':
                        header=value.get('payload',{}).get('id')==row[0]
                    when=datetime.fromisoformat(value['timestamp'].replace('Z','+00:00')).timestamp()
                    if started<=when<=finished:frames.append(value)
            require(header and frames,'native_trace_identity_or_turn_missing')
            result['native_trace']=frames
            result['native_trace_sha256']=trace_digest.hexdigest()
            result['raw_native_trace_observed']=True
        result['status']='partial' if result['errors'] else 'observed'
        result['raw_native_and_runtime_verified']=result.get('raw_native_trace_observed',False) and not result['errors']
    except (AcceptanceError,KeyError,OSError,sqlite3.Error,ValueError) as error:
        result['errors'].append(str(error))
    return result


def native_rejections(frames):
    failures=[]
    for frame in frames:
        payload=frame.get('payload',{})
        if frame.get('type')!='response_item' or payload.get('type')!='function_call_output':continue
        output=payload.get('output')
        failed=False
        if isinstance(output,str):
            if output.startswith('Wall time: ') and '\nOutput:\n' in output:output=output.split('\nOutput:\n',1)[1]
            if output.startswith(('Tool call blocked by ','Error calling tool','Tool execution failed')):failed=True
            else:
                try:output=json.loads(output)
                except ValueError:output=None
        if isinstance(output,dict) and (output.get('isError') is True or output.get('ok') is False):failed=True
        if failed:failures.append({'code':'native_tool_failure','call_id':payload.get('call_id')})
    return failures


def observe_catalog(report,calls):
    """Use the product's strict discovery-page verifier on actual receipts."""
    from harness.clients.discovery import observe_catalog as accept_catalog, observe_catalog_page
    state=report.setdefault('catalog_observation_state',{'capabilities':{}})
    for call in sorted(calls,key=lambda item:item.get('started_at') or 0):
        capability=call.get('capability')
        result=call.get('result')
        if capability=='harness.capabilities':
            arguments=call.get('arguments')
            accept_catalog(state,result,arguments if isinstance(arguments,dict) else {})
        elif capability=='harness.read_result':
            observe_catalog_page(state,result)
    if state.get('capability_catalog_complete') is True:
        names=sorted({normalize_tool(record.get('mcp_tool_name',name))
                      for name,record in state.get('capabilities',{}).items()}-{None})
        report['announced_catalog']={'verified':True,'source':'current_runtime_capability_discovery_receipts',
                                     'names':names,'count':len(names)}


def download_artifacts(client, session_id, directory, previous=()):
    response=client.get(f'/api/v1/sessions/{quote(session_id,safe="")}/artifacts')
    response.raise_for_status()
    artifacts=response.json().get('artifacts',[])
    require(isinstance(artifacts,list),'artifact_listing_invalid')
    records={record['id']:record for record in previous}
    for artifact in artifacts:
        identifier=artifact.get('id')
        require(isinstance(identifier,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}',identifier),'artifact_identity_invalid')
        if identifier in records:continue
        target=Path(directory)/identifier
        if target.exists():
            require(target.is_file() and not target.is_symlink(),'artifact_resume_path_invalid')
            require(target.stat().st_size<=MAX_ARTIFACT,'artifact_resume_bound_exceeded')
            with target.open('rb') as stream:payload=stream.read(MAX_ARTIFACT+1)
            digest=hashlib.sha256(payload).hexdigest()
            require(len(payload)<=MAX_ARTIFACT and digest==artifact.get('sha256')
                    and len(payload)==artifact.get('bytes'),'artifact_resume_hash_mismatch')
            records[identifier]={'id':identifier,'metadata':artifact,'file':str(target),
                                 'downloaded_bytes':len(payload),'sha256':digest,'verified':True}
            continue
        digest=hashlib.sha256();size=0
        with client.stream('GET',f'/api/v1/artifacts/{identifier}/content') as stream:
            stream.raise_for_status()
            descriptor=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            try:
                with os.fdopen(descriptor,'wb') as destination:
                    for chunk in stream.iter_bytes():
                        size+=len(chunk)
                        require(size<=MAX_ARTIFACT,'artifact_download_bound_exceeded')
                        digest.update(chunk);destination.write(chunk)
            except BaseException:
                target.unlink(missing_ok=True)
                raise
        valid=(artifact.get('sha256')==digest.hexdigest() and artifact.get('bytes')==size)
        records[identifier]={'id':identifier,'metadata':artifact,'file':str(target),'downloaded_bytes':size,
                             'sha256':digest.hexdigest(),'verified':valid}
    return list(records.values())


def run(client, document, output, *, base, workspace, account_id, provider_instance_id,
        timeout=900, persona=None, resume=False, receipt=None, sleep=time.sleep, monotonic=time.monotonic,
        login_username='admin',login_password='1234'):
    output=Path(output).absolute()
    require(not output.resolve().is_relative_to(Path(__file__).resolve().parents[2]),'report_must_be_outside_repository')
    require(all(not ancestor.is_symlink() for ancestor in (output,*output.parents)),'output_symlink_refused')
    output.mkdir(parents=True,exist_ok=True,mode=0o700)
    report_path=output/'report.json'
    fingerprint=hashlib.sha256(json.dumps(document,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    if resume:
        report=load(report_path,64*1024*1024)
        require(report.get('scenarios_sha256')==fingerprint and report.get('base_url')==base
                and report.get('workspace_id')==workspace and report.get('account_id')==account_id
                and report.get('provider_instance_id')==provider_instance_id,'resume_contract_changed')
    else:
        require(not report_path.exists(),'report_exists_use_resume')
        report={'schema_version':1,'run_id':uuid4().hex,'started_at':now(),'status':'running',
                'base_url':base,'workspace_id':workspace,'account_id':account_id,
                'provider_instance_id':provider_instance_id,'scenarios_sha256':fingerprint,
                'model_id':MODEL,'reasoning_effort':EFFORT,'personas':{},'errors':[],
                'business_checks':'operator_review_required','desktop_visual_validation':'not_performed',
                'model_access':'existing_codex_native_account_only','operator_oracle_sent_to_model':False}
    atomic_json(output/'scenarios.operator.json',document)
    def save():
        records=[turn for person in report['personas'].values() for turn in person.get('turns',[])]
        report['tool_coverage']=matrix(document,records)
        report['completed_turns']=sum(turn.get('status')=='completed' for turn in records)
        report['automated_behavior_pass']=len(records)==15 and all(
            turn.get('automated_pass') and turn.get('evidence_complete') for turn in records)
        report['raw_native_coverage_complete']=bool(records) and all(
            turn.get('operator_evidence',{}).get('raw_native_and_runtime_verified') is True for turn in records)
        report['all_77_tools_observed']=report['tool_coverage']['planned_count']==77 and report['tool_coverage']['all_planned_observed']
        # Planned names and observed calls are distinct from the server's exact
        # tools/list response. A declaration cannot attest its own announcement.
        report.setdefault('announced_catalog',{'verified':False,'reason':'exact_tools_list_not_observed'})
        announced=report['announced_catalog']
        observed_names={name for name,row in report['tool_coverage']['tools'].items() if row['observed_in']}
        report['exhaustive_announced_catalog']=(report['all_77_tools_observed'] and announced['verified']
            and announced.get('count')==77 and set(announced.get('names',[]))<=observed_names)
        atomic_json(report_path,report)
    save()
    try:
        status=client.get('/api/v1/status');status.raise_for_status()
        require(status.json().get('deployment_mode')=='private_local_demo','private_demo_backend_required')
        client.post('/auth/local/login',json={'username':login_username,'password':login_password}).raise_for_status()
        report['backend_status']=status.json()
        about=client.get('/api/v1/about');about.raise_for_status()
        report['backend_manifest']=about.json()
        identity=client.get('/api/v1/me');identity.raise_for_status()
        require(any(item.get('id')==workspace for item in identity.json().get('workspaces',[])),'workspace_unavailable')
        people=[person for person in document['personas'] if persona is None or person['id']==persona]
        require(people,'persona_unknown')
        for person in people:
            state=report['personas'].setdefault(person['id'],{'label':person['label'],'cursor':0,'turns':[],
                'session_title':f"Recette {person['label']} [{report['run_id'][:12]}]"})
            if not state.get('session_id'):
                known=client.get('/api/v1/sessions');known.raise_for_status()
                matches=[item for item in known.json().get('sessions',[]) if item.get('title')==state['session_title']
                         and item.get('workspace_id')==workspace]
                require(len(matches)<=1,'ambiguous_resume_conversation')
                if matches:state['session_id']=matches[0]['id']
                else:
                    catalog=client.get('/api/v1/model-catalog',params={'workspace_id':workspace});catalog.raise_for_status()
                    instance=next((item for item in catalog.json().get('instances',[]) if item.get('id')==provider_instance_id),None)
                    require(instance is not None and instance.get('driver_kind')=='codex'
                            and instance.get('connection_mode')=='native_subscription','existing_native_subscription_required')
                    created=client.post('/api/v1/sessions',json={'workspace_id':workspace,'provider':'codex',
                        'account_id':account_id,'provider_instance_id':provider_instance_id,'model_id':MODEL,
                        'model_options':{'reasoning_effort':EFFORT},'catalog_revision':catalog.json()['catalog_revision'],
                        'title':state['session_title']})
                    created.raise_for_status();state['session_id']=created.json()['id']
                save()
            sid=state['session_id']
            for question in person['questions']:
                record=next((turn for turn in state['turns'] if turn['id']==question['id']),None)
                if record and record.get('status') in {'completed','failed','interrupted'} and record.get('evidence_complete'):continue
                if record is None:
                    record={'id':question['id'],'title':question.get('title'),'status':'submitting','started_at':now(),
                            'started_epoch':time.time(),'idempotency_key':f"acceptance-{report['run_id']}-{question['id']}",
                            'expected_tools':question['expected_tools'],'operator_checks':question.get('checks',[])}
                    state['turns'].append(record);save()
                folder=output/person['id']/question['id'];folder.mkdir(parents=True,exist_ok=True,mode=0o700)
                event_path=folder/'events.json'
                events=load(event_path,64*1024*1024) if event_path.exists() else []
                if not record.get('task_id'):
                    # Exact prompt only. No expectations, checks, IDs, oracle or
                    # runner instructions are appended to the user's text.
                    message=client.post(f'/api/v1/sessions/{quote(sid,safe="")}/messages',json={
                        'text':question['prompt'],'idempotency_key':record['idempotency_key']})
                    message.raise_for_status();record['task_id']=message.json()['task_id'];record['status']='running';save()
                task=record['task_id'];deadline=monotonic()+timeout
                while True:
                    terminal=[event for event in events if event.get('task_id')==task and event.get('type') in TERMINAL]
                    if terminal:break
                    require(monotonic()<deadline,'task_timeout_preserved_for_resume')
                    page=client.get(f'/api/v1/sessions/{quote(sid,safe="")}/events',params={'after':state['cursor']})
                    page.raise_for_status();payload=page.json()
                    require(isinstance(payload.get('events'),list) and type(payload.get('cursor')) is int,'event_page_invalid')
                    require(payload['cursor']>=state['cursor'],'event_cursor_regressed')
                    seen={event.get('sequence') for event in events}
                    events.extend(event for event in payload['events'] if event.get('sequence') not in seen)
                    state['cursor']=payload['cursor']
                    atomic_json(event_path,events);record['events_file']=str(event_path);save()
                    if not payload['events']:sleep(1)
                record['status']=terminal[-1]['type'].removeprefix('task.')
                record['finished_at']=now();record['observation']=observe(events,task)
                evidence=operator_evidence(receipt,sid,task,events,record['started_epoch'])
                evidence_path=folder/'operator-evidence.json'
                atomic_json(evidence_path,evidence)
                record['operator_evidence']={key:evidence[key] for key in (
                    'status','errors','raw_native_and_runtime_verified','native_session_id') if key in evidence}
                record['operator_evidence'].update(file=str(evidence_path),runtime_calls=len(evidence.get('runtime_calls',[])),
                                                  hook_events=len(evidence.get('hook_events',[])))
                observe_catalog(report,evidence.get('runtime_calls',[]))
                record['automated_pass']=record['status']=='completed' and not record['observation']['automated_errors']
                if receipt is not None and not evidence.get('raw_native_and_runtime_verified'):
                    record['automated_pass']=False;record['observation']['automated_errors'].append('operator_evidence_incomplete')
                denied={'denied','mcp_failed','mcp_catalog_invalid','execution_failed','journal_read_failed'}
                if any(value.get('status') in denied for value in evidence.get('hook_events',[])):
                    record['automated_pass']=False;record['observation']['automated_errors'].append('native_hook_denial')
                native_errors=native_rejections(evidence.get('native_trace',[]))
                if native_errors:
                    record['automated_pass']=False;record['observation']['automated_errors'].append('native_tool_failures')
                record['operator_evidence']['native_failures']=native_errors
                record['artifacts']=download_artifacts(client,sid,folder,record.get('artifacts',[]))
                if any(not value['verified'] for value in record['artifacts']):
                    record['automated_pass']=False;record['observation']['automated_errors'].append('artifact_hash_or_length_mismatch')
                atomic_json(folder/'transcript.json',{'prompt':question['prompt'],'events':events,
                            'final':record['observation']['final'],'task_id':task,'session_id':sid})
                record['evidence_complete']=True
                print(json.dumps({'persona':person['id'],'question':question['id'],'status':record['status'],
                                  'automated_pass':record['automated_pass']},ensure_ascii=False),flush=True)
                save()
        report['status']='collected';report['finished_at']=now();save()
    except Exception as error:
        report['status']='interrupted';report['errors'].append({'at':now(),'type':type(error).__name__,'message':str(error)})
        save();raise
    return report


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url',default='http://127.0.0.1:8799')
    parser.add_argument('--workspace',default='atelier-achats')
    parser.add_argument('--login-username',default='admin')
    parser.add_argument('--login-input-file',type=Path,help='Private JSON containing password; default is the initial demo password')
    parser.add_argument('--account-id',required=True)
    parser.add_argument('--provider-instance-id',required=True)
    parser.add_argument('--scenarios',type=Path,default=Path(__file__).with_name('scenarios.json'))
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--timeout-seconds',type=int,default=900)
    parser.add_argument('--persona')
    parser.add_argument('--resume',action='store_true')
    parser.add_argument('--operator-receipt',type=Path)
    parser.add_argument('--run',action='store_true',help='Explicitly invoke the existing native account through product HTTP')
    args=parser.parse_args(argv)
    document=scenarios(args.scenarios)
    require(args.workspace==document['workspace_id'],'workspace_scenario_mismatch')
    require(1<=args.timeout_seconds<=86400,'timeout_invalid')
    base=base_url(args.base_url)
    if not args.run:
        print(json.dumps({'status':'prepared','model_requests_performed':0,'personas':5,'questions':15,
                          'planned_tools':len({tool for p in document['personas'] for q in p['questions'] for tool in q['expected_tools']}),
                          'requires':'--run','output':str(args.output)},ensure_ascii=False))
        return 0
    receipt=load(args.operator_receipt) if args.operator_receipt else None
    login_password='1234'
    if args.login_input_file:
        from harness.product.identity_operator import read_private_input
        credentials=read_private_input(args.login_input_file)
        require(isinstance(credentials,dict) and set(credentials)=={'password'} and isinstance(credentials['password'],str),'login_input_invalid')
        login_password=credentials['password']
    with httpx.Client(base_url=base,timeout=30,trust_env=False,follow_redirects=False,headers={'Origin':base}) as client:
        report=run(client,document,args.output,base=base,workspace=args.workspace,account_id=args.account_id,
                   provider_instance_id=args.provider_instance_id,timeout=args.timeout_seconds,persona=args.persona,
                   resume=args.resume,receipt=receipt,login_username=args.login_username,login_password=login_password)
    return 0 if report['automated_behavior_pass'] else 1


if __name__=='__main__':
    try:raise SystemExit(main())
    except (AcceptanceError,httpx.HTTPError,OSError,ValueError) as error:
        print(json.dumps({'status':'failed','type':type(error).__name__,'message':str(error)},ensure_ascii=False))
        raise SystemExit(2)
