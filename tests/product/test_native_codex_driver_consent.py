"""Real product CodexDriver + pinned binary + HTTP MCP + durable human consent.

The model endpoint, subscription account/read and enterprise identity are local
fixtures. No operator credential, paid inference or client source is used.
The product driver's initialize, hooks, policy, request handler and transport
remain real; this specifically detects a driver/probe negotiation divergence.
"""
import asyncio
from dataclasses import asdict,replace
import http.server
import json
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
import uvicorn

from backend_test import env,signing
from harness.clients.export import export_profiles
from harness.clients.hooks import _welcome_line
from harness.product.app import create_product_app
from harness.product.config import Workspace
from harness.product.native_codex import CodexDriver
from harness.product.native_policy import native_environment,sanitize_codex_catalog,worker_home
from harness.product.native_process import NativeRPC
from harness.product.native_versions import codex_empty_form_adapter
from harness.product.native_probe import ModelFixture,_handler
from harness.product.native_profile_cli import resolve_native_binary
from harness.product.providers import native_identity_sha256
from harness.product.store import ProductError
from harness.transports.tool_names import public_tool_names


def tool_receipts(requests):
    values={}
    for request in requests:
        for item in request.get('input',[]):
            if not isinstance(item,dict) or item.get('type')!='function_call_output':continue
            output=item.get('output')
            chunks=[output] if isinstance(output,str) else [v.get('text','') for v in output if isinstance(v,dict)] if isinstance(output,list) else []
            for text in chunks:
                if not isinstance(text,str):continue
                try:decoded=json.loads(text.split('Output:\n',1)[-1])
                except ValueError:continue
                if isinstance(decoded,dict) and type(decoded.get('ok')) is bool:
                    values[item.get('call_id')]=decoded
    return values


class ContextWindowFixture(ModelFixture):
    def response(self,body):
        value=super().response(body)
        # Counts are synthetic fixture data. The context window is deliberately
        # absent: the real SDK must derive it from its qualified native model
        # metadata/config, including the effective-window percentage.
        value['usage']={'input_tokens':100,'output_tokens':10,'total_tokens':110,
                        'input_tokens_details':{'cached_tokens':0},'output_tokens_details':{'reasoning_tokens':0}}
        return value


@pytest.mark.skipif(shutil.which('codex') is None,reason='No native installation is performed')
def test_real_product_codex_driver_routes_decline_accept_and_replay_to_durable_consent(tmp_path,monkeypatch,env):
    import harness.product.native_codex as native
    config,auth,token=env
    home=tmp_path/'inspection';home.mkdir();(home/'.codex').mkdir();(home/'.claude').mkdir()
    binary=resolve_native_binary('codex','codex')
    inspection_env=native_environment(home,'codex')
    version=subprocess.run([str(binary),'--version'],cwd=home,env=inspection_env,capture_output=True,
                           text=True,timeout=10,check=True).stdout.strip()
    adapter=codex_empty_form_adapter(version)
    if adapter is None:
        pytest.skip('This receipt requires an explicitly supported Codex protocol version')
    bundled=subprocess.run([str(binary),'debug','models','--bundled'],cwd=home,env=inspection_env,
        capture_output=True,text=True,timeout=10,check=True)
    catalog=sanitize_codex_catalog(json.loads(bundled.stdout))
    model=next((m['slug'] for m in catalog['models'] if m['slug']=='gpt-6.1-sol'),catalog['models'][0]['slug'])
    catalog_path=home/'models.json';catalog_path.write_text(json.dumps(catalog));catalog_path.chmod(0o600)
    source_root=tmp_path/'source';source_root.mkdir()
    fixture_db=source_root/'fixture.sqlite'
    with sqlite3.connect(fixture_db) as db:
        db.execute('CREATE TABLE purchases(id INTEGER PRIMARY KEY)')
    harness_config=source_root/'harness.toml'
    harness_config.write_text('[harness]\ncompatibility=true\nbootstrap_catalog=true\n'
        'grants=["read","legacy","legacy.write","data.write"]\n'
        '[harness.authorization]\nmode="required"\ntechnical_capabilities=["catalog.refresh"]\n'
        '[sources.fixture]\ndriver="sqlite"\nlocation='+json.dumps(str(fixture_db))+'\n')
    note='Document de recette CodexDriver ; aucune donnée client.'
    calls=[{'id':'fc_driver_capabilities','type':'function_call','call_id':'call_driver_capabilities',
            'name':'harness_capabilities','namespace':'mcp__harness','arguments':'{}'}]
    calls.append({'id':'fc_driver_plan_contract','type':'function_call','call_id':'call_driver_plan_contract',
        'name':'harness_capabilities','namespace':'mcp__harness',
        'arguments':json.dumps({'names':['file_write'],'details':True})})
    for suffix,key in (('decline','driver-decline'),('accept','driver-accept'),('replay','driver-accept')):
        args={'scope':'completeness','db':'fixture','schema_name':'main','table_name':'purchases',
              'column_name':'id','value':99,
              'runtime_context':{'idempotency_key':key}}
        calls.append({'id':'fc_driver_'+suffix,'type':'function_call','call_id':'call_driver_'+suffix,
                      'name':'quality_set_threshold','namespace':'mcp__harness','arguments':json.dumps(args)})
    for suffix, tool, args in (
            ('csv','file_write',{'path':'output/receipt.csv','create':True,'ops_json':json.dumps([
                {'op':'add_column','name':'id'},{'op':'add_column','name':'label'},
                {'op':'add_row','values':{'id':1,'label':'recette native'}},
            ])}),
            ('text','file_write',{'path':'output/receipt.txt','content':note}),
            ('markdown','file_write',{'path':'output/rapport.md','content':
             '# Recette documentaire\n\n```mermaid\nflowchart LR\n A[Source] --> B[Rapport]\n```'}),
            ('pdf','document_render',{'source_path':'output/rapport.md'})):
        calls.append({'id':'fc_driver_'+suffix,'type':'function_call','call_id':'call_driver_'+suffix,
            'name':tool,'namespace':'mcp__harness','arguments':json.dumps({
                **args,'runtime_context':{'idempotency_key':'driver-'+suffix}})})
    fixture=ContextWindowFixture([],calls,'Recette locale terminée, sans accès extérieur.',
                         _welcome_line()+'\nJe vérifie uniquement les confirmations de cette recette locale.')
    model_server=http.server.ThreadingHTTPServer(('127.0.0.1',0),_handler(fixture))
    model_thread=threading.Thread(target=model_server.serve_forever,daemon=True);model_thread.start()
    original_overrides=native.codex_overrides
    def offline_overrides(catalog,*,model,mcp_url=None,**kwargs):
        result=original_overrides(catalog,model=model,mcp_url=mcp_url,**kwargs)
        result.update({'model_provider':'isolated_driver_fixture',
            'model_providers.isolated_driver_fixture':{'name':'Isolated driver fixture',
                'base_url':f'http://127.0.0.1:{model_server.server_port}/v1','wire_api':'responses',
                'requires_openai_auth':False,'request_max_retries':0,'stream_max_retries':0},
            'features.enable_request_compression':False})
        return result
    # Only the model endpoint is redirected. No production configuration can
    # activate these pytest substitutions or skip native account admission.
    monkeypatch.setattr(native,'codex_overrides',offline_overrides)
    account={'type':'chatgpt','email':'native-driver@example.invalid','planType':'team'}
    rpc_call=NativeRPC.call
    native_methods=[]
    async def no_real_account_read(rpc,method,params=None):
        native_methods.append(method)
        if method=='account/read':
            return {'account':dict(account)}
        return await rpc_call(rpc,method,params)
    monkeypatch.setattr(NativeRPC,'call',no_real_account_read)
    class Providers:
        def __init__(self):
            self.workers_root=tmp_path/'workers';self.drivers={};self.app=None;self.handler=None;self.forms=[]
        def configure_runtime(self,**kwargs):
            self.mcp_url=kwargs['mcp_url'];self.identity=kwargs['mcp_identity'];self.admit=kwargs['workspace_admission']
        def set_consent_handler(self,handler):
            async def observed(binding,params):
                self.forms.append({'mode':params.get('mode'),'requestedSchema':params.get('requestedSchema')})
                return await handler(binding,params)
            self.handler=observed
        def status(self,*args,**kwargs):return {'providers':{'codex':{'status':'qualification_only','accounts':[]}}}
        def capabilities(self):return {'fixture':True,'real_native_account':False}
        def authorize_binding(self,binding):
            if binding['account_id']!='personal':raise ProductError('account_denied','Compte refusé.',403)
        async def send(self,binding,message,emit):
            self.admit(binding)
            runtime=self.app.state.runtime_bridge.runtime(config.workspaces[0])
            names=public_tool_names(runtime.registry.describe())
            assert {'harness_capabilities','harness_read_result','file_write','quality_set_threshold'}<=set(names)
            worker=worker_home(self.workers_root,binding)
            export_profiles(worker/'workspace',client='codex',mcp_url=self.mcp_url,
                token_env='HARNESS_WORKER_MCP_TOKEN',python_executable=sys.executable,profile_mode='business')
            profile=SimpleNamespace(provider='codex',version=version,executable=binary,catalog=catalog_path,model=model,
                model_options={'reasoning_effort':'medium'},settings={'mcp_tool_names':names})
            native_account=SimpleNamespace(native_workspace_id='isolated-fixture-workspace',
                native_identity_sha256=native_identity_sha256(account))
            driver=CodexDriver(profile,native_account,worker,self.mcp_url,self.identity(binding),self.handler)
            self.drivers[binding['task_id']]=driver
            try:
                self.last_result=await driver.send(binding,message,emit)
                self.admitted_schemas=driver.admitted_schemas
                return self.last_result
            except Exception as error:
                self.last_error=repr(error)
                self.last_context_error=getattr(error,'context_preflight',None)
                raise
            finally:self.drivers.pop(binding['task_id'],None);await driver.close()
        async def cancel(self,task_id):
            if task_id in self.drivers:await self.drivers[task_id].cancel()
        async def close(self):
            await asyncio.gather(*(driver.close() for driver in self.drivers.values()))
    listener=socket.socket();listener.bind(('127.0.0.1',0))
    origin=f'http://127.0.0.1:{listener.getsockname()[1]}'
    workspace=Workspace('main',config_path=harness_config,groups=('analysts',),
        capabilities=('read','legacy','legacy.write'),sources=('fixture',))
    config=replace(config,port=listener.getsockname()[1],allowed_hosts=('127.0.0.1','localhost'),
                   allowed_origins=(origin,),workspaces=(workspace,))
    # Source access is a separate, explicit operator preparation. Starting the
    # harness or a native worker must not silently initialize a client catalog.
    from harness.product_admin import initialize_catalog
    operator_config=tmp_path/'product.json'
    operator_config.write_text(json.dumps(asdict(config),default=str))
    prepared=initialize_catalog(operator_config,'main',confirm_source_access=True,
                                idempotency_key='explicit-local-fixture-bootstrap')
    assert prepared['initialized'] and prepared['models_called']==0
    assert prepared['source_services_started'] is False
    providers=Providers();app=create_product_app(config,authenticator=auth,provider_manager=providers);providers.app=app
    def thresholds():
        runtime=app.state.runtime_bridge.runtime(workspace)
        with runtime.data_service._connect() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='completeness_threshold'").fetchone() is None:
                return []
            return [tuple(row) for row in db.execute('SELECT min_fill_pct FROM completeness_threshold '
                'WHERE db=? AND schema_name=? AND table_name=? AND column_name=?',
                ('fixture','main','purchases','id')).fetchall()]
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=config.port,access_log=False,log_level='critical'))
    thread=threading.Thread(target=lambda:server.run(sockets=[listener]),daemon=True);thread.start()
    deadline=time.monotonic()+10
    while not server.started and thread.is_alive() and time.monotonic()<deadline:time.sleep(.01)
    try:
        assert server.started,'Isolated backend did not start'
        # The quality-registry mutation needs the existing workspace-management
        # permission; document creation alone must not confer it.
        with httpx.Client(base_url=origin,headers={'Authorization':'Bearer '+token(groups=['analysts','operators'])},timeout=10) as client:
            identity=client.get('/api/v1/me')
            assert identity.status_code==200,identity.text
            administration=client.get('/api/v1/admin/state')
            assert administration.status_code==200,administration.text
            assigned=client.put('/api/v1/admin/users/'+identity.json()['user_id']+'/assignments',json={
                'workspace_id':'main','profile_ids':['admin'],'sources':['fixture'],'connections':[],
                'active':True,'expected_revision':administration.json()['revision'],
                'idempotency_key':'fixture-quality-registry-permission'})
            assert assigned.status_code==200,assigned.text
            identity=client.get('/api/v1/me')
            assert identity.status_code==200,identity.text
            assert 'workspace.manage' in identity.json()['workspaces'][0]['permissions']
            response=client.post('/api/v1/sessions',json={'workspace_id':'main','provider':'codex','account_id':'personal'})
            assert response.status_code==201,response.text
            sid=response.json()['id']
            response=client.post(f'/api/v1/sessions/{sid}/messages',json={
                'text':'Après confirmation, applique le paramétrage local prévu par cette recette, puis crée les documents CSV, TXT, Markdown et PDF demandés.',
                'idempotency_key':'native-driver-consent'})
            assert response.status_code==202,response.text
            prompts=[];resolved=set();events=[];cursor=0;deadline=time.monotonic()+45
            while time.monotonic()<deadline:
                response=client.get(f'/api/v1/sessions/{sid}/events',params={'after':cursor})
                assert response.status_code==200,response.text
                page=response.json();received=page['events']
                assert all(event['sequence']>cursor for event in received),page
                assert [event['sequence'] for event in received]==sorted({event['sequence'] for event in received}),page
                assert page['cursor']==(received[-1]['sequence'] if received else cursor),page
                cursor=page['cursor'];events.extend(received)
                for event in received:
                    if event['type']!='consent.requested' or event['payload']['id'] in resolved:continue
                    proposal=event['payload'];resolved.add(proposal['id']);prompts.append(proposal)
                    assert proposal['content']['requestedSchema']=={'type':'object','properties':{},'additionalProperties':False}
                    assert thresholds()==[],'The quality registry must not change before exact human acceptance'
                    assert client.get(f'/api/v1/sessions/{sid}/artifacts').json()['artifacts']==[]
                    decision='decline' if len(prompts)==1 else 'accept'
                    reply=client.post('/api/v1/decisions/'+proposal['id'],json={'decision':decision,'fingerprint':proposal['fingerprint']})
                    assert reply.status_code==200,reply.text
                if any(e['type'] in {'task.completed','task.failed','task.interrupted'} for e in events):break
                time.sleep(.1)
            assert any(e['type']=='task.completed' for e in events),{
                'provider_error':getattr(providers,'last_error',None),
                'context_preflight':getattr(providers,'last_context_error',None),
                'terminal':[(e['type'],e['payload']) for e in events if e['type'] in ('task.failed','error')]}
            assert len(prompts)==2,providers.forms
            assert thresholds()==[(99.0,)]
            assert [p['content']['mode'] for p in prompts]==['form','form']
            assert all(p['content']['native_requested_schema']=={'type':'object','properties':{}} for p in prompts)
            assert all(p['content']['native_schema_adapter']==adapter for p in prompts)
            assert [e['payload']['status'] for e in events if e['type']=='consent.resolved']==['decline','accept']
            assert not any(e['type']=='consent.unavailable' for e in events)
            assert any(e['type']=='artifact.ready' for e in events)
            assert 'account/read' in native_methods
            assert fixture.requests and all(r.get('model')==model for r in fixture.requests)
            assert 'file_write' in providers.admitted_schemas
            assert 'urn:data-explorer:spreadsheet-plan:1' not in json.dumps(providers.admitted_schemas), \
                'Full operation plans must not inflate the actual admitted MCP declarations'
            preflight=[event['payload'] for event in events if event['type']=='internal.context'
                       and event['payload'].get('scope')=='native_request_increment']
            assert len(preflight)==1 and preflight[0]['schemas_included'] is True
            assert preflight[0]['sdk_history_included'] is False and preflight[0]['estimate_exact'] is False
            assert preflight[0]['estimated_input_tokens']<=preflight[0]['input_limit']
            observed=[event['payload'] for event in events if event['type']=='context.usage']
            assert observed and observed[-1]['max_tokens']==preflight[0]['max_tokens']
            assert 'harness_context_anchor' in json.dumps(fixture.requests,ensure_ascii=False)
            results=tool_receipts(fixture.requests)
            detail=results['call_driver_plan_contract']
            assert detail['ok'] is True
            recorded=app.state.runtime_bridge.runtime(workspace).store.get_call(detail['call_id'])['result']
            operation_contract=recorded['data']['items'][0]['operation_contracts']['ops_json']
            assert operation_contract['version']=='spreadsheet-plan-1'
            assert operation_contract['schema']['$id']=='urn:data-explorer:spreadsheet-plan:1'
            assert results['call_driver_decline']['error']['code']=='authorization_denied'
            assert results['call_driver_accept']['ok'] is True
            assert results['call_driver_replay']['ok'] is True and results['call_driver_replay']['replayed'] is True
            assert results['call_driver_csv']['ok'] is True
            assert results['call_driver_text']['ok'] is True
            assert results['call_driver_markdown']['ok'] is True
            assert results['call_driver_pdf']['ok'] is True
            artifact=results['call_driver_pdf']['data']['artifact']
            assert artifact['source_artifact_id']==results['call_driver_markdown']['data']['artifact']['id']
            assert any(event['type']=='artifact.ready' and event['payload']['id']==artifact['id'] for event in events)
            published=client.get(f'/api/v1/sessions/{sid}/artifacts')
            assert published.status_code==200,published.text
            assert {item['name'] for item in published.json()['artifacts']}=={'receipt.csv','receipt.txt','rapport.md','rapport.pdf'}
            assert len([event for event in events if event['type']=='artifact.ready'])==4
            csv=results['call_driver_csv']['data']['artifact']
            downloaded_csv=client.get(csv['url'])
            assert downloaded_csv.status_code==200,downloaded_csv.text
            assert downloaded_csv.content==b'id,label\r\n1,recette native\r\n'
            text=results['call_driver_text']['data']['artifact']
            downloaded=client.get(text['url'])
            assert downloaded.status_code==200,downloaded.text
            assert downloaded.content==note.encode('utf-8')
            with sqlite3.connect(fixture_db) as db:
                assert db.execute('SELECT COUNT(*) FROM purchases').fetchone()[0]==0
    finally:
        server.should_exit=True;thread.join(timeout=8);listener.close()
        model_server.shutdown();model_server.server_close();model_thread.join(timeout=2)
    assert not thread.is_alive(),'Isolated product backend must stop its owned native drivers'
