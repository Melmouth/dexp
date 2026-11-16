"""Delegated profiles are separate; authentication stays in the canonical HOME."""

import asyncio
import hashlib
import json
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace

import pytest

from harness.clients.export import export_profiles
from harness.clients.governed import load_context
from harness.product.native_hooks import admit_codex_hooks, prepare_hook_journal
from harness.product.native_policy import (
    ProviderAdmissionError,
    native_environment,
    native_workspace,
    validate_native_workspace,
    worker_home,
)


def bindings():
    parent = {
        "user_id": "alice",
        "workspace_id": "main",
        "provider": "codex",
        "account_id": "personal",
        "execution_path": "remote",
        "role": "main",
        "session_id": "a" * 32,
    }
    child = {**parent, "role": "subagent", "session_id": "b" * 32, "parent_task_id": "c" * 32}
    return parent, child


@pytest.fixture
def family(tmp_path):
    root = tmp_path / "workers"
    parent, child = bindings()
    home = worker_home(root, parent)
    assert worker_home(root, child) == home
    return root, home, parent, child


def export(workspace, role):
    export_profiles(
        workspace,
        client="codex",
        mcp_url="http://127.0.0.1:1/mcp",
        token_env="HARNESS_WORKER_MCP_TOKEN",
        python_executable=sys.executable,
        knowledge_workflow="governed",
        product_permissions=["knowledge.propose"],
        agent_role=role,
    )


def test_parent_profile_and_authentication_are_unchanged_by_child_bootstrap(family):
    root, home, parent, child = family
    main = native_workspace(home, parent)
    delegated = native_workspace(home, child)
    assert main == home / "workspace" and delegated != main
    assert native_workspace(home, child) == delegated
    assert native_workspace(home, {**child, "session_id": "d" * 32}) != delegated
    auth = home / ".codex/auth.json"
    auth.write_bytes(b'{"fixture_only":"not-a-secret"}')
    before_auth = hashlib.sha256(auth.read_bytes()).hexdigest()
    export(main, "main")
    before = {
        name: (main / name).read_bytes()
        for name in ("AGENTS.md", ".harness-hooks/governance.json", ".codex/hooks.json")
    }
    export(delegated, "subagent")
    assert {name: (main / name).read_bytes() for name in before} == before
    assert load_context(main)["role"] == "main" and load_context(delegated)["role"] == "subagent"
    first = prepare_hook_journal(root, home, main)
    second = prepare_hook_journal(root, home, delegated)
    assert first["path"] != second["path"]
    assert hashlib.sha256(auth.read_bytes()).hexdigest() == before_auth
    assert not (delegated / ".codex/auth.json").exists()
    parent_env = native_environment(home, "codex", mcp_token="parent-fixture-token")
    child_env = native_environment(home, "codex", mcp_token="child-fixture-token")
    assert parent_env["HOME"] == child_env["HOME"] == str(home)
    assert parent_env["CODEX_HOME"] == child_env["CODEX_HOME"] == str(home / ".codex")
    assert parent_env["HARNESS_WORKER_MCP_TOKEN"] != child_env["HARNESS_WORKER_MCP_TOKEN"]
    assert delegated.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize(
    "variant", ["outside", "malformed", "relative", "public", "symlink", "wrong-session"]
)
def test_untrusted_child_workspace_is_refused_before_native_start(family, tmp_path, variant):
    _, home, _, child = family
    delegated = native_workspace(home, child)
    if variant == "outside":
        candidate = tmp_path
    elif variant == "malformed":
        candidate = home / "delegates/not-a-server-scope/workspace"
    elif variant == "relative":
        candidate = Path("workspace")
    elif variant == "public":
        delegated.chmod(0o755)
        candidate = delegated
    elif variant == "symlink":
        delegated.rmdir()
        delegated.symlink_to(tmp_path, target_is_directory=True)
        candidate = delegated
    else:
        from harness.product.native_claude import ClaudeDriver

        foreign = native_workspace(home, {**child, "session_id": "e" * 32})
        driver = ClaudeDriver(
            SimpleNamespace(),
            SimpleNamespace(),
            home,
            "http://127.0.0.1:1/mcp",
            "fixture-token",
            workspace=foreign,
        )

        async def emit(*args):
            pass

        async def scenario():
            with pytest.raises(ProviderAdmissionError) as error:
                await driver.send(child, "Question", emit)
            assert error.value.code == "unsafe_worker_workspace"

        asyncio.run(scenario())
        return
    with pytest.raises(ProviderAdmissionError):
        validate_native_workspace(home, candidate)


def test_codex_hook_bootstrap_is_serialized_but_thread_start_is_not(family, monkeypatch, tmp_path):
    from harness.product import native_codex, native_hooks
    from harness.product.providers import native_identity_sha256

    _, home, parent, child = family
    main = native_workspace(home, parent)
    delegated = native_workspace(home, child)
    account_value = {"type": "chatgpt", "email": "fixture@example.invalid"}
    account = SimpleNamespace(
        native_workspace_id="fixture", native_identity_sha256=native_identity_sha256(account_value)
    )
    profile = SimpleNamespace(
        provider="codex",
        version="codex-cli 0.167.0",
        model="fixture",
        model_descriptor={"context_tokens": 258400},
        executable="/fixture/no-process",
        catalog=tmp_path / "models.json",
        model_options={},
    )
    active = 0
    maximum = 0
    started = []

    class StopAfterStart(Exception):
        pass

    class LocalRPC:
        def __init__(self, *args, **kwargs):
            pass

        async def start(self):
            pass

        async def notify(self, *args):
            pass

        async def close(self):
            pass

        async def call(self, method, params):
            if method == "initialize":
                return {}
            if method == "account/read":
                return {"account": account_value}
            assert method == "thread/start"
            started.append(params["cwd"])
            # Both processes must leave the short bootstrap critical section.
            while len(started) < 2:
                await asyncio.sleep(0.001)
            raise StopAfterStart

    async def admit(rpc, workspace, *args, **kwargs):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0.01)
        active -= 1

    monkeypatch.setattr(native_codex, "NativeRPC", LocalRPC)
    monkeypatch.setattr(native_hooks, "admit_codex_hooks", admit)

    async def emit(*args):
        pass

    async def scenario():
        lock = asyncio.Lock()
        drivers = [
            native_codex.CodexDriver(
                profile,
                account,
                home,
                "http://127.0.0.1:1/mcp",
                "fixture-token",
                workspace=workspace,
                bootstrap_lock=lock,
            )
            for workspace in (main, delegated)
        ]

        async def send(driver, binding):
            try:
                with pytest.raises(StopAfterStart):
                    await driver.send(binding, "Question", emit)
            finally:
                await driver.close()

        await asyncio.wait_for(
            asyncio.gather(*(send(driver, binding) for driver, binding in zip(drivers, (parent, child)))), 3
        )

    asyncio.run(scenario())
    assert maximum == 1 and set(started) == {str(main), str(delegated)}


@pytest.mark.skipif(shutil.which("codex") is None, reason="Requires an already installed official Codex CLI")
def test_official_cli_admits_parent_and_child_hooks_with_shared_auth_home(family):
    from harness.product.native_process import NativeRPC
    from harness.product.native_profile_cli import resolve_native_binary

    root, home, parent, child = family
    workspaces = [native_workspace(home, binding) for binding in (parent, child)]
    for workspace, role in zip(workspaces, ("main", "subagent")):
        export(workspace, role)
        prepare_hook_journal(root, home, workspace)
    binary = resolve_native_binary("codex", "codex")

    async def scenario():
        lock = asyncio.Lock()

        async def admit(workspace, index):
            from harness.product.native_codex import codex_client_capabilities

            command = [
                str(binary),
                "app-server",
                "--stdio",
                "--strict-config",
                "-c",
                "features.hooks=true",
                "-c",
                "projects={" + json.dumps(str(workspace)) + '={trust_level="trusted"}}',
            ]
            rpc = NativeRPC(
                command,
                cwd=workspace,
                env=native_environment(home, "codex", mcp_token="fixture-" + str(index)),
            )
            try:
                async with lock:
                    await rpc.start()
                    await rpc.call(
                        "initialize",
                        {
                            "clientInfo": {"name": "data-harness-test", "version": "1"},
                            "capabilities": codex_client_capabilities(),
                        },
                    )
                    await rpc.notify("initialized")
                    await admit_codex_hooks(rpc, workspace, home, sys.executable, approve=True)
                hooks = await rpc.call("hooks/list", {"cwds": [str(workspace)]})
                assert all(hook["trustStatus"] == "trusted" for hook in hooks["data"][0]["hooks"])
            except ProviderAdmissionError as error:
                pytest.fail(
                    json.dumps(
                        {
                            "code": error.code,
                            "diagnostic": getattr(error, "diagnostic", {}),
                            "process_exit": rpc.process.returncode if rpc.process else None,
                        }
                    )
                )
            finally:
                await rpc.close()

        results = await asyncio.wait_for(
            asyncio.gather(
                *(admit(workspace, index) for index, workspace in enumerate(workspaces)),
                return_exceptions=True,
            ),
            20,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result

    asyncio.run(scenario())
    assert load_context(workspaces[0])["role"] == "main"
    assert load_context(workspaces[1])["role"] == "subagent"
