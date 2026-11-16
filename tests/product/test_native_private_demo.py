"""Private demo admission uses its own scope; production receipts remain intact.

All account/device responses here are local protocol doubles. No login or model
request is made by these tests.
"""
import asyncio
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys

import pytest

from harness.product import native_auth, native_codex
from harness.product.native_policy import ProviderAdmissionError, file_sha256, sanitize_codex_catalog
from harness.product.providers import (
    PRIVATE_LOCAL_DEMO_DEPLOYMENT, ProviderAccount, ProviderManager, ProviderProfile,
    native_identity_sha256,
)


def binding(**extra):
    return {"user_id": "local-person", "workspace_id": "fixture", "provider": "codex",
            "account_id": "server-owned-slot", "execution_path": "remote", "task_id": "unit-task", **extra}


def candidate(tmp_path, version="codex-cli 0.166.0", *, tool_count=78):
    binary = Path(sys.executable).resolve()
    catalog = tmp_path / "models.json"
    catalog.write_text(json.dumps(sanitize_codex_catalog({"models": [{"slug": "unit-model"}]})))
    controls = ["harness_capabilities"] + (["harness_read_result"] if tool_count != 78 else [])
    names = [f"unit_tool_{i}" for i in range(tool_count-len(controls))] + controls
    proof = {"provider": "codex", "version": version, "model": "unit-model",
             "executable_sha256": file_sha256(binary), "catalog_sha256": file_sha256(catalog),
             "status": "passed_local_dispatch_probe", "commercial_activation": False,
             "tool_count": tool_count, "tool_names": ["mcp__harness." + name for name in names],
             "forbidden_tools": [], "hook_events_observed": ["sessionStart", "userPromptSubmit", "preToolUse", "postToolUse", "stop"],
             "native_helpers": ["functions.list_mcp_resources", "functions.list_mcp_resource_templates",
                                "functions.read_mcp_resource", "functions.request_user_input"],
             "checks": {"native_dispatch_denies": True, "native_inventory_closed": True,
                        "mcp_catalog": True, "mcp_call_succeeded": True, "hooks_executed": True, "native_consent_roundtrip": True,
                        "native_account_mode": False, "host_isolation": False}}
    receipt = tmp_path / "offline.json"
    receipt.write_text(json.dumps(proof))
    return ProviderProfile("codex", binary, file_sha256(binary), version, "unit-model",
        state="private_local_demo", deployment=PRIVATE_LOCAL_DEMO_DEPLOYMENT,
        native_auth_protocol="codex-app-server-device-code-v1", catalog=catalog,
        catalog_sha256=file_sha256(catalog), qualification=receipt,
        qualification_sha256=file_sha256(receipt), settings={"mcp_tool_names": names})


def manager_for(tmp_path, profile, **options):
    return ProviderManager(profiles={"codex": profile}, workers_root=tmp_path / "workers",
        mcp_url="http://127.0.0.1:8787/internal/mcp", private_local_demo=True, **options)


@pytest.mark.parametrize('count',[78,79])
def test_private_demo_admits_historical_and_manifest_current_exact_catalogues(tmp_path,count):
    from harness.product.native_catalog import admit_catalog
    profile=candidate(tmp_path,'codex-cli 0.167.0',tool_count=count)
    original=profile.qualification.read_bytes()
    assert profile.verify(private_local_demo=True)['tool_count']==count
    assert profile.qualification.read_bytes()==original
    names=profile.settings['mcp_tool_names']
    assert admit_catalog(profile,{},names,error_code='catalog_mismatch')==frozenset(names)
    expanded=[*names,'unqualified_extra_tool']
    with pytest.raises(ProviderAdmissionError):
        admit_catalog(profile,{},expanded,error_code='catalog_mismatch')
    if count==78:
        current={'knowledge_workflow':'governed','mcp_tool_names':[*names,'harness_read_result']}
        with pytest.raises(ProviderAdmissionError):
            admit_catalog(profile,current,current['mcp_tool_names'],error_code='catalog_mismatch')


@pytest.mark.parametrize('count',[77,80])
def test_private_demo_refuses_an_unqualified_catalogue_size(tmp_path,count):
    with pytest.raises(ProviderAdmissionError) as error:
        candidate(tmp_path,tool_count=count).verify(private_local_demo=True)
    assert error.value.code=='private_demo_qualification_incomplete'


def test_private_demo_current_tool_count_is_read_from_product_manifest(tmp_path,monkeypatch):
    from harness import product_release
    manifest=product_release.product_manifest()
    monkeypatch.setattr(product_release,'product_manifest',lambda:{**manifest,'standalone_mcp_tools':80})
    assert candidate(tmp_path,tool_count=80).verify(private_local_demo=True)['tool_count']==80


@pytest.mark.parametrize("version", ["codex-cli 0.166.0", "codex-cli 0.167.0"])
def test_private_demo_requires_explicit_launcher_context_not_a_json_setting(tmp_path, version):
    profile = candidate(tmp_path, version)
    manager = ProviderManager(profiles={"codex": profile})
    state = manager.status()["providers"]["codex"]
    assert state["status"] == "unavailable" and state["reason"] == "private_demo_context_required"
    with pytest.raises(ProviderAdmissionError) as error:
        asyncio.run(manager.start_login(binding()))
    assert error.value.code == "private_demo_context_required"
    document = tmp_path / "providers.json"
    document.write_text(json.dumps({"schema_version": 1, "profiles": {}, "private_local_demo": True}))
    with pytest.raises(ProviderAdmissionError) as error:
        ProviderManager.from_file(document)
    assert error.value.code == "invalid_provider_manifest"
    document.write_text(json.dumps({"schema_version": 1, "profiles": {"codex": asdict(profile)}}, default=str))
    assert ProviderManager.from_file(document).status()["providers"]["codex"]["status"] == "unavailable"
    explicit = ProviderManager.from_file(document, private_local_demo=True)
    assert explicit.status()["providers"]["codex"]["status"] == "private_local_demo"


@pytest.mark.parametrize("version", ["codex-cli 0.166.0", "codex-cli 0.167.0"])
def test_private_demo_preserves_offline_receipt_and_production_gates(tmp_path, version):
    profile = candidate(tmp_path, version)
    before = profile.qualification.read_bytes()
    manager = manager_for(tmp_path, profile)
    assert manager.status()["providers"]["codex"]["status"] == "private_local_demo"
    assert profile.qualification.read_bytes() == before
    assert profile.commercial_authorization_reference is None
    assert not profile.verify(private_local_demo=True)["checks"]["native_account_mode"]
    production = replace(profile, state="pilot_authorized", deployment="dedicated_remote_backend_per_enterprise")
    with pytest.raises(ProviderAdmissionError) as error:
        production.verify(private_local_demo=True)
    assert error.value.code == "commercial_authorization_missing"
    production = replace(production, commercial_authorization_reference="unit-operator-reference")
    with pytest.raises(ProviderAdmissionError) as error:
        production.verify(private_local_demo=True)
    assert error.value.code == "qualification_scope_mismatch"


@pytest.mark.parametrize("version", ["codex-cli 0.167.1", "codex-cli 0.168.0", "codex-cli latest"])
def test_an_unknown_native_version_stays_refused_even_with_a_matching_offline_receipt(tmp_path, version):
    profile = candidate(tmp_path, version)
    with pytest.raises(ProviderAdmissionError) as error:
        profile.verify(private_local_demo=True)
    assert error.value.code == "invalid_private_demo_profile"


@pytest.mark.parametrize(("profile_version", "receipt_version"), [
    ("codex-cli 0.167.0", "codex-cli 0.166.0"),
    ("codex-cli 0.166.0", "codex-cli 0.167.0"),
])
def test_supported_native_versions_cannot_borrow_each_others_receipt(tmp_path, profile_version, receipt_version):
    profile = candidate(tmp_path, profile_version)
    proof = json.loads(profile.qualification.read_text())
    proof["version"] = receipt_version
    profile.qualification.write_text(json.dumps(proof))
    profile = replace(profile, qualification_sha256=file_sha256(profile.qualification))
    with pytest.raises(ProviderAdmissionError) as error:
        profile.verify(private_local_demo=True)
    assert error.value.code == "qualification_scope_mismatch"


@pytest.mark.parametrize("version", ["codex-cli 0.166.0", "codex-cli 0.167.0"])
def test_supported_protocol_does_not_admit_a_different_executable(tmp_path, version):
    profile = replace(candidate(tmp_path, version), executable_sha256="0" * 64)
    with pytest.raises(ProviderAdmissionError) as error:
        profile.verify(private_local_demo=True)
    assert error.value.code == "profile_asset_changed"


@pytest.mark.parametrize("version", ["codex-cli 0.166.0", "codex-cli 0.167.0"])
def test_supported_protocol_still_requires_the_exact_qualified_effort(tmp_path, version):
    profile = candidate(tmp_path, version)
    proof = json.loads(profile.qualification.read_text())
    proof["model_options"] = {"reasoning_effort": "low"}
    proof["checks"].update(model_applied=True, model_options_applied=True)
    profile.qualification.write_text(json.dumps(proof))
    profile = replace(profile, model_options={"reasoning_effort": "low"},
                      qualification_sha256=file_sha256(profile.qualification))
    assert profile.verify(private_local_demo=True)["model_options"] == {"reasoning_effort": "low"}
    with pytest.raises(ProviderAdmissionError) as error:
        replace(profile, model_options={"reasoning_effort": "high"}).verify(private_local_demo=True)
    assert error.value.code == "qualification_scope_mismatch"


@pytest.mark.parametrize("change", [
    {"deployment": "dedicated_remote_backend_per_enterprise"},
    {"commercial_authorization_reference": "never-use-a-fake-commercial-reference"},
    {"provider": "claude"}, {"version": "unqualified-version"},
    {"native_auth_protocol": None}, {"model": "another-model"},
])
def test_demo_profile_cannot_relax_exact_provider_scope(tmp_path, change):
    profile = replace(candidate(tmp_path), **change)
    with pytest.raises(ProviderAdmissionError):
        profile.verify(private_local_demo=True)


@pytest.mark.parametrize("key", ["native_dispatch_denies", "native_inventory_closed", "mcp_catalog", "mcp_call_succeeded",
                                 "hooks_executed", "native_consent_roundtrip"])
def test_missing_native_boundary_proof_refuses_demo_before_login(tmp_path, key):
    profile = candidate(tmp_path)
    proof = json.loads(profile.qualification.read_text())
    proof["checks"][key] = False
    profile.qualification.write_text(json.dumps(proof))
    profile = replace(profile, qualification_sha256=file_sha256(profile.qualification))
    with pytest.raises(ProviderAdmissionError):
        asyncio.run(manager_for(tmp_path, profile).start_login(binding()))


@pytest.mark.parametrize("url", ["https://remote.invalid/mcp", "http://127.0.0.1:8787/mcp?token=x",
                                 "http://user:password@127.0.0.1:8787/mcp"])
def test_demo_native_mcp_must_remain_on_loopback(tmp_path, url):
    profile = candidate(tmp_path)
    manager = manager_for(tmp_path, profile)
    with pytest.raises(ProviderAdmissionError) as error:
        manager.configure_runtime(mcp_url=url)
    assert error.value.code == "private_demo_loopback_required"
    assert manager.mcp_url == "http://127.0.0.1:8787/internal/mcp"


class DeviceRPC:
    account = {"type": "chatgpt", "email": "personal@example.invalid", "planType": "plus"}

    def __init__(self, command, **options):
        self.command, self.env = command, options["env"]
        self.on_notification, self.closed = options["on_notification"], False

    async def start(self): pass
    async def notify(self, *args): pass
    async def close(self): self.closed = True

    async def call(self, method, params=None):
        if method == "account/login/start":
            return {"type": "chatgptDeviceCode", "loginId": "fixture-only", "userCode": "UNIT-CODE",
                    "verificationUrl": "https://auth.openai.com/codex/device"}
        if method == "account/read": return {"account": dict(self.account)}
        return {}


def test_personal_demo_device_login_reserves_new_private_account_without_org_or_tokens(tmp_path, monkeypatch):
    monkeypatch.setattr(native_auth, "NativeRPC", DeviceRPC)
    profile = candidate(tmp_path)
    manager = manager_for(tmp_path, profile)
    async def scenario():
        flow = await manager.start_login(binding())
        state = manager._logins[flow["login_id"]]
        assert state.scope == ("local-person", "fixture", "codex", "server-owned-slot")
        assert 'forced_login_method="chatgpt"' in state.rpc.command
        assert not any("forced_chatgpt_workspace_id" in arg for arg in state.rpc.command)
        assert not any(key in state.rpc.env for key in ("OPENAI_API_KEY", "OPENAI_ACCESS_TOKEN", "DATABASE_URL"))
        await state.rpc.on_notification("account/login/completed", {"loginId": "fixture-only", "success": True})
        assert (await manager.login_status(binding(), state.id))["status"] == "connected"
        account = manager.authorize_binding(binding())
        assert account.native_identity_sha256 == native_identity_sha256(DeviceRPC.account)
        assert account.native_workspace_id is None and account.connection_status == "connected"
        assert state.rpc.closed
    asyncio.run(scenario())
    text = (tmp_path / "workers/provider-accounts.json").read_text()
    assert "personal@example.invalid" not in text and "UNIT-CODE" not in text
    assert json.loads(profile.qualification.read_text())["checks"]["native_account_mode"] is False


def test_demo_login_refuses_api_account_even_if_native_completion_says_success(tmp_path, monkeypatch):
    class APIRPC(DeviceRPC): account = {"type": "apiKey"}
    monkeypatch.setattr(native_auth, "NativeRPC", APIRPC)
    manager = manager_for(tmp_path, candidate(tmp_path))
    async def scenario():
        flow = await manager.start_login(binding())
        state = manager._logins[flow["login_id"]]
        await state.rpc.on_notification("account/login/completed", {"loginId": "fixture-only", "success": True})
        result = await manager.login_status(binding(), state.id)
        assert result["status"] == "failed" and result["error_code"] == "subscription_login_required"
        assert manager.authorize_binding(binding()).native_identity_sha256 is None
    asyncio.run(scenario())


def test_demo_cannot_send_before_native_account_verification(tmp_path):
    manager = manager_for(tmp_path, candidate(tmp_path), accounts=[ProviderAccount(
        "local-person", "fixture", "codex", "server-owned-slot", "Mon compte", None)])
    async def scenario():
        async def emit(*args): raise AssertionError("No native turn may start")
        with pytest.raises(ProviderAdmissionError) as error:
            await manager.send(binding(), "unit fixture", emit)
        assert error.value.code == "subscription_login_required"
    asyncio.run(scenario())


def test_personal_workspace_exception_cannot_be_applied_to_production_driver(tmp_path):
    profile = replace(candidate(tmp_path), state="pilot_authorized", deployment="dedicated_remote_backend_per_enterprise")
    account = ProviderAccount("local-person", "fixture", "codex", "server-owned-slot", "Mon compte",
        native_identity_sha256(DeviceRPC.account), connection_status="connected")
    with pytest.raises(ProviderAdmissionError) as error:
        native_codex.CodexDriver(profile, account, tmp_path, "http://127.0.0.1:8787/internal/mcp", "unit-token",
                                 private_local_demo=True)
    assert error.value.code == "invalid_private_demo_context"
    async def scenario():
        async def emit(*args): raise AssertionError("No native process may start")
        driver = native_codex.CodexDriver(profile, account, tmp_path, "http://127.0.0.1:8787/internal/mcp", "unit-token")
        with pytest.raises(ProviderAdmissionError) as failure:
            await driver.send(binding(), "unit fixture", emit)
        assert failure.value.code == "native_workspace_not_bound" and driver.rpc is None
    asyncio.run(scenario())


@pytest.mark.parametrize("native_account", [DeviceRPC.account, {"type": "apiKey"}])
def test_personal_driver_rechecks_native_account_and_never_uses_api_fallback(tmp_path, monkeypatch, native_account):
    profile = candidate(tmp_path)
    account = ProviderAccount("local-person", "fixture", "codex", "server-owned-slot", "Mon compte",
        native_identity_sha256(DeviceRPC.account), connection_status="connected")
    instances = []
    class TurnRPC:
        def __init__(self, command, **options):
            self.command, self.calls = command, []
            instances.append(self)
        async def start(self): pass
        async def notify(self, *args): pass
        async def close(self): pass
        async def call(self, method, params=None):
            self.calls.append((method, params))
            if method == "account/read": return {"account": native_account}
            if method == "thread/start":
                from harness.clients.security import business_approval_policy
                return {"thread": {"id": "unit-thread"}, "approvalPolicy": business_approval_policy(),
                        "approvalsReviewer": "user", "sandbox": {"type": "readOnly", "networkAccess": False}}
            if method == "mcpServerStatus/list":
                return {"data": [{"name": "harness", "connectionStatus": "connected",
                                  "tools": {name: {'name':name,'inputSchema':{'type':'object','properties':{}}}
                                            for name in profile.settings["mcp_tool_names"]}}]}
            if method == "turn/start": raise ProviderAdmissionError("unit_stopped_before_inference")
            return {}
    async def admit(*args, **options): return {"admitted": True}
    import harness.product.native_hooks as hooks
    monkeypatch.setattr(hooks, "admit_codex_hooks", admit)
    monkeypatch.setattr(native_codex, "NativeRPC", TurnRPC)
    async def scenario():
        async def emit(*args): pass
        driver = native_codex.CodexDriver(profile, account, tmp_path, "http://127.0.0.1:8787/internal/mcp", "unit-token",
                                         private_local_demo=True)
        try:
            with pytest.raises(ProviderAdmissionError) as error:
                await driver.send(binding(), "fixture only", emit)
            expected = "unit_stopped_before_inference" if native_account.get("type") == "chatgpt" else "subscription_login_required"
            assert error.value.code == expected
        finally:
            await driver.close()
    asyncio.run(scenario())
    rpc = instances[0]
    assert 'forced_login_method="chatgpt"' in rpc.command
    assert not any("forced_chatgpt_workspace_id" in arg for arg in rpc.command)
    if native_account.get("type") != "chatgpt":
        assert not any(method in {"thread/start", "turn/start"} for method, _ in rpc.calls)
