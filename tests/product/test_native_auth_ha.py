"""Real PG replicas with an SDK stub; no native login or paid inference."""
from dataclasses import replace
import json
import os
import threading
import time
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest

from harness.persistence import PersistenceSettings
from harness.persistence.migrations import migrate_product
from harness.product.app import create_product_app
from harness.product.auth import user_identifier
from harness.product.providers import ProviderAccount, ProviderManager, ProviderProfile
from backend_test import env as env, signing as signing, headers


pytestmark=pytest.mark.skipif(not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'),
                            reason='Explicit isolated PostgreSQL test connection is required')


def poll(client, provider, login_id, predicate):
    deadline=time.monotonic()+10
    result=None
    while time.monotonic()<deadline:
        result=client.get(f'/api/v1/providers/{provider}/login/{login_id}')
        assert result.status_code==200,result.text
        if predicate(result.json()):
            return result.json()
        time.sleep(.05)
    raise AssertionError(result.text)


def test_native_login_status_cancel_and_logout_route_across_api_replicas(env,tmp_path,monkeypatch):
    config,auth,token=env
    complete=threading.Event()
    monkeypatch.setenv('HARNESS_NATIVE_TEST_AUTH_KEY',Fernet.generate_key().decode())
    settings=PersistenceSettings(mode='postgres',dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
        migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN' if os.environ.get('HARNESS_PERSISTENCE_TEST_MIGRATION_DSN') else None,
        application_role=os.environ.get('HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'),namespace='native-auth-ha-'+uuid4().hex)
    config=replace(config,persistence=settings,auth_state_key_env='HARNESS_NATIVE_TEST_AUTH_KEY',
                   native_host_id='native-host',execution_role='api',worker_lease_seconds=5)
    profile=ProviderProfile('codex',tmp_path/'unused-sdk','a'*64,'fixture','fixture-native-model',
                            state='qualification_only',qualification_sha256='b'*64)
    class SDK(ProviderManager):
        def __init__(self):
            super().__init__(profiles={'codex':profile})
            self.starts=[]
            self.states={}
            self.model_calls=[]
            self.logout_calls=[]
        def _verify_profile(self, value):
            return {'fixture':True}
        async def start_login(self,binding):
            self.starts.append(dict(binding))
            login_id='private-sdk-'+str(len(self.starts))
            self.states[login_id]='pending'
            if not self.accounts:
                self.accounts.append(ProviderAccount(binding['user_id'],binding['workspace_id'],'codex',
                    binding['account_id'],'Fixture account',None,native_host_id='native-host'))
                self._save_accounts()
            return {'login_id':login_id,'status':'pending','auth_url':'https://auth.openai.com/device',
                    'user_code':'FIXTURE-CODE','access_token':'never-persist-this-sdk-credential'}
        async def login_status(self,binding,login_id):
            if complete.is_set() and self.states[login_id]=='pending':
                account=self.authorize_binding(binding)
                self.accounts=[replace(value,native_identity_sha256='c'*64,connection_status='connected',
                                       verified_at=int(time.time())) if value==account else value for value in self.accounts]
                self._save_accounts()
                self.states[login_id]='connected'
            return {'login_id':login_id,'status':self.states[login_id]}
        async def cancel_login(self,binding,login_id):
            if self.states[login_id]=='pending':
                self.states[login_id]='cancelled'
            return True
        async def logout(self,binding):
            self.logout_calls.append(dict(binding))
            account=self.authorize_binding(binding)
            self.accounts=[replace(value,connection_status='disconnected') if value==account else value for value in self.accounts]
            self._save_accounts()
            return {'status':'disconnected'}
        async def send(self,binding,text,emit):
            assert complete.is_set(),'An inference must not race an active authentication lease'
            self.model_calls.append(binding)
            await emit('assistant.message',{'message_id':'fixture-native-final','channel':'final','text':'SDK fixture terminé.'})
            return {'ok':True}
    migrate_product(config)
    api_a,api_b,worker_sdk=SDK(),SDK(),SDK()
    app_a=create_product_app(config,authenticator=auth,provider_manager=api_a)
    app_b=create_product_app(config,authenticator=auth,provider_manager=api_b)
    worker=create_product_app(replace(config,execution_role='worker'),authenticator=auth,provider_manager=worker_sdk)
    user=headers(token())
    with TestClient(app_a,base_url='https://testserver',headers=user) as first, \
            TestClient(app_b,base_url='https://testserver',headers=user) as second, \
            TestClient(worker,base_url='https://testserver'):
        started=first.post('/api/v1/providers/codex/login',json={'workspace_id':'main'})
        assert started.status_code==202,started.text
        login_id=started.json()['login_id']
        duplicated=second.post('/api/v1/providers/codex/login',json={'workspace_id':'main'})
        assert duplicated.status_code==202 and duplicated.json()['login_id']==login_id,duplicated.text
        challenge=poll(second,'codex',login_id,lambda value:value.get('user_code')=='FIXTURE-CODE')
        assert challenge['auth_url']=='https://auth.openai.com/device'
        assert 'never-persist-this-sdk-credential' not in json.dumps(challenge)
        assert len(worker_sdk.starts)==1 and not api_a.starts and not api_b.starts
        account_id=worker_sdk.starts[0]['account_id']
        # Bind a conversation only after the first verified native identity.
        # Reauthentication of that same identity exercises lease exclusion
        # without silently admitting a changed account fingerprint.
        complete.set()
        poll(first,'codex',login_id,lambda value:value['status']=='connected')
        created=first.post('/api/v1/sessions',json={'workspace_id':'main','provider':'codex','account_id':account_id})
        assert created.status_code==201,created.text
        session_id=created.json()['id']
        complete.clear()
        reauthentication=second.post('/api/v1/providers/codex/login',json={'workspace_id':'main'})
        assert reauthentication.status_code==202,reauthentication.text
        reauthentication_id=reauthentication.json()['login_id']
        poll(first,'codex',reauthentication_id,lambda value:value.get('user_code')=='FIXTURE-CODE')
        queued=first.post(f'/api/v1/sessions/{session_id}/messages',json={'text':'Read fixture','idempotency_key':'lease-exclusion'})
        assert queued.status_code==202,queued.text
        time.sleep(.3)
        assert not worker_sdk.model_calls
        complete.set()
        poll(first,'codex',reauthentication_id,lambda value:value['status']=='connected')
        deadline=time.monotonic()+10
        owner=user_identifier(config.issuer,'alice')
        while time.monotonic()<deadline:
            task=app_a.state.product_store.task(queued.json()['task_id'],owner)
            if task['status'] in ('completed','failed','interrupted'):
                break
            time.sleep(.05)
        assert task['status']=='completed',{'status':task['status'],'error_code':task['error_code']}
        assert len(worker_sdk.model_calls)==1
        # A later login can be cancelled from the other API; its native child
        # must be stopped before the shared account lease is released.
        complete.clear()
        pending=second.post('/api/v1/providers/codex/login',json={'workspace_id':'main'})
        assert pending.status_code==202,pending.text
        pending_id=pending.json()['login_id']
        poll(first,'codex',pending_id,lambda value:value.get('user_code')=='FIXTURE-CODE')
        cancelled=first.post(f'/api/v1/providers/codex/login/{pending_id}/cancel')
        assert cancelled.status_code==200,cancelled.text
        poll(second,'codex',pending_id,lambda value:value['status']=='cancelled')
        logged_out=second.post('/api/v1/providers/codex/logout',json={'workspace_id':'main','account_id':account_id})
        assert logged_out.status_code==202,logged_out.text
        poll(first,'codex',logged_out.json()['login_id'],lambda value:value['status']=='disconnected')
        assert len(worker_sdk.logout_calls)==1 and not api_a.logout_calls and not api_b.logout_calls
        assert app_a.state.product_store.load_provider_accounts()[0]['connection_status']=='disconnected'
        record=app_a.state.product_store.provider_login(login_id,owner,'codex')
        assert 'never-persist-this-sdk-credential' not in json.dumps(record)
