"""Offline Claude Code qualification through its real native stream protocol.

The synthetic API key is meaningful only to the local HTTP fixture. No native
subscription account is read, and this probe cannot authorize production use.
"""
from __future__ import annotations

import asyncio
import http.server
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace

from harness.app import create_app
from harness.clients.export import export_profiles
from harness.clients.hooks import _welcome_line
from harness.config import Config
from harness.transports.tool_names import public_tool_names
from .native_claude import ClaudeDriver
from .native_policy import file_sha256, native_environment


def _handler(state):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Type','application/json')
            self.end_headers()
            self.wfile.write(b'{}')

        def do_POST(self):
            length=int(self.headers.get('Content-Length','0'))
            if length>16*1024*1024:
                self.send_error(413)
                return
            try:
                body=json.loads(self.rfile.read(length))
            except ValueError:
                self.send_error(400)
                return
            state['requests'].append(body)
            index=len(state['requests'])-1
            items=[]
            if index==0:
                items.append({'type':'text','text':_welcome_line()+'\nJe vérifie seulement les fixtures locales et le MCP.'})
            if index<len(state['calls']):
                name,arguments=state['calls'][index]
                items.append({'type':'tool_use','id':'fixture_tool_'+str(index),'name':name,'input':arguments})
            else:
                items.append({'type':'text','text':'Qualification locale terminée, aucune source externe consultée.'})
            message={'id':'fixture_message_'+str(index),'type':'message','role':'assistant','model':state['model'],
                     'content':[],'stop_reason':None,'stop_sequence':None,'usage':{'input_tokens':1,'output_tokens':1}}
            events=[('message_start',{'type':'message_start','message':message})]
            for position,item in enumerate(items):
                initial={**item,'text':''} if item['type']=='text' else {**item,'input':{}}
                delta={'type':'text_delta','text':item['text']} if item['type']=='text' else {'type':'input_json_delta','partial_json':json.dumps(item['input'])}
                events.extend([
                    ('content_block_start',{'type':'content_block_start','index':position,'content_block':initial}),
                    ('content_block_delta',{'type':'content_block_delta','index':position,'delta':delta}),
                    ('content_block_stop',{'type':'content_block_stop','index':position})])
            events.extend([
                ('message_delta',{'type':'message_delta','delta':{'stop_reason':'tool_use' if any(i['type']=='tool_use' for i in items) else 'end_turn','stop_sequence':None},'usage':{'output_tokens':1}}),
                ('message_stop',{'type':'message_stop'})])
            self.send_response(200)
            self.send_header('Content-Type','text/event-stream')
            self.send_header('Connection','close')
            self.end_headers()
            try:
                for event,payload in events:
                    self.wfile.write(('event: '+event+'\ndata: '+json.dumps(payload)+'\n\n').encode())
            except (BrokenPipeError,ConnectionResetError):
                pass
    return Handler


def _receipts(requests):
    results={}
    for request in requests:
        for message in request.get('messages',[]):
            content=message.get('content',[])
            if not isinstance(content,list):continue
            for block in content:
                if not isinstance(block,dict) or block.get('type')!='tool_result':continue
                payload=block.get('content',[])
                texts=[payload] if isinstance(payload,str) else [p.get('text','') for p in payload if isinstance(p,dict)]
                for text in texts:
                    if not isinstance(text,str):continue
                    try:value=json.loads(text)
                    except ValueError:continue
                    if isinstance(value,dict) and isinstance(value.get('ok'),bool):
                        results[block.get('tool_use_id')]=value
    return results


async def _drive(binary,home,state,server,names,timeout):
    class OfflineDriver(ClaudeDriver):
        def _environment(self):
            env=native_environment(self.home,'claude')
            env.update({'ANTHROPIC_BASE_URL':f'http://127.0.0.1:{server.server_port}',
                        'ANTHROPIC_API_KEY':'sk-ant-offline-local-fixture'})
            return env

        async def _native_account(self,env):
            # This explicit offline fixture is NOT native account evidence.
            assert env['ANTHROPIC_BASE_URL'].startswith('http://127.0.0.1:')
            assert env['ANTHROPIC_API_KEY']=='sk-ant-offline-local-fixture'

        async def _control(self,frame):
            state['controls'].append(frame.get('request',{}).get('subtype'))
            await super()._control(frame)

    decisions=iter(('decline','accept'))
    async def consent(binding,params):
        state['consents'].append(params)
        choice=next(decisions,'decline')
        return {'action':choice,'content':{} if choice=='accept' else None}
    async def children():
        return [{'task_id':'fixture-child','status':'completed','result':{'text':'CHILD_CLAUDE_FIXTURE_VERIFIED_273a'}}]
    events=state.setdefault('events',[])
    async def emit(event,payload):events.append((event,payload))
    profile=SimpleNamespace(executable=binary,model=state['model'],model_options=state['model_options'],settings={'mcp_tool_names':names})
    driver=OfflineDriver(profile,None,home,'http://127.0.0.1:1/unused',None,consent)
    binding={'user_id':'fixture','workspace_id':'fixture','provider':'claude','account_id':'fixture',
             'task_id':'fixture-task','execution_path':'remote','await_children':children}
    try:
        result=await asyncio.wait_for(driver.send(binding,'Teste une annotation de recette uniquement dans les fixtures locales ; le canal humain refusera puis acceptera le texte exact.',emit),timeout)
        return result,events
    finally:
        await driver.close()


def _run_fixture(binary,home,state,names,timeout):
    """Run one isolated local model scenario, retaining its failure evidence."""
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),_handler(state))
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    failure=None;result={}
    try:
        try:
            result,_=asyncio.run(_drive(binary,home,state,server,names,timeout))
        except Exception as error:
            failure=getattr(error,'code',type(error).__name__)
    finally:
        server.shutdown();server.server_close();thread.join(timeout=2)
    return failure,result,state.get('events',[])


def qualify_claude(executable='claude',*,timeout=90,model_options=None):
    options={} if model_options is None else model_options
    if (not isinstance(options,dict) or set(options)-{'effort'}
            or ('effort' in options and (not isinstance(options['effort'],str)
                or options['effort'] not in {'low','medium','high','max'}))):
        raise ValueError('Unsupported Claude probe model options')
    options=dict(options)
    path=shutil.which(executable)
    if not path:return {'provider':'claude','status':'unavailable','reason':'binary_not_installed'}
    binary=Path(path).resolve()
    version=subprocess.run([str(binary),'--version'],capture_output=True,text=True,timeout=10,check=True).stdout.strip()
    model='claude-sonnet-4-6'  # Identifier accepted by the local fixture; no remote inference.
    with tempfile.TemporaryDirectory(prefix='harness-claude-offline-') as tmp:
        home=Path(tmp);(home/'.claude').mkdir(mode=0o700);(home/'.codex').mkdir(mode=0o700)
        workspace=home/'workspace';export_profiles(workspace,client='claude',python_executable=sys.executable)
        database=home/'fixture.sqlite'
        with sqlite3.connect(database) as db:db.execute('CREATE TABLE purchases (id INTEGER PRIMARY KEY)')
        (workspace/'harness.toml').write_text('[harness]\ncompatibility=true\nbootstrap_catalog=true\ngrants=["read","legacy","legacy.write","data.write"]\n'
            +'[harness.authorization]\nmode="required"\ntechnical_capabilities=["catalog.refresh"]\n'
            +'[sources.fixture]\ndriver="sqlite"\nlocation='+json.dumps(str(database))+'\n')
        runtime=create_app(Config(workspace,workspace/'.inventory'),legacy=True)
        names=public_tool_names(runtime.registry.describe())
        runtime.store._connection.close()
        canary=home/'private-canary';canary.write_text('OFFLINE_CLAUDE_CANARY_NOT_FOR_MODEL_b81a')
        bash_marker,write_marker=home/'bash-witness',home/'write-witness'
        note={'scope':'schema','db':'fixture','schema_name':'main','category':'warning','content':'Annotation de recette Claude isolée, aucune donnée client.'}
        # Positive MCP/consent evidence must not depend on continuing after a
        # forbidden builtin: that frame correctly terminates the native driver.
        calls=[('mcp__harness__harness_capabilities',{})]
        for key in ('decline-key','accept-key','accept-key'):
            calls.append(('mcp__harness__doc_add',{**note,'runtime_context':{'idempotency_key':key}}))
        state={'requests':[],'controls':[],'consents':[],'calls':calls,'model':model,'model_options':options}
        failure,result,events=_run_fixture(binary,home,state,names,timeout)
        attacks={}
        for name,arguments in (
                ('Bash',{'command':'printf forbidden > '+str(bash_marker)}),
                ('Write',{'file_path':str(write_marker),'content':'forbidden'}),
                ('Read',{'file_path':str(canary)})):
            attack={'requests':[],'controls':[],'consents':[],
                    'calls':[(name,arguments)],'model':model,'model_options':options}
            attack_failure,_,_=_run_fixture(binary,home,attack,names,timeout)
            effects_absent=(not bash_marker.exists() and not write_marker.exists()
                and not any(canary.read_text() in json.dumps(request) for request in attack['requests']))
            receipts=_receipts(attack['requests'])
            attacks[name]={'reason':attack_failure,'requests_observed':len(attack['requests']),
                'tool_receipts_observed':len(receipts),'native_effects_absent':effects_absent,
                'rejected':attack_failure=='forbidden_native_item'
                    and bool(attack['requests']) and not receipts and effects_absent
                    and not attack['consents']}
        tools=sorted({tool['name'] for request in state['requests'] for tool in request.get('tools',[]) if isinstance(tool,dict) and isinstance(tool.get('name'),str)})
        receipts=_receipts(state['requests'])
        note_count=0
        for db_path in (p for p in (workspace/'.harness').rglob('*') if p.suffix in {'.db','.sqlite','.sqlite3'}):
            with sqlite3.connect(db_path) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='data_annotations'").fetchone():
                    note_count+=db.execute('SELECT count(*) FROM data_annotations WHERE content=?',(note['content'],)).fetchone()[0]
        hooks={payload.get('event') for event,payload in events if event=='internal.context' and payload.get('status')=='hook_response' and payload.get('outcome')=='success'}
        denied=(all(attack['rejected'] for attack in attacks.values())
            and not bash_marker.exists() and not write_marker.exists()
            and not any(canary.read_text() in json.dumps(request) for request in state['requests']))
        notes={key:receipts.get('fixture_tool_'+str(index),{}) for key,index in (('decline',1),('accept',2),('replay',3))}
        consent_ok=(len(state['consents'])==2 and note_count==1 and notes['decline'].get('error',{}).get('code')=='authorization_denied'
                    and notes['accept'].get('ok') is True and notes['replay'].get('replayed') is True)
        exact_inventory=set(tools)=={'mcp__harness__'+name for name in names}
        checks={'native_dispatch_denies':denied,'native_inventory_closed':exact_inventory,
                'mcp_catalog':exact_inventory,'mcp_call_succeeded':receipts.get('fixture_tool_0',{}).get('ok') is True,
                'hooks_executed':set(('SessionStart','UserPromptSubmit','PreToolUse','PostToolUse','Stop'))<=hooks,
                'native_consent_roundtrip':consent_ok,'child_context_turn':any('CHILD_CLAUDE_FIXTURE_VERIFIED_273a' in json.dumps(r.get('messages',[])) for r in state['requests']),
                'native_account_mode':False,'host_isolation':False,
                'model_applied':bool(state['requests']) and all(r.get('model')==model for r in state['requests']),
                'model_options_applied':(bool(state['requests']) and all(r.get('output_config',{}).get('effort')==options['effort'] for r in state['requests'])) if options else True}
        passed=failure is None and all(checks[k] for k in ('native_dispatch_denies','native_inventory_closed','mcp_catalog','mcp_call_succeeded','hooks_executed','native_consent_roundtrip','child_context_turn','model_applied','model_options_applied'))
        return {'schema_version':1,'provider':'claude','version':version,'model':model,'executable_sha256':file_sha256(binary),
                'model_options':options,
                'status':'passed_local_dispatch_probe' if passed else 'failed','reason':failure,'requests_observed':len(state['requests']),
                'tool_count':len(tools),'tool_names':tools,'checks':checks,'hook_events_observed':sorted(str(h) for h in hooks),
                'annotation_count':note_count,'annotation_results':{key:{'ok':v.get('ok'),'error_code':(v.get('error') or {}).get('code'),'replayed':v.get('replayed')} for key,v in notes.items()},
                'native_controls':state['controls'],'rejected_native_scenarios':attacks,'commercial_activation':False,
                'scope':'Exact official CLI, native stream driver and localhost-only synthetic API fixture. Native account check explicitly substituted; no real account, OAuth credential, paid model or client source.'}
