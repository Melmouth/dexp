"""Behavioral boundary tests with real JWT signatures and no external services."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import jwt
import pytest

from harness.product.app import create_product_app
from harness.product.auth import OIDCAuthenticator, user_identifier
from harness.product.config import ProductConfig, Workspace
from harness.product.store import ProductError, ProductStore


ISSUER='https://identity.example.test'
AUDIENCE='harness-api'


@pytest.fixture(scope='module')
def signing():
    return rsa.generate_private_key(public_exponent=65537,key_size=2048)


class Keys:
    def __init__(self,key):self.key=key
    def get_signing_key_from_jwt(self,token):return SimpleNamespace(key=self.key)


class Providers:
    def __init__(self,consent=False):self.calls=0;self.effects=0;self.handler=None;self.consent=consent
    def status(self,user_id=None,workspace_id=None):
        return {'providers':{'codex':{'status':'qualification_only','accounts':[
            {'account_id':'personal','label':'Mon compte','status':'configured'}] if user_id else []}}}
    def capabilities(self):return {'fixture':True}
    def authorize_binding(self,binding):
        if binding['account_id']!='personal':raise ProductError('account_denied','Compte refusé.',403)
    def set_consent_handler(self,handler):self.handler=handler
    async def send(self,context,text,emit):
        self.calls+=1
        await emit('internal.context',{'role':'user','text':'contexte de hook'})
        await emit('assistant.delta',{'text':'Analyse métier.'})
        if self.consent:
            reply=await self.handler(context,{'request_id':'native-1','message':'Enregistrer cette connaissance exacte',
                'requestedSchema':{'type':'object','properties':{},'additionalProperties':False}})
            if reply['action']=='accept':self.effects+=1
        return {'ok':True,'text':'Analyse métier.'}
    async def cancel(self,task_id):return True


@pytest.fixture
def env(tmp_path,signing):
    config=ProductConfig(state=tmp_path/'state',allowed_hosts=('testserver',),
        allowed_origins=('https://testserver',),issuer=ISSUER,audience=AUDIENCE,
        jwks_url=ISSUER+'/keys',operator_groups=('operators',),
        workspaces=(Workspace('main',groups=('analysts',),capabilities=('read','knowledge.write')),))
    auth=OIDCAuthenticator(config,jwks_client=Keys(signing.public_key()))
    def token(subject='alice',groups=None,**extra):
        now=int(time.time())
        claims={'iss':ISSUER,'aud':AUDIENCE,'sub':subject,'iat':now,'exp':now+240,
                'groups':['analysts'] if groups is None else groups,**extra}
        return jwt.encode(claims,signing,algorithm='RS256')
    return config,auth,token


def headers(token):return {'Authorization':'Bearer '+token}


def session(client,token):
    return client.post('/api/v1/sessions',headers=headers(token),json={
        'workspace_id':'main','provider':'codex','account_id':'personal','title':'Achats'} )


def wait_for(client,token,sid,predicate,*,attempts=100,timeout_seconds=None,diagnostics=None):
    from httpx import TimeoutException
    started=time.monotonic()
    deadline=started+timeout_seconds if timeout_seconds is not None else None
    polls=0;events=[];status=None;cursor=0
    while polls<attempts if deadline is None else time.monotonic()<deadline:
        options={} if deadline is None else {'timeout':min(5,max(.001,deadline-time.monotonic())),
            'params':{'after':cursor}}
        try:response=client.get(f'/api/v1/sessions/{sid}/events',headers=headers(token),**options)
        except TimeoutException as error:
            if deadline is None:raise
            status=type(error).__name__;break
        status=response.status_code;polls+=1
        if deadline is not None and status!=200:break
        received=response.json().get('events',[])
        if deadline is None:
            events=received
        else:
            assert all(event['sequence']>cursor for event in received)
            assert [event['sequence'] for event in received]==sorted({event['sequence'] for event in received})
            events.extend(received)
            if received:cursor=received[-1]['sequence']
        if predicate(events):return events
        # This is an integration wait, not a load test. Read each event once
        # and leave CPU to the genuine HTTP/MCP/PDF work under parallel suites.
        time.sleep(.01 if deadline is None else min(.1,max(0,deadline-time.monotonic())))
    recent=[{'sequence':event.get('sequence'),'type':event.get('type'),
        **{key:event.get('payload',{}).get(key) for key in ('name','status','error_code')
           if key in event.get('payload',{})}} for event in events[-20:]]
    raise AssertionError('Expected event was not observed: '+json.dumps({
        'elapsed_seconds':round(time.monotonic()-started,3),'polls':polls,'http_status':status,
        'recent_events':recent,'diagnostics':diagnostics() if diagnostics else None}))


def test_real_jwt_validated_without_network(env):
    config,auth,token=env
    p=auth.authenticate(token())
    assert p.subject=='alice' and auth.workspace_ids(p)==['main']
    assert p.user_id==user_identifier(ISSUER,'alice')


@pytest.mark.parametrize('override',[{'aud':'other'},{'iss':'https://evil.test'},{'exp':1},
    {'iat':1},{'sub':''},{'iat':True},{'groups':'analysts'},{'groups':[1]}])
def test_jwt_bad_claims_rejected(env,override):
    _,auth,token=env
    with pytest.raises(Exception) as caught:auth.authenticate(token(**override))
    assert caught.value.status_code==401


def test_algorithm_confusion_rejected(env):
    _,auth,_=env
    forged=jwt.encode({'iss':ISSUER,'aud':AUDIENCE,'sub':'alice','iat':int(time.time()),
                       'exp':int(time.time())+100},'not-the-signing-key-not-the-real-key-12345',algorithm='HS256')
    with pytest.raises(Exception) as caught:auth.authenticate(forged)
    assert caught.value.status_code==401


def test_public_status_no_account_or_identity(env):
    config,auth,token=env
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=Providers()),base_url='https://testserver') as c:
        r=c.get('/api/v1/status')
        assert r.status_code==200 and r.json()['schema_version']==1
        assert 'personal' not in r.text and 'alice' not in r.text
        assert c.get('/api/v1/me').status_code==401
        assert c.get('/docs').status_code==404
        assert c.get('/openapi.json').status_code==404


def test_host_and_origin_forgery_rejected(env):
    config,auth,token=env
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=Providers()),base_url='https://testserver') as c:
        assert c.get('/api/v1/status',headers={'Host':'evil.test'}).status_code==400
        assert c.get('/api/v1/status',headers={'Origin':'https://evil.test'}).status_code==403
        assert c.get('/api/v1/status',headers={'Origin':'https://testserver'}).status_code==200


def test_me_uses_admin_workspace_and_provider_account_list(env):
    config,auth,token=env
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=Providers()),base_url='https://testserver') as c:
        m=c.get('/api/v1/me',headers=headers(token())).json()
        assert m['workspaces'][0]['id']=='main'
        assert m['accounts'][0]['account_id']=='personal'
        assert m['roles']==['business']
        assert c.get('/api/v1/me',headers=headers(token(groups=['other']))).json()['workspaces']==[]


def test_workspace_and_account_not_user_selected_authority(env):
    config,auth,token=env
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=Providers()),base_url='https://testserver') as c:
        assert session(c,token(groups=['other'])).status_code==403
        r=c.post('/api/v1/sessions',headers=headers(token()),json={
            'workspace_id':'main','provider':'codex','account_id':'stolen'})
        assert r.status_code==403
        r=c.post('/api/v1/sessions',headers=headers(token()),json={
            'workspace_id':'main','provider':'codex','account_id':'personal','role':'operator'})
        assert r.status_code==422


def test_private_sessions_and_events(env):
    config,auth,token=env
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=Providers()),base_url='https://testserver') as c:
        sid=session(c,token()).json()['id']
        assert c.get('/api/v1/sessions',headers=headers(token('bob'))).json()=={'sessions':[]}
        assert c.get(f'/api/v1/sessions/{sid}/events',headers=headers(token('bob'))).status_code==404
        assert c.post(f'/api/v1/sessions/{sid}/messages',headers=headers(token('bob')),
                      json={'text':'Lire','idempotency_key':'a'}).status_code==404


def test_message_idempotence_and_internal_context_not_forged_user(env):
    config,auth,token=env; providers=Providers()
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=providers),base_url='https://testserver') as c:
        t=token();sid=session(c,t).json()['id'];url=f'/api/v1/sessions/{sid}/messages'
        body={'text':'Qui sont les fournisseurs ?','idempotency_key':'intent-1'}
        first=c.post(url,headers=headers(t),json=body)
        assert first.status_code==202
        ev=wait_for(c,t,sid,lambda es:any(e['type']=='task.completed' for e in es))
        replay=c.post(url,headers=headers(t),json=body)
        assert replay.json()['task_id']==first.json()['task_id'] and replay.json()['replayed']
        assert providers.calls==1
        assert len([e for e in ev if e['type']=='user.message'])==1
        assert any(e['type']=='internal.context' for e in ev)
        assert c.post(url,headers=headers(t),json={**body,'text':'Autre demande'}).status_code==409
        cursor=ev[-1]['sequence']
        assert c.get(f'/api/v1/sessions/{sid}/events?after={cursor}',headers=headers(t)).json()=={'events':[],'cursor':cursor}


@pytest.mark.parametrize('decision,effects',[('accept',1),('decline',0),('cancel',0)])
def test_consent_human_roundtrip_and_foreign_user_rejected(env,decision,effects):
    config,auth,token=env; providers=Providers(consent=True)
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=providers),base_url='https://testserver') as c:
        t=token();sid=session(c,t).json()['id']
        c.post(f'/api/v1/sessions/{sid}/messages',headers=headers(t),json={'text':'Conserver cette règle','idempotency_key':'a'})
        ev=wait_for(c,t,sid,lambda es:any(e['type']=='consent.requested' for e in es))
        proposal=next(e['payload'] for e in ev if e['type']=='consent.requested')
        url='/api/v1/decisions/'+proposal['id']
        body={'decision':decision,'fingerprint':proposal['fingerprint']}
        assert c.post(url,headers=headers(token('bob')),json=body).status_code==404
        assert c.post(url,headers=headers(t),json={**body,'fingerprint':'0'*64}).status_code==409
        assert providers.effects==0
        assert c.post(url,headers=headers(t),json=body).status_code==200
        assert c.post(url,headers=headers(t),json=body).status_code==200
        other={**body,'decision':'decline' if decision=='accept' else 'accept'}
        assert c.post(url,headers=headers(t),json=other).status_code==409
        wait_for(c,t,sid,lambda es:any(e['type']=='task.completed' for e in es))
        assert providers.effects==effects


def test_operator_revocation_stops_pending_approval(env):
    config,auth,token=env; providers=Providers(consent=True)
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=providers),base_url='https://testserver') as c:
        t=token();sid=session(c,t).json()['id']
        c.post(f'/api/v1/sessions/{sid}/messages',headers=headers(t),json={'text':'Enregistrer','idempotency_key':'a'})
        wait_for(c,t,sid,lambda es:any(e['type']=='consent.requested' for e in es))
        assert c.post('/api/v1/admin/revoke',headers=headers(t),json={'user_id':'someone'}).status_code==403
        r=c.post('/api/v1/admin/revoke',headers=headers(token('admin',groups=['operators'])),
                 json={'user_id':user_identifier(ISSUER,'alice')})
        assert r.status_code==200
        assert c.get('/api/v1/me',headers=headers(t)).status_code==401
        assert providers.effects==0


def test_default_provider_is_disabled_not_fake_success(env):
    config,auth,token=env
    with TestClient(create_product_app(config,authenticator=auth),base_url='https://testserver') as c:
        assert session(c,token()).status_code==503


def test_static_files_cannot_traverse_and_csp(env,tmp_path):
    config,auth,token=env
    static=tmp_path/'public';static.mkdir();(static/'index.html').write_text('<p>Console</p>')
    (tmp_path/'private.env').write_text('NOT_A_REAL_SECRET')
    with TestClient(create_product_app(replace(config,static_root=static),authenticator=auth),base_url='https://testserver') as c:
        assert c.get('/console/').status_code==200
        assert c.get('/console/%2e%2e/private.env').status_code==404
        assert c.get('/console/.hidden').status_code==404
        assert c.get('/console/missing.js').status_code==404
        assert "frame-ancestors 'none'" in c.get('/console/').headers['content-security-policy']


def test_restart_records_uncertain_without_automatic_replay(tmp_path):
    state=tmp_path/'s';store=ProductStore(state)
    session=store.create_session('u',Workspace('w'),'codex','a','T')
    task,_=store.create_task(session,'Question','k',per_user=2,total=2)
    store.task_state(task['id'],'running');store.close()
    reopened=ProductStore(state);reopened.recover()
    assert reopened.task(task['id'],'u')['status']=='interrupted'
    assert reopened.task(task['id'],'u')['error_code']=='server_restarted'
    reopened.close()


def test_unknown_state_rejected_without_ddl_or_file_change(tmp_path):
    state=tmp_path/'s';state.mkdir();path=state/'product.sqlite3'
    db=sqlite3.connect(path);db.execute('CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)')
    db.execute("INSERT INTO meta VALUES('schema_version','999')");db.commit();db.close()
    before=path.read_bytes()
    with pytest.raises(ValueError,match='incompatible'):ProductStore(state)
    assert path.read_bytes()==before
    db=sqlite3.connect(path);assert db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()==[('meta',)];db.close()


def test_single_owner_required(tmp_path):
    state=tmp_path/'s';store=ProductStore(state)
    with pytest.raises(ValueError,match='single Linux'):ProductStore(state)
    store.close()
    reopened=ProductStore(state);reopened.close()


def test_concurrent_decision_first_valid_wins(tmp_path):
    store=ProductStore(tmp_path/'s');s=store.create_session('u',Workspace('w'),'codex','a','T')
    t,_=store.create_task(s,'Q','k',per_user=2,total=4)
    d=store.request_decision(s,t['id'],'r',{'message':'exact'},300)
    def take(choice):
        try:return store.decide(d['id'],'u',s['binding_id'],choice,d['fingerprint'])['status']
        except ProductError as exc:return exc.code
    with ThreadPoolExecutor(8) as pool:results=list(pool.map(take,['accept','decline']*4))
    final=store.decision(d['id'])['status']
    assert final in ('accept','decline')
    assert all(r in (final,'decision_resolved') for r in results)
    assert len([e for e in store.events(s['id']) if e['type']=='consent.resolved'])==1
    store.close()


def test_expired_decision_is_durably_expired(tmp_path):
    now=[100.0];store=ProductStore(tmp_path/'s',clock=lambda:now[0]);s=store.create_session('u',Workspace('w'),'codex','a','T')
    t,_=store.create_task(s,'Q','k',per_user=2,total=4)
    d=store.request_decision(s,t['id'],'r',{},1);now[0]=102
    with pytest.raises(ProductError,match='expir'):store.decide(d['id'],'u',s['binding_id'],'accept',d['fingerprint'])
    assert store.decision(d['id'])['status']=='expired';store.close()


@pytest.mark.parametrize('field,value',[('allowed_hosts','localhost'),('allowed_origins','https://test.test'),
                                        ('operator_groups','admins'),('port',True)])
def test_config_rejects_ambiguous_types(tmp_path,field,value):
    with pytest.raises(ValueError):ProductConfig(tmp_path/'s',**{field:value})


def test_config_load_rejects_string_list(tmp_path):
    p=tmp_path/'config.json';p.write_text(json.dumps({'allowed_hosts':'localhost'}))
    with pytest.raises(ValueError,match='array'):ProductConfig.load(p)


def test_workspace_never_treats_string_as_group_list():
    with pytest.raises(ValueError):Workspace('w',groups='admins')
    with pytest.raises(ValueError):Workspace('w',capabilities=('*',))


def test_runtime_bridge_refuses_source_scope_and_shared_state(env,tmp_path):
    from harness.product.runtime_bridge import RuntimeBridge
    config,_,_=env
    source=tmp_path/'source.sqlite';sqlite3.connect(source).close()
    runtime_config=tmp_path/'harness.toml'
    runtime_config.write_text('[harness]\nstate="business-state"\ncompatibility=true\ngrants=["read","legacy","legacy.write"]\n[sources.business]\ndriver="sqlite"\nlocation="source.sqlite"\n')
    workspace=Workspace('main',config_path=runtime_config,groups=('analysts',),capabilities=('read','legacy','legacy.write'),sources=('business',))
    bridge=RuntimeBridge(replace(config,workspaces=(workspace,)))
    with pytest.raises(ProductError) as e:bridge.runtime(replace(workspace,sources=()))
    assert e.value.code=='source_scope_not_admitted'
    runtime=bridge.runtime(workspace)
    from harness.transports.tool_names import public_capabilities
    assert len(public_capabilities(runtime.registry.describe()))==77
    forbidden=runtime.call('repository.read',{'path':str(runtime_config)})
    assert not forbidden.ok
    assert 'compatibility=true' not in str(forbidden.to_dict())
    with pytest.raises(ProductError) as denied:
        RuntimeBridge(replace(config,workspaces=(workspace,))).runtime(replace(workspace,exposed_root=tmp_path))
    assert denied.value.code=='workspace_exposes_operator_state'
    with pytest.raises(ProductError) as e:bridge.runtime(replace(workspace,id='other'))
    assert e.value.code=='workspace_state_shared'


def test_real_http_mcp_to_product_confirmation_to_existing_runtime(env,tmp_path):
    """Real MCP HTTP/SSE and runtime; the model driver is an explicit test double."""
    import socket
    import threading
    import httpx
    import uvicorn
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.types import ElicitResult
    config,auth,token=env
    runtime_config=tmp_path/'harness.toml'
    database=sqlite3.connect(tmp_path/'business.sqlite');database.execute('CREATE TABLE suppliers(id INTEGER)');database.commit();database.close()
    runtime_config.write_text('[harness]\nstate="business-state"\ncompatibility=true\ngrants=["read","legacy","legacy.write"]\n[sources.business]\ndriver="sqlite"\nlocation="business.sqlite"\n')
    workspace=Workspace('main',config_path=runtime_config,groups=('analysts',),capabilities=('read','legacy','legacy.write'),sources=('business',))
    class RealMCP(Providers):
        def configure_runtime(self,**kwargs):self.connection=kwargs
        async def send(self,context,text,emit):
            self.started=time.monotonic();self.phases=[]
            def phase(value):self.phases.append({'elapsed':round(time.monotonic()-self.started,3),'phase':value})
            phase('workspace_admission')
            self.connection['workspace_admission'](context)
            credential=self.connection['mcp_identity'](context)
            async def elicit(ctx,params):
                answer=await self.handler(context,{'request_id':'real-approval',**params.model_dump()})
                return ElicitResult(**answer)
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+credential}) as http:
                async with streamable_http_client(self.connection['mcp_url'],http_client=http) as (read,write,_):
                    async with ClientSession(read,write,elicitation_callback=elicit) as mcp:
                        await mcp.initialize()
                        listed=await mcp.list_tools()
                        assert {'doc_add','etl_lineage','etl_get_sql'} <= {x.name for x in listed.tools}
                        assert not {'doc_confirm','doc_delete','km_delete'} & {x.name for x in listed.tools}
                        assert 'harness_execute' not in {x.name for x in listed.tools}
                        assert 'document_render' in {x.name for x in listed.tools}

                        async def call(name, arguments):
                            phase('request:'+name)
                            reply=await mcp.call_tool(name,arguments)
                            phase('received:'+name)
                            return reply.structuredContent or json.loads(reply.content[0].text)

                        report='# Fournisseurs\n\nFlux qualifié.\n\n```mermaid\nflowchart LR\n A[Source] --> B[Restitution]\n```\n'
                        draft={'path':'output/fournisseurs.md','content':report,
                               'runtime_context':{'idempotency_key':'publish-markdown'}}
                        written=await call('file_write',draft)
                        assert written['ok'],written
                        assert (await call('file_write',draft))['replayed']
                        read=await call('file_read',{'path':'output/fournisseurs.md'})
                        assert read['ok'] and any(item['text']=='Flux qualifié.' for item in read['data']['segments'])
                        listing=await call('repository_list',{'path':'output'})
                        assert listing['ok'] and [row['path'] for row in listing['data']['files']]==[draft['path']]
                        found=await call('repository_search',{'path':'output','query':'Flux qualifié'})
                        assert found['ok'] and found['data']['hits'][0]['resource']=='repo:'+draft['path']
                        pdf=await call('document_render',{'source_path':'output/fournisseurs.md',
                            'source_sha256':written['data']['sha256'],
                            'runtime_context':{'idempotency_key':'publish-pdf'}})
                        assert pdf['ok'],pdf
                        self.document_outputs=[written['data']['artifact'],pdf['data']['artifact']]
                        assert self.document_outputs[1]['source_artifact_id']==self.document_outputs[0]['id']
                        args={'scope':'table','db':'business','schema_name':'main','table_name':'suppliers',
                              'category':'warning','content':'Conserver cette réserve exacte.',
                              'runtime_context':{'idempotency_key':'human-approved-annotation'}}
                        phase('request:doc_add')
                        response=await mcp.call_tool('doc_add',args)
                        phase('received:doc_add')
                        first=response.structuredContent or json.loads(response.content[0].text)
                        
                        assert first['ok'],first
                        args['runtime_context']['run_id']=first['run_id']
                        phase('request:doc_add_replay')
                        again=await mcp.call_tool('doc_add',args)
                        phase('received:doc_add_replay')
                        repeated=again.structuredContent or json.loads(again.content[0].text)
                        
                        assert repeated['replayed'] and repeated['call_id']==first['call_id']
                        self.effects+=1
            # The server issues a distinct read-only child identity; the actual
            # MCP action gate refuses a write before any elicitation occurs.
            product_store=app.state.product_store
            parent=product_store.task(context['task_id'],context['user_id'])
            child,_=product_store.delegate(parent,workspace,'Lecture indépendante','fixture-child',per_user=4,total=8)
            child_context=product_store.binding(child['binding_id'])
            child_context.update(task_id=child['id'],principal_issued_at=context['principal_issued_at'],
                                 principal_expires_at=context['principal_expires_at'])
            child_token=self.connection['mcp_identity'](child_context)
            assert child_token!=credential
            async def never_approve(ctx,params):
                raise AssertionError('Read-only child must not request consent')
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+child_token}) as http:
                async with streamable_http_client(self.connection['mcp_url'],http_client=http) as (read,write,_):
                    async with ClientSession(read,write,elicitation_callback=never_approve) as mcp:
                        await mcp.initialize()
                        assert 'doc_add' not in {tool.name for tool in (await mcp.list_tools()).tools}
                        child_args={**args,'runtime_context':{'idempotency_key':'child-forbidden-write'}}
                        denied=await mcp.call_tool('doc_add',child_args)
                        assert denied.isError
            product_store.task_state(child['id'],'completed')
            phase('read_only_child_completed')
            return {'ok':True,'text':'Les opérations de recette sont terminées.'}
    listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen()
    port=listener.getsockname()[1]
    config=replace(config,port=port,allowed_hosts=('127.0.0.1',),allowed_origins=(),workspaces=(workspace,))
    # Explicit fixture bootstrap is scoped before any state is populated.
    from harness.product.runtime_bridge import RuntimeBridge
    from harness.core import AuthorizationPolicy
    scope_store=ProductStore(config.state)
    bootstrap_bridge=RuntimeBridge(config,scope_store)
    bootstrap=bootstrap_bridge.runtime(workspace)
    bootstrap.grants=frozenset((*bootstrap.grants,'data.write'))
    bootstrap.authorization=AuthorizationPolicy(mode='required',technical_capabilities=('catalog.refresh',))
    refreshed=bootstrap.call('catalog.refresh',{},idempotency_key='fixture-catalog')
    assert refreshed.ok,refreshed.to_dict()
    bootstrap_bridge.close();scope_store.close()
    provider=RealMCP()
    provider_error=[]
    provider_send=provider.send
    async def observed_send(*args,**kwargs):
        try:return await provider_send(*args,**kwargs)
        except Exception as error:
            provider_error.append(repr(error))
            raise
    provider.send=observed_send
    app=create_product_app(config,authenticator=auth,provider_manager=provider)
    server=uvicorn.Server(uvicorn.Config(app,log_level='error',timeout_graceful_shutdown=2))
    thread=threading.Thread(target=server.run,kwargs={'sockets':[listener]},daemon=True)
    try:
        thread.start();deadline=time.monotonic()+5
        while not server.started and time.monotonic()<deadline:time.sleep(.01)
        assert server.started
        with httpx.Client(base_url=f'http://127.0.0.1:{port}',headers=headers(token())) as c:
            sid=session(c,token()).json()['id']
            response=c.post(f'/api/v1/sessions/{sid}/messages',json={
                'text':'Créer le rapport Markdown et PDF, puis proposer cette réserve.','idempotency_key':'real-intent'})
            assert response.status_code==202,response.text
            # This real HTTP/SSE + Mermaid/PDF path normally needs ~20s.
            # A poll count also budgets variable GET processing time, so use
            # an actual monotonic deadline independently of worker contention.
            ev=wait_for(c,token(),sid,lambda es:any(e['type'] in ('task.completed','task.failed') for e in es),
                        timeout_seconds=60,diagnostics=lambda:{'provider_phases':getattr(provider,'phases',[]),
                            'provider_errors':provider_error,'server_started':server.started})
            assert any(e['type']=='task.completed' for e in ev),(ev,provider_error)
            assert not any(e['type']=='consent.requested' for e in ev)
            outputs=c.get(f'/api/v1/sessions/{sid}/artifacts').json()['artifacts']
            assert [item['id'] for item in outputs]==[item['id'] for item in provider.document_outputs]
            assert all(item['task_id']==response.json()['task_id'] for item in outputs)
            assert {e['payload']['id'] for e in ev if e['type']=='artifact.ready'}=={item['id'] for item in outputs}
            md=c.get(outputs[0]['url'])
            assert md.status_code==200 and md.headers['content-type'].startswith('text/markdown')
            assert b'flowchart LR' in md.content
            rendered=c.get(outputs[1]['url'])
            assert rendered.status_code==200 and rendered.headers['content-type']=='application/pdf'
            from io import BytesIO
            from pypdf import PdfReader
            pages=PdfReader(BytesIO(rendered.content)).pages
            assert any(page.images for page in pages)
            assert 'Flux qualifié' in ''.join(page.extract_text() for page in pages)
            assert provider.effects==1
            candidates=c.get('/api/v1/workspaces/main/knowledge',params={'view':'proposals','session_id':sid})
            assert candidates.status_code==200,candidates.text
            item=candidates.json()['items'][0]
            assert item['status']=='proposed' and item['category']=='warning'
            assert item['content']=='Conserver cette réserve exacte.'
            assert not any(e['type']=='annotation.recorded' for e in ev)
            accepted=c.post('/api/v1/workspaces/main/knowledge/'+item['id']+'/decisions',json={
                'action':'accept','version_id':item['version_id'],
                'expected_revision':item['state_revision'],'idempotency_key':'human-acceptance'})
            assert accepted.status_code==200,accepted.text
            assert accepted.json()['item']['status']=='personal'
            known=[e['payload']['internal_identifiers'] for e in ev if e['type']=='internal_identifiers']
            assert known and all(isinstance(value,str) and len(value)==32 for group in known for value in group)
            assert any(e['type']=='tool.failed' and e['payload']['origin']=='runtime' for e in ev)==False
    finally:
        server.should_exit=True;thread.join(5);listener.close()
    assert not thread.is_alive()


def test_broker_cleanup_is_bounded_and_revokes_before_waiting(env):
    from harness.product.runtime_bridge import MCPBroker
    async def check():
        config,_,_=env
        broker=MCPBroker(config,None,None)
        broker.shutdown_timeout=.02
        release=asyncio.Event()
        entered=asyncio.Event()
        async def stubborn_cleanup():
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # Model the shielded cleanup of an asynchronous transport.
                await release.wait()
        task=asyncio.create_task(stubborn_cleanup())
        await entered.wait()
        record={'binding':{'task_id':'turn'},'key':('binding',),'stop':asyncio.Event(),
                'requests':set(),'task':task}
        broker.identities['private-credential']=record
        broker.bindings[record['key']]='private-credential'
        broker.tasks.append(task)
        started=time.monotonic()
        await broker.close_task('turn')
        assert time.monotonic()-started<.3
        assert broker.identities=={} and broker.bindings=={} and record['stop'].is_set()
        assert task in broker.tasks
        release.set()
        await task
        await broker.close()
        assert not broker.tasks
        with pytest.raises(ProductError) as caught:
            broker.identity({})
        assert caught.value.code=='server_stopping'
    asyncio.run(check())


def test_real_mcp_abandoned_session_and_product_sse_shutdown_are_bounded(env,tmp_path):
    """Real MCP stateful HTTP, an abandoned session, and a live product SSE."""
    import socket
    import threading
    import httpx
    import uvicorn
    from harness.product.server import ProductServer
    config,auth,token=env
    runtime_config=tmp_path/'harness.toml'
    sqlite3.connect(tmp_path/'business.sqlite').close()
    runtime_config.write_text('[harness]\nstate="business-state"\ncompatibility=true\ngrants=["read","legacy"]\n[sources.business]\ndriver="sqlite"\nlocation="business.sqlite"\n')
    workspace=Workspace('main',config_path=runtime_config,groups=('analysts',),
                        capabilities=('read','legacy'),sources=('business',))
    class AbandonedSession(Providers):
        def __init__(self):
            super().__init__()
            self.closed=False
            self.http=None
            self.stream=None
        def configure_runtime(self,**kwargs):self.connection=kwargs
        async def send(self,context,text,emit):
            credential=self.connection['mcp_identity'](context)
            # A real client opens a session and disconnects without DELETE.
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+credential,
                    'Accept':'application/json, text/event-stream'}) as client:
                opened=await client.post(self.connection['mcp_url'],json={
                    'jsonrpc':'2.0','id':1,'method':'initialize','params':{
                        'protocolVersion':'2025-11-25','capabilities':{},
                        'clientInfo':{'name':'shutdown-fixture','version':'1'}}})
                assert opened.status_code==200
                assert opened.headers.get('mcp-session-id')
                initialized=await client.post(self.connection['mcp_url'],headers={
                    'Mcp-Session-Id':opened.headers['mcp-session-id'],
                    'Mcp-Protocol-Version':'2025-11-25'},json={
                    'jsonrpc':'2.0','method':'notifications/initialized'})
                assert initialized.status_code==202
                called=await client.post(self.connection['mcp_url'],headers={
                    'Mcp-Session-Id':opened.headers['mcp-session-id'],
                    'Mcp-Protocol-Version':'2025-11-25'},json={
                    'jsonrpc':'2.0','id':2,'method':'tools/call','params':{
                        'name':'doc_search','arguments':{'query':'reserve','db':'business'}}})
                assert called.status_code==200
                frames=[json.loads(line[6:]) for line in called.text.splitlines() if line.startswith('data: ')]
                assert frames and frames[-1]['result']['isError'] is False
                session_id=opened.headers['mcp-session-id']
            # Keep the optional server notification SSE connected after the
            # provider turn ends, as a native client's connection cache can do.
            self.http=httpx.AsyncClient(headers={'Authorization':'Bearer '+credential,
                'Accept':'text/event-stream','Mcp-Session-Id':session_id,
                'Mcp-Protocol-Version':'2025-11-25'})
            self.stream=self.http.stream('GET',self.connection['mcp_url'])
            connection=await self.stream.__aenter__()
            assert connection.status_code==200
            return {'ok':True,'text':'La lecture des annotations est terminée.'}
        async def close(self):
            try:
                if self.stream is not None:
                    await self.stream.__aexit__(None,None,None)
            finally:
                if self.http is not None:
                    await self.http.aclose()
                self.closed=True
    listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen()
    port=listener.getsockname()[1]
    config=replace(config,port=port,allowed_hosts=('127.0.0.1',),allowed_origins=(),workspaces=(workspace,))
    provider=AbandonedSession()
    app=create_product_app(config,authenticator=auth,provider_manager=provider)
    server=ProductServer(uvicorn.Config(app,log_level='error',timeout_graceful_shutdown=.5))
    thread=threading.Thread(target=server.run,kwargs={'sockets':[listener]},daemon=True)
    stream_done=threading.Event()
    reader=None
    sid=None
    try:
        thread.start();deadline=time.monotonic()+5
        while not server.started and time.monotonic()<deadline:time.sleep(.01)
        assert server.started
        with httpx.Client(base_url=f'http://127.0.0.1:{port}',headers=headers(token())) as client:
            sid=session(client,token()).json()['id']
            response=client.post(f'/api/v1/sessions/{sid}/messages',json={
                'text':'Lecture locale','idempotency_key':'shutdown-fixture'})
            assert response.status_code==202
            wait_for(client,token(),sid,lambda es:any(e['type']=='task.completed' for e in es))
            deadline=time.monotonic()+3
            while app.state.mcp_broker.tasks and time.monotonic()<deadline:time.sleep(.01)
            assert not app.state.mcp_broker.tasks
        connected=threading.Event()
        def read_stream():
            try:
                with httpx.Client(base_url=f'http://127.0.0.1:{port}',headers=headers(token()),timeout=5) as client:
                    with client.stream('GET',f'/api/v1/sessions/{sid}/stream') as stream:
                        assert stream.status_code==200
                        connected.set()
                        for _ in stream.iter_lines():pass
            finally:
                stream_done.set()
        reader=threading.Thread(target=read_stream,daemon=True)
        reader.start();assert connected.wait(3)
        started=time.monotonic()
        server.should_exit=True
        thread.join(4)
        assert not thread.is_alive()
        assert time.monotonic()-started<4
        assert stream_done.wait(1)
        assert provider.closed
        assert not app.state.mcp_broker.identities
    finally:
        server.should_exit=True
        thread.join(4)
        listener.close()
        if reader:reader.join(1)
    # Completed work remains completed; shutdown does not invent a failure.
    reopened=ProductStore(config.state)
    try:
        assert reopened.sessions(auth.authenticate(token()).user_id,['main'])[0]['id']==sid
        with reopened.db() as db:
            assert db.execute('SELECT status FROM tasks').fetchone()['status']=='completed'
    finally:
        reopened.close()


def test_shutdown_bounds_provider_cleanup_and_releases_store(env):
    config,auth,token=env
    class SlowClose(Providers):
        def __init__(self):
            super().__init__()
            self.close_called=False
            self.close_cancelled=False
        async def close(self):
            self.close_called=True
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.close_cancelled=True
                raise
    provider=SlowClose()
    app=create_product_app(config,authenticator=auth,provider_manager=provider)
    with TestClient(app,base_url='https://testserver') as client:
        sid=session(client,token()).json()['id']
        response=client.post(f'/api/v1/sessions/{sid}/messages',headers=headers(token()),json={
            'text':'Lecture','idempotency_key':'before-shutdown'})
        assert response.status_code==202
        wait_for(client,token(),sid,lambda es:any(e['type']=='task.completed' for e in es))
        started=time.monotonic()
    assert time.monotonic()-started<4.5
    assert provider.close_called and provider.close_cancelled
    reopened=ProductStore(config.state)
    reopened.close()


def test_shutdown_retracts_pending_consent_and_keeps_uncertain_work_interrupted(env):
    config,auth,token=env
    provider=Providers(consent=True)
    app=create_product_app(config,authenticator=auth,provider_manager=provider)
    with TestClient(app,base_url='https://testserver') as client:
        sid=session(client,token()).json()['id']
        response=client.post(f'/api/v1/sessions/{sid}/messages',headers=headers(token()),json={
            'text':'Préparer une connaissance','idempotency_key':'waiting-at-shutdown'})
        assert response.status_code==202
        task_id=response.json()['task_id']
        events=wait_for(client,token(),sid,lambda es:any(e['type']=='consent.requested' for e in es))
        decision_id=next(e['payload']['id'] for e in events if e['type']=='consent.requested')
    reopened=ProductStore(config.state)
    try:
        task=reopened.task(task_id,auth.authenticate(token()).user_id)
        assert task['status']=='interrupted' and task['error_code']=='server_stopping'
        assert reopened.decision(decision_id)['status']=='unavailable'
        assert any(e['type']=='consent.resolved' and e['payload']['id']==decision_id
                   for e in reopened.events(sid))
        assert provider.effects==0
    finally:
        reopened.close()


def test_oidc_login_real_pkce_signature_and_desktop_one_shot(env,signing):
    import httpx
    from urllib.parse import parse_qs,urlparse
    from harness.product.login import COOKIE,challenge
    config,auth,token=env
    config=replace(config,authorization_endpoint=ISSUER+'/authorize',token_endpoint=ISSUER+'/token',
                   client_id='harness-client',redirect_uri='https://testserver/auth/callback')
    expected_nonce=['']
    def exchange(request):
        data=parse_qs(request.content.decode())
        assert data['grant_type']==['authorization_code']
        assert len(data['code_verifier'][0])>=43
        now=int(time.time())
        identity=jwt.encode({'iss':ISSUER,'aud':'harness-client','sub':'alice','iat':now,'exp':now+240,
                             'nonce':expected_nonce[0]},signing,algorithm='RS256')
        return httpx.Response(200,json={'access_token':token(),'id_token':identity,'token_type':'Bearer'})
    def client_factory(**kwargs):return httpx.AsyncClient(transport=httpx.MockTransport(exchange),**kwargs)
    app=create_product_app(config,authenticator=auth,provider_manager=Providers(),login_client_factory=client_factory)
    with TestClient(app,base_url='https://testserver',follow_redirects=False) as browser:
        verifier='v'*64
        started=browser.post('/auth/desktop/start',json={'challenge':challenge(verifier)}).json()
        flow_id=started['flow_id']
        redirect=browser.get(started['login_url'])
        params=parse_qs(urlparse(redirect.headers['location']).query)
        state=params['state'][0]
        expected_nonce[0]=app.state.login.pending[state].nonce
        assert params['code_challenge_method']==['S256'] and 'client_secret' not in redirect.headers['location']
        callback=browser.get('/auth/callback',params={'state':state,'code':'temporary-auth-code'})
        assert callback.status_code==200 and started['comparison_code'] in callback.text
        assert callback.headers['Referrer-Policy']=='same-origin'
        assert redirect.headers['Referrer-Policy']=='no-referrer'
        assert 'temporary-auth-code' not in callback.text
        cookie=callback.headers['set-cookie']
        assert 'HttpOnly' in cookie and 'Secure' in cookie and 'SameSite=lax' in cookie
        assert browser.get('/api/v1/me').json()['display_name']=='alice'
        assert browser.post('/auth/desktop/exchange',headers={'Origin':'https://testserver'},
            json={'flow_id':flow_id,'verifier':verifier}).status_code==202
        assert browser.post('/auth/desktop/exchange',headers={'Origin':'https://testserver'},
            json={'flow_id':flow_id,'verifier':'x'*64}).status_code==400
        confirm=app.state.login.desktop[flow_id]['confirm']
        assert browser.post('/auth/desktop/confirm',headers={'Origin':'null'},
                            data={'flow_id':flow_id,'confirmation':confirm}).status_code==403
        answer=browser.post('/auth/desktop/confirm',headers={'Origin':'https://testserver'},
                            data={'flow_id':flow_id,'confirmation':confirm})
        assert answer.status_code==200
        browser.cookies.clear()
        connected=browser.post('/auth/desktop/exchange',json={'flow_id':flow_id,'verifier':verifier})
        assert connected.status_code==200 and COOKIE in connected.headers['set-cookie']
        assert browser.get('/api/v1/me').status_code==200
        repeated=browser.post('/auth/desktop/exchange',headers={'Origin':'https://testserver'},
                              json={'flow_id':flow_id,'verifier':verifier})
        assert repeated.status_code==400
        assert browser.post('/auth/logout').status_code==403
        assert browser.post('/auth/logout',headers={'Origin':'https://testserver'}).status_code==200
        assert browser.get('/api/v1/me').status_code==401


def test_oidc_callback_login_csrf_and_no_unconfigured_fake_login(env):
    config,auth,_=env
    app=create_product_app(config,authenticator=auth,provider_manager=Providers())
    with TestClient(app,base_url='https://testserver',follow_redirects=False) as c:
        assert c.get('/auth/login').status_code==503
        assert c.get('/auth/callback?state=forged&code=forged').status_code==503
        assert c.get('/api/v1/status').json()['authentication']['configured'] is False


def test_delegate_role_is_server_owned_and_graph_sealed(tmp_path):
    store=ProductStore(tmp_path/'state');workspace=Workspace('main')
    s=store.create_session('alice',workspace,'codex','account','Parent')
    parent,_=store.create_task(s,'Parent question','parent',per_user=4,total=8)
    store.task_state(parent['id'],'running')
    child,fresh=store.delegate(parent,workspace,'Lire la documentation','child-key',per_user=4,total=8)
    assert fresh
    binding=store.binding(child['binding_id'])
    assert binding['role']=='subagent' and binding['parent_task_id']==parent['id']
    assert binding['account_id']=='account' and binding['workspace_id']=='main'
    replay,repeated=store.delegate(parent,workspace,'Lire la documentation','child-key',per_user=4,total=8)
    assert not repeated and replay['id']==child['id']
    store.seal_children(parent['id'])
    assert store.pending_children(parent['id'])
    with pytest.raises(ProductError) as e:store.delegate(parent,workspace,'Une autre lecture','new',per_user=4,total=8)
    assert e.value.code=='delegation_closed'
    store.task_state(child['id'],'completed')
    assert not store.pending_children(parent['id'])
    store.task_state(parent['id'],'completed')
    assert store.task(parent['id'],'alice')['status']=='completed'
    store.close()


def test_native_thread_resume_survives_product_restart_and_binding_is_immutable(env):
    config,auth,token=env
    contexts=[]
    class Continuity(Providers):
        async def send(self,context,text,emit):
            contexts.append(context['native_session_id'])
            await emit('assistant.delta',{'text':'Réponse '+text})
            return {'ok':True,'native_session_id':'native-thread-stable','text':'Réponse '+text}
    first=create_product_app(config,authenticator=auth,provider_manager=Continuity())
    with TestClient(first,base_url='https://testserver') as c:
        t=token();created=session(c,t).json();sid=created['id']
        original=first.state.product_store.binding(created['binding_id'])
        c.post(f'/api/v1/sessions/{sid}/messages',headers=headers(t),json={'text':'Première demande','idempotency_key':'one'})
        wait_for(c,t,sid,lambda es:any(e['type']=='task.completed' for e in es))
        assert first.state.product_store.binding(created['binding_id'])==original
        assert first.state.product_store.native_session(created['binding_id'])['generation']==1
    second=create_product_app(config,authenticator=auth,provider_manager=Continuity())
    with TestClient(second,base_url='https://testserver') as c:
        t=token()
        c.post(f'/api/v1/sessions/{sid}/messages',headers=headers(t),json={'text':'Question de suivi','idempotency_key':'two'})
        wait_for(c,t,sid,lambda es:len([e for e in es if e['type']=='task.completed'])==2)
        assert contexts==[None,'native-thread-stable']
        assert second.state.product_store.native_session(created['binding_id'])['generation']==1


def test_history_survives_admission_change_but_new_work_requires_revision(env):
    config,auth,token=env
    first=create_product_app(config,authenticator=auth,provider_manager=Providers())
    with TestClient(first,base_url='https://testserver') as c:
        created=session(c,token()).json();sid=created['id'];old_binding=first.state.product_store.binding(created['binding_id'])
    narrowed=replace(config,workspaces=(replace(config.workspaces[0],capabilities=('read',)),))
    second=create_product_app(narrowed,authenticator=auth,provider_manager=Providers())
    with TestClient(second,base_url='https://testserver') as c:
        assert c.get(f'/api/v1/sessions/{sid}/events',headers=headers(token())).status_code==200
        assert c.get(f'/api/v1/sessions/{sid}/history',headers=headers(token())).status_code==200
        denied=c.post(f'/api/v1/sessions/{sid}/messages',headers=headers(token()),json={'text':'Suivi','idempotency_key':'k'})
        assert denied.status_code==409 and denied.json()['detail']['code']=='session_readmission_required'
        refreshed=c.post(f'/api/v1/sessions/{sid}/readmit',headers=headers(token()),json={'account_id':'personal','policy_version':'1'})
        assert refreshed.status_code==200
        new_binding=refreshed.json()['binding_id']
        assert new_binding!=created['binding_id']
        assert second.state.product_store.binding(created['binding_id'])==old_binding
        assert second.state.product_store.native_session(new_binding)['native_session_id'] is None
        assert c.get(f'/api/v1/sessions/{sid}/events',headers=headers(token())).status_code==200


def test_native_session_cas_rejects_late_or_cancelled_task(tmp_path):
    store=ProductStore(tmp_path/'state');s=store.create_session('u',Workspace('w'),'codex','a','T')
    task,_=store.create_task(s,'Q','k',per_user=2,total=4);store.task_state(task['id'],'running')
    store.update_native_session(s['binding_id'],task['id'],'thread',0)
    with pytest.raises(ProductError) as e:store.update_native_session(s['binding_id'],task['id'],'lost-update',0)
    assert e.value.code=='native_session_conflict'
    store.task_state(task['id'],'interrupted')
    with pytest.raises(ProductError) as e:store.update_native_session(s['binding_id'],task['id'],'cancelled-update',1)
    assert e.value.code=='native_session_stale'
    assert store.native_session(s['binding_id'])['native_session_id']=='thread';store.close()


def test_runtime_scope_is_persisted_and_source_change_fails_before_opening(env,tmp_path):
    from harness.product.runtime_bridge import RuntimeBridge
    config,_,_=env
    runtime_config=tmp_path/'scope.toml';runtime_config.write_text('[harness]\nstate="scoped-state"\ncompatibility=true\ngrants=["read"]\n')
    workspace=Workspace('main',config_path=runtime_config,groups=('analysts',))
    config=replace(config,workspaces=(workspace,))
    state=ProductStore(config.state);bridge=RuntimeBridge(config,state);bridge.runtime(workspace);bridge.close();state.close()
    original=(tmp_path/'scoped-state/data/catalog.sqlite3').read_bytes()
    runtime_config.write_text('[harness]\nstate="scoped-state"\ncompatibility=true\ngrants=["read"]\n[sources.other]\ndriver="sqlite"\nlocation="not-opened.sqlite"\n')
    changed=replace(workspace,sources=('other',));config=replace(config,workspaces=(changed,))
    state=ProductStore(config.state);bridge=RuntimeBridge(config,state)
    with pytest.raises(ProductError) as e:bridge.runtime(changed)
    assert e.value.code=='workspace_state_scope_changed'
    assert not (tmp_path/'not-opened.sqlite').exists()
    assert (tmp_path/'scoped-state/data/catalog.sqlite3').read_bytes()==original
    state.close()


def test_unsealed_historical_state_requires_adoption_review(env,tmp_path):
    from harness.product.runtime_bridge import RuntimeBridge
    config,_,_=env
    historical=tmp_path/'historical';historical.mkdir();(historical/'old-knowledge.txt').write_text('Keep me')
    runtime_config=tmp_path/'scope.toml';runtime_config.write_text('[harness]\nstate="historical"\ncompatibility=true\ngrants=["read"]\n')
    workspace=Workspace('main',config_path=runtime_config,groups=('analysts',))
    config=replace(config,workspaces=(workspace,));state=ProductStore(config.state)
    with pytest.raises(ProductError) as e:RuntimeBridge(config,state).runtime(workspace)
    assert e.value.code=='workspace_state_scope_unverified'
    assert (historical/'old-knowledge.txt').read_text()=='Keep me'
    assert not (historical/'runtime.db').exists();state.close()


def test_unknown_rich_confirmation_form_is_cancelled_before_ui(env):
    config,auth,token=env
    class RichForm(Providers):
        async def send(self,context,text,emit):
            result=await self.handler(context,{'requestedSchema':{'type':'object','properties':{'name':{'type':'string'}}}})
            assert result['action']=='cancel'
            return {'ok':True,'text':'La confirmation demandée est indisponible.'}
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=RichForm()),base_url='https://testserver') as c:
        t=token();sid=session(c,t).json()['id']
        c.post(f'/api/v1/sessions/{sid}/messages',headers=headers(t),json={'text':'Confirmer','idempotency_key':'one'})
        ev=wait_for(c,t,sid,lambda es:any(e['type']=='task.completed' for e in es))
        assert any(e['type']=='consent.unavailable' for e in ev)
        assert not any(e['type']=='consent.requested' for e in ev)


def test_provider_login_binds_actor_workspace_and_filters_credentials(env):
    config,auth,token=env
    class LoginProvider(Providers):
        def __init__(self):super().__init__();self.binding=None
        async def start_login(self,binding):
            self.binding=binding
            return {'login_id':'login-fixture','status':'pending','auth_url':'https://auth.openai.com/codex/device',
                    'user_code':'ABCD-EFGH','access_token':'DO_NOT_RETURN_THIS_FIXTURE_TOKEN','expires_at':time.time()+300}
        async def login_status(self,binding,login_id):
            assert binding==self.binding and login_id=='login-fixture'
            return {'status':'connected','access_token':'DO_NOT_RETURN_THIS_FIXTURE_TOKEN'}
        async def cancel_login(self,binding,login_id):return True
        async def logout(self,binding):return {'status':'disconnected','token':'DO_NOT_RETURN_THIS_FIXTURE_TOKEN'}
    manager=LoginProvider()
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=manager),base_url='https://testserver') as c:
        t=token()
        started=c.post('/api/v1/providers/codex/login',headers=headers(t),json={'workspace_id':'main'})
        assert started.status_code==202 and 'DO_NOT_RETURN' not in started.text
        assert manager.binding['user_id']==user_identifier(ISSUER,'alice')
        assert c.get('/api/v1/providers/codex/login/login-fixture',headers=headers(token('bob'))).status_code==404
        assert c.get('/api/v1/providers/claude/login/login-fixture',headers=headers(t)).status_code==404
        connected=c.get('/api/v1/providers/codex/login/login-fixture',headers=headers(t))
        assert connected.json()['status']=='connected' and 'DO_NOT_RETURN' not in connected.text
        assert c.post('/api/v1/providers/codex/login/login-fixture/cancel',headers=headers(t)).json()['status']=='cancelled'
        assert c.post('/api/v1/providers/codex/logout',headers=headers(t),json={'workspace_id':'main','account_id':'stolen'}).status_code==403
        signed_out=c.post('/api/v1/providers/codex/logout',headers=headers(t),json={'workspace_id':'main','account_id':'personal'})
        assert signed_out.json()['status']=='signed_out' and 'DO_NOT_RETURN' not in signed_out.text


def test_missing_provider_login_is_explicit_and_closed_models_reject_free_account(env):
    config,auth,token=env
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=Providers()),base_url='https://testserver') as c:
        assert c.post('/api/v1/providers/codex/login',headers=headers(token()),json={'workspace_id':'main'}).status_code==503
        assert c.post('/api/v1/providers/codex/login',headers=headers(token()),json={'workspace_id':'main','account_id':'other-user'}).status_code==422


def test_chunked_body_limit_cannot_be_bypassed_by_missing_length(env):
    config,auth,_=env
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=Providers()),base_url='https://testserver') as c:
        response=c.post('/auth/desktop/start',content=iter([b'x'*600000,b'y'*600000]),headers={'Content-Type':'application/json'})
        assert response.status_code==413 and response.json()['detail']['code']=='request_too_large'


@pytest.mark.parametrize('method',['logout','cancel_login'])
def test_provider_control_failure_is_never_a_success(env,method):
    config,auth,token=env
    class Unconfirmed(Providers):
        async def start_login(self,binding):return {'status':'pending','login_id':'unconfirmed','expires_at':time.time()+300}
        async def cancel_login(self,binding,login_id):return False
        async def logout(self,binding):return {'ok':False,'status':'failed'}
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=Unconfirmed()),base_url='https://testserver') as c:
        if method=='logout':
            r=c.post('/api/v1/providers/codex/logout',headers=headers(token()),json={'workspace_id':'main','account_id':'personal'})
            assert r.status_code==503 and r.json()['detail']['code']=='provider_logout_unconfirmed'
        else:
            c.post('/api/v1/providers/codex/login',headers=headers(token()),json={'workspace_id':'main'})
            r=c.post('/api/v1/providers/codex/login/unconfirmed/cancel',headers=headers(token()))
            assert r.status_code==409 and r.json()['detail']['code']=='provider_login_cancellation_unconfirmed'


def test_cancelled_task_retracts_pending_consent_without_accepting_late_reply(tmp_path):
    store=ProductStore(tmp_path/'state');s=store.create_session('u',Workspace('w'),'codex','a','T')
    task,_=store.create_task(s,'Q','k',per_user=2,total=4);store.task_state(task['id'],'running')
    d=store.request_decision(s,task['id'],'request',{'message':'exact'},300)
    store.task_state(task['id'],'interrupted','cancel_requested')
    assert store.decision(d['id'])['status']=='unavailable'
    with pytest.raises(ProductError) as e:store.decide(d['id'],'u',s['binding_id'],'accept',d['fingerprint'])
    assert e.value.code=='decision_resolved'
    assert any(e['type']=='consent.resolved' and e['payload']['status']=='unavailable' for e in store.events(s['id']))
    store.close()


def test_readmission_replaces_profile_and_preserves_previous_binding(tmp_path):
    store=ProductStore(tmp_path/'state');s=store.create_session('u',Workspace('w',profile='old-profile'),'codex','a','T','old-fp')
    old=store.binding(s['binding_id'])
    changed=store.revise(s,Workspace('w',profile='new-profile'),'a','new-fp')
    assert store.binding(changed['binding_id'])['profile']=='new-profile'
    assert store.binding(changed['binding_id'])['admission_fingerprint']=='new-fp'
    assert store.binding(s['binding_id'])==old
    store.close()


def test_active_runtime_cache_refuses_modified_configuration(env,tmp_path):
    from harness.product.runtime_bridge import RuntimeBridge
    config,_,_=env
    path=tmp_path/'harness.toml';path.write_text('[harness]\nstate="business"\ncompatibility=true\ngrants=["read"]\n')
    workspace=Workspace('main',config_path=path)
    bridge=RuntimeBridge(replace(config,workspaces=(workspace,)))
    runtime=bridge.runtime(workspace)
    path.write_text('[harness]\nstate="business"\ncompatibility=true\ngrants=["read"]\nname="New declared configuration"\n')
    with pytest.raises(ProductError) as e:bridge.runtime(workspace)
    assert e.value.code=='workspace_runtime_reload_required'
    assert bridge.runtimes['main'] is runtime
    bridge.close()


def test_source_identity_detects_env_target_and_role_but_not_password(monkeypatch,tmp_path):
    from harness.product.source_identity import identities
    source={'orders':{'driver':'postgres','location':'TEST_PRODUCT_SOURCE_DSN','schema':'purchasing'}}
    monkeypatch.delenv('PGSERVICE',raising=False)
    monkeypatch.setenv('TEST_PRODUCT_SOURCE_DSN','host=db.example.invalid port=5432 dbname=orders user=reader password=fixture-password-1')
    first=identities(source,tmp_path)
    serialized=json.dumps(first)
    assert 'password' not in serialized and 'fixture-password' not in serialized
    monkeypatch.setenv('TEST_PRODUCT_SOURCE_DSN','host=db.example.invalid port=5432 dbname=orders user=reader password=fixture-password-2')
    assert identities(source,tmp_path)==first
    monkeypatch.setenv('TEST_PRODUCT_SOURCE_DSN','host=other.example.invalid port=5432 dbname=orders user=reader password=fixture-password-2')
    assert identities(source,tmp_path)!=first
    monkeypatch.setenv('TEST_PRODUCT_SOURCE_DSN','host=db.example.invalid port=5432 dbname=orders user=another_role password=fixture-password-2')
    assert identities(source,tmp_path)!=first


def test_source_identity_opaque_input_fails_without_secret_echo(monkeypatch,tmp_path):
    from harness.product.source_identity import identities
    source={'orders':{'driver':'postgres','location':'TEST_PRODUCT_SOURCE_DSN'}}
    monkeypatch.delenv('PGSERVICE',raising=False)
    monkeypatch.setenv('TEST_PRODUCT_SOURCE_DSN','password=PRIVATE_FIXTURE_VALUE')
    with pytest.raises(ProductError) as e:identities(source,tmp_path)
    assert e.value.code=='source_identity_unavailable'
    assert 'PRIVATE_FIXTURE_VALUE' not in str(e.value)
    with pytest.raises(ProductError) as e:identities({'flow':{'driver':'custom-api'}},tmp_path)
    assert e.value.code=='source_namespace_required'
    assert identities({'flow':{'driver':'custom-api'}},tmp_path,{'flow':'customer-prod-v1'})['flow']['operator_namespace']=='customer-prod-v1'


def test_restart_retracts_old_pending_confirmation_in_event_replay(tmp_path):
    state=tmp_path/'state';store=ProductStore(state);s=store.create_session('u',Workspace('w'),'codex','a','T')
    task,_=store.create_task(s,'Q','k',per_user=2,total=4);store.task_state(task['id'],'running')
    d=store.request_decision(s,task['id'],'request',{'message':'exact'},300);store.close()
    reopened=ProductStore(state);reopened.recover()
    assert reopened.decision(d['id'])['status']=='unavailable'
    ev=reopened.events(s['id'])
    requested=next(e['sequence'] for e in ev if e['type']=='consent.requested')
    retracted=next(e for e in ev if e['type']=='consent.resolved' and e['payload']['id']==d['id'])
    assert retracted['sequence']>requested and retracted['payload']['status']=='unavailable'
    reopened.close()


def test_runtime_private_workers_cannot_be_exposed_as_file_root(env,tmp_path):
    from harness.product.runtime_bridge import RuntimeBridge
    config,_,_=env
    path=tmp_path/'harness.toml';path.write_text('[harness]\nstate="business"\ncompatibility=true\ngrants=["read"]\n')
    private=tmp_path/'private-native';private.mkdir()
    workspace=Workspace('main',config_path=path,exposed_root=private/'nested')
    bridge=RuntimeBridge(replace(config,workspaces=(workspace,)),private_roots=(private,))
    with pytest.raises(ProductError) as e:bridge.runtime(workspace)
    assert e.value.code=='workspace_exposes_operator_state'


def test_effective_postgres_scope_survives_password_rotation_and_blocks_target_change(env,tmp_path,monkeypatch):
    import psycopg2
    from harness.product.runtime_bridge import RuntimeBridge
    config,_,_=env
    monkeypatch.delenv('PGSERVICE',raising=False)
    def no_connection(*a,**kw):raise AssertionError('Identity and admission must not connect to PostgreSQL')
    monkeypatch.setattr(psycopg2,'connect',no_connection)
    monkeypatch.setenv('TEST_PRODUCT_SOURCE_DSN','host=db.example.invalid dbname=orders user=reader password=fixture-one')
    path=tmp_path/'harness.toml';path.write_text('[harness]\nstate="business"\ncompatibility=true\ngrants=["read"]\n[sources.orders]\ndriver="postgres"\nlocation="TEST_PRODUCT_SOURCE_DSN"\n')
    workspace=Workspace('main',config_path=path,sources=('orders',));config=replace(config,workspaces=(workspace,))
    store=ProductStore(config.state);bridge=RuntimeBridge(config,store);runtime=bridge.runtime(workspace)
    monkeypatch.setenv('TEST_PRODUCT_SOURCE_DSN','host=db.example.invalid dbname=orders user=reader password=fixture-two')
    assert bridge.runtime(workspace) is runtime
    monkeypatch.setenv('TEST_PRODUCT_SOURCE_DSN','host=new.example.invalid dbname=orders user=reader password=fixture-two')
    with pytest.raises(ProductError) as e:bridge.runtime(workspace)
    assert e.value.code=='workspace_runtime_reload_required'
    bridge.close()
    with pytest.raises(ProductError) as e:RuntimeBridge(config,store).runtime(workspace)
    assert e.value.code=='workspace_state_scope_changed'
    row=store.db()
    with row as db:
        saved=db.execute('SELECT * FROM runtime_scopes').fetchall()
        assert saved and 'fixture-' not in str([tuple(r) for r in saved])
    store.close()


def test_native_session_is_retained_even_when_first_turn_fails(env):
    config,auth,token=env;seen=[]
    class Partial(Providers):
        async def send(self,context,text,emit):
            seen.append(context['native_session_id'])
            if len(seen)==1:
                await emit('native.session.started',{'native_session_id':'thread-created-before-failure'})
                raise RuntimeError('Fixture interrupted after native session admission')
            assert context['native_session_id']=='thread-created-before-failure'
            return {'ok':True,'native_session_id':context['native_session_id'],
                    'text':'Le contexte natif a été repris.'}
    app=create_product_app(config,authenticator=auth,provider_manager=Partial())
    with TestClient(app,base_url='https://testserver') as c:
        t=token();sid=session(c,t).json()['id']
        c.post(f'/api/v1/sessions/{sid}/messages',headers=headers(t),json={'text':'Premier essai','idempotency_key':'one'})
        wait_for(c,t,sid,lambda es:any(e['type']=='task.failed' for e in es))
        c.post(f'/api/v1/sessions/{sid}/messages',headers=headers(t),json={'text':'Reprendre le contexte','idempotency_key':'two'})
        wait_for(c,t,sid,lambda es:any(e['type']=='task.completed' for e in es))
        assert seen==[None,'thread-created-before-failure']


@pytest.mark.parametrize('endpoint',['https://user:fixture@identity.example.test/keys','https://identity.example.test/keys?token=fixture'])
def test_oidc_endpoint_does_not_accept_embedded_credentials(env,endpoint):
    config,_,_=env
    with pytest.raises(ValueError):OIDCAuthenticator(replace(config,jwks_url=endpoint))


def test_two_distinct_native_confirmation_ids_in_one_task_do_not_collide(env):
    config,auth,token=env;answers=[]
    class TwoForms(Providers):
        async def send(self,context,text,emit):
            for request_id in ('native-frame-101','native-frame-102'):
                answer=await self.handler(context,{'request_id':request_id,'message':'Confirmer '+request_id,
                    'requestedSchema':{'type':'object','properties':{},'additionalProperties':False}})
                answers.append(answer['action'])
            return {'ok':True,'text':'Les deux confirmations ont été traitées.'}
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=TwoForms()),base_url='https://testserver') as c:
        t=token();sid=session(c,t).json()['id']
        c.post(f'/api/v1/sessions/{sid}/messages',headers=headers(t),json={'text':'Deux opérations','idempotency_key':'one'})
        for index,choice in enumerate(('decline','accept'),start=1):
            ev=wait_for(c,t,sid,lambda es:len([e for e in es if e['type']=='consent.requested'])==index)
            request=[e['payload'] for e in ev if e['type']=='consent.requested'][-1]
            response=c.post('/api/v1/decisions/'+request['id'],headers=headers(t),json={'decision':choice,'fingerprint':request['fingerprint']})
            assert response.status_code==200
        wait_for(c,t,sid,lambda es:any(e['type']=='task.completed' for e in es))
        assert answers==['decline','accept']


def test_cookie_replacement_invalidates_previous_browser_session(env):
    from fastapi import Request,Response
    from harness.product.login import COOKIE,LoginManager
    config,auth,token=env;manager=LoginManager(config,auth)
    first=Response();manager._issue_cookie(first,token(),auth.authenticate(token()))
    old=first.headers['set-cookie'].split(';')[0].split('=',1)[1]
    request=Request({'type':'http','method':'GET','path':'/','headers':[(b'cookie',(COOKIE+'='+old).encode())]})
    assert manager.cookie_token(request)
    second=Response();manager._issue_cookie(second,token('bob'),auth.authenticate(token('bob')),request)
    assert manager.cookie_token(request) is None


def test_existing_cookie_stream_closes_on_logout_even_before_jwt_expiry(env):
    from fastapi import Request,Response
    from harness.product.login import COOKIE
    config,auth,token=env
    app=create_product_app(config,authenticator=auth,provider_manager=Providers())
    with TestClient(app,base_url='https://testserver') as c:
        t=token();sid=session(c,t).json()['id'];principal=auth.authenticate(t)
        cookie=Response();app.state.login._issue_cookie(cookie,t,principal)
        opaque=cookie.headers['set-cookie'].split(';')[0].split('=',1)[1]
        async def receive():return {'type':'http.request','body':b'','more_body':False}
        request=Request({'type':'http','method':'GET','path':f'/api/v1/sessions/{sid}/stream',
                         'headers':[(b'cookie',(COOKIE+'='+opaque).encode())]},receive)
        endpoint=next(r.endpoint for r in app.routes if getattr(r,'path','')=='/api/v1/sessions/{session_id}/stream')
        async def scenario():
            response=await endpoint(request,sid,0,principal)
            stream=response.body_iterator
            first=await anext(stream)
            assert 'session.created' in first
            app.state.login.cookies.pop(opaque)
            expired=await asyncio.wait_for(anext(stream),timeout=2)
            assert 'authentication.expired' in expired
            await stream.aclose()
        asyncio.run(scenario())
