"""The read-only maintenance surface uses current identity, workspace and source ACLs."""
from dataclasses import replace
import json

from fastapi.testclient import TestClient

from backend_test import Providers,env,headers,signing  # noqa: F401
from harness.product.app import create_product_app
from harness.product.config import CatalogRefreshPolicy
from tools.permission_inventory import authority,inventory


def test_http_status_requires_current_workspace_access_and_filters_physical_source_clocks(env):
    config,auth,token=env
    config=replace(config,workspaces=(replace(config.workspaces[0],sources=('public',)),))
    providers=Providers()
    app=create_product_app(config,authenticator=auth,provider_manager=providers)
    with TestClient(app,base_url='https://testserver') as client:
        maintenance=app.state.catalog_maintenance
        repository=maintenance.repository
        for workspace,connector,scopes in (('main','metadata',['public']),('main','secret-producer',['secret']),
                ('other-space','other-tenant-source',['public'])):
            job=repository.claim(CatalogRefreshPolicy(workspace,connector),'fixture-service')
            repository.finish(job,{'ok':True,'data':{'catalog':{'source_clocks':[
                {'source':connector,'scope_sources':scopes,'content_version':'fixture',
                 'delivery_contract':'snapshot_only','max_age_seconds':900}]}}})
        path='/api/v1/workspaces/main/catalog-maintenance'
        assert client.get(path).status_code==401
        assert client.get(path,headers=headers(token('outside',groups=[]))).status_code==403
        assert client.get('/api/v1/workspaces/not-admitted/catalog-maintenance',headers=headers(token())).status_code==403
        response=client.get(path,headers=headers(token()))
        assert response.status_code==200,response.text
        result=response.json()
        assert result['enabled'] is False and result['executes_here'] is False
        assert [job['connector'] for job in result['jobs']]==['metadata']
        assert 'secret-producer' not in json.dumps(result) and 'other-tenant-source' not in json.dumps(result)
        assert result['jobs'][0]['source_clock']['freshness']=='unknown'
        with app.state.product_store.read_db() as db:
            assert db.execute('SELECT count(*) FROM sessions').fetchone()[0]==0
            assert db.execute('SELECT count(*) FROM tasks').fetchone()[0]==0
        assert providers.calls==0


def test_permission_inventory_classifies_the_actual_read_only_route():
    expected=('human','workspace.current_access AND conversation.read AND current_source_scope')
    assert authority('/api/v1/workspaces/{workspace_id}/catalog-maintenance','GET')==expected
    surface=[item for item in inventory()['http_surfaces'] if item['path'].endswith('/catalog-maintenance')]
    assert len(surface)==1 and surface[0]['method']=='GET'
    assert surface[0]['boundary']==expected[0] and surface[0]['authority']==expected[1]
