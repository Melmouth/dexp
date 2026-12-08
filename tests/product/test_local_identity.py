from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from harness.product.auth import Principal,user_identifier
from harness.product.config import ProductConfig,Workspace
from harness.product.identity import IdentityAuthenticator,IdentityService
from harness.product.local_login import LocalLoginManager
from harness.product.store import ProductStore,ProductError

PASSWORD='A sufficiently long password!'
NEW_PASSWORD='Another sufficiently long password!'


@pytest.fixture
def identity(tmp_path):
    config=ProductConfig(state=tmp_path,authentication_mode='local')
    store=ProductStore(tmp_path)
    service=IdentityService(store,config)
    service.admit_mode()
    summary=service.bootstrap_local('Admin',PASSWORD,'Admin',force_change=False)
    token,admin=service.login('ADMIN',PASSWORD)
    yield service,token,admin
    store.close()


def test_password_hash_token_hash_and_normalized_unique(identity):
    service,token,admin=identity
    with service._db() as db:
        credential=db.execute('SELECT * FROM local_credentials').fetchone()
        assert credential['password_hash'].startswith('$argon2id$')
        stored=db.execute('SELECT token_hash FROM local_auth_tokens').fetchone()[0]
        assert stored==hashlib.sha256(token.encode()).hexdigest()
        assert PASSWORD not in str([tuple(r) for r in db.execute('SELECT * FROM identity_audit')])
    assert service.authenticate_local(token).user_id==admin.user_id
    with pytest.raises(ProductError,match='username_conflict'):
        service.create_local(' ＡＤＭＩＮ ',PASSWORD,'Duplicate',actor=admin)
    with pytest.raises(ProductError,match='authentication_required'):
        service.login('admin','incorrect')


def test_no_workspace_or_operator_authority_from_global_credentials(identity):
    service,_,admin=identity
    auth=IdentityAuthenticator(service.config,service)
    assert service.is_credential_admin(admin)
    assert not auth.is_operator(admin)
    assert not auth.can_access(admin,Workspace('one',users=('Admin',)))
    assert auth.can_access(admin,Workspace('one',users=(admin.user_id,)))


def test_rename_preserves_identity_and_old_login_does_not_transfer(identity):
    service,token,admin=identity
    summary=service.rename_local(admin,admin.user_id,'renamed',expected_revision=1,idempotency_key='rename')
    assert summary['user_id']==admin.user_id
    assert service.authenticate_local(token).subject=='renamed'
    assert service.rename_local(admin,admin.user_id,'renamed',expected_revision=1,idempotency_key='rename')==summary
    with pytest.raises(ProductError,match='authentication_required'):service.login('Admin',PASSWORD)
    assert service.login('RENAMED',PASSWORD)[1].user_id==admin.user_id
    with pytest.raises(ProductError,match='identity_revision_conflict'):
        service.rename_local(admin,admin.user_id,'again',expected_revision=1)


def test_editing_an_active_account_does_not_revoke_its_open_sessions(identity):
    service,token,admin=identity
    updated=service.update_local(admin,admin.user_id,username='renamed',display_name='Renamed',
        enabled=True,expected_revision=1,idempotency_key='edit-active')
    fresh=service.authenticate_local(token)
    assert fresh.user_id==admin.user_id and fresh.subject=='renamed'
    assert fresh.credential_version==admin.credential_version
    assert updated['revision']==2


def test_admin_reset_revokes_across_instances_and_force_change(identity):
    service,_,admin=identity
    user=service.create_local('user',PASSWORD,'User',actor=admin,force_change=False)
    token,principal=service.login('user',PASSWORD)
    replica=IdentityService(service.store,service.config)
    changed=service.reset_password(admin,user['user_id'],NEW_PASSWORD,expected_revision=user['revision'],idempotency_key='reset')
    assert changed['password_change_required']
    with pytest.raises(ProductError,match='authentication_required'):replica.authenticate_local(token)
    with pytest.raises(ProductError,match='authentication_required'):service.login('user',PASSWORD)
    next_token,next_user=replica.login('user',NEW_PASSWORD)
    assert next_user.password_change_required
    with pytest.raises(ProductError,match='current_password_invalid'):
        replica.change_password(next_user,'bad old',PASSWORD)
    replica.change_password(next_user,NEW_PASSWORD,PASSWORD)
    with pytest.raises(ProductError,match='authentication_required'):service.authenticate_local(next_token)
    assert not replica.login('user',PASSWORD)[1].password_change_required


def test_reset_idempotency_checks_secret_without_plaintext_records(identity):
    service,_,admin=identity
    user=service.create_local('user',PASSWORD,'User',actor=admin)
    changed=service.reset_password(admin,user['user_id'],NEW_PASSWORD,idempotency_key='reset')
    assert service.reset_password(admin,user['user_id'],NEW_PASSWORD,idempotency_key='reset')==changed
    with pytest.raises(ProductError,match='idempotency_conflict'):
        service.reset_password(admin,user['user_id'],PASSWORD,idempotency_key='reset')
    with service._db() as db:
        row=db.execute('SELECT * FROM identity_operations').fetchone()
        assert row['secret_hash'].startswith('$argon2id$')
        assert NEW_PASSWORD not in str(tuple(row))
        assert 'password_hash' not in row['result']


def test_disabled_account_rejects_valid_token_and_password(identity):
    service,_,admin=identity
    user=service.create_local('user',PASSWORD,'User',actor=admin)
    token,_=service.login('user',PASSWORD)
    service.set_enabled(admin,user['user_id'],False)
    with pytest.raises(ProductError,match='authentication_required'):service.authenticate_local(token)
    with pytest.raises(ProductError,match='authentication_required'):service.login('user',PASSWORD)


def test_invalid_login_never_aliases_real_invalid_user(identity):
    service,_,admin=identity
    service.create_local('invalid',PASSWORD,'Valid account',actor=admin)
    with pytest.raises(ProductError,match='authentication_required'):
        service.login('not a valid username',PASSWORD)


def test_login_does_not_invalidate_account_administration_revision(identity):
    service,_,admin=identity
    before=service.state(admin)['revision']
    service.login('admin',PASSWORD)
    assert service.state(admin)['revision']==before


def test_personal_password_change_replays_after_fresh_authentication(identity):
    service,_,admin=identity
    changed=service.change_password(admin,PASSWORD,NEW_PASSWORD,idempotency_key='personal')
    token,fresh=service.login('admin',NEW_PASSWORD)
    replay=service.change_password(fresh,PASSWORD,NEW_PASSWORD,idempotency_key='personal')
    assert replay==changed
    assert service.authenticate_local(token).credential_version==fresh.credential_version
    with pytest.raises(ProductError,match='idempotency_conflict'):
        service.change_password(fresh,NEW_PASSWORD,PASSWORD,idempotency_key='personal')


def test_last_admin_guard_atomic(identity):
    service,token,admin=identity
    with pytest.raises(ProductError,match='last_credential_admin'):service.set_enabled(admin,admin.user_id,False)
    assert service.authenticate_local(token).user_id==admin.user_id
    with pytest.raises(ProductError,match='last_credential_admin'):service.grant_credential_admin(admin.user_id,False)
    assert service.is_credential_admin(admin)


def test_persisted_rate_limit_shared_bounded(identity):
    service,_,_=identity
    replica=IdentityService(service.store,service.config)
    # The limiter runs before expensive hashing.
    for n in range(12):service._rate_limit('target','host')
    with pytest.raises(ProductError,match='login_rate_limited'):replica._rate_limit('target','otherhost')
    for n in range(400):
        try:replica._rate_limit('random'+str(n),'host'+str(n))
        except ProductError:pass
    with service._db() as db:assert db.execute('SELECT count(*) FROM identity_login_limits').fetchone()[0]<=601


def test_local_login_rate_policy_configurable_and_validated(identity):
    service,_,_=identity
    configured=IdentityService(service.store,replace(service.config,local_login_account_limit=1))
    configured._rate_limit('limited','host')
    with pytest.raises(ProductError,match='login_rate_limited'):
        configured._rate_limit('limited','other-host')
    for changes in [{'local_login_peer_limit':0},{'local_login_global_limit':True},{'local_login_window_seconds':1}]:
        with pytest.raises(ValueError):replace(service.config,**changes)


def test_local_mode_cannot_validate_oidc_and_oidc_cannot_accept_local(identity):
    service,token,admin=identity
    oidc=IdentityService(service.store,replace(service.config,authentication_mode='oidc'))
    with pytest.raises(ProductError,match='authentication_mode_drift'):oidc.admit_mode()
    with pytest.raises(ProductError,match='authentication_mode_drift'):oidc.authenticate_local(token)
    with pytest.raises(ProductError,match='authentication_mode_denied'):
        service.authenticate_oidc(Principal('x','s','https://id.example','Name',(),1,9999999999))


def test_oidc_mapping_cutover_preserves_old_user_and_no_email_merge(identity):
    service,token,admin=identity
    configured=replace(service.config,issuer='https://id.example',audience='product',jwks_url='https://id.example/jwks',
        authorization_endpoint='https://id.example/authorize',token_endpoint='https://id.example/token',
        client_id='product',redirect_uri='https://product.example/auth/callback')
    operator=IdentityService(service.store,configured)
    link=dict(user_id=admin.user_id,issuer=configured.issuer,subject='subject-admin')
    assert operator.validate_mode('oidc',oidc_links=[link])['ready']
    assert service.authenticate_local(token)
    operator.switch_mode('oidc',oidc_links=[link])
    with pytest.raises(ProductError,match='authentication_mode_drift'):service.authenticate_local(token)
    oidc=IdentityService(service.store,replace(configured,authentication_mode='oidc'))
    oidc.admit_mode()
    principal=Principal(user_identifier(configured.issuer,'subject-admin'),'subject-admin',configured.issuer,'Admin',(),1,9999999999)
    assert oidc.authenticate_oidc(principal).user_id==admin.user_id
    other=oidc.authenticate_oidc(replace(principal,subject='other',display_name='Admin'))
    assert other.user_id!=admin.user_id
    with pytest.raises(ProductError,match='authentication_mode_denied'):oidc.login('Admin',PASSWORD)
    with pytest.raises(ProductError,match='authentication_mode_denied'):oidc.reset_password(principal,admin.user_id,NEW_PASSWORD)
    with pytest.raises(ProductError,match='oidc_link_conflict'):oidc.link_oidc(other.user_id,configured.issuer,'subject-admin')


def test_historical_oidc_identity_uses_same_stable_user(tmp_path,monkeypatch):
    config=ProductConfig(state=tmp_path)
    store=ProductStore(tmp_path)
    try:
        service=IdentityService(store,config);service.admit_mode()
        user_id=user_identifier('https://id.example','historical')
        with store.db() as db:db.execute('INSERT INTO authz_users VALUES(?,?,?)',(user_id,'Old name','active'))
        principal=Principal(user_id,'historical','https://id.example','New name',(),1,9999999999)
        assert service.authenticate_oidc(principal).user_id==user_id
        assert service.user_summary(user_id)['display_name']=='New name'
        with monkeypatch.context() as patch:
            def no_write():
                pytest.fail('A known SSO identity must not acquire the tenant writer lock')
            patch.setattr(store,'db',no_write)
            assert service.authenticate_oidc(principal).user_id==user_id
        with store.db() as db:db.execute("UPDATE authz_users SET status='disabled' WHERE id=?",(user_id,))
        with pytest.raises(ProductError,match='authentication_required'):service.authenticate_oidc(principal)
    finally:store.close()


def test_demo_password_exception_explicit_only(identity):
    service,_,admin=identity
    with pytest.raises(ProductError,match='invalid_password'):service.create_local('test','1234','Test',actor=admin)
    with pytest.raises(ProductError,match='invalid_password'):service.bootstrap_local('test','1234','Test')
    service.bootstrap_local('demo','1234','Demo',demo=True,credential_admin=False,force_change=False)
    assert service.login('demo','1234')[1].subject=='demo'


def test_http_local_cookie_logout_and_desktop_contract(identity):
    service,_,admin=identity
    auth=IdentityAuthenticator(service.config,service)
    manager=LocalLoginManager(service.config,auth)
    app=FastAPI();app.include_router(manager.router)
    @app.exception_handler(ProductError)
    async def error(request,exc):return JSONResponse({'detail':{'code':exc.code}},status_code=exc.status)
    client=TestClient(app,base_url='https://localhost')
    response=client.post('/auth/local/login',json={'username':'admin','password':PASSWORD})
    assert response.status_code==200 and 'token' not in response.json()
    cookie=client.cookies.get(manager.cookie_name)
    assert 'HttpOnly' in response.headers['set-cookie'] and 'Secure' in response.headers['set-cookie']
    assert service.authenticate_local(cookie).user_id==admin.user_id
    assert client.post('/auth/logout').status_code==200
    with pytest.raises(ProductError,match='authentication_required'):service.authenticate_local(cookie)
    assert client.get('/auth/callback').status_code==404
    assert client.get('/auth/config').json()['mode']=='local'
    from harness.product.login import challenge
    verifier='a'*43
    flow=client.post('/auth/desktop/start',json={'challenge':challenge(verifier)}).json()
    assert flow['login_url'].startswith('/auth/login?desktop_flow=')
    login=client.post('/auth/local/login',json={'username':'Admin','password':PASSWORD,'desktop_flow':flow['flow_id']})
    assert login.status_code==200 and flow['comparison_code'] in login.text
    assert client.post('/auth/desktop/exchange',json={'flow_id':flow['flow_id'],'verifier':verifier}).status_code==202
    pending=manager.desktop[flow['flow_id']]
    assert client.post('/auth/desktop/confirm',data={'flow_id':flow['flow_id'],'confirmation':pending['confirm']}).status_code==200
    assert client.post('/auth/desktop/exchange',json={'flow_id':flow['flow_id'],'verifier':verifier}).status_code==200
    assert client.post('/auth/desktop/exchange',json={'flow_id':flow['flow_id'],'verifier':verifier}).status_code==400


def test_backups_keep_credentials_but_never_resurrect_bearers(identity,tmp_path):
    import sqlite3
    from harness.product_release import snapshot_sqlite_database
    from harness.persistence.backup import _reconcile_local_authority
    service,token,admin=identity
    safe=tmp_path/'safe.sqlite3'
    snapshot_sqlite_database(service.store.path,safe,exclude_ephemeral=True)
    with sqlite3.connect(safe) as db:
        assert db.execute('SELECT count(*) FROM local_auth_tokens').fetchone()[0]==0
        assert db.execute('SELECT user_id FROM local_credentials').fetchone()[0]==admin.user_id
    old_archive=tmp_path/'old-archive.sqlite3'
    snapshot_sqlite_database(service.store.path,old_archive,exclude_ephemeral=False)
    _reconcile_local_authority(old_archive,product=True)
    with sqlite3.connect(old_archive) as db:
        assert db.execute('SELECT count(*) FROM local_auth_tokens').fetchone()[0]==0
        assert db.execute('SELECT user_id FROM local_credentials').fetchone()[0]==admin.user_id
    assert service.authenticate_local(token).user_id==admin.user_id


def test_preparing_local_credentials_in_oidc_does_not_activate_them(tmp_path):
    config=ProductConfig(state=tmp_path)
    store=ProductStore(tmp_path)
    try:
        service=IdentityService(store,config);service.admit_mode()
        user=service.bootstrap_local('prepared',PASSWORD,'Prepared',force_change=False)
        assert service.validate_mode('local')['ready']
        with pytest.raises(ProductError,match='authentication_mode_denied'):service.login('prepared',PASSWORD)
        service.switch_mode('local')
        local=IdentityService(store,replace(config,authentication_mode='local'))
        assert local.login('prepared',PASSWORD)[1].user_id==user['user_id']
    finally:store.close()
