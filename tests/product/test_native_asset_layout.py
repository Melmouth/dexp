"""An API node verifies public native assets without a native credential home."""
import asyncio
from dataclasses import asdict, replace
import hashlib
import json
from types import SimpleNamespace

import pytest

from harness.product.frontend_catalog import validate_session_selection
from harness.product.native_policy import ProviderAdmissionError
from harness.product.providers import ProviderAccount, ProviderManager, ProviderProfile


def test_api_native_selection_uses_nonsecret_assets_and_registry_only(tmp_path,monkeypatch):
    def digest(value):
        return hashlib.sha256(value).hexdigest()
    api_assets,worker_assets=tmp_path/'api-assets',tmp_path/'worker-assets'
    api_assets.mkdir()
    worker_assets.mkdir()
    binary=b'\x7fELFnonsecret fixture asset; never executed'
    checks={name:True for name in ('native_dispatch_denies','mcp_catalog','hooks_executed',
                                  'native_consent_roundtrip','native_account_mode','host_isolation')}
    receipt={'provider':'claude','version':'fixture','executable_sha256':digest(binary),'model':'fixture-model',
        'deployment':'dedicated_remote_backend_per_enterprise','profile_version':'business-v1','checks':checks}
    proof=json.dumps(receipt).encode()
    for directory in (api_assets,worker_assets):
        (directory/'sdk').write_bytes(binary)
        (directory/'qualification.json').write_bytes(proof)
        (directory/'sdk').chmod(0o500)
        (directory/'qualification.json').chmod(0o400)
    profile=ProviderProfile('claude',api_assets/'sdk',digest(binary),'fixture','fixture-model',
        state='pilot_authorized',qualification=api_assets/'qualification.json',qualification_sha256=digest(proof),
        commercial_authorization_reference='fixture-operator-authorization')
    # Independent immutable copies verify against the same non-secret hashes.
    assert profile.verify()['checks']['host_isolation']
    assert replace(profile,executable=worker_assets/'sdk',qualification=worker_assets/'qualification.json').verify()
    account=ProviderAccount('alice','main','claude','private-account','Compte distant','a'*64,
                            native_host_id='remote-worker',connection_status='connected')
    class Registry:
        def load_provider_accounts(self):
            return [asdict(account)]
        def load_provider_connections(self):
            return []
    def forbidden(*args,**kwargs):
        raise AssertionError('The API must not access native home or launch an SDK')
    monkeypatch.setattr(ProviderManager,'_account_state_path',forbidden)
    monkeypatch.setattr('harness.product.providers.worker_home',forbidden)
    monkeypatch.setattr('subprocess.Popen',forbidden)
    native_root=tmp_path/'api-without-native-home'
    manager=ProviderManager(profiles={'claude':profile},account_registry=Registry(),
                            workers_root=native_root,native_host_id='api-control-plane')
    assert manager.status('alice','main')['providers']['claude']['accounts'][0]['status']=='connected'
    catalog=manager.model_catalog('alice','main')
    assert catalog['instances'][0]['models'][0]['qualified']
    assert catalog['instances'][0]['models'][0]['access_status']=='not_verified'
    selected=validate_session_selection(manager,SimpleNamespace(id='main'),SimpleNamespace(user_id='alice'),
        provider='claude',account_id='private-account')
    binding={'user_id':'alice','workspace_id':'main','provider':'claude','account_id':'private-account',
             'execution_path':'remote','selection':selected,'task_id':'fixture'}
    assert manager.authorize_binding(binding)==account
    assert not native_root.exists()
    async def scenario():
        async def emit(*args):
            pass
        with pytest.raises(ProviderAdmissionError) as error:
            await manager.send(binding,'Not executable on the API node',emit)
        assert error.value.code=='native_host_affinity_mismatch'
    asyncio.run(scenario())
    assert not native_root.exists()
    (api_assets/'sdk').unlink()
    missing=manager.model_catalog('alice','main')['instances'][0]
    assert missing['status']=='unavailable' and not missing['models'][0]['qualified']
    # Missing API assets cannot be repaired by reading the remote private home.
    assert not native_root.exists()
