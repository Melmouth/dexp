"""Offline identity setup preserves accounts and never prints credentials."""
import io
import json
from pathlib import Path

import pytest

from harness.product.identity_operator import read_private_input
from harness.product_cli import main


def config(tmp_path):
    path=tmp_path/'server.json'
    path.write_text(json.dumps({'authentication_mode':'local','state':'state','host':'127.0.0.1',
        'allowed_hosts':['localhost','127.0.0.1'],'allowed_origins':['https://localhost'], 'workspaces':[]}))
    return path


def private_json(tmp_path,value):
    directory=tmp_path/'private'
    directory.mkdir(mode=0o700,exist_ok=True)
    path=directory/'input.json'
    path.write_text(json.dumps(value));path.chmod(0o600)
    return path


def test_private_input_accepts_stdin_and_owner_only_file(tmp_path):
    value={'password':'never-write-this-to-output'}
    assert read_private_input(stream=io.StringIO(json.dumps(value)))==value
    assert read_private_input(private_json(tmp_path,value))==value


@pytest.mark.parametrize('change',['public_file','public_directory','symlink','duplicate','oversize'])
def test_private_input_refuses_unsafe_or_ambiguous_secret_material(tmp_path,change):
    path=private_json(tmp_path,{'password':'private'})
    if change=='public_file':path.chmod(0o644)
    elif change=='public_directory':path.parent.chmod(0o755)
    elif change=='symlink':
        target=path.with_name('secret');path.rename(target);path.symlink_to(target)
    elif change=='duplicate':path.write_text('{"password":"one","password":"two"}')
    else:path.write_text('"'+'x'*65_536+'"')
    with pytest.raises(ValueError):read_private_input(path)


def test_cli_prepares_idempotent_accounts_without_echoing_secrets(tmp_path,capsys):
    path=config(tmp_path)
    secret='operator-initial-secret'
    payload={'accounts':[{'username':'admin','password':secret,'display_name':'Operator',
                         'user_id':'retained-actor','credential_admin':True}]}
    input_path=private_json(tmp_path,payload)
    arguments=['prepare-local-accounts','--config',str(path),'--quiescent','--input-file',str(input_path)]
    assert main(arguments)==0
    first=capsys.readouterr()
    assert secret not in first.out+first.err
    assert json.loads(first.out)['accounts'][0]['user_id']=='retained-actor'
    payload['accounts'][0]['password']='replacement-that-must-not-reset'
    input_path.write_text(json.dumps(payload))
    assert main(arguments)==0
    second=capsys.readouterr()
    assert payload['accounts'][0]['password'] not in second.out+second.err
    from harness.product.identity_operator import identity_service
    with identity_service(path) as service:
        token,user=service.login('admin',secret)
        assert token and user.user_id=='retained-actor'
        assert user.password_change_required
        assert service.user_summary(user.user_id)['credential_admin']


def test_cli_has_no_password_argument_and_requires_quiescence(tmp_path):
    with pytest.raises(SystemExit):
        main(['recover-local-admin','--config',str(tmp_path/'server.json'),'--user-id','actor',
              '--quiescent','--password','must-not-be-accepted'])
    with pytest.raises(SystemExit):
        main(['prepare-local-accounts','--config',str(tmp_path/'server.json'),'--input-stdin'])


def test_weak_demo_password_is_not_accepted_by_product_account_setup(tmp_path,capsys):
    path=config(tmp_path)
    value={'accounts':[{'username':'admin','password':'1234','display_name':'Operator','credential_admin':True,'user_id':'operator'}]}
    assert main(['prepare-local-accounts','--config',str(path),'--quiescent',
                 '--input-file',str(private_json(tmp_path,value))])==1
    output=capsys.readouterr()
    assert '1234' not in output.out+output.err


def test_demo_bootstrap_keeps_work_and_existing_account_changes(tmp_path):
    from harness.product.demo import bootstrap_demo_accounts,DEMO_ISSUER,demo_subject
    from harness.product.auth import user_identifier
    from harness.product.config import ProductConfig
    from harness.product.identity_operator import identity_service
    manifest=tmp_path/'harness.toml'
    manifest.write_text('[harness]\nstate="business-state"\ncompatibility=true\ngrants=["read","legacy"]\n')
    path=tmp_path/'server.json'
    path.write_text(json.dumps({'authentication_mode':'local','issuer':DEMO_ISSUER,'state':'product-state',
        'host':'127.0.0.1','allowed_hosts':['127.0.0.1'],'allowed_origins':['http://127.0.0.1:18780'],
        'workspaces':[{'id':'business','config_path':str(manifest),'groups':['demo-users'],'capabilities':['read','legacy']}]}))
    assert bootstrap_demo_accounts(path)['status']=='initialized'
    with identity_service(path) as service:
        _,admin=service.login('admin','1234')
        user=service.user_summary(user_identifier(DEMO_ISSUER,demo_subject()+':user'))
        service.rename_local(admin,user['user_id'],'renamed-user',expected_revision=user['revision'],idempotency_key='rename')
        user=service.user_summary(user['user_id'])
        service.reset_password(admin,user['user_id'],'new-personal-secret',force_change=False,
            expected_revision=user['revision'],idempotency_key='reset')
        user=service.user_summary(user['user_id'])
        service.set_enabled(admin,user['user_id'],False,expected_revision=user['revision'],idempotency_key='disable')
        workspace=ProductConfig.load(path).workspaces[0]
        conversation=service.store.create_session(admin.user_id,workspace,'codex','personal','Keep this work')
        before=service.user_summary(user['user_id'])
        with service.store.read_db() as db:
            password_hash=db.execute('SELECT password_hash FROM local_credentials WHERE user_id=?',(user['user_id'],)).fetchone()[0]
    assert bootstrap_demo_accounts(path)['status']=='already_initialized'
    with identity_service(path) as service:
        assert service.user_summary(user['user_id'])==before
        with service.store.read_db() as db:
            assert db.execute('SELECT password_hash FROM local_credentials WHERE user_id=?',(user['user_id'],)).fetchone()[0]==password_hash
            assert db.execute('SELECT user_id FROM sessions WHERE id=?',(conversation['id'],)).fetchone()[0]==admin.user_id


def test_mode_transition_preview_is_read_only_and_activation_keeps_actor(tmp_path,capsys):
    from harness.product.identity_operator import identity_service
    local=config(tmp_path)
    with identity_service(local) as service:
        service.bootstrap_local('admin','operator-initial-secret','Operator',user_id='stable-actor',force_change=False)
        token,user=service.login('admin','operator-initial-secret')
    target=tmp_path/'sso.json'
    target.write_text(json.dumps({**json.loads(local.read_text()),'authentication_mode':'oidc',
        'issuer':'https://idp.example.invalid','audience':'product','jwks_url':'https://idp.example.invalid/jwks',
        'authorization_endpoint':'https://idp.example.invalid/authorize','token_endpoint':'https://idp.example.invalid/token',
        'client_id':'product','redirect_uri':'https://localhost/auth/callback'}))
    links=private_json(tmp_path,[{'user_id':user.user_id,'issuer':'https://idp.example.invalid','subject':'idp-subject'}])
    options=['--config',str(target),'--mode','oidc','--identity-map',str(links)]
    assert main(['validate-identity-transition',*options])==0
    assert json.loads(capsys.readouterr().out)['ready']
    with identity_service(local) as service:
        assert service.authenticate_local(token).user_id==user.user_id
        with service.store.read_db() as db:
            assert db.execute('SELECT mode FROM identity_auth_config').fetchone()[0]=='local'
            assert db.execute('SELECT COUNT(*) FROM oidc_identity_links').fetchone()[0]==0
    assert main(['activate-identity-mode',*options,'--quiescent','--confirm-tested-login'])==0
    capsys.readouterr()
    with identity_service(target) as service:
        assert service.user_summary(user.user_id)['user_id']=='stable-actor'
        with service.store.read_db() as db:
            assert db.execute('SELECT mode FROM identity_auth_config').fetchone()[0]=='oidc'
            assert db.execute('SELECT COUNT(*) FROM local_auth_tokens').fetchone()[0]==0
    assert main(['activate-identity-mode','--config',str(local),'--mode','local','--quiescent','--confirm-tested-login'])==0
    capsys.readouterr()
    with identity_service(local) as service:
        _,restored=service.login('admin','operator-initial-secret')
        assert restored.user_id==user.user_id


@pytest.mark.parametrize('field,value',[('user_id','bad user'),('user_id','a'*129),('display_name','a'*201)])
def test_cli_rejects_unusable_identity_before_any_creation(tmp_path,capsys,field,value):
    from harness.product.identity_operator import identity_service
    path=config(tmp_path)
    account={'username':'admin','password':'operator-initial-secret','display_name':'Operator',
             'user_id':'stable-actor','credential_admin':True}
    account[field]=value
    payload=private_json(tmp_path,{'accounts':[account]})
    assert main(['prepare-local-accounts','--config',str(path),'--input-file',str(payload),'--quiescent'])==1
    capsys.readouterr()
    with identity_service(path) as service:
        with service.store.read_db() as db:
            assert db.execute('SELECT count(*) FROM product_identities').fetchone()[0]==0


@pytest.mark.parametrize('legacy_owner',[False,True])
def test_demo_managed_owner_preserves_opaque_or_historical_actor(tmp_path,legacy_owner):
    from harness.product.demo import _demo_configuration,bootstrap_demo_accounts,DEMO_ISSUER,demo_subject
    from harness.product.auth import user_identifier
    from harness.product.identity_operator import identity_service
    manifest=tmp_path/'harness.toml'
    manifest.write_text('[harness]\nstate="business-state"\ncompatibility=true\ngrants=["read","legacy"]\n')
    owner=demo_subject() if legacy_owner else 'opaque-local-owner-identity'
    expected=user_identifier(DEMO_ISSUER,owner) if legacy_owner else owner
    path=tmp_path/'server.json'
    path.write_text(json.dumps({'authentication_mode':'local','issuer':DEMO_ISSUER,'state':'product-state',
        'host':'127.0.0.1','allowed_hosts':['127.0.0.1'],'allowed_origins':['http://127.0.0.1:18780'],
        'workspaces':[{'id':'business','config_path':str(manifest),'groups':['demo-users'],
                       'capabilities':['read','legacy'],'managed':True,'owner_users':[owner]}]}))
    loaded,_=_demo_configuration(path)
    assert loaded.workspaces[0].owner_users==(expected,)
    bootstrap_demo_accounts(path)
    with identity_service(path) as service:
        with service.store.read_db() as db:
            owners=db.execute("SELECT user_id FROM collab_memberships WHERE role='owner'").fetchall()
            assert [row[0] for row in owners]==[expected]
