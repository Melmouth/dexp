"""Real local HTTP authority with fixture providers; no source or model calls."""
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend_test import Providers
from harness.product.app import create_product_app
from harness.product.config import ProductConfig, Workspace
from harness.product.identity import IdentityService
from harness.product.store import ProductStore

PASSWORD='A sufficiently long password!'
NEW_PASSWORD='A different sufficiently long password!'
ORIGIN={'Origin':'https://testserver'}


@pytest.fixture
def application(tmp_path):
    owner=uuid4().hex
    workspace=Workspace('main',managed=True,owner_users=(owner,),capabilities=('read','legacy'))
    config=ProductConfig(state=tmp_path/'state',authentication_mode='local',
        allowed_hosts=('testserver',),allowed_origins=('https://testserver',),workspaces=(workspace,))
    store=ProductStore(config.state)
    identity=IdentityService(store,config)
    identity.bootstrap_local('admin',PASSWORD,'Admin',user_id=owner,force_change=False)
    store.close()
    app=create_product_app(config,provider_manager=Providers())
    with TestClient(app,base_url='https://testserver') as client:
        service=app.state.identity_service
        _,admin=service.login('admin',PASSWORD)
        tokens={}
        for name,profile in [('user1','user'),('user2','user'),('viewer1','viewer'),('steward','steward')]:
            item=service.create_local(name,PASSWORD,name,actor=admin,force_change=False)
            state=app.state.admin.state(admin)
            app.state.admin.mutate(admin,'assignment',item['user_id'],{
                'workspace_id':'main','profile_ids':['user','steward'] if profile=='steward' else [profile],
                'sources':[],'connections':[],'active':True,
                'expected_revision':state['revision'],'idempotency_key':uuid4().hex})
            token,user=service.login(name,PASSWORD)
            tokens[name]=(token,user)
        token,admin=service.login('admin',PASSWORD)
        tokens['admin']=(token,admin)
        yield app,client,tokens


def headers(tokens,name):
    return {**ORIGIN,'Authorization':'Bearer '+tokens[name][0]}


def test_local_accounts_roles_and_private_conversations(application):
    app,client,tokens=application
    sessions={}
    for name in ['user1','user2']:
        reply=client.post('/api/v1/sessions',headers=headers(tokens,name),json={
            'workspace_id':'main','provider':'codex','account_id':'personal','title':name})
        assert reply.status_code==201,reply.text
        sessions[name]=reply.json()['id']
    for name,expected in [('user1',[sessions['user1']]),('user2',[sessions['user2']]),('admin',[])]:
        result=client.get('/api/v1/sessions',headers=headers(tokens,name))
        assert [row['id'] for row in result.json()['sessions']]==expected
    for name in ['user2','admin','viewer1','steward']:
        for suffix in ['/events', '/history', '/documents', '/stream']:
            response=client.get('/api/v1/sessions/'+sessions['user1']+suffix,headers=headers(tokens,name))
            assert response.status_code in (403,404),response.text
    for name in ['user1','user2','viewer1','steward']:
        assert client.get('/api/v1/admin/state',headers=headers(tokens,name)).status_code==403
        assert client.get('/api/v1/admin/identities',headers=headers(tokens,name)).status_code==403
    viewer=client.get('/api/v1/me',headers=headers(tokens,'viewer1')).json()
    steward=client.get('/api/v1/me',headers=headers(tokens,'steward')).json()
    assert 'conversation.execute' not in viewer['permissions']
    assert 'knowledge.certify' in steward['permissions'] and not steward['can_admin']
    assert client.post('/api/v1/sessions',headers=headers(tokens,'viewer1'),json={
        'workspace_id':'main','provider':'codex','account_id':'personal','title':'Forbidden'}).status_code==403
    assert app.state.providers.calls==0


def test_expected_identity_rejects_old_tab_before_mutation(application):
    app,client,tokens=application
    base=headers(tokens,'user2')
    for expected in [{'X-Harness-Actor':tokens['user1'][1].user_id},{'X-Harness-Tenant':'another-enterprise'}]:
        reply=client.post('/api/v1/sessions',headers={**base,**expected},json={
            'workspace_id':'main','provider':'codex','account_id':'personal','title':'Must not exist'})
        assert reply.status_code==401 and reply.json()['detail']['code']=='identity_changed'
    assert client.get('/api/v1/sessions',headers=base).json()['sessions']==[]
    assert app.state.providers.calls==0


def test_global_credentials_without_workspace_authority(application):
    app,client,tokens=application
    identity=app.state.identity_service
    admin=tokens['admin'][1]
    item=identity.create_local('credentialadmin',PASSWORD,'Credential admin',actor=admin,force_change=False)
    identity.grant_credential_admin(item['user_id'])
    token,_=identity.login('credentialadmin',PASSWORD)
    h={**ORIGIN,'Authorization':'Bearer '+token}
    me=client.get('/api/v1/me',headers=h).json()
    assert me['can_admin'] and me['workspace_ids']==[] and me['roles']==['business']
    state=client.get('/api/v1/admin/state',headers=h).json()
    assert state['workspaces']==[] and not state['actions']['manage_profiles']
    assert client.get('/api/v1/admin/identities',headers=h).status_code==200
    response=client.put('/api/v1/admin/profiles/escalation',headers=h,json={
        'label':'Escalation','permissions':['product.admin'],'expected_revision':state['revision'],
        'idempotency_key':'attempt-escalation'})
    assert response.status_code==403
    assert client.post('/api/v1/admin/revoke',headers=h,json={'user_id':admin.user_id}).status_code==403


def test_exact_account_lookup_allows_separate_credential_and_workspace_admins(application):
    app,client,tokens=application
    identity=app.state.identity_service
    admin=tokens['admin'][1]
    created=identity.create_local('unassigned',PASSWORD,'New account',actor=admin,force_change=False)
    # The workspace administrator has no global credential authority.
    item=identity.create_local('scopedadmin',PASSWORD,'Workspace admin',actor=admin,force_change=False)
    state=app.state.admin.state(admin)
    app.state.admin.mutate(admin,'assignment',item['user_id'],{
        'workspace_id':'main','profile_ids':['admin'],'sources':[],'connections':[],
        'expected_revision':state['revision'],'idempotency_key':'grant-scoped-admin'})
    token,_=identity.login('scopedadmin',PASSWORD)
    h={**ORIGIN,'Authorization':'Bearer '+token}
    assert client.get('/api/v1/admin/identities',headers=h).status_code==403
    result=client.get('/api/v1/admin/users/lookup',params={'workspace_id':'main','query':'unassigned'},headers=h)
    assert result.status_code==200 and result.json()=={
        'id':created['user_id'],'display_name':'New account','status':'active','assignments':[]}
    for query in ['unassign','%']:
        assert client.get('/api/v1/admin/users/lookup',params={'workspace_id':'main','query':query},headers=h).status_code in (400,404)
    assert client.get('/api/v1/admin/users/lookup',params={'workspace_id':'main','query':'unassigned'},
        headers=headers(tokens,'user1')).status_code==403
    state=client.get('/api/v1/admin/state',headers=h).json()
    assigned=client.put('/api/v1/admin/users/'+created['user_id']+'/assignments',headers=h,json={
        'workspace_id':'main','profile_ids':['user'],'sources':[],'connections':[],
        'expected_revision':state['revision'],'idempotency_key':'assign-prepared-account'})
    assert assigned.status_code==200,assigned.text


def test_password_reset_forces_change_and_revokes_existing_tokens(application):
    app,client,tokens=application
    service=app.state.identity_service
    user=tokens['user1'][1]
    service.reset_password(tokens['admin'][1],user.user_id,NEW_PASSWORD)
    assert client.get('/api/v1/me',headers=headers(tokens,'user1')).status_code==401
    token,fresh=service.login('user1',NEW_PASSWORD)
    h={**ORIGIN,'Authorization':'Bearer '+token}
    assert client.get('/api/v1/me',headers=h).json()['password_change_required']
    assert client.get('/api/v1/sessions',headers=h).status_code==403
    assert client.post('/api/v1/me/password',headers=h,json={
        'current_password':NEW_PASSWORD,'new_password':PASSWORD,'idempotency_key':'change'}).status_code==200
    assert client.get('/api/v1/me',headers=h).status_code==401
    token,fresh=service.login('user1',PASSWORD)
    assert not fresh.password_change_required
    assert client.get('/api/v1/sessions',headers={**ORIGIN,'Authorization':'Bearer '+token}).status_code==200


def test_http_secret_errors_are_redacted_and_secure_login_has_csrf(application):
    _,client,tokens=application
    secret='private-password-'*100
    for route,body in [('/auth/local/login',{'username':'user1','password':secret}),
        ('/api/v1/me/password',{'current_password':secret,'new_password':PASSWORD,'idempotency_key':'bad'})]:
        reply=client.post(route,headers=headers(tokens,'user1'),json=body)
        assert reply.status_code==422 and secret not in reply.text and 'input' not in reply.text
    assert client.post('/auth/local/login',json={'username':'user1','password':PASSWORD}).status_code==403
    logged=client.post('/auth/local/login',headers=ORIGIN,json={'username':'user1','password':PASSWORD})
    assert logged.status_code==200
    assert all(value in logged.headers['set-cookie'] for value in ['Secure','HttpOnly','SameSite=lax'])
    assert client.post('/auth/logout',headers=ORIGIN).status_code==200
    assert client.get('/api/v1/me').status_code==401


def test_opaque_historical_identity_with_slash_is_managed_without_rekey(application):
    app,client,tokens=application
    service=app.state.identity_service
    user=service.create_local('opaque',PASSWORD,'Opaque identity',user_id='division/member',
                              actor=tokens['admin'][1],force_change=False)
    h=headers(tokens,'admin')
    path='/api/v1/admin/identities/division%2Fmember'
    changed=client.put(path,headers=h,json={'display_name':'Renamed','expected_revision':user['revision'],'idempotency_key':'rename-opaque'})
    assert changed.status_code==200 and changed.json()['user_id']=='division/member'
    reset=client.post(path+'/password',headers=h,json={'password':NEW_PASSWORD,
        'expected_revision':changed.json()['revision'],'idempotency_key':'reset-opaque'})
    assert reset.status_code==200 and reset.json()['user_id']=='division/member'
    state=client.get('/api/v1/admin/state',headers=h).json()
    assigned=client.put('/api/v1/admin/users/division%2Fmember/assignments',headers=h,json={
        'workspace_id':'main','profile_ids':['viewer'],'sources':[],'connections':[],
        'expected_revision':state['revision'],'idempotency_key':'assign-opaque'})
    assert assigned.status_code==200
