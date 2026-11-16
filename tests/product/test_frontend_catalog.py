"""Selections are data; exact native admission never infers entitlement."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from harness.product.frontend_catalog import (catalog_revision,model_catalog,validate_catalog_config,
    validate_session_selection,profile_for_binding)
from harness.product.providers import ProviderProfile
from harness.product.store import ProductError
from backend_test import env as env, signing as signing, Providers, headers
from fastapi.testclient import TestClient
from harness.product.app import create_product_app


@pytest.fixture
def manager(tmp_path):
    profile=ProviderProfile('codex',tmp_path/'native','a'*64,'fixture','model-a',qualification_sha256='b'*64)
    options=[{'id':'reasoning_effort','label':'Effort','type':'select','role':'reasoning',
              'options':[{'value':'low','label':'Léger'},{'value':'high','label':'Approfondi'}],'default':'high'}]
    document={'instances':[{'id':'enterprise','driver_kind':'codex','label':'Équipe','connection_mode':'native_subscription','billing_mode':'subscription',
        'models':[{'id':'model-b','label':'Modèle B','is_default':True,'options':options,'qualified_selections':[
            {'model_options':{'reasoning_effort':'high'},'qualification':str(tmp_path/'proof'),'qualification_sha256':'c'*64}]}]}]}
    def verify(p):
        assert p.model=='model-b' and p.model_options=={'reasoning_effort':'high'}
        assert p.qualification_sha256=='c'*64
        return {}
    return SimpleNamespace(profiles={'codex':profile},frontend_catalog=validate_catalog_config(document),_verify_profile=verify)


def selection(manager,**kwargs):
    return validate_session_selection(manager,SimpleNamespace(id='main'),SimpleNamespace(user_id='alice'),
             provider_instance_id='enterprise',account_id='personal',**kwargs)


def test_catalog_and_effective_selection_are_serializable_and_scoped(manager):
    catalog=model_catalog(manager,'alice','main')
    model=catalog['instances'][0]['models'][0]
    assert model['qualified'] is True and model['access_status']=='not_verified'
    assert catalog['defaults']['model_options']=={'reasoning_effort':'high'}
    s=selection(manager,catalog_revision=catalog['catalog_revision'])
    assert s['requested']['model_options']=={'reasoning_effort':'high'}
    assert s['effective']['status']=='submitted_not_confirmed'
    assert s['qualification_sha256']=='c'*64
    assert 'qualification' not in str(catalog)
    p=profile_for_binding(manager,{'provider':'codex','selection':s})
    assert p.model=='model-b' and p.model_options['reasoning_effort']=='high'


@pytest.mark.parametrize('kwargs,code',[
    ({'catalog_revision':'old'},'catalog_revision_conflict'),
    ({'model_options':{'reasoning_effort':'low'}},'selection_not_qualified'),
    ({'model_options':{'arbitrary_command':'ls'}},'unknown_model_option'),
    ({'model_options':{'reasoning_effort':True}},'invalid_model_options'),
    ({'model_id':'unknown'},'model_unavailable'),
    ({'provider':'claude'},'provider_selection_conflict')])
def test_rejects_unqualified_or_stale_choices(manager,kwargs,code):
    with pytest.raises(ProductError,match=code):
        selection(manager,**kwargs)


def test_revision_and_receipt_revalidated_on_every_binding(manager):
    s=selection(manager)
    manager.profiles['codex']=replace(manager.profiles['codex'],version='changed')
    with pytest.raises(ProductError,match='catalog_revision_conflict'):
        profile_for_binding(manager,{'provider':'codex','selection':s})


def test_unintegrated_vertex_is_surface_only(manager):
    instance=manager.frontend_catalog['instances'][0]
    instance.update(id='vertex',driver_kind='vertex',connection_mode='enterprise_api',billing_mode='metered')
    c=model_catalog(manager,'alice','main')
    assert c['instances'][0]['models'][0]['qualified'] is False
    with pytest.raises(ProductError,match='driver_not_integrated'):
        validate_session_selection(manager,None,None,provider_instance_id='vertex',account_id='account')


def test_admin_catalogue_scopes_do_not_leak_other_workspace_or_accounts(manager):
    instance=manager.frontend_catalog['instances'][0]
    instance.update(workspace_ids=['main'],account_ids=['permitted'])
    manager.accounts=[SimpleNamespace(user_id='alice',workspace_id='main',provider='codex',account_id='permitted')]
    assert model_catalog(manager,'alice','other')['instances']==[]
    assert model_catalog(manager,'bob','main')['instances']==[]
    assert model_catalog(manager,'alice','main')['instances'][0]['id']=='enterprise'
    with pytest.raises(ProductError,match='provider_instance_unavailable'):
        selection(manager)


@pytest.mark.parametrize('bad',[{'instances':[],'secret':'x'},{'instances':[{}]},
    {'instances':[],'defaults':{'provider_instance_id':'absent','model_id':'x','model_options':{}}}])
def test_closed_catalog_configuration(bad):
    with pytest.raises(ProductError):
        validate_catalog_config(bad)


def test_legacy_driver_request_resolves_unique_opaque_instance(manager):
    result=validate_session_selection(manager,SimpleNamespace(id='main'),SimpleNamespace(user_id='alice'),
                                      provider='codex',account_id='personal')
    assert result['provider_instance_id']=='enterprise' and result['model_id']=='model-b'


def test_legacy_selection_uses_admin_default_and_rejects_ambiguity(manager):
    from copy import deepcopy
    second=deepcopy(manager.frontend_catalog['instances'][0]);second['id']='second'
    manager.frontend_catalog['instances'].append(second)
    def pick():
        return validate_session_selection(manager,SimpleNamespace(id='main'),SimpleNamespace(user_id='alice'),
                                          provider='codex',account_id='personal')
    with pytest.raises(ProductError,match='provider_instance_ambiguous'):
        pick()
    manager.frontend_catalog['defaults']={'provider_instance_id':'second','model_id':'model-b','model_options':{'reasoning_effort':'high'}}
    assert pick()['provider_instance_id']=='second'
    second['workspace_ids']=['other']
    assert pick()['provider_instance_id']=='enterprise'


def test_multiple_model_defaults_are_rejected(manager):
    from copy import deepcopy
    model=deepcopy(manager.frontend_catalog['instances'][0]['models'][0]);model['id']='duplicate-default'
    manager.frontend_catalog['instances'][0]['models'].append(model)
    with pytest.raises(ProductError,match='ambiguous_model_default'):
        validate_catalog_config(manager.frontend_catalog)


def test_readmit_preserves_selected_options_instead_of_current_defaults(env,manager):
    config,auth,token=env
    providers=Providers()
    providers.profiles=manager.profiles;providers.frontend_catalog=manager.frontend_catalog
    providers._verify_profile=manager._verify_profile
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=providers),base_url='https://testserver') as client:
        user=headers(token())
        created=client.post('/api/v1/sessions',headers=user,json={'workspace_id':'main','provider':'codex','account_id':'personal'})
        assert created.status_code==201,created.text
        sid=created.json()['id']
        providers.frontend_catalog['instances'][0]['models'][0]['options'][0]['default']='low'
        revised=client.post(f'/api/v1/sessions/{sid}/readmit',headers=user,json={'account_id':'personal'})
        assert revised.status_code==200,revised.text
        assert revised.json()['selection']['model_options']=={'reasoning_effort':'high'}
        assert revised.json()['selection']['catalog_revision']==catalog_revision(providers)


def test_native_selection_is_compared_after_resolving_the_authorized_account_host(env,manager):
    config,auth,token=env
    class Hosted(Providers):
        host='worker-one'
        def authorize_binding(self,binding):
            super().authorize_binding(binding)
            return SimpleNamespace(native_host_id=self.host)
    providers=Hosted()
    providers.profiles=manager.profiles;providers.frontend_catalog=manager.frontend_catalog
    providers._verify_profile=manager._verify_profile
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=providers),base_url='https://testserver') as client:
        user=headers(token())
        created=client.post('/api/v1/sessions',headers=user,json={'workspace_id':'main','provider':'codex','account_id':'personal'})
        assert created.status_code==201,created.text
        assert created.json()['selection']['native_host_id']=='worker-one'
        url='/api/v1/sessions/'+created.json()['id']+'/readmit'
        revised=client.post(url,headers=user,json={'account_id':'personal','model_id':'model-b'})
        assert revised.status_code==200,revised.text
        assert revised.json()['selection']['native_host_id']=='worker-one'
        providers.host='worker-two'
        denied=client.post(url,headers=user,json={'account_id':'personal'})
        assert denied.status_code==409 and denied.json()['detail']['code']=='selection_requires_new_conversation'


@pytest.mark.parametrize('effort',['low','medium','high','xhigh','max'])
def test_effort_revision_after_work_preserves_thread_and_historical_selection(env,manager,effort):
    """A request sends choices only; server receipts never roundtrip as input."""
    config,auth,token=env
    model=manager.frontend_catalog['instances'][0]['models'][0]
    efforts=['low','medium','high','xhigh','max']
    model['options'][0]['options']=[{'value':value,'label':value} for value in efforts]
    receipt=model['qualified_selections'][0]
    model['qualified_selections']=[{**receipt,'model_options':{'reasoning_effort':value}} for value in efforts]
    verified=[]

    def verify(profile):
        assert profile.model=='model-b'
        assert profile.model_options['reasoning_effort'] in efforts
        verified.append(dict(profile.model_options))
        return {}

    providers=Providers()
    providers.profiles=manager.profiles
    providers.frontend_catalog=manager.frontend_catalog
    providers._verify_profile=verify
    app=create_product_app(config,authenticator=auth,provider_manager=providers)
    with TestClient(app,base_url='https://testserver') as client:
        user=headers(token())
        created=client.post('/api/v1/sessions',headers=user,json={
            'workspace_id':'main','provider':'codex','account_id':'personal'})
        assert created.status_code==201,created.text
        original=created.json()
        store=app.state.product_store
        original_binding=store.binding(original['binding_id'])
        task,_=store.create_task(original,'Question déjà traitée','first',per_user=4,total=4)
        store.update_native_session(original['binding_id'],task['id'],'same-native-thread',0)
        store.task_state(task['id'],'completed')
        requested={key:original['selection'][key] for key in (
            'provider_instance_id','model_id','model_options','catalog_revision')}
        requested['model_options']={'reasoning_effort':effort}
        revised=client.post(f"/api/v1/sessions/{original['id']}/readmit",headers=user,
                            json={**requested,'account_id':'personal'})
        assert revised.status_code==200,revised.text
        current=revised.json()
        assert current['id']==original['id']
        assert current['binding_id']!=original['binding_id']
        assert current['selection']['model_options']=={'reasoning_effort':effort}
        assert current['context_continuity']['status']=='preserved'
        assert store.native_session(current['binding_id'])['native_session_id']=='same-native-thread'
        assert store.binding(original['binding_id'])==original_binding
        assert store.binding(task['binding_id'])['selection']['model_options']=={'reasoning_effort':'high'}
        following,_=store.create_task(current,'Suite du même échange','next',per_user=4,total=4)
        assert following['binding_id']==current['binding_id']
        assert store.binding(following['binding_id'])['selection']['model_options']=={'reasoning_effort':effort}
        assert verified[-1]=={'reasoning_effort':effort}
        assert providers.calls==0


def test_revision_rejects_server_selection_receipts_without_mutating_session(env,manager):
    config,auth,token=env
    providers=Providers()
    providers.profiles=manager.profiles
    providers.frontend_catalog=manager.frontend_catalog
    providers._verify_profile=manager._verify_profile
    app=create_product_app(config,authenticator=auth,provider_manager=providers)
    with TestClient(app,base_url='https://testserver') as client:
        user=headers(token())
        created=client.post('/api/v1/sessions',headers=user,json={
            'workspace_id':'main','provider':'codex','account_id':'personal'})
        assert created.status_code==201,created.text
        original=created.json()
        response=client.post(f"/api/v1/sessions/{original['id']}/readmit",headers=user,
                             json={**original['selection'],'account_id':'personal'})
        assert response.status_code==422
        rejected={item['loc'][-1] for item in response.json()['detail'] if item['type']=='extra_forbidden'}
        assert rejected=={'driver_kind','qualification_sha256','requested','effective','native_host_id','instance_revision'}
        with app.state.product_store.db() as db:
            current=db.execute('SELECT binding_id FROM sessions WHERE id=?',(original['id'],)).fetchone()
            assert current['binding_id']==original['binding_id']
            assert db.execute('SELECT count(*) FROM bindings WHERE session_id=?',(original['id'],)).fetchone()[0]==1
        assert providers.calls==0
