"""Actual pinned LiteLLM proxy against a loopback upstream and real private MCP."""
import asyncio
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import threading
import time

import httpx
import pytest

from harness.core import Capability, Registry, Runtime
from harness.product.api_connections import APIConnection
from harness.product.api_engine import APIEngine
from harness.product.native_policy import ProviderAdmissionError
from harness.transports.mcp import make_server


PINNED_VERSION='1.108.3'
PINNED_WHEEL_SHA256='4ac55c4a80be5b131659b1f42487de96fed69c6717745953c74fede1d6a5113c'


@pytest.mark.parametrize('protocol,streaming,thinking_mode',[
    ('chat_completions',True,None),('responses',True,None),
    ('responses',True,'standard'),('responses',True,'pro'),('responses',False,None),
],ids=['chat','responses','responses-standard-max','responses-pro-max','responses-nonstreaming'])
def test_real_litellm_proxy_alias_stream_tools_usage_and_rejections(request,tmp_path,monkeypatch,protocol,streaming,thinking_mode):
    import uvicorn
    executable=request.config.getoption('litellm_test_executable')
    if not executable:
        pytest.skip('Explicit pinned LiteLLM executable is required; no bundled gateway or paid request')
    executable=Path(executable).resolve()
    assert executable.is_file()
    installed=executable.parent.parent.parent
    if (installed/'artifact.json').is_file():
        artifact=json.loads((installed/'artifact.json').read_text())
        assert artifact['version']==PINNED_VERSION and artifact['wheel_sha256']==PINNED_WHEEL_SHA256
        wheels=list(installed.glob('litellm-'+PINNED_VERSION+'-*.whl'))
        assert len(wheels)==1 and hashlib.sha256(wheels[0].read_bytes()).hexdigest()==PINNED_WHEEL_SHA256
        gateway_integrity='verified_wheel_archive'
    else:
        release=executable.parent.parent
        complete=json.loads((release/'.complete.json').read_text())
        managed=release.parent.parent
        current=json.loads((managed/'current.json').read_text())
        distribution=Path(__file__).resolve().parents[2]/'product/gateway'
        manifest=json.loads((distribution/'manifest.json').read_text())
        lock=(distribution/'requirements-litellm.txt').read_bytes()
        lock_hash=hashlib.sha256(lock).hexdigest()
        assert complete['version']==current['version']==manifest['version']==PINNED_VERSION
        assert complete['requirements_sha256']==current['requirements_sha256']==manifest['requirements_sha256']==lock_hash
        assert (managed/current['python']).absolute()==executable.parent/'python'
        assert manifest['wheel_sha256']==PINNED_WHEEL_SHA256
        assert re.search(r'(?m)^litellm=='+re.escape(PINNED_VERSION)+r'\s*\\\n\s+--hash=sha256:'+PINNED_WHEEL_SHA256+r'\b',lock.decode())
        metadata=subprocess.run([str(executable.parent/'python'),'-I','-c',
            'import importlib.metadata;print(importlib.metadata.version("litellm"))'],
            env={'PATH':str(executable.parent)+':/usr/bin:/bin','LANG':'C.UTF-8'},capture_output=True,text=True,timeout=10,check=True)
        assert metadata.stdout.strip()==PINNED_VERSION
        gateway_integrity='managed_hash_locked_installation_and_installed_metadata'
    upstream_model='gpt-6-luna' if thinking_mode else 'fixture-model'
    received=[]
    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path=='/v1/'+('responses' if protocol=='responses' else 'chat/completions')
            assert self.headers['Authorization']=='Bearer fixture-upstream-only'
            payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            received.append(payload)
            assert payload['model']==upstream_model
            assert payload.get('stream',False) is streaming
            if thinking_mode:
                assert payload['reasoning']=={'effort':'max','mode':thinking_mode}
            if protocol=='responses':
                model='unexpected-model' if any(item.get('content')=='Mismatch' for item in payload['input']) else upstream_model
                completed=any(item.get('type')=='function_call_output' for item in payload['input'])
                text='La valeur observée est confirmée.' if completed else 'Je consulte.'
                message={'id':'msg-fixture','type':'message','status':'completed','role':'assistant',
                    'content':[{'type':'output_text','text':text,'annotations':[]}]}
                output=[{'id':'rs-fixture','type':'reasoning','summary':[],'encrypted_content':'private-opaque-fixture'},message]
                if not completed:
                    output.append({'id':'fc-fixture','type':'function_call','status':'completed','call_id':'call-fixture',
                        'name':'note_read','arguments':'{"value":"observed"}'})
                full={'id':'resp-'+str(len(received)),'object':'response','created_at':int(time.time()),'status':'completed',
                    'model':model,'output':output,'error':None,'incomplete_details':None,'instructions':None,'metadata':{},
                    'max_output_tokens':1024,'parallel_tool_calls':True,'previous_response_id':None,
                    'reasoning':{**payload.get('reasoning',{}),'summary':None},'store':False,'temperature':1,'top_p':1,
                    'text':{'format':{'type':'text'}},'tool_choice':'auto','tools':[],'truncation':'disabled','user':None,
                    'usage':{'input_tokens':12,'output_tokens':8,'total_tokens':20,
                             'input_tokens_details':{'cached_tokens':3},'output_tokens_details':{'reasoning_tokens':2}}}
                if not streaming:
                    data=json.dumps(full).encode()
                    self.send_response(200)
                    self.send_header('Content-Type','application/json')
                    self.send_header('Content-Length',str(len(data)))
                    self.end_headers();self.wfile.write(data)
                    return
                frames=[{'type':'response.created','response':{**full,'status':'in_progress','output':[],'usage':None},'sequence_number':0},
                    {'type':'response.output_text.delta','delta':text,'item_id':'msg-fixture','output_index':1,'content_index':0,'sequence_number':1},
                    {'type':'response.completed','response':full,'sequence_number':2}]
                data=''.join('data: '+json.dumps(frame)+'\n\n' for frame in frames).encode()
                self.send_response(200)
                self.send_header('Content-Type','text/event-stream')
                self.send_header('Content-Length',str(len(data)))
                self.end_headers()
                for offset in range(0,len(data),19):
                    self.wfile.write(data[offset:offset+19])
                    self.wfile.flush()
                return
            model='unexpected-model' if any(item.get('content')=='Mismatch' for item in payload['messages']) else 'fixture-model'
            completed=any(item.get('role')=='tool' for item in payload['messages'])
            base={'id':'upstream-response-'+str(len(received)),'object':'chat.completion.chunk','created':int(time.time()),'model':model}
            if completed:
                frames=[{**base,'choices':[{'index':0,'delta':{'role':'assistant','content':'La valeur observée est confirmée.'},'finish_reason':None}]},
                        {**base,'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]}]
            else:
                frames=[{**base,'choices':[{'index':0,'delta':{'role':'assistant','content':'Je consulte.','tool_calls':[
                    {'index':0,'id':'call-fixture','type':'function','function':{'name':'note_read','arguments':'{"value":'}}]},'finish_reason':None}]},
                    {**base,'choices':[{'index':0,'delta':{'tool_calls':[{'index':0,'function':{'arguments':'"observed"}'}}]},'finish_reason':'tool_calls'}]}]
            frames.append({**base,'choices':[],'usage':{'prompt_tokens':12,'completion_tokens':8,'total_tokens':20,
                'prompt_tokens_details':{'cached_tokens':3}}})
            body=''.join('data: '+json.dumps(frame)+'\n\n' for frame in frames)+'data: [DONE]\n\n'
            data=body.encode()
            self.send_response(200)
            self.send_header('Content-Type','text/event-stream')
            self.send_header('Content-Length',str(len(data)))
            self.end_headers()
            # Fragment both SSE and function JSON at the actual HTTP boundary.
            for offset in range(0,len(data),19):
                self.wfile.write(data[offset:offset+19])
                self.wfile.flush()
        def log_message(self,*args):
            pass
    upstream=ThreadingHTTPServer(('127.0.0.1',0),Upstream)
    upstream_thread=threading.Thread(target=upstream.serve_forever,daemon=True)
    reservation=socket.socket()
    reservation.bind(('127.0.0.1',0))
    gateway_port=reservation.getsockname()[1]
    reservation.close()
    config=tmp_path/'gateway.yaml'
    config.write_text(json.dumps({'model_list':[{'model_name':'fixture-alias','litellm_params':{
            'model':'openai/'+upstream_model,'api_base':f'http://127.0.0.1:{upstream.server_port}/v1',
        'api_key':'os.environ/FIXTURE_UPSTREAM_KEY'},'model_info':{'mode':'responses' if protocol=='responses' else 'chat'}}],
        'general_settings':{'master_key':'os.environ/FIXTURE_GATEWAY_KEY'},
        'router_settings':{'num_retries':0,'timeout':10},
        'litellm_settings':{'telemetry':False,'num_retries':0,'request_timeout':10,'drop_params':False}}))
    config.chmod(0o600)
    # This is a qualification-only egress guard, not a product sandbox feature.
    # Third-party startup cannot receive operator environment or reach a model.
    launcher=tmp_path/'gateway_runner.py'
    audit=tmp_path/'gateway_environment.json'
    denied=tmp_path/'blocked_network.jsonl'
    launcher.write_text('''import ipaddress,json,os,runpy,socket,sys
from pathlib import Path
Path(sys.argv[2]).write_text(json.dumps({"operator_sentinel_present": bool(os.getenv("OPERATOR_SOURCE_SECRET_SENTINEL")),"environment_keys": sorted(os.environ)}))
denied=Path(sys.argv[3])
original_connect=socket.socket.connect
original_resolve=socket.getaddrinfo
def allowed(host):
    if host in (None,"localhost",b"localhost"): return True
    try: return ipaddress.ip_address(host.decode() if isinstance(host,bytes) else host).is_loopback
    except ValueError: return False
def resolve(host,*args,**kwargs):
    if not allowed(host):
        with denied.open("a") as file: file.write(json.dumps({"operation":"dns","host":str(host)})+"\\n")
        raise OSError("qualification permits loopback only")
    return original_resolve(host,*args,**kwargs)
def connect(self,address):
    if isinstance(address,tuple) and not allowed(address[0]):
        with denied.open("a") as file: file.write(json.dumps({"operation":"connect","host":str(address[0])})+"\\n")
        raise OSError("qualification permits loopback only")
    return original_connect(self,address)
socket.getaddrinfo=resolve
socket.socket.connect=connect
executable=sys.argv[1]
sys.argv=[executable,*sys.argv[4:]]
runpy.run_path(executable,run_name="__main__")
''')
    monkeypatch.setenv('OPERATOR_SOURCE_SECRET_SENTINEL','must-not-reach-proxy')
    environment={'PATH':str(executable.parent)+':/usr/bin:/bin','LANG':'C.UTF-8','PYTHONNOUSERSITE':'1',
        'LITELLM_LOCAL_MODEL_COST_MAP':'True','LITELLM_MODE':'PRODUCTION','LITELLM_TELEMETRY_DISABLED':'True',
        'DO_NOT_TRACK':'1','FIXTURE_UPSTREAM_KEY':'fixture-upstream-only','FIXTURE_GATEWAY_KEY':'fixture-gateway-only'}
    monkeypatch.setenv('HARNESS_GATEWAY_TEST_KEY','fixture-gateway-only')
    registry,observed=Registry(),[]
    registry.register(Capability('note.read','Lire une valeur vérifiée',lambda args,context:observed.append(args) or {'value':'observed'},
        input_schema={'type':'object','properties':{'value':{'type':'string'}},'required':['value'],'additionalProperties':False}))
    runtime=Runtime(registry)
    mcp_socket=socket.socket()
    mcp_socket.bind(('127.0.0.1',0))
    mcp_socket.listen()
    mcp_port=mcp_socket.getsockname()[1]
    mcp_token='fixture-private-mcp-token-qualification-123456789'
    mcp=make_server(runtime,transport='streamable-http',host='127.0.0.1',port=mcp_port,token=mcp_token)
    mcp_server=uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(),log_level='error',timeout_graceful_shutdown=2))
    mcp_thread=threading.Thread(target=mcp_server.run,kwargs={'sockets':[mcp_socket]},daemon=True)
    log=tempfile.TemporaryFile()
    process=None
    events=[]
    try:
        upstream_thread.start()
        mcp_thread.start()
        version=subprocess.run([str(executable.parent/'python'),str(launcher),str(executable),str(audit),str(denied),'--version'],
            cwd=tmp_path,env=environment,capture_output=True,text=True,timeout=20)
        assert version.returncode==0 and 'Current Version = '+PINNED_VERSION in version.stdout
        process=subprocess.Popen([str(executable.parent/'python'),str(launcher),str(executable),str(audit),str(denied),
            '--config',str(config),'--host','127.0.0.1','--port',str(gateway_port),'--num_workers','1'],
            cwd=tmp_path,env=environment,stdout=log,stderr=log)
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            if process.poll() is not None:
                log.seek(0)
                raise AssertionError(log.read().decode(errors='replace')[-8000:])
            try:
                if httpx.get(f'http://127.0.0.1:{gateway_port}/health/liveliness',timeout=.3).status_code==200 and mcp_server.started:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(.1)
        else:
            log.seek(0)
            raise AssertionError(log.read().decode(errors='replace')[-8000:])
        connection=APIConnection(id='actual-gateway',driver='litellm',protocol=protocol,
            endpoint=f'http://127.0.0.1:{gateway_port}/v1/'+('responses' if protocol=='responses' else 'chat/completions'),
            api_key_env='HARNESS_GATEWAY_TEST_KEY',workspace_ids=('main',),
            models=({'id':'fixture-alias','supports_streaming':streaming},'not-deployed'),
            state='qualification_only',allow_insecure_loopback=True,model_aliases={'fixture-alias':[upstream_model]})
        async def scenario(model,message,task_id):
            async def emit(kind,payload):
                events.append((kind,payload))
            options={'reasoning_effort':'max','reasoning_mode':thinking_mode} if thinking_mode else {}
            engine=APIEngine(connection.profile(model,options),f'http://127.0.0.1:{mcp_port}/mcp',mcp_token,None)
            try:
                return await engine.send({'task_id':task_id,'user_id':'fixture','workspace_id':'main'},message,emit)
            finally:
                await engine.close()
        assert asyncio.run(scenario('fixture-alias','Analyse fixture','success'))['ok']
        assert observed==[{'value':'observed'}]
        assert len(received)==2
        if protocol=='responses':
            assert received[1]['input'][-1]['type']=='function_call_output'
            assert any(item.get('encrypted_content')=='private-opaque-fixture' for item in received[1]['input'])
            assert 'private-opaque-fixture' not in json.dumps(events)
        else:
            assert received[1]['messages'][-1]['role']=='tool'
        assert any(kind=='assistant.message' and payload['channel']=='final' for kind,payload in events)
        usage=[payload for kind,payload in events if kind=='usage.sample']
        assert len(usage)==2 and all(sample['input_tokens']==12 and sample['output_tokens']==8 for sample in usage)
        applied=[payload for kind,payload in events if kind=='model.selection']
        assert all(item['requested']['model_id']=='fixture-alias' for item in applied)
        assert all(item['effective']['gateway_model_id'] in ('fixture-alias',upstream_model) for item in applied),applied
        assert all(item['effective']['gateway_selection_status']=='accepted' for item in applied)
        assert all(item['effective']['status']=='submitted_not_confirmed' for item in applied)
        assert all(item['effective']['upstream_model_status']=='not_confirmed' for item in applied)
        try:
            asyncio.run(scenario('not-deployed','Unknown','unknown'))
        except ProviderAdmissionError as error:
            assert error.code in ('api_request_rejected','api_model_or_endpoint_unavailable')
        else:
            raise AssertionError('Undeployed gateway model was accepted')
        assert len(received)==2
        # The actual proxy restamps the unexpected upstream model as the alias.
        # Record this limitation instead of fabricating an upstream confirmation.
        masked=False
        try:
            assert asyncio.run(scenario('fixture-alias','Mismatch','mismatch'))['ok']
            masked=True
            assert len(observed)==2 and len(received)==4
        except ProviderAdmissionError as error:
            assert error.code=='model_selection_mismatch'
            assert len(observed)==1 and len(received)==3
        assert all(payload['effective']['upstream_model_status']=='not_confirmed'
                   for kind,payload in events if kind=='model.selection')
        environment_report=json.loads(audit.read_text())
        assert environment_report['operator_sentinel_present'] is False
        assert not denied.exists(),denied.read_text() if denied.exists() else ''
        assert 'fixture-gateway-only' not in json.dumps(events)
        assert 'fixture-upstream-only' not in json.dumps(received)
        manifest=json.loads((Path(__file__).resolve().parents[2]/'src/harness/product_manifest.json').read_text())
        report={'product_version':manifest['version'],'status':'passed','gateway':{'name':'LiteLLM','version':PINNED_VERSION,
            'version_source':'actual_cli_and_'+gateway_integrity,'wheel_sha256':PINNED_WHEEL_SHA256,
            'wheel_archive_rehashed':gateway_integrity=='verified_wheel_archive','core_dependency':False},'checks':{
            'actual_proxy_process':True,'real_private_mcp':True,'fragmented_tool_stream':streaming,'tool_continuation':True,
            'streaming':streaming,'reasoning_mode_forwarded':thinking_mode,
            'alias_observed':True,'usage_reported':True,'unknown_model_rejected':True,
            'protocol':protocol,'upstream_mismatch_masked_by_gateway':masked,'upstream_model_confirmed':False,
            'operator_environment_excluded':True,'loopback_only':True,'paid_inference':False,'native_cli_called':False},
            'limits':['This gateway rewrites response.model to the routing alias; its ordinary response does not verify the upstream model.']}
        destination=Path(request.config.getoption('litellm_test_report') or tmp_path/'litellm-qualification.json')
        if request.config.getoption('litellm_test_report'):
            case=protocol+('-'+thinking_mode+'-max' if thinking_mode else '')+('-nonstreaming' if not streaming else '')
            destination=destination.with_name(destination.stem+'-'+case+destination.suffix)
        destination.parent.mkdir(parents=True,exist_ok=True)
        destination.write_text(json.dumps(report,indent=2))
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        mcp_server.should_exit=True
        mcp_thread.join(5)
        mcp_socket.close()
        upstream.shutdown()
        upstream.server_close()
        upstream_thread.join(3)
        log.close()
