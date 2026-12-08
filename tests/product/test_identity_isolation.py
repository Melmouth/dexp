"""Independent isolation regressions with actual local identities and HTTP ACLs."""
import time
from uuid import uuid4
from dataclasses import replace
from types import SimpleNamespace

import pytest

from harness.product.config import ProductConfig
from harness.product.identity import IdentityService,IdentityAuthenticator
from harness.product.store import ProductError,ProductStore,encode
from harness.product.admin_service import AdminService
from harness.product.config import Workspace

from test_identity_integration import application, headers  # noqa: F401


@pytest.mark.parametrize('legacy_workspace',[False,True])
def test_physical_identity_authority_cannot_be_readmitted_as_another_tenant(tmp_path,legacy_workspace):
    store=ProductStore(tmp_path)
    first=ProductConfig(state=tmp_path,authentication_mode='local',tenant_id='company-a')
    if legacy_workspace:
        store.ensure_workspace('existing-space','company-a','existing-owner',sources=())
    else:
        authority=IdentityService(store,first)
        authority.admit_mode()
        authority.bootstrap_local('admin','sufficiently-long-test-password','Tenant A',
                                  user_id='tenant-a-admin',force_change=False)
    second=IdentityService(store,replace(first,tenant_id='company-b'))
    try:
        with pytest.raises(ProductError,match='tenant'):
            second.admit_mode()
        with pytest.raises(ProductError,match='tenant'):
            second.bootstrap_local('other','sufficiently-long-test-password','Tenant B',user_id='tenant-b-admin')
        with store.read_db() as db:
            assert not db.execute("SELECT 1 FROM product_identities WHERE tenant_id='company-b'").fetchone()
            assert not db.execute("SELECT 1 FROM identity_auth_config WHERE tenant_id='company-b'").fetchone()
    finally:
        store.close()


def test_unmanaged_workspace_enforces_current_iam_source_scope(tmp_path):
    """Demo-style local workspaces must not bypass per-user source assignments."""
    store=ProductStore(tmp_path)
    config=ProductConfig(state=tmp_path,authentication_mode='local',
        workspaces=(Workspace('space',managed=False,sources=('allowed','secret')),))
    identity=IdentityService(store,config)
    identity.admit_mode()
    identity.bootstrap_local('admin','long-test-password','Admin',user_id='admin',force_change=False)
    _,actor=identity.login('admin','long-test-password')
    member=identity.create_local('member','long-test-password','Member',actor=actor,force_change=False)
    service=AdminService(store,config,IdentityAuthenticator(config,identity))
    store.admin=service
    try:
        # Trusted operator bootstrap, equivalent to the local demo installer.
        with store.db() as db:
            db.execute("INSERT INTO authz_assignments VALUES(?,?,?,?,?,1,'active')",
                ('space','admin',encode(['admin']),encode(['allowed','secret']),'[]'))
        service.mutate(actor,'assignment',member['user_id'],{'workspace_id':'space','profile_ids':['user'],
            'sources':['allowed'],'connections':[],'expected_revision':service.state(actor)['revision'],
            'idempotency_key':uuid4().hex})
        query=SimpleNamespace(name='legacy.execute_sql',read_only=True,permission='read')
        catalog=SimpleNamespace(name='legacy.describe_schema',read_only=True,permission='read')
        assert store.authorize_capability('space',member['user_id'],query,{'db':'allowed','query':'SELECT 1'},
            configured_sources=('allowed','secret'))
        for capability,arguments in [(query,{'db':'secret','query':'SELECT 1'}),
                                     (catalog,{'db':'allowed'})]:
            with pytest.raises(ProductError,match='source_scope'):
                store.authorize_capability('space',member['user_id'],capability,arguments,
                    configured_sources=('allowed','secret'))
    finally:
        store.close()


def session(client,tokens,name):
    response=client.post('/api/v1/sessions',headers=headers(tokens,name),json={
        'workspace_id':'main','provider':'codex','account_id':'personal','title':'Private '+name})
    assert response.status_code==201,response.text
    return response.json()['id']


def test_documents_artifacts_and_history_remain_private_to_local_account(application):
    app,client,tokens=application
    sid=session(client,tokens,'user1')
    body=b'# Private report\nConfidential local-account analysis.'
    uploaded=client.post(f'/api/v1/sessions/{sid}/documents',params={'filename':'private.md'},
        headers={**headers(tokens,'user1'),'Idempotency-Key':'private-upload'},content=body)
    assert uploaded.status_code==201,uploaded.text
    document=uploaded.json()['document']
    artifact=app.state.artifacts.publish(sid,tokens['user1'][1].user_id,
        'private-result.csv',b'private_value\n42\n','private-result')
    for name in ['user2','admin','viewer1','steward']:
        h=headers(tokens,name)
        for path in [document['url'],document['extraction_url'],
                     '/api/v1/documents/'+document['id'],artifact['url'],
                     f'/api/v1/sessions/{sid}/history',f'/api/v1/sessions/{sid}/documents']:
            response=client.get(path,headers=h)
            assert response.status_code in (403,404),(name,path,response.text)
            assert 'Confidential local-account analysis' not in response.text
        denied=client.post(f'/api/v1/sessions/{sid}/documents',params={'filename':'injected.md'},
            headers={**h,'Idempotency-Key':'foreign-upload'},content=b'# Unwanted')
        assert denied.status_code in (403,404)
    assert client.get(document['url'],headers=headers(tokens,'user1')).content==body
    assert client.get(artifact['url'],headers=headers(tokens,'user1')).content==b'private_value\n42\n'
    assert app.state.providers.calls==0


def test_native_login_poll_does_not_complete_after_connection_permission_removed(application):
    app,client,tokens=application
    provider=app.state.providers
    observed=[]
    async def start(binding):
        observed.append(('start',binding['user_id']))
        return {'login_id':'pending-private-login','status':'pending','expires_at':time.time()+300}
    async def poll(binding,login_id):
        observed.append(('poll',binding['user_id']))
        return {'status':'connected'}
    async def cancel(binding,login_id):
        observed.append(('cancel',binding['user_id']))
        return True
    provider.start_login=start
    provider.login_status=poll
    provider.cancel_login=cancel
    started=client.post('/api/v1/providers/codex/login',headers=headers(tokens,'user1'),json={'workspace_id':'main'})
    assert started.status_code==202,started.text
    route='/api/v1/providers/codex/login/pending-private-login'
    for name in ['user2','admin','steward']:
        assert client.get(route,headers=headers(tokens,name)).status_code==404
    admin=tokens['admin'][1]
    state=app.state.admin.state(admin)
    app.state.admin.mutate(admin,'assignment',tokens['user1'][1].user_id,{
        'workspace_id':'main','profile_ids':['viewer'],'sources':[],'connections':[],'active':True,
        'expected_revision':state['revision'],'idempotency_key':uuid4().hex})
    response=client.get(route,headers=headers(tokens,'user1'))
    assert response.status_code==403,response.text
    assert not any(kind=='poll' for kind,_ in observed)
    cancelled=client.post(route+'/cancel',headers=headers(tokens,'user1'))
    assert cancelled.status_code==200 and cancelled.json()['status']=='cancelled'
    assert observed[-1]==('cancel',tokens['user1'][1].user_id)
