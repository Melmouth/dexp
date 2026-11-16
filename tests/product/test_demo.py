"""Explicit local identity and network boundaries; no provider or source contact."""
import json
import os
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs,urlparse

from fastapi.testclient import TestClient
import pytest

from harness.product.config import ProductConfig
from harness.product.demo import (
    DEMO_COOKIE,DEMO_GROUP,DEMO_ISSUER,DEMO_MARKER,DEMO_MODE,create_demo_app,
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
    raw={'state':'product-state','host':'127.0.0.1','port':18780,'issuer':DEMO_ISSUER,
         'allowed_hosts':['127.0.0.1','localhost'],
         'allowed_origins':['http://127.0.0.1:18780','http://localhost:18780'],
         'operator_groups':[DEMO_GROUP],'static_root':str(static),
         'workspaces':[{'id':'business','config_path':str(workspace),'groups':[DEMO_GROUP],
                        'capabilities':['read','legacy']}]}
    config.write_text(json.dumps(raw))
    return config,raw


def client(app,**kwargs):
    return TestClient(app,base_url='http://127.0.0.1:18780',client=('127.0.0.1',43000),follow_redirects=False,**kwargs)


def origin():return {'Origin':'http://127.0.0.1:18780'}


@pytest.mark.parametrize('root_path',['','/client'])
def test_confirmation_form_preserves_browser_origin_without_accepting_null_origin(setup,root_path):
    config,_=setup
    with client(create_demo_app(config,provider_manager=Providers()),root_path=root_path) as c:
        page=c.get('/auth/login')
        assert page.status_code==200 and '<form' in page.text
        assert page.headers['Referrer-Policy']=='same-origin'
        assert c.post('/auth/demo/login',data={},headers={'Origin':'null'}).status_code==403
        assert c.post('/auth/demo/login',data={},headers={'Origin':'https://foreign.invalid'}).status_code==403
        assert c.post('/auth/demo/login',data={},headers=origin(),follow_redirects=False).status_code==303
        assert c.get('/api/v1/status').headers['Referrer-Policy']=='no-referrer'


def test_demo_identity_requires_explicit_click_and_has_no_admin(setup):
    path,_=setup;manager=Providers();app=create_demo_app(path,provider_manager=manager)
    with client(app) as c:
        status=c.get('/api/v1/status').json()
        assert status['authentication']['mode']==DEMO_MODE
        assert status['deployment_mode']==DEMO_MODE
        about=c.get('/api/v1/about').json()
        assert about['deployment_mode']==DEMO_MODE
        assert about['display_name']=='Data Explorer' and about['product']=='data-harness-product'
        assert app.title=='Data Explorer'
        assert '<title>Démo locale Data Explorer</title>' in c.get('/auth/login').text
        assert c.get('/api/v1/me').status_code==401
        login=c.post('/auth/demo/login',json={},headers=origin())
        assert login.status_code==200 and login.json()=={'status':'connected','identity_mode':DEMO_MODE}
        assert 'HttpOnly' in login.headers['set-cookie'] and 'SameSite=strict' in login.headers['set-cookie']
        assert 'Secure' not in login.headers['set-cookie']
        assert 'token' not in login.text and DEMO_COOKIE not in login.text
        me=c.get('/api/v1/me')
        assert me.status_code==200 and me.json()['display_name']=='Démo locale'
        assert me.json()['roles']==['business'] and me.json()['identity_mode']==DEMO_MODE
        assert me.json()['workspace_ids']==['business']
        assert c.post('/api/v1/admin/revoke',json={'user_id':'other'},headers=origin()).status_code==404
        assert manager.calls==0
        assert c.post('/auth/logout',headers=origin()).status_code==200
        assert c.get('/api/v1/me').status_code==401


@pytest.mark.parametrize('headers',[{}, {'Origin':'https://evil.example'}, {'Origin':'null'}])
def test_demo_login_refuses_missing_or_foreign_origin(setup,headers):
    path,_=setup
    with client(create_demo_app(path,provider_manager=Providers())) as c:
        assert c.post('/auth/demo/login',json={},headers=headers).status_code==403
        assert c.get('/api/v1/me').status_code==401


def test_demo_cookie_keeps_existing_csrf_guard(setup):
    path,_=setup
    with client(create_demo_app(path,provider_manager=Providers())) as c:
        assert c.post('/auth/demo/login',json={},headers=origin()).status_code==200
        assert c.post('/auth/logout').status_code==403
        assert c.post('/api/v1/sessions',json={}).status_code==403


def test_local_user_cannot_choose_user_or_operator_claims(setup):
    path,_=setup
    with client(create_demo_app(path,provider_manager=Providers())) as c:
        assert c.post('/auth/demo/login',json={'user_id':'administrator','groups':['operators']},headers=origin()).status_code==400
        assert c.get('/api/v1/me').status_code==401
        assert c.get('/api/v1/me',headers={'Authorization':'Bearer forged'}).status_code==401


@pytest.mark.parametrize('peer',['192.0.2.3','172.16.0.1','not-an-ip'])
def test_nonloopback_peers_cannot_use_any_demo_route(setup,peer):
    path,_=setup
    with TestClient(create_demo_app(path,provider_manager=Providers()),base_url='http://127.0.0.1:18780',client=(peer,5000)) as c:
        assert c.get('/api/v1/status').status_code==403
        assert c.get('/console/').status_code==403


@pytest.mark.parametrize('header',['Forwarded','X-Forwarded-For','X-Forwarded-Host','X-Forwarded-Proto','X-Real-IP'])
def test_reverse_proxy_headers_never_enable_remote_demo(setup,header):
    path,_=setup
    with client(create_demo_app(path,provider_manager=Providers())) as c:
        assert c.get('/api/v1/status',headers={header:'127.0.0.1'}).status_code==403


def test_demo_desktop_handoff_uses_real_one_shot_proof_without_oidc(setup):
    path,_=setup;app=create_demo_app(path,provider_manager=Providers())
    with client(app) as browser:
        verifier='d'*64
        started=browser.post('/auth/desktop/start',json={'challenge':challenge(verifier)}).json()
        assert started['login_url'].startswith('/auth/login?desktop_flow=')
        assert 'token' not in started['login_url']
        page=browser.get(started['login_url'])
        assert page.status_code==200 and started['comparison_code'] in page.text
        flow_id=parse_qs(urlparse(started['login_url']).query)['desktop_flow'][0]
        assert browser.post('/auth/desktop/exchange',json={'flow_id':flow_id,'verifier':verifier}).status_code==202
        confirmed=browser.post('/auth/demo/login',data={'desktop_flow':flow_id},headers=origin())
        assert confirmed.status_code==200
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
    with pytest.raises(ValueError):create_demo_app(path,provider_manager=Providers())
    assert not (path.parent/'product-state'/DEMO_MARKER).exists()


def test_production_json_cannot_activate_local_identity(setup):
    path,raw=setup;path.write_text(json.dumps({**raw,'private_local_demo':True}))
    with pytest.raises(ValueError,match='Unknown'):ProductConfig.load(path)


def test_demo_refuses_to_adopt_existing_conversations_and_never_resets_them(setup):
    path,_=setup;config=ProductConfig.load(path);store=ProductStore(config.state)
    session=store.create_session('existing-employee',config.workspaces[0],'codex','old','Protected history')
    store.close();before=(config.state/'product.sqlite3').read_bytes()
    with pytest.raises(ValueError,match='existing non-demo'):create_demo_app(path,provider_manager=Providers())
    assert not (config.state/DEMO_MARKER).exists()
    assert (config.state/'product.sqlite3').read_bytes()==before


def test_demo_accepts_explicit_empty_technical_bootstrap_state_and_resumes_own_marker(setup):
    path,_=setup;config=ProductConfig.load(path);store=ProductStore(config.state);store.close()
    first=create_demo_app(path,provider_manager=Providers())
    with client(first) as c:assert c.get('/api/v1/status').status_code==200
    marker=json.loads((config.state/DEMO_MARKER).read_text())
    assert marker['owner_uid']==os.getuid() and marker['mode']==DEMO_MODE
    with client(create_demo_app(path,provider_manager=Providers())) as c:assert c.get('/api/v1/status').status_code==200


def test_demo_rejects_state_or_worker_roots_outside_its_directory(setup,tmp_path):
    path,raw=setup;path.write_text(json.dumps({**raw,'state':str(tmp_path.parent/'not-demo-state')}))
    with pytest.raises(ValueError,match='own state'):create_demo_app(path,provider_manager=Providers())
    assert not (tmp_path.parent/'not-demo-state').exists()


def test_demo_admin_has_every_permission_on_fresh_and_initialized_state_without_elevating_other_personas(setup):
    from harness.product.demo import DEMO_ADMIN_PROFILE,demo_subject
    from harness.product.auth import user_identifier
    from harness.product.industrial_permissions import PERMISSIONS,TEMPLATES
    path,_=setup
    app=create_demo_app(path,provider_manager=Providers())
    store=app.state.product_store
    admin=user_identifier(DEMO_ISSUER,demo_subject())
    users=[user_identifier(DEMO_ISSUER,demo_subject()+':'+name) for name in ('user','viewer')]
    assert app.state.admin.effective(admin,'business')['permissions']==frozenset(PERMISSIONS)
    with store.read_db() as db:
        other_before=[dict(db.execute('SELECT * FROM authz_assignments WHERE user_id=?',(actor,)).fetchone()) for actor in users]
        original_admin=db.execute("SELECT permissions FROM authz_profiles WHERE id='admin'").fetchone()[0]
    assert set(json.loads(original_admin))==TEMPLATES['admin'][1]
    # Simulate an already initialized demo from a prior release; only its
    # explicit local admin receives the demo-only profile during restart.
    with store.db() as db:
        db.execute('UPDATE authz_assignments SET profile_ids=? WHERE user_id=?',(' ["admin"]',admin))
        db.execute('UPDATE authz_profiles SET permissions=? WHERE id=?',('[]',DEMO_ADMIN_PROFILE))
    store.close()
    restarted=create_demo_app(path,provider_manager=Providers())
    assert restarted.state.admin.effective(admin,'business')['permissions']==frozenset(PERMISSIONS)
    with restarted.state.product_store.read_db() as db:
        other_after=[dict(db.execute('SELECT * FROM authz_assignments WHERE user_id=?',(actor,)).fetchone()) for actor in users]
        revision=db.execute('SELECT revision FROM authz_profiles WHERE id=?',(DEMO_ADMIN_PROFILE,)).fetchone()[0]
        iam_revision=db.execute('SELECT revision FROM authz_meta WHERE id=1').fetchone()[0]
    assert other_before==other_after
    restarted.state.product_store.close()
    again=create_demo_app(path,provider_manager=Providers())
    with again.state.product_store.read_db() as db:
        assert db.execute('SELECT revision FROM authz_profiles WHERE id=?',(DEMO_ADMIN_PROFILE,)).fetchone()[0]==revision
        assert db.execute('SELECT revision FROM authz_meta WHERE id=1').fetchone()[0]==iam_revision
        assert db.execute("SELECT permissions FROM authz_profiles WHERE id='admin'").fetchone()[0]==original_admin
    again.state.product_store.close()


def test_business_workspace_label_does_not_rekey_native_account_scope(setup):
    path,raw=setup
    raw['workspaces'][0]['label']='Groupe Alizé — Achats'
    path.write_text(json.dumps(raw))
    with client(create_demo_app(path,provider_manager=Providers())) as c:
        assert c.post('/auth/demo/login',json={},headers=origin()).status_code==200
        identity=c.get('/api/v1/me').json()
        assert identity['workspace_ids']==['business']
        assert identity['workspaces'][0]['id']=='business'
        assert identity['workspaces'][0]['label']=='Groupe Alizé — Achats'


@pytest.mark.parametrize('label',['', '   ', '\nEntreprise', 17, 'x'*257])
def test_workspace_label_rejects_invalid_configuration(label):
    from harness.product.config import Workspace
    with pytest.raises(ValueError):Workspace('unchanged-identity',label=label)
