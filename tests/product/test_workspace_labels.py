"""Workspace names share one authority without changing retained identities."""
from dataclasses import asdict, replace
import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend_test import Providers, env, headers, signing, wait_for  # noqa: F401
from harness.product.app import create_product_app
from harness.product.store import fingerprint
from test_admin_service import command, iam  # noqa: F401


def configured(env,label):
    config,auth,issue=env
    user=auth.authenticate(issue())
    workspace=replace(config.workspaces[0],label=label,managed=True,owner_users=(user.user_id,))
    return replace(config,workspaces=(workspace,)),auth,issue,user


def client(app):
    return TestClient(app,base_url='https://testserver')


def labels(browser,token):
    state=browser.get('/api/v1/admin/state',headers=headers(token))
    me=browser.get('/api/v1/me',headers=headers(token))
    assert state.status_code==me.status_code==200
    admin_names={row['id']:row['label'] for row in state.json()['workspaces']}
    user_names={row['id']:row['label'] for row in me.json()['workspaces']}
    assert admin_names==user_names
    return admin_names


def rename(browser,token,workspace_id,label):
    state=browser.get('/api/v1/admin/state',headers=headers(token)).json()
    item=next(row for row in state['workspaces'] if row['id']==workspace_id)
    return browser.put('/api/v1/admin/workspaces/'+workspace_id,headers=headers(token),json={
        'label':label,'sources':item['sources'],'connections':item['connections'],
        'expected_revision':state['revision'],'idempotency_key':uuid4().hex})


@pytest.mark.parametrize('label',[None,'Entreprise — Analyse','N'*256])
def test_initial_workspace_name_is_consistent_in_admin_me_and_sqlite(env,label):
    config,auth,issue,user=configured(env,label)
    app=create_product_app(config,authenticator=auth,provider_manager=Providers())
    with client(app) as browser:
        assert labels(browser,issue())=={'main':label or 'main'}
        assert app.state.admin.workspaces_for(user)[0].label==(label or 'main')
        with app.state.product_store.read_db() as db:
            assert db.execute("SELECT label FROM authz_workspaces WHERE id='main'").fetchone()[0]==(label or 'main')
        # Every configured valid name must remain editable through the same API.
        assert rename(browser,issue(),'main','L'*256).status_code==200
        assert labels(browser,issue())=={'main':'L'*256}
        assert rename(browser,issue(),'main','X'*257).status_code==422


def test_legacy_untouched_default_uses_config_without_mutating_stored_revision(env):
    config,auth,issue,user=configured(env,'Configured business name')
    app=create_product_app(config,authenticator=auth,provider_manager=Providers())
    with client(app) as browser:
        with app.state.product_store.db() as db:
            db.execute("UPDATE authz_workspaces SET label=id,revision=1 WHERE id='main'")
            before=dict(db.execute("SELECT * FROM authz_workspaces WHERE id='main'").fetchone())
            revision=db.execute('SELECT revision FROM authz_meta').fetchone()[0]
        assert labels(browser,issue())=={'main':'Configured business name'}
        assert app.state.admin.workspace('main').label=='Configured business name'
        with app.state.product_store.read_db() as db:
            assert dict(db.execute("SELECT * FROM authz_workspaces WHERE id='main'").fetchone())==before
            assert db.execute('SELECT revision FROM authz_meta').fetchone()[0]==revision
    changed=replace(config,workspaces=(replace(config.workspaces[0],label='New operator default'),))
    with client(create_product_app(changed,authenticator=auth,provider_manager=Providers())) as browser:
        assert labels(browser,issue())=={'main':'New operator default'}


@pytest.mark.parametrize('renamed',['Chosen business name','main'])
def test_admin_rename_including_literal_id_survives_restart_and_config_changes(env,renamed):
    config,auth,issue,user=configured(env,'Configured name')
    app=create_product_app(config,authenticator=auth,provider_manager=Providers())
    with client(app) as browser:
        before=asdict(app.state.admin.workspace('main'))
        assert rename(browser,issue(),'main',renamed).status_code==200
        assert labels(browser,issue())=={'main':renamed}
        after=asdict(app.state.admin.workspace('main'))
        assert {k:v for k,v in after.items() if k!='label'}=={k:v for k,v in before.items() if k!='label'}
        with app.state.product_store.read_db() as db:
            assert db.execute("SELECT revision FROM authz_workspaces WHERE id='main'").fetchone()[0]>1
    changed=replace(config,workspaces=(replace(config.workspaces[0],label='Other configured label'),))
    restarted=create_product_app(changed,authenticator=auth,provider_manager=Providers())
    with client(restarted) as browser:
        assert labels(browser,issue())=={'main':renamed}
        assert restarted.state.admin.workspace('main').id=='main'


@pytest.mark.parametrize('template_label',[None,'Template business name'])
def test_dynamic_workspace_has_own_name_and_keeps_legacy_admission_anchor(iam,template_label):
    service,store,config,alice,_,_=iam
    configured_template=replace(config.workspaces[0],label=template_label)
    object.__setattr__(config,'workspaces',(configured_template,*config.workspaces[1:]))
    service._templates['main']=configured_template
    command(service,alice,'workspace','child',label='Child business name',template_workspace_id='main',
            sources=['business'],connections=[],owner_user_id=alice.user_id)
    original=service.workspace('child')
    assert original.label=='Child business name'
    assert service.admission_label('child')==template_label
    command(service,alice,'workspace','main',label='Renamed parent',sources=['business','restricted'],connections=[])
    assert service.workspace('child').label=='Child business name'
    command(service,alice,'workspace','child',label='child',sources=['business'],connections=[])
    assert service.workspace('child').label=='child'
    assert {k:v for k,v in asdict(service.workspace('child')).items() if k!='label'}=={
        k:v for k,v in asdict(original).items() if k!='label'}
    assert service.admission_label('child')==template_label
    # A child equal to its own ID must never inherit its parent's configured name.
    with store.db() as db:db.execute("UPDATE authz_workspaces SET revision=1 WHERE id='child'")
    assert service.workspace('child').label=='child'
    assert next(row for row in service.state(alice)['workspaces'] if row['id']=='child')['label']=='child'


@pytest.mark.parametrize('initial_label',[None,'Initial operator name'])
def test_existing_binding_survives_admin_rename_but_policy_change_requires_readmission(env,initial_label):
    config,auth,issue,user=configured(env,initial_label)
    provider=Providers()
    app=create_product_app(config,authenticator=auth,provider_manager=provider)
    with client(app) as browser:
        created=browser.post('/api/v1/sessions',headers=headers(issue()),json={
            'workspace_id':'main','provider':'codex','account_id':'personal','title':'Retained work'})
        assert created.status_code==201,created.text
        session=created.json();store=app.state.product_store
        binding=store.binding(session['binding_id'])
        manifest=json.loads((Path(__file__).parents[2]/'src/harness/product_manifest.json').read_text())
        legacy_workspace=store.effective_workspace(config.workspaces[0],user)
        legacy_payload={'manifest':manifest,'workspace':asdict(legacy_workspace),'provider':'codex',
                        'account_id':'personal','profile':None,'native_account':None}
        legacy=fingerprint(json.loads(json.dumps(legacy_payload,default=str)))
        assert binding['admission_fingerprint']==legacy
        assert rename(browser,issue(),'main','New displayed name').status_code==200
        assert labels(browser,issue())=={'main':'New displayed name'}
        result=browser.post('/api/v1/sessions/'+session['id']+'/messages',headers=headers(issue()),
            json={'text':'Continue the retained conversation.','idempotency_key':'after-rename'})
        assert result.status_code==202,result.text
        wait_for(browser,issue(),session['id'],lambda rows:any(row['type']=='task.completed' for row in rows))
        assert store.binding(session['binding_id'])==binding
        assert binding['workspace_id']=='main' and binding['user_id']==user.user_id and binding['account_id']=='personal'
        current=store.authorize_workspace('main',user.user_id)
        store.reconcile_workspace_configuration('main',config.tenant_id,user.user_id,sources=(),
            connections=(),policy_version='2',expected_revision=current['workspace_revision'])
    changed=replace(config,workspaces=(replace(config.workspaces[0],policy_version='2'),))
    with client(create_product_app(changed,authenticator=auth,provider_manager=Providers())) as browser:
        denied=browser.post('/api/v1/sessions/'+session['id']+'/messages',headers=headers(issue()),
            json={'text':'Policy changed.','idempotency_key':'after-policy-change'})
        assert denied.status_code==409 and denied.json()['detail']['code']=='session_readmission_required'


def test_dynamic_child_name_is_consistent_in_admin_and_me_and_survives_parent_rename(env,tmp_path):
    config,auth,issue,user=configured(env,'Operator template name')
    harness=tmp_path/'template.toml'
    harness.write_text('[harness]\nstate="template-state"\ncompatibility=true\ngrants=["read","legacy"]\n')
    config=replace(config,workspaces=(replace(config.workspaces[0],config_path=harness,capabilities=('read','legacy')),))
    app=create_product_app(config,authenticator=auth,provider_manager=Providers())
    with client(app) as browser:
        state=browser.get('/api/v1/admin/state',headers=headers(issue())).json()
        created=browser.put('/api/v1/admin/workspaces/child',headers=headers(issue()),json={
            'label':'Child name','template_workspace_id':'main','sources':[],'connections':[],
            'owner_user_id':user.user_id,'expected_revision':state['revision'],'idempotency_key':'create-child'})
        assert created.status_code==200,created.text
        assert labels(browser,issue())=={'main':'Operator template name','child':'Child name'}
        assert rename(browser,issue(),'main','Renamed parent').status_code==200
        assert labels(browser,issue())=={'main':'Renamed parent','child':'Child name'}
        assert rename(browser,issue(),'child','child').status_code==200
        assert labels(browser,issue())=={'main':'Renamed parent','child':'child'}
    restarted=create_product_app(config,authenticator=auth,provider_manager=Providers())
    with client(restarted) as browser:
        assert labels(browser,issue())=={'main':'Renamed parent','child':'child'}
