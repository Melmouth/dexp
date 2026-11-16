"""Direct HTTP calls enforce the same ownership/CAS boundary as the console."""
import json
from pathlib import Path

from fastapi.testclient import TestClient

from backend_test import Providers,env,signing,headers,session
from harness.product.app import create_product_app
from harness.product.providers import ProviderManager,ProviderAccount,ProviderProfile


def test_title_direct_post_is_owned_scoped_and_idempotent(env):
    config,auth,token=env
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=Providers()),base_url='https://testserver') as c:
        t=token();sid=session(c,t).json()['id'];url=f'/api/v1/sessions/{sid}/title'
        body={'title':'Contrats en cours','expected_revision':0,'idempotency_key':'rename'}
        assert c.post(url,json=body).status_code==401
        assert c.post(url,headers=headers(token('bob')),json=body).status_code==404
        assert c.post(url,headers=headers(token(groups=['other'])),json=body).status_code==403
        first=c.post(url,headers=headers(t),json=body)
        assert first.status_code==200 and first.json()['title_source']=='manual'
        assert first.json()['title_revision']==1
        assert c.post(url,headers=headers(t),json=body).json()==first.json()
        conflict=c.post(url,headers=headers(t),json={**body,'idempotency_key':'other'})
        assert conflict.status_code==409 and conflict.json()['detail']['code']=='title_revision_conflict'


def test_catalog_and_usage_require_workspace_and_private_scope(env):
    config,auth,token=env
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=Providers()),base_url='https://testserver') as c:
        t=token();sid=session(c,t).json()['id']
        assert c.get('/api/v1/model-catalog?workspace_id=main').status_code==401
        assert c.get('/api/v1/model-catalog?workspace_id=main',headers=headers(token(groups=['other']))).status_code==403
        result=c.get('/api/v1/model-catalog?workspace_id=main',headers=headers(t)).json()
        assert result['instances']==[] and result['defaults'] is None
        assert c.get(f'/api/v1/usage?workspace_id=main&session_id={sid}',headers=headers(token('bob'))).status_code==404
        usage=c.get('/api/v1/usage?workspace_id=main',headers=headers(t)).json()
        assert usage['usage']['status']=='unavailable'


def test_doctor_and_public_catalog_do_not_expose_account_or_private_proof(tmp_path,capsys):
    from harness.product_cli import main
    secret_label='PRIVATE_ACCOUNT_LABEL'
    providers=tmp_path/'providers.json'
    document={'schema_version':1,'profiles':{'codex':{
        'provider':'codex','executable':str(tmp_path/'PRIVATE_BINARY_PATH'),'executable_sha256':'a'*64,
        'version':'fixture','model':'model-safe','state':'disabled','qualification':str(tmp_path/'PRIVATE_PROOF_PATH'),
        'qualification_sha256':'b'*64}},'accounts':[{
        'user_id':'PRIVATE_USER','workspace_id':'main','provider':'codex','account_id':'PRIVATE_ACCOUNT',
        'label':secret_label,'native_identity_sha256':'c'*64}]}
    providers.write_text(json.dumps(document));providers.chmod(0o600)
    config=tmp_path/'product.json'
    config.write_text(json.dumps({'state':'state','provider_config':str(providers),'issuer':'https://id.example.test',
        'audience':'harness','jwks_url':'https://id.example.test/keys','workspaces':[{'id':'main','groups':['users']}]}))
    assert main(['doctor','--config',str(config)])==0
    output=capsys.readouterr().out
    assert 'PRIVATE_' not in output and 'c'*64 not in output and 'b'*64 not in output
    result=json.loads(output)
    assert result['network_access_performed'] is False and result['source_services_started'] is False
    assert result['model_catalog']['instances'][0]['models'][0]['access_status']=='not_verified'
    assert result['providers']['codex']['accounts']==[]
