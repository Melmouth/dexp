import asyncio
from dataclasses import replace
import json
from pathlib import Path
import sys

import pytest

from harness.product import native_auth
from harness.product.native_policy import ProviderAdmissionError, file_sha256, worker_home
from harness.product.providers import ProviderAccount, ProviderManager, ProviderProfile, native_identity_sha256


def binding(**kw):
    return {'user_id':'alice','workspace_id':'client','provider':'codex','account_id':'personal','execution_path':'remote',**kw}


def profile():
    executable=Path(sys.executable).resolve()
    return ProviderProfile('codex',executable,file_sha256(executable),'unit-test','unit-model',
        state='pilot_authorized',commercial_authorization_reference='unit-test-only-no-real-account',
        native_auth_protocol='codex-app-server-device-code-v1',native_workspace_id='provider-workspace')


class FakeRPC:
    instances=[]
    response={'type':'chatgptDeviceCode','loginId':'native-id','userCode':'TEST-CODE','verificationUrl':'https://auth.openai.com/codex/device'}
    account={'type':'chatgpt','email':'alice@example.invalid','planType':'team','workspaceName':'Fixture'}
    def __init__(self,command,**kw):
        self.command=command;self.env=kw['env'];self.on_notification=kw.get('on_notification');self.calls=[];self.closed=False
        self.instances.append(self)
    async def start(self):pass
    async def call(self,method,params=None):
        assert not self.closed
        self.calls.append((method,params))
        if method=='account/login/start':return dict(self.response)
        if method=='account/read':return {'account':dict(self.account),'requiresOpenaiAuth':True}
        return {}
    async def notify(self,*args):pass
    async def close(self):self.closed=True


def test_device_login_preserves_native_flow_without_collecting_credentials(tmp_path,monkeypatch):
    monkeypatch.setattr(native_auth,'NativeRPC',FakeRPC)
    manager=ProviderManager(profiles={'codex':profile()},workers_root=tmp_path/'workers')
    async def scenario():
        pending=await manager.start_login(binding())
        assert pending['status']=='pending' and pending['user_code']=='TEST-CODE'
        assert pending['auth_url']=='https://auth.openai.com/codex/device'
        rpc=manager._logins[pending['login_id']].rpc
        assert ('account/login/start',{'type':'chatgptDeviceCode'}) in rpc.calls
        assert all(key not in rpc.env for key in ('OPENAI_API_KEY','ANTHROPIC_API_KEY','DATABASE_URL'))
        await rpc.on_notification('account/login/completed',{'loginId':'native-id','success':True})
        result=await manager.login_status(binding(),pending['login_id'])
        assert result['status']=='connected' and 'auth_url' not in result and 'user_code' not in result
        assert rpc.closed
        assert (await manager.login_status(binding(),pending['login_id']))['status']=='connected'
        account=manager.authorize_binding(binding())
        assert account.native_identity_sha256==native_identity_sha256(FakeRPC.account)
        assert account.native_workspace_id=='provider-workspace'
        assert manager.status('alice','client')['providers']['codex']['accounts'][0]['status']=='connected'
    asyncio.run(scenario())
    path=tmp_path/'workers'/'provider-accounts.json'
    assert path.stat().st_mode & 0o077==0
    text=path.read_text()
    assert 'access_token' not in text and 'refresh_token' not in text and FakeRPC.account['email'] not in text
    again=ProviderManager(profiles={'codex':profile()},workers_root=tmp_path/'workers')
    assert again.authorize_binding(binding()).native_identity_sha256==native_identity_sha256(FakeRPC.account)


def test_login_scope_cannot_be_stolen_and_cancel_does_not_connect(tmp_path,monkeypatch):
    monkeypatch.setattr(native_auth,'NativeRPC',FakeRPC)
    manager=ProviderManager(profiles={'codex':profile()},workers_root=tmp_path/'workers')
    async def scenario():
        pending=await manager.start_login(binding())
        with pytest.raises(ProviderAdmissionError):await manager.login_status(binding(user_id='bob'),pending['login_id'])
        assert await manager.cancel_login(binding(),pending['login_id'])
        assert (await manager.login_status(binding(),pending['login_id']))['status']=='cancelled'
        assert manager.authorize_binding(binding()).native_identity_sha256 is None
    asyncio.run(scenario())


@pytest.mark.parametrize('url',['https://auth.openai.com.evil.invalid/device','https://user:password@auth.openai.com/device','http://auth.openai.com/device','https://auth.openai.com:444/device','https://auth.openai.com/device#token'])
def test_spoofed_native_verification_url_is_never_exposed(tmp_path,url):
    class BadRPC(FakeRPC):response={**FakeRPC.response,'verificationUrl':url}
    async def scenario():
        home=worker_home(tmp_path/'workers',binding())
        with pytest.raises(ProviderAdmissionError):await native_auth.begin_codex_login(profile(),home,binding(),rpc_factory=BadRPC)
        assert BadRPC.instances[-1].closed
    asyncio.run(scenario())


def test_disabled_provider_cannot_start_native_login(tmp_path):
    manager=ProviderManager(profiles={'codex':replace(profile(),state='disabled')},workers_root=tmp_path/'workers')
    async def scenario():
        with pytest.raises(ProviderAdmissionError) as error:await manager.start_login(binding())
        assert error.value.code=='provider_login_not_authorized'
    asyncio.run(scenario())
    assert not manager.accounts


def test_different_native_account_does_not_rebind_existing_sessions(tmp_path,monkeypatch):
    monkeypatch.setattr(native_auth,'NativeRPC',FakeRPC)
    previous='a'*64
    account=ProviderAccount('alice','client','codex','personal','Mon compte',previous,native_workspace_id='provider-workspace')
    manager=ProviderManager(profiles={'codex':profile()},accounts=[account],workers_root=tmp_path/'workers')
    async def scenario():
        pending=await manager.start_login(binding())
        state=manager._logins[pending['login_id']]
        await state.rpc.on_notification('account/login/completed',{'loginId':'native-id','success':True})
        result=await manager.login_status(binding(),pending['login_id'])
        assert result['status']=='failed' and result['error_code']=='account_changed_requires_readmission'
        assert manager.authorize_binding(binding()).native_identity_sha256==previous
    asyncio.run(scenario())


def test_no_callback_relay_or_token_exchange_endpoint_is_added(tmp_path,monkeypatch):
    monkeypatch.setattr(native_auth,'NativeRPC',FakeRPC)
    manager=ProviderManager(profiles={'codex':profile()},workers_root=tmp_path/'workers')
    async def scenario():
        pending=await manager.start_login(binding())
        with pytest.raises(ProviderAdmissionError) as error:
            await manager.complete_login_callback(binding(),pending['login_id'],'http://127.0.0.1/private?code=fake')
        assert error.value.code=='callback_relay_not_supported'
        await manager.cancel_login(binding(),pending['login_id'])
    asyncio.run(scenario())


def test_simultaneous_login_starts_share_one_native_flow_and_one_reserved_slot(tmp_path,monkeypatch):
    calls=[]
    original=native_auth.begin_codex_login
    async def slow_begin(*args,**kw):
        calls.append(True)
        await asyncio.sleep(0)
        return await original(*args,**kw)
    monkeypatch.setattr(native_auth,'NativeRPC',FakeRPC)
    monkeypatch.setattr(native_auth,'begin_codex_login',slow_begin)
    manager=ProviderManager(profiles={'codex':profile()},workers_root=tmp_path/'workers',maximum_workers=1)
    async def scenario():
        one,two=await asyncio.gather(manager.start_login(binding()),manager.start_login(binding()))
        assert one['login_id']==two['login_id'] and len(calls)==1
        with pytest.raises(ProviderAdmissionError) as error:await manager.start_login(binding(user_id='bob'))
        assert error.value.code=='login_capacity_reached'
        await manager.cancel_login(binding(),one['login_id'])
    asyncio.run(scenario())


def test_failed_native_login_releases_reservation_and_closes_rpc(tmp_path,monkeypatch):
    class BrokenRPC(FakeRPC):
        async def call(self,method,params=None):
            if method=='account/login/start':raise ProviderAdmissionError('native_disconnected')
            return await super().call(method,params)
    monkeypatch.setattr(native_auth,'NativeRPC',BrokenRPC)
    manager=ProviderManager(profiles={'codex':profile()},workers_root=tmp_path/'workers',maximum_workers=1)
    async def scenario():
        with pytest.raises(ProviderAdmissionError):await manager.start_login(binding())
        assert not manager._login_reservations and BrokenRPC.instances[-1].closed
        monkeypatch.setattr(native_auth,'NativeRPC',FakeRPC)
        pending=await manager.start_login(binding())
        assert pending['status']=='pending'
        state=manager._logins[pending['login_id']]
        state.expires_at=0
        assert (await manager.login_status(binding(),pending['login_id']))['status']=='expired'
        assert state.rpc.closed
    asyncio.run(scenario())
