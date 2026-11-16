"""Workspace export and normalized client lifecycle, without models or services."""
from concurrent.futures import ThreadPoolExecutor
import asyncio
import json
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
import tomllib

import pytest

from harness.clients import ExportConflict, export_profiles, rollback_profiles
from harness.clients.export import MANIFEST
from harness.clients.hooks import handle_event


def snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def event(root, name, *, client="codex", session="session-one", **fields):
    return handle_event(root, client, name, {"session_id": session, "hook_event_name": name, **fields})


def capabilities(root, *, client="codex", session="session-one", **fields):
    return event(root, "PostToolUse", client=client, session=session,
                 tool_name="mcp__harness__harness_capabilities",
                 tool_response={"structuredContent": {"result": [
                     {"name": "graph.query", "read_only": True},
                     {"name": "metadata.register", "read_only": False},
                 ]}}, **fields)


def executed(root, *, ok=True, client="codex", session="session-one", **fields):
    return event(root, "PostToolUse", client=client, session=session,
                 tool_name="mcp__harness__harness_execute",
                 tool_response={"content": [{"type": "text", "text": json.dumps({
                     "ok": ok, "run_id": "a" * 32, "evidence_ids": ["b" * 32] if ok else [],
                     "data": {"password": "must-not-be-stored", "sql": "private query"},
                 })}]}, **fields)


def test_export_both_valid_documents_and_no_runtime_seed(tmp_path):
    result = export_profiles(tmp_path)
    assert result["ok"] and result["connection_verified"] is False
    config = tomllib.loads((tmp_path / ".codex/config.toml").read_text())
    server = config["mcp_servers"]["harness"]
    assert server == {"command": sys.executable, "args": ["-I", "-m", "harness", "--workspace", str(tmp_path), "mcp"]}
    claude = json.loads((tmp_path / ".mcp.json").read_text())["mcpServers"]["harness"]
    assert claude == {"type": "stdio", **server}
    assert not (tmp_path / ".harness").exists()
    for name in ('AGENTS.md', 'CLAUDE.md', 'PERSONALITY.md'):
        content = (tmp_path / name).read_text()
        assert 'Data Explorer' in content
        assert 'installed Harness' not in content
    for provider in ("codex", "claude"):
        filename = ".codex/hooks.json" if provider == "codex" else ".claude/settings.json"
        hooks = json.loads((tmp_path / filename).read_text())["hooks"]
        assert set(hooks) == {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"}
        command = shlex.split(hooks["SessionStart"][0]["hooks"][0]["command"])
        assert command[:4] == [sys.executable, "-I", "-m", "harness.clients.hooks"]
    for role in ("harness_analyst", "harness_reviewer"):
        agent = tomllib.loads((tmp_path / f".codex/agents/{role}.toml").read_text())
        assert set(agent) == {"name", "description", "developer_instructions"}
        assert agent["name"] == role
        assert "model: inherit" in (tmp_path / f".claude/agents/{role}.md").read_text()


def test_export_idempotent_and_preserves_user_sections(tmp_path):
    (tmp_path / "AGENTS.md").write_text("My instructions.\n")
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex/config.toml").write_text('model = "existing-model"\n')
    (tmp_path / ".claude").mkdir()
    user_hook = {"hooks": [{"type": "command", "command": "user-hook"}]}
    (tmp_path / ".claude/settings.json").write_text(json.dumps({
        "permissions": {"deny": ["Bash(rm:*)"]}, "hooks": {"Stop": [user_hook]},
    }))
    export_profiles(tmp_path)
    first = snapshot(tmp_path)
    assert export_profiles(tmp_path)["changed"] == []
    assert snapshot(tmp_path) == first
    (tmp_path / "AGENTS.md").write_text((tmp_path / "AGENTS.md").read_text() + "New user note.\n")
    settings = json.loads((tmp_path / ".claude/settings.json").read_text())
    settings["custom"] = "new-user-field"
    (tmp_path / ".claude/settings.json").write_text(json.dumps(settings))
    export_profiles(tmp_path, mcp_url="http://127.0.0.1:8123/mcp")
    assert "New user note." in (tmp_path / "AGENTS.md").read_text()
    settings = json.loads((tmp_path / ".claude/settings.json").read_text())
    assert settings["custom"] == "new-user-field" and user_hook in settings["hooks"]["Stop"]
    assert tomllib.loads((tmp_path / ".codex/config.toml").read_text())["model"] == "existing-model"


def test_business_personality_and_annotation_banner_are_loaded_by_both_clients(tmp_path):
    from harness.compat.contracts import FINITE_CHOICES
    import re

    export_profiles(tmp_path)
    personality = (tmp_path / 'PERSONALITY.md').read_text()
    for filename in ('AGENTS.md', 'CLAUDE.md'):
        assert personality in (tmp_path / filename).read_text()
    assert '💾 **ANNOTATION MÉTIER — À VALIDER**' in personality
    assert 'restitution doit rester fonctionnelle' in personality
    categories = re.findall(r'^\| `([a-z]+)` \|', personality, re.MULTILINE)
    assert set(categories) == set(FINITE_CHOICES[('doc_add', 'category')])
    assert len(categories) == 6
    assert export_profiles(tmp_path)['changed'] == []


def test_export_preserves_a_user_authored_personality_file(tmp_path):
    (tmp_path / 'PERSONALITY.md').write_text('Personnalité propre à cet espace.\n')
    before = snapshot(tmp_path)
    with pytest.raises(ExportConflict, match='PERSONALITY.md'):
        export_profiles(tmp_path)
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("target", ["AGENTS.md", ".codex/agents/harness_reviewer.toml", ".mcp.json",
                                    ".claude/settings.json"])
def test_managed_edits_abort_all_changes(tmp_path, target):
    export_profiles(tmp_path)
    path = tmp_path / target
    content = path.read_text()
    if target == ".mcp.json":
        data = json.loads(content)
        data["mcpServers"]["harness"]["command"] = "user-changed-python"
        content = json.dumps(data)
    elif target == ".claude/settings.json":
        data = json.loads(content)
        data["hooks"]["Stop"][0]["hooks"][0]["command"] = "user-edited-hook"
        content = json.dumps(data)
    else:
        content = content.replace("harness", "user-edit", 1)
    path.write_text(content)
    before = snapshot(tmp_path)
    with pytest.raises(ExportConflict):
        export_profiles(tmp_path, mcp_url="http://127.0.0.1:9999/mcp")
    assert snapshot(tmp_path) == before


def test_unowned_mcp_conflict_and_symlink_refused(tmp_path):
    (tmp_path / ".mcp.json").write_text('{"mcpServers":{"harness":{"command":"user"}}}')
    before = snapshot(tmp_path)
    with pytest.raises(ExportConflict):
        export_profiles(tmp_path)
    assert snapshot(tmp_path) == before
    (tmp_path / ".mcp.json").unlink()
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / ".codex").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ExportConflict):
        export_profiles(tmp_path)
    assert list(outside.iterdir()) == []


def test_http_exports_variable_references_only(tmp_path, monkeypatch):
    monkeypatch.setenv("PRIVATE_MCP_TOKEN", "secret-value-do-not-export")
    export_profiles(tmp_path, mcp_url="http://127.0.0.1:8001/mcp", token_env="PRIVATE_MCP_TOKEN")
    assert all(b"secret-value-do-not-export" not in item for item in snapshot(tmp_path).values())
    codex = tomllib.loads((tmp_path / ".codex/config.toml").read_text())
    assert codex["mcp_servers"]["harness"]["bearer_token_env_var"] == "PRIVATE_MCP_TOKEN"
    claude = json.loads((tmp_path / ".mcp.json").read_text())
    assert claude["mcpServers"]["harness"]["headers"]["Authorization"] == "Bearer ${PRIVATE_MCP_TOKEN}"


def test_explicit_remote_interpreter_is_not_claimed_locally_available(tmp_path):
    remote = tmp_path / "remote-container-only/bin/python"
    result = export_profiles(tmp_path / "project", python_executable=remote)
    assert result["interpreter_exists_locally"] is False
    config = tomllib.loads((tmp_path / "project/.codex/config.toml").read_text())
    assert config["mcp_servers"]["harness"]["command"] == str(remote)
    with pytest.raises(ValueError, match="absolute"):
        export_profiles(tmp_path / "invalid", python_executable="relative/bin/python")


@pytest.mark.parametrize("url", ["file:///tmp/x", "http://user:secret@host/mcp", "https://host/mcp?token=secret",
                                 "http://localhost:wrong/mcp"])
def test_reject_secret_bearing_or_unsupported_url(tmp_path, url):
    with pytest.raises(ValueError):
        export_profiles(tmp_path, mcp_url=url)
    assert not list(tmp_path.iterdir())


def test_cli_export_and_hook_without_paid_or_external_services(tmp_path):
    run = subprocess.run([sys.executable, "-m", "harness.clients", "export", "--workspace", str(tmp_path)],
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    config = json.loads((tmp_path / ".codex/hooks.json").read_text())
    command = shlex.split(config["hooks"]["SessionStart"][0]["hooks"][0]["command"])
    hook = subprocess.run(command, input='{"session_id":"cli-session","hook_event_name":"SessionStart"}',
                          capture_output=True, text=True)
    assert hook.returncode == 0, hook.stderr
    assert "not yet verified" in json.loads(hook.stdout)["hookSpecificOutput"]["additionalContext"]


def test_hook_cli_malformed_input_is_visible_and_never_echoed(tmp_path):
    command = [sys.executable, "-m", "harness.clients.hooks", "--workspace", str(tmp_path),
               "--client", "codex", "--event"]
    pre = subprocess.run([*command, "PreToolUse"], input="not-json-private-sentinel",
                         capture_output=True, text=True)
    assert pre.returncode == 0
    assert json.loads(pre.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    post = subprocess.run([*command, "PostToolUse"], input="not-json-private-sentinel",
                          capture_output=True, text=True)
    assert post.returncode != 0
    assert "could not validate" in json.loads(post.stdout)["systemMessage"]
    assert "private-sentinel" not in pre.stdout + pre.stderr + post.stdout + post.stderr


@pytest.mark.parametrize('failure', ['input', 'journal'])
def test_codex_stop_cli_errors_keep_failure_exit_code_without_conversation_feedback(tmp_path, failure):
    if failure == 'journal':
        (tmp_path / '.harness').write_text('not-a-directory')
    command = [sys.executable, '-m', 'harness.clients.hooks', '--workspace', str(tmp_path),
               '--client', 'codex', '--event', 'Stop']
    payload = ('not-json-private-sentinel' if failure == 'input' else
               json.dumps({'session_id': 'stop-fixture', 'last_assistant_message': 'private-sentinel'}))
    result = subprocess.run(command, input=payload, capture_output=True, text=True)
    assert result.returncode == 1
    assert json.loads(result.stdout) == {}
    assert 'could not validate' in result.stderr
    assert 'private-sentinel' not in result.stdout + result.stderr


@pytest.mark.parametrize('corruption', ['list', 'welcome', 'missing_fields'])
def test_codex_stop_corrupt_journal_structure_is_failed_without_payload_or_continuation(tmp_path, corruption):
    event(tmp_path, 'SessionStart')
    from harness.persistence import connect_local_state
    with connect_local_state(tmp_path / '.harness/clients/hooks.sqlite3', logical_name='clients/hooks.sqlite3') as db:
        state = json.loads(db.execute('SELECT state FROM sessions').fetchone()[0])
        if corruption == 'list':
            state = ['private-journal-sentinel']
        elif corruption == 'welcome':
            state['welcome'] = 'private-journal-sentinel'
        else:
            state = {'private': 'private-journal-sentinel'}
        db.execute('UPDATE sessions SET state=?', (json.dumps(state),))
    command = [sys.executable, '-m', 'harness.clients.hooks', '--workspace', str(tmp_path),
               '--client', 'codex', '--event', 'Stop']
    result = subprocess.run(command, input=json.dumps({
        'session_id': 'session-one', 'last_assistant_message': 'private-answer-sentinel'}),
        capture_output=True, text=True)
    assert result.returncode == 1
    assert json.loads(result.stdout) == {}
    expected = {'list': 'AttributeError', 'welcome': 'TypeError', 'missing_fields': 'KeyError'}
    assert result.stderr == f'Data Explorer Stop hook failed ({expected[corruption]}).\n'
    assert 'sentinel' not in result.stdout + result.stderr


def test_exported_commands_ignore_workspace_python_shadowing(tmp_path, monkeypatch):
    export_profiles(tmp_path)
    (tmp_path / "harness.py").write_text('raise RuntimeError("workspace-shadow-was-imported")\n')
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    config = tomllib.loads((tmp_path / ".codex/config.toml").read_text())
    server = config["mcp_servers"]["harness"]
    command = [server["command"], *server["args"][:-1], "--help"]
    process = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert process.returncode == 0 and "capabilities" in process.stdout
    hooks = json.loads((tmp_path / ".claude/settings.json").read_text())["hooks"]
    command = shlex.split(hooks["SessionStart"][0]["hooks"][0]["command"])
    process = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True,
                             input='{"session_id":"isolation-check","hook_event_name":"SessionStart"}')
    assert process.returncode == 0
    assert "not yet verified" in json.loads(process.stdout)["hookSpecificOutput"]["additionalContext"]


def test_session_restart_invalidates_prior_connection_receipt(tmp_path):
    capabilities(tmp_path)
    event(tmp_path, "SessionStart", source="resume")
    denied = event(tmp_path, "PreToolUse", tool_name="mcp__harness__harness_execute",
                   tool_input={"name": "graph.query", "arguments": {}})
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_hooks_require_capabilities_and_mutation_idempotence(tmp_path, client):
    inputs = {"name": "metadata.register", "arguments": {}}
    kwargs = {"tool_name": "mcp__harness__harness_execute", "tool_input": inputs, "client": client}
    denied = event(tmp_path, "PreToolUse", **kwargs)
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    capabilities(tmp_path, client=client)
    denied = event(tmp_path, "PreToolUse", **kwargs)
    assert "idempotency_key" in denied["hookSpecificOutput"]["permissionDecisionReason"]
    inputs["idempotency_key"] = "same-operation"
    assert event(tmp_path, "PreToolUse", **kwargs) == {}
    assert event(tmp_path, "PreToolUse", client=client, tool_name="mcp__unrelated__harness_execute") == {}


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_proof_receipts_preserve_client_specific_stop_behavior(tmp_path, client):
    executed(tmp_path, client=client)
    first = event(tmp_path, "Stop", client=client, last_assistant_message="run_id: " + "a" * 32)
    assert first == {} if client == 'codex' else first['decision'] == 'block'
    assert event(tmp_path, "Stop", client=client, last_assistant_message="Done.") == {}
    event(tmp_path, "UserPromptSubmit", client=client)
    assert event(tmp_path, "Stop", client=client, last_assistant_message="A general answer.") == {}
    executed(tmp_path, client=client)
    assert event(tmp_path, "Stop", client=client, last_assistant_message="Les sources vérifiées étayent la conclusion.") == {}
    exposed = event(tmp_path, "Stop", client=client, last_assistant_message="a" * 32 + " " + "b" * 32)
    if client == 'codex':
        assert exposed == {}
        with sqlite3.connect(tmp_path / '.harness/clients/hooks.sqlite3') as db:
            state = json.loads(db.execute('SELECT state FROM sessions').fetchone()[0])
        assert 'internal_identifiers_exposed' in state['final_review']['findings']
    else:
        assert exposed['decision'] == 'block'
    assert event(tmp_path, "Stop", client=client, stop_hook_active=True) == {}


def test_codex_turn_identifier_does_not_reset_each_event(tmp_path):
    capabilities(tmp_path, turn_id="turn-one")
    executed(tmp_path, turn_id="turn-one")
    assert event(tmp_path, "Stop", turn_id="turn-one", last_assistant_message="run_id: " + "a" * 32) == {}
    with sqlite3.connect(tmp_path / '.harness/clients/hooks.sqlite3') as db:
        state = json.loads(db.execute('SELECT state FROM sessions').fetchone()[0])
    assert 'internal_identifiers_exposed' in state['final_review']['findings']
    assert len(state['receipts']) == 1
    assert event(tmp_path, "Stop", turn_id="turn-one") == {}
    assert event(tmp_path, "Stop", turn_id="turn-two") == {}


def test_client_and_session_isolation_and_no_sensitive_journal(tmp_path):
    executed(tmp_path, client="claude", session="private-session")
    assert event(tmp_path, "Stop", client="codex", session="private-session") == {}
    assert event(tmp_path, "Stop", client="claude", session="different-session") == {}
    content = (tmp_path / ".harness/clients/hooks.sqlite3").read_bytes()
    for forbidden in (b"private-session", b"must-not-be-stored", b"private query", b"password"):
        assert forbidden not in content


def test_mcp_failure_never_sets_connection_ready(tmp_path):
    capabilities(tmp_path)
    event(tmp_path, "PostToolUse", tool_name="mcp__harness__harness_capabilities",
          tool_response={"isError": True, "content": [{"type": "text", "text": "secret-error"}]})
    denied = event(tmp_path, "PreToolUse", tool_name="mcp__harness__harness_execute",
                   tool_input={"name": "graph.query", "arguments": {}})
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    with sqlite3.connect(tmp_path / ".harness/clients/hooks.sqlite3") as db:
        state = json.loads(db.execute("SELECT state FROM sessions").fetchone()[0])
        assert state["connected"] is False
    assert event(tmp_path, "Stop", last_assistant_message="All checks passed.") == {}
    with sqlite3.connect(tmp_path / '.harness/clients/hooks.sqlite3') as db:
        state = json.loads(db.execute('SELECT state FROM sessions').fetchone()[0])
    assert 'failure_unacknowledged' in state['final_review']['findings']


def test_failed_execution_requires_honest_reporting(tmp_path):
    post = executed(tmp_path, ok=False)
    assert 'execution failed' in post['hookSpecificOutput']['additionalContext']
    assert event(tmp_path, "Stop", last_assistant_message="Everything passed.") == {}
    with sqlite3.connect(tmp_path / '.harness/clients/hooks.sqlite3') as db:
        state = json.loads(db.execute('SELECT state FROM sessions').fetchone()[0])
    assert 'failure_unacknowledged' in state['final_review']['findings']
    event(tmp_path, "UserPromptSubmit")
    executed(tmp_path, ok=False)
    assert event(tmp_path, "Stop", last_assistant_message="La mesure a échoué ; résultat indisponible.") == {}


def test_concurrent_hook_events_are_serialized(tmp_path):
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda n: event(tmp_path, "SessionStart", session=f"session-{n}"), range(20)))
    assert len(results) == 20
    with sqlite3.connect(tmp_path / ".harness/clients/hooks.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM sessions").fetchone()[0] == 20
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == 20


def test_partial_file_write_rolls_back(tmp_path, monkeypatch):
    export_profiles(tmp_path)
    before = snapshot(tmp_path)
    import harness.clients.export as module
    actual = module.os.replace
    count = 0

    def fail_once(source, target):
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("simulated filesystem error")
        return actual(source, target)

    monkeypatch.setattr(module.os, "replace", fail_once)
    with pytest.raises(OSError):
        export_profiles(tmp_path, mcp_url="http://127.0.0.1:8012/mcp")
    assert snapshot(tmp_path) == before


def test_sequential_single_client_exports_keep_manifest_ownership(tmp_path):
    export_profiles(tmp_path, "claude")
    export_profiles(tmp_path, "codex")
    assert ".claude/settings.json" in json.loads((tmp_path / MANIFEST).read_text())["files"]
    assert export_profiles(tmp_path, "both")["changed"] == []


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_real_local_mcp_envelopes_drive_hooks(tmp_path, client):
    mcp = pytest.importorskip("mcp")
    from mcp.client.stdio import stdio_client

    async def exercise():
        parameters = mcp.StdioServerParameters(
            command=sys.executable, args=["-m", "harness", "--workspace", str(tmp_path), "mcp"])
        async with stdio_client(parameters) as (reader, writer):
            async with mcp.ClientSession(reader, writer) as session:
                await session.initialize()
                response = await session.call_tool("harness_capabilities")
                assert response.isError is False
                discovery = event(tmp_path, "PostToolUse", client=client,
                                  tool_name="mcp__harness__harness_capabilities",
                                  tool_response=response.model_dump(mode="json"))
                text = discovery['hookSpecificOutput']['additionalContext']
                assert 'data_investigate avec measure="never"' in text
                assert 'data_query' in text and 'execute_sql' not in text
                arguments = {"name": "repository.list", "arguments": {"limit": 2}}
                assert event(tmp_path, "PreToolUse", client=client, tool_name="mcp__harness__harness_execute",
                             tool_input=arguments) == {}
                response = await session.call_tool("harness_execute", arguments)
                assert response.isError is False
                assert event(tmp_path, "PostToolUse", client=client, tool_name="mcp__harness__harness_execute",
                             tool_response=response.model_dump(mode="json")) == {}
                assert event(tmp_path, "Stop", client=client, last_assistant_message="Les fichiers exposés ont été consultés.") == {}
                stopped = event(tmp_path, "Stop", client=client,
                                last_assistant_message="run_id: " + "a" * 32)
                assert stopped == {} if client == 'codex' else stopped['decision'] == 'block'

    asyncio.run(exercise())


def test_export_rollback_restores_user_bytes_and_modes(tmp_path):
    workspace, private = tmp_path / "workspace", tmp_path / "private"
    workspace.mkdir()
    private.mkdir(mode=0o700)
    original = workspace / "AGENTS.md"
    original.write_bytes(b"User instructions.\r\n")
    original.chmod(0o640)
    before = snapshot(workspace)
    backup = private / "export-backup.json"
    export_profiles(workspace, rollback_snapshot=backup)
    assert backup.stat().st_mode & 0o777 == 0o600
    assert original.read_bytes().startswith(before["AGENTS.md"])
    result = rollback_profiles(workspace, backup)
    assert result["ok"] and "AGENTS.md" in result["restored"]
    assert snapshot(workspace) == before
    assert original.stat().st_mode & 0o777 == 0o640
    assert rollback_profiles(workspace, backup)["restored"] == []


def test_upgrade_rollback_refuses_all_if_one_user_edit(tmp_path):
    workspace, private = tmp_path / "workspace", tmp_path / "private"
    private.mkdir(mode=0o700)
    export_profiles(workspace)
    backup = private / "export-backup.json"
    export_profiles(workspace, mcp_url="http://localhost:8123/mcp", rollback_snapshot=backup)
    changed = workspace / ".mcp.json"
    changed.write_text(changed.read_text() + "\n")
    before = snapshot(workspace)
    with pytest.raises(ExportConflict, match="rollback refused"):
        rollback_profiles(workspace, backup)
    assert snapshot(workspace) == before


def test_failed_export_snapshot_can_be_rolled_back_after_internal_restore(tmp_path, monkeypatch):
    workspace, private = tmp_path / "workspace", tmp_path / "private"
    private.mkdir(mode=0o700)
    export_profiles(workspace)
    before = snapshot(workspace)
    import harness.clients.export as module
    replace = module.os.replace
    count = 0

    def fail_once(source, target):
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("simulated interruption")
        return replace(source, target)

    monkeypatch.setattr(module.os, "replace", fail_once)
    backup = private / "export-backup.json"
    with pytest.raises(OSError):
        export_profiles(workspace, mcp_url="http://localhost:8123/mcp", rollback_snapshot=backup)
    assert backup.exists() and snapshot(workspace) == before
    assert rollback_profiles(workspace, backup)["restored"] == []


def test_rollback_snapshot_requires_private_nonworkspace_location(tmp_path):
    workspace, public = tmp_path / "workspace", tmp_path / "public"
    public.mkdir(mode=0o755)
    with pytest.raises(ExportConflict, match="private"):
        export_profiles(workspace, rollback_snapshot=public / "snapshot.json")
    assert snapshot(workspace) == {}
    with pytest.raises(ExportConflict, match="outside"):
        export_profiles(workspace, rollback_snapshot=workspace / "snapshot.json")
    assert snapshot(workspace) == {}
