"""Explicit local identity and network boundaries; no provider or source contact."""
import json
import os
import re
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs,urlparse

from fastapi.testclient import TestClient
import pytest

from harness.product.config import ProductConfig
from harness.product.demo import (
    DEMO_COOKIE,DEMO_GROUP,DEMO_ISSUER,DEMO_MARKER,DEMO_MODE,create_demo_app,bootstrap_demo_accounts,
)
from harness.product.login import challenge
from harness.product.store import ProductStore


class Providers:
    def __init__(self):self.calls=0
    def status(self,user_id=None,workspace_id=None):
        return {'providers':{'codex':{'status':DEMO_MODE,'accounts':[]}}}
    def capabilities(self):return {'available':False}
    def configure_runtime(self,**kwargs):pass
    def set_consent_handler(self,handler):self.handler=handler
    async def cancel(self,task_id):return False


@pytest.fixture
def setup(tmp_path):
    workspace=tmp_path/'harness.toml'
    workspace.write_text('[harness]\nstate="business-state"\ncompatibility=true\ngrants=["read","legacy"]\n')
    static=tmp_path/'web';static.mkdir();(static/'index.html').write_text('<p>Demo UI</p>')
    config=tmp_path/'server.json'
    raw={'authentication_mode':'local','state':'product-state','host':'127.0.0.1','port':18780,'issuer':DEMO_ISSUER,
         'allowed_hosts':['127.0.0.1','localhost'],
         'allowed_origins':['http://127.0.0.1:18780','http://localhost:18780'],
         'operator_groups':[DEMO_GROUP],'static_root':str(static),
         'workspaces':[{'id':'business','config_path':str(workspace),'groups':[DEMO_GROUP],
                        'capabilities':['read','legacy']}]}
    config.write_text(json.dumps(raw))
    return config,raw


def prepared_app(path,**kwargs):
    bootstrap_demo_accounts(path)
    return create_demo_app(path,**kwargs)


def client(app,**kwargs):
    return TestClient(app,base_url='http://127.0.0.1:18780',client=('127.0.0.1',43000),follow_redirects=False,**kwargs)


def origin():return {'Origin':'http://127.0.0.1:18780'}


@pytest.mark.parametrize('root_path',['','/client'])
def test_confirmation_form_preserves_browser_origin_without_accepting_null_origin(setup,root_path):
    config,_=setup
    with client(prepared_app(config,provider_manager=Providers()),root_path=root_path) as c:
        page=c.get('/auth/login')
        assert page.status_code==200 and '<form' in page.text
        assert page.headers['Referrer-Policy']=='same-origin'
        form={'username':'admin','password':'1234','state':c.cookies.get('harness-demo-login')}
        assert c.post('/auth/local/form',data=form,headers={'Origin':'null'}).status_code==403
        assert c.post('/auth/local/form',data=form,headers={'Origin':'https://foreign.invalid'}).status_code==403
        assert c.post('/auth/local/form',data=form,headers=origin(),follow_redirects=False).status_code==303
        assert c.get('/api/v1/status').headers['Referrer-Policy']=='no-referrer'


def test_demo_requires_password_and_uses_shared_local_identity(setup):
    path,_=setup;manager=Providers();app=prepared_app(path,provider_manager=manager)
    with client(app) as c:
        status=c.get('/api/v1/status').json()
        assert status['authentication']['mode']=='local'
        assert status['deployment_mode']==DEMO_MODE
        about=c.get('/api/v1/about').json()
        assert about['deployment_mode']==DEMO_MODE
        assert about['display_name']=='Data Explorer' and about['product']=='data-harness-product'
        assert app.title=='Data Explorer'
        assert 'password' in c.get('/auth/login').text
        assert c.get('/api/v1/me').status_code==401
        login=c.post('/auth/local/login',json={'username':'admin','password':'1234'},headers=origin())
        assert login.status_code==200 and login.json()['status']=='connected'
        assert 'HttpOnly' in login.headers['set-cookie'] and 'SameSite=lax' in login.headers['set-cookie']
        assert 'Secure' not in login.headers['set-cookie']
        assert 'token' not in login.text and DEMO_COOKIE not in login.text
        me=c.get('/api/v1/me')
        assert me.status_code==200 and me.json()['display_name']=='Administrateur'
        assert me.json()['roles']==['business'] and me.json()['identity_mode']=='local'
        assert me.json()['workspace_ids']==['business']
        assert c.post('/auth/demo/login',json={},headers=origin()).status_code==404
        assert c.post('/api/v1/demo/identity',json={'id':'admin'},headers=origin()).status_code==404
        assert manager.calls==0
        assert c.post('/auth/logout',headers=origin()).status_code==200
        assert c.get('/api/v1/me').status_code==401


@pytest.mark.parametrize('headers',[{}, {'Origin':'https://evil.example'}, {'Origin':'null'}])
def test_demo_login_refuses_missing_or_foreign_origin(setup,headers):
    path,_=setup
    with client(prepared_app(path,provider_manager=Providers())) as c:
        assert c.post('/auth/local/login',json={'username':'admin','password':'1234'},headers=headers).status_code==403
        assert c.get('/api/v1/me').status_code==401


def test_demo_cookie_keeps_existing_csrf_guard(setup):
    path,_=setup
    with client(prepared_app(path,provider_manager=Providers())) as c:
        assert c.post('/auth/local/login',json={'username':'admin','password':'1234'},headers=origin()).status_code==200
        assert c.post('/auth/logout').status_code==403
        assert c.post('/api/v1/sessions',json={}).status_code==403


def test_local_user_cannot_choose_user_or_operator_claims(setup):
    path,_=setup
    with client(prepared_app(path,provider_manager=Providers())) as c:
        assert c.post('/auth/local/login',json={'user_id':'administrator','groups':['operators']},headers=origin()).status_code==422
        assert c.get('/api/v1/me').status_code==401
        assert c.get('/api/v1/me',headers={'Authorization':'Bearer forged'}).status_code==401


@pytest.mark.parametrize('peer',['192.0.2.3','172.16.0.1','not-an-ip'])
def test_nonloopback_peers_cannot_use_any_demo_route(setup,peer):
    path,_=setup
    with TestClient(prepared_app(path,provider_manager=Providers()),base_url='http://127.0.0.1:18780',client=(peer,5000)) as c:
        assert c.get('/api/v1/status').status_code==403
        assert c.get('/console/').status_code==403


@pytest.mark.parametrize('header',['Forwarded','X-Forwarded-For','X-Forwarded-Host','X-Forwarded-Proto','X-Real-IP'])
def test_reverse_proxy_headers_never_enable_remote_demo(setup,header):
    path,_=setup
    with client(prepared_app(path,provider_manager=Providers())) as c:
        assert c.get('/api/v1/status',headers={header:'127.0.0.1'}).status_code==403


def test_demo_desktop_handoff_uses_real_one_shot_proof_without_oidc(setup):
    path,_=setup;app=prepared_app(path,provider_manager=Providers())
    with client(app) as browser:
        verifier='d'*64
        started=browser.post('/auth/desktop/start',json={'challenge':challenge(verifier)}).json()
        assert started['login_url'].startswith('/auth/login?desktop_flow=')
        assert 'token' not in started['login_url']
        page=browser.get(started['login_url'])
        assert page.status_code==200 and 'password' in page.text
        flow_id=parse_qs(urlparse(started['login_url']).query)['desktop_flow'][0]
        assert browser.post('/auth/desktop/exchange',json={'flow_id':flow_id,'verifier':verifier}).status_code==202
        confirmed=browser.post('/auth/local/login',json={'username':'admin','password':'1234','desktop_flow':flow_id},headers=origin())
        assert confirmed.status_code==200 and started['comparison_code'] in confirmed.text
        confirmation=re.search(r'name="confirmation" value="([^"]+)"',confirmed.text).group(1)
        assert browser.post('/auth/desktop/confirm',data={'flow_id':flow_id,'confirmation':confirmation},headers=origin()).status_code==200
        browser.cookies.clear()
        assert browser.post('/auth/desktop/exchange',json={'flow_id':flow_id,'verifier':'x'*64}).status_code==400
        exchanged=browser.post('/auth/desktop/exchange',json={'flow_id':flow_id,'verifier':verifier})
        assert exchanged.status_code==200 and DEMO_COOKIE in exchanged.headers['set-cookie']
        assert browser.get('/api/v1/me').status_code==200
        assert browser.post('/auth/desktop/exchange',json={'flow_id':flow_id,'verifier':verifier},headers=origin()).status_code==400


@pytest.mark.parametrize('change',[{'host':'0.0.0.0'},{'host':'192.0.2.1'},
    {'issuer':'https://company.example/tenant'}, {'allowed_origins':['https://company.example']},
    {'allowed_hosts':['company.example']}])
def test_demo_rejects_enterprise_or_remote_configuration(setup,change):
    path,raw=setup;path.write_text(json.dumps({**raw,**change}))
    with pytest.raises(ValueError):prepared_app(path,provider_manager=Providers())
    assert not (path.parent/'product-state'/DEMO_MARKER).exists()


def test_production_json_cannot_activate_local_identity(setup):
    path,raw=setup;path.write_text(json.dumps({**raw,'private_local_demo':True}))
    with pytest.raises(ValueError,match='Unknown'):ProductConfig.load(path)


def test_demo_refuses_to_adopt_existing_conversations_and_never_resets_them(setup):
    path,_=setup;config=ProductConfig.load(path);store=ProductStore(config.state)
    session=store.create_session('existing-employee',config.workspaces[0],'codex','old','Protected history')
    store.close();before=(config.state/'product.sqlite3').read_bytes()
    with pytest.raises(ValueError,match='existing non-demo'):prepared_app(path,provider_manager=Providers())
    assert not (config.state/DEMO_MARKER).exists()
    assert (config.state/'product.sqlite3').read_bytes()==before


def test_demo_accepts_explicit_empty_technical_bootstrap_state_and_resumes_own_marker(setup):
    path,_=setup;config=ProductConfig.load(path);store=ProductStore(config.state);store.close()
    first=prepared_app(path,provider_manager=Providers())
    with client(first) as c:assert c.get('/api/v1/status').status_code==200
    marker=json.loads((config.state/DEMO_MARKER).read_text())
    assert marker['owner_uid']==os.getuid() and marker['mode']==DEMO_MODE
    with client(prepared_app(path,provider_manager=Providers())) as c:assert c.get('/api/v1/status').status_code==200


def test_demo_rejects_state_or_worker_roots_outside_its_directory(setup,tmp_path):
    path,raw=setup;path.write_text(json.dumps({**raw,'state':str(tmp_path.parent/'not-demo-state')}))
    with pytest.raises(ValueError,match='own state'):prepared_app(path,provider_manager=Providers())
    assert not (tmp_path.parent/'not-demo-state').exists()


def test_bootstrap_preserves_historical_actor_keys_and_never_regrants_on_restart(setup):
    from harness.product.demo import demo_subject
    from harness.product.auth import user_identifier
    from harness.product.industrial_permissions import TEMPLATES
    path,_=setup
    app=prepared_app(path,provider_manager=Providers())
    store=app.state.product_store
    expected={'admin':('',('admin','steward')),'user1':(':user',('user',)),
              'user2':(':user2',('user',)),'viewer1':(':viewer',('viewer',)),
              'steward':(':steward',('user','steward'))}
    for username,(suffix,profiles) in expected.items():
        actor=user_identifier(DEMO_ISSUER,demo_subject()+suffix)
        permissions=set().union(*(TEMPLATES[profile][1] for profile in profiles))
        assert app.state.admin.effective(actor,'business')['permissions']==frozenset(permissions)
    admin=user_identifier(DEMO_ISSUER,demo_subject())
    with store.db() as db:
        db.execute('UPDATE authz_assignments SET profile_ids=?,revision=revision+1 WHERE user_id=?',
                   ('["viewer"]',admin))
        before=[dict(row) for row in db.execute('SELECT * FROM authz_assignments ORDER BY user_id')]
    store.close()
    assert bootstrap_demo_accounts(path)=={'status':'already_initialized','accounts_preserved':True}
    restarted=create_demo_app(path,provider_manager=Providers())
    with restarted.state.product_store.read_db() as db:
        assert [dict(row) for row in db.execute('SELECT * FROM authz_assignments ORDER BY user_id')]==before
    restarted.state.product_store.close()


def test_server_start_does_not_create_accounts_or_offer_persona_bypass(setup):
    path,_=setup
    with client(create_demo_app(path,provider_manager=Providers())) as browser:
        assert browser.post('/auth/local/login',json={'username':'admin','password':'1234'},headers=origin()).status_code==401
        assert browser.post('/auth/demo/login',json={},headers=origin()).status_code==404
        assert browser.post('/api/v1/demo/identity',json={'id':'admin'},headers=origin()).status_code==404


def test_business_workspace_label_does_not_rekey_native_account_scope(setup):
    path,raw=setup
    raw['workspaces'][0]['label']='Groupe Alizé — Achats'
    path.write_text(json.dumps(raw))
    with client(prepared_app(path,provider_manager=Providers())) as c:
        assert c.post('/auth/local/login',json={'username':'admin','password':'1234'},headers=origin()).status_code==200
        identity=c.get('/api/v1/me').json()
        assert identity['workspace_ids']==['business']
        assert identity['workspaces'][0]['id']=='business'
        assert identity['workspaces'][0]['label']=='Groupe Alizé — Achats'


@pytest.mark.parametrize('label',['', '   ', '\nEntreprise', 17, 'x'*257])
def test_workspace_label_rejects_invalid_configuration(label):
    from harness.product.config import Workspace
    with pytest.raises(ValueError):Workspace('unchanged-identity',label=label)
