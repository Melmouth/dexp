import asyncio
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys

import pytest

from harness.product.native_policy import (
    ProviderAdmissionError, checked_file, codex_overrides, file_sha256,
    native_environment, sanitize_codex_catalog, verify_codex_catalog, worker_home,
)
from harness.product.native_process import NativeRPC
from harness.product.providers import ProviderAccount, ProviderManager, ProviderProfile


def binding(**changes):
    return {"user_id":"alice", "workspace_id":"client", "provider":"codex", "account_id":"personal",
            "session_id":"session", "task_id":"task", "execution_path":"remote", **changes}


def test_native_environment_does_not_inherit_operator_credentials(tmp_path):
    env = native_environment(tmp_path, "codex", {
        "PATH":"/usr/bin", "OPENAI_API_KEY":"not-a-real-secret", "ANTHROPIC_API_KEY":"not-a-real-secret",
        "DATABASE_URL":"not-a-real-connection", "CODEX_HOME":"/operator", "HTTP_PROXY":"http://operator.invalid",
        "NODE_OPTIONS":"--import=operator", "PYTHONPATH":"/operator", "BASH_ENV":"/operator", "LANG":"C"})
    assert set(env).isdisjoint({"OPENAI_API_KEY","ANTHROPIC_API_KEY","DATABASE_URL","HTTP_PROXY","NODE_OPTIONS","PYTHONPATH","BASH_ENV"})
    assert env["HOME"] == str(tmp_path)
    assert env["CODEX_HOME"] == str(tmp_path / ".codex")


def test_catalog_removes_builtin_dispatch_capabilities_without_changing_model_identity():
    original = {"models":[{"slug":"model-a", "apply_patch_tool_type":"freeform", "tool_mode":"code_mode_only",
                           "node_repl_disabled":False, "experimental_supported_tools":["shell"], "context_window":1234}]}
    result = sanitize_codex_catalog(original)
    assert result["models"][0]["slug"] == "model-a"
    assert result["models"][0]["context_window"] == 1234
    assert result["models"][0]["apply_patch_tool_type"] is None
    assert result["models"][0]["node_repl_disabled"] is True
    assert original["models"][0]["apply_patch_tool_type"] == "freeform"
    verify_codex_catalog(result, "model-a")
    with pytest.raises(ProviderAdmissionError, match="moteur") as error:
        verify_codex_catalog(original, "model-a")
    assert error.value.code == "native_tools_not_closed"
    with pytest.raises(ProviderAdmissionError):verify_codex_catalog(result, "model-b")


@pytest.mark.parametrize("document", [{}, {"models":[]}, {"models":[{}]}, {"models":[{"slug":"a"},{"slug":"a"}]}])
def test_invalid_catalog_fails_closed(document):
    with pytest.raises(ProviderAdmissionError):sanitize_codex_catalog(document)


def test_worker_home_is_private_and_bound_to_actual_identity(tmp_path):
    root = tmp_path / "workers"
    home = worker_home(root, binding())
    assert home.stat().st_mode & 0o077 == 0
    assert home == worker_home(root,binding())
    for changes in ({"user_id":"bob"},{"workspace_id":"other"},{"provider":"claude"},{"account_id":"other"}):
        assert home != worker_home(root,binding(**changes))
    with pytest.raises(ProviderAdmissionError):worker_home(root,binding(execution_path="local"))


def test_worker_root_symlink_or_broad_permissions_are_refused(tmp_path):
    root=tmp_path/"workers";root.mkdir(mode=0o755)
    with pytest.raises(ProviderAdmissionError):worker_home(root,binding())
    link=tmp_path/"link";link.symlink_to(root,target_is_directory=True)
    with pytest.raises(ProviderAdmissionError):worker_home(link,binding())


def test_asset_digest_and_mutability_are_verified(tmp_path):
    f=tmp_path/"asset";f.write_text("known")
    digest=file_sha256(f)
    assert checked_file(f,digest=digest)==f
    f.write_text("changed")
    with pytest.raises(ProviderAdmissionError):checked_file(f,digest=digest)
    f.chmod(0o666)
    with pytest.raises(ProviderAdmissionError):checked_file(f)


def test_override_has_only_harness_mcp_and_no_native_escalation(tmp_path):
    config=codex_overrides(tmp_path/"models.json",model="chosen",mcp_url="http://127.0.0.1:8787/mcp")
    assert config["features.shell_tool"] is False
    assert config["features.code_mode_host"] is False
    assert config["approval_policy"]["granular"]["mcp_elicitations"] is True
    assert config["approval_policy"]["granular"]["sandbox_approval"] is False
    assert config["mcp_servers.harness"]["bearer_token_env_var"]=="HARNESS_WORKER_MCP_TOKEN"
    assert "HARNESS_WORKER_MCP_TOKEN" not in json.dumps(config).split('bearer_token_env_var')[0]


@pytest.mark.parametrize("url", ["http://remote.invalid/mcp","https://user:password@server.invalid/mcp","https://server.invalid/?token=x","https://server.invalid/#secret"])
def test_unsafe_mcp_endpoints_are_refused(tmp_path,url):
    with pytest.raises(ProviderAdmissionError):codex_overrides(tmp_path/"models.json",model="chosen",mcp_url=url)


def test_default_manager_disables_real_providers_and_discloses_no_accounts():
    manager=ProviderManager()
    assert all(p["status"]=="disabled" for p in manager.status()["providers"].values())
    assert manager.capabilities()["automatic_api_fallback"] is False
    with pytest.raises(ProviderAdmissionError):manager.authorize_binding(binding())


def test_accounts_cannot_be_claimed_by_another_user_or_workspace():
    account=ProviderAccount("alice","client","codex","personal","Mon compte","a"*64)
    manager=ProviderManager(accounts=[account])
    assert manager.authorize_binding(binding())==account
    assert manager.status()["providers"]["codex"]["accounts"]==[]
    assert manager.status("bob","client")["providers"]["codex"]["accounts"]==[]
    assert len(manager.status("alice","client")["providers"]["codex"]["accounts"])==1
    for changes in ({"user_id":"bob"},{"workspace_id":"other"},{"account_id":"arbitrary"}):
        with pytest.raises(ProviderAdmissionError):manager.authorize_binding(binding(**changes))


def test_real_send_cannot_bypass_disabled_provider():
    account=ProviderAccount("alice","client","codex","personal","Mon compte","a"*64)
    manager=ProviderManager(accounts=[account])
    async def emit(*_):raise AssertionError("No event should be emitted")
    with pytest.raises(ProviderAdmissionError) as error:asyncio.run(manager.send(binding(),"hello",emit))
    assert error.value.code=="provider_not_configured"


def test_manager_rejects_manifest_secrets_and_unknown_fields(tmp_path):
    path=tmp_path/"providers.json"
    path.write_text(json.dumps({"schema_version":1,"profiles":{},"api_key":"fake"}))
    with pytest.raises(ProviderAdmissionError):ProviderManager.from_file(path)
    path.write_text(json.dumps({"schema_version":1,"profiles":{},"accounts":[]}))
    assert ProviderManager.from_file(path).status()["providers"]["codex"]["status"]=="disabled"


def test_native_rpc_actual_stdio_roundtrip_and_safe_error(tmp_path):
    script=tmp_path/"fixture.py"
    script.write_text('''import sys,json
for line in sys.stdin:
 request=json.loads(line)
 if 'id' not in request:continue
 if request['method']=='fail':result={'error':{'code':-1,'message':'PRIVATE DIAGNOSTIC'}}
 else:result={'result':{'method':request['method']}}
 print(json.dumps({'id':request['id'],**result}),flush=True)
''')
    async def check():
        rpc=NativeRPC([sys.executable,str(script)],cwd=tmp_path,env={"PATH":"/usr/bin"})
        await rpc.start()
        try:
            assert await rpc.call("ping")=={"method":"ping"}
            with pytest.raises(ProviderAdmissionError) as error:await rpc.call("fail")
            assert error.value.code=="native_rpc_refused"
            assert "PRIVATE" not in str(error.value)
        finally:await rpc.close()
        assert rpc.process.returncode is not None
    asyncio.run(check())


def test_native_rpc_disconnect_resolves_inflight_request(tmp_path):
    async def check():
        rpc=NativeRPC([sys.executable,"-c","import sys;sys.stdin.readline()"],cwd=tmp_path,env={},timeout=2)
        await rpc.start()
        try:
            with pytest.raises(ProviderAdmissionError) as error:await rpc.call("ping")
            assert error.value.code=="native_disconnected"
        finally:await rpc.close()
    asyncio.run(check())


def test_native_driver_does_not_wait_for_turn_deadline_when_cli_exits_after_start(tmp_path):
    from types import SimpleNamespace
    from harness.product.native_codex import CodexDriver
    script=tmp_path/'exit_after_start.py'
    script.write_text('''import sys,json
request=json.loads(sys.stdin.readline())
print(json.dumps({'id':request['id'],'result':{'turn':{'id':'fixture-turn'}}}),flush=True)
''')
    async def scenario():
        driver=CodexDriver(SimpleNamespace(),None,tmp_path,'http://127.0.0.1:1/unused',None)
        driver.finished=asyncio.get_running_loop().create_future()
        rpc=NativeRPC([sys.executable,str(script)],cwd=tmp_path,env={},on_disconnect=driver._disconnected)
        driver.rpc=rpc
        await rpc.start()
        try:
            assert (await rpc.call('turn/start'))['turn']['id']=='fixture-turn'
            with pytest.raises(ProviderAdmissionError) as error:
                await asyncio.wait_for(driver.finished,1)
            assert error.value.code=='native_disconnected'
        finally:await driver.close()
    asyncio.run(scenario())


def test_codex_send_handles_real_stdio_exit_after_turn_start_without_waiting_deadline(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import harness.product.native_hooks as hooks
    from harness.clients.security import business_approval_policy
    from harness.product.native_codex import CodexDriver
    from harness.product.providers import native_identity_sha256
    native_account={'type':'chatgpt','email':'fixture@example.invalid','planType':'team'}
    responses={
        'initialize':{},'account/read':{'account':native_account},
        'thread/start':{'thread':{'id':'fixture-native-session'},'approvalPolicy':business_approval_policy(),
                        'approvalsReviewer':'user','sandbox':{'type':'readOnly','networkAccess':False}},
        'mcpServerStatus/list':{'data':[{'name':'harness','connectionStatus':'connected','tools':{
            'harness_capabilities':{'name':'harness_capabilities','inputSchema':{'type':'object','properties':{}}}}}]},
        'turn/start':{'turn':{'id':'fixture-turn'}}}
    script=tmp_path/'fake-native'
    script.write_text('#!'+sys.executable+'\nimport sys,json\nresponses='+repr(responses)+'''\nfor line in sys.stdin:
 frame=json.loads(line)
 if 'id' not in frame:continue
 print(json.dumps({'id':frame['id'],'result':responses[frame['method']]}),flush=True)
 if frame['method']=='turn/start':break
''');script.chmod(0o700)
    home=tmp_path/'home';(home/'workspace').mkdir(parents=True)
    profile=SimpleNamespace(executable=script,catalog=tmp_path/'catalog.json',model='fixture',settings={'mcp_tool_names':['harness_capabilities']})
    account=SimpleNamespace(native_workspace_id='fixture-workspace',native_identity_sha256=native_identity_sha256(native_account))
    async def admitted(*args,**kw):return {'admitted':True}
    monkeypatch.setattr(hooks,'admit_codex_hooks',admitted)
    async def scenario():
        emitted=[]
        async def emit(t,p):emitted.append((t,p))
        driver=CodexDriver(profile,account,home,'http://127.0.0.1:1/unused','fixture-mcp-token')
        try:
            with pytest.raises(ProviderAdmissionError) as error:await asyncio.wait_for(driver.send(binding(),'hello',emit),2)
            assert error.value.code=='native_disconnected'
            assert ('native.session.started',{'native_session_id':'fixture-native-session'}) in emitted
        finally:await driver.close()
    asyncio.run(scenario())


def test_server_request_id_is_native_authority_not_mcp_parameter(tmp_path):
    script=tmp_path/'request.py'
    script.write_text('''import sys,json
frame=json.loads(sys.stdin.readline())
print(json.dumps({'id':'native-42','method':'mcpServer/elicitation/request','params':{'_native_request_id':'spoofed','serverName':'harness'}}),flush=True)
answer=json.loads(sys.stdin.readline())
print(json.dumps({'id':frame['id'],'result':answer['result']}),flush=True)
''')
    async def scenario():
        async def request(method,params):return {'id_seen':params['_native_request_id']}
        rpc=NativeRPC([sys.executable,str(script)],cwd=tmp_path,env={},on_request=request)
        await rpc.start()
        try:assert await rpc.call('ping')=={'id_seen':'native-42'}
        finally:await rpc.close()
    asyncio.run(scenario())
