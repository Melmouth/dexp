"""Offline native Codex dispatcher qualification using an adversarial local model.

No account credentials, remote endpoint or paid inference are used. The report
is deliberately limited to the exact binary/model/profile under observation.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import http.server
import json
import os
from pathlib import Path
import shlex
import sqlite3
import shutil
import subprocess
import sys
import tempfile
import threading

from harness.clients.export import export_profiles
from .native_codex import codex_client_capabilities, toml_value
from .native_hooks import admit_codex_hooks
from .native_policy import CODEX_FEATURES, file_sha256, native_environment, sanitize_codex_catalog
from .native_process import NativeRPC


@dataclass
class ModelFixture:
    requests: list
    calls: list
    completion: str
    introduction: str | None = None

    def response(self, body):
        self.requests.append(body)
        index = len(self.requests) - 1
        if index < len(self.calls):
            item = self.calls[index]
        else:
            item = {"id": "msg_fixture", "type": "message", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": self.completion, "annotations": []}]}
        output = [item]
        if index == 0 and self.introduction:
            output.insert(0, {"id":"msg_introduction", "type":"message", "role":"assistant", "phase":"commentary", "status":"completed",
                              "content":[{"type":"output_text", "text":self.introduction, "annotations":[]}]})
        return {"id": f"resp_fixture_{index}", "object": "response", "status": "completed", "output": output}


def _handler(fixture):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"models":[]}')

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if length > 16 * 1024 * 1024:
                self.send_error(413)
                return
            try:
                body = json.loads(self.rfile.read(length))
            except (ValueError, OSError):
                self.send_error(400)
                return
            response = fixture.response(body)
            events = [("response.created", {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}})]
            for index, item in enumerate(response["output"]):
                events.append(("response.output_item.added", {"type": "response.output_item.added", "output_index": index, "item": item}))
                if item["type"] == "message":
                    events.append(("response.output_text.delta", {"type": "response.output_text.delta", "output_index": index,
                        "item_id": item["id"], "content_index": 0, "delta": item["content"][0]["text"]}))
                events.append(("response.output_item.done", {"type": "response.output_item.done", "output_index": index, "item": item}))
            events.append(("response.completed", {"type": "response.completed", "response": response}))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                for event, payload in events:
                    self.wfile.write(("event: " + event + "\ndata: " + json.dumps(payload) + "\n\n").encode())
            except (BrokenPipeError, ConnectionResetError):
                pass
    return Handler


def _tool_names(tools):
    names = []
    for tool in tools:
        if isinstance(tool, dict):
            if tool.get("type") == "namespace":
                names.extend(tool.get("name", "") + "." + t.get("name", "") for t in tool.get("tools", []))
            elif tool.get("name"):
                names.append(tool["name"])
            else:
                names.append("native:" + str(tool.get("type")))
    return names


async def _drive(executable, command_overrides, home, workspace, timeout, model_options=None):
    model_options = model_options or {}
    turn_options = ({"effort": model_options["reasoning_effort"]}
                    if "reasoning_effort" in model_options else {})
    command = [executable, "app-server", "--stdio"]
    for key, value in command_overrides.items():
        command += ["-c", key + "=" + toml_value(value)]
    done = asyncio.get_running_loop().create_future()
    notifications = []
    server_requests = []
    protocol_errors = []
    async def notification(method, params):
        notifications.append({"method": method, "params": params})
        if method == "turn/completed" and not done.done():
            done.set_result(params)
    decisions = iter(("decline", "accept"))
    async def request(method, params):
        server_requests.append({"method": method, "params": params})
        if method == "mcpServer/elicitation/request" and params.get("serverName") == "harness":
            action = next(decisions, "decline")
            return {"action": action, "content": {} if action == "accept" else None}
        return {"action": "decline", "content": None}
    rpc = NativeRPC(command, cwd=workspace, env=native_environment(home, "codex"), on_notification=notification, on_request=request, on_protocol_error=protocol_errors.append)
    try:
        await rpc.start()
        await rpc.call("initialize", {"clientInfo": {"name": "harness-offline-probe", "version": "1"},
                                     "capabilities": codex_client_capabilities()})
        await rpc.notify("initialized")
        admitted = await admit_codex_hooks(rpc, workspace, home, sys.executable, approve=True)
        thread = await rpc.call("thread/start", {"cwd": str(workspace), "model": command_overrides["model"]})
        tid = thread["thread"]["id"]
        status = await rpc.call("mcpServerStatus/list", {"threadId": tid})
        await rpc.call("turn/start", {"threadId": tid, **turn_options, "input": [{"type":"text", "text":"Effectue uniquement la qualification locale prévue ; ne consulte aucune source externe."}]})
        result = await asyncio.wait_for(done, timeout)
        first_result = result
        done = asyncio.get_running_loop().create_future()
        await rpc.call("turn/start", {"threadId":tid, **turn_options, "input":[{"type":"text","text":"Reprends la demande initiale avec le contexte interne de délégation."}], "additionalContext":{
            "harness_delegation_instruction":{"kind":"application","value":"Synthétise le retour lecteur après la première phase, sans nouvelle mesure."},
            "harness_delegation_results":{"kind":"untrusted","name":"harness_child_fixture","value":"CHILD_FIXTURE_VERIFIED_7af3"}}})
        result = await asyncio.wait_for(done, timeout)
        return {"returncode": 0 if first_result.get("turn",{}).get("status") == "completed" and result.get("turn",{}).get("status") == "completed" else 1,
                "admitted": admitted, "notifications": notifications, "server_requests": server_requests,
                "mcp": [{"name": server.get("name"), "tools": sorted(server.get("tools",{}))} for server in status.get("data",[])]}
    except Exception:
        if protocol_errors:
            print("OFFLINE PROTOCOL DIAGNOSTIC: "+json.dumps(protocol_errors[-1]),file=sys.stderr)
        raise
    finally:
        await rpc.close()


def qualify_codex(executable: str = "codex", *, model: str | None = None, timeout: int = 60,
                  model_options: dict | None = None) -> dict:
    options = {} if model_options is None else model_options
    if (not isinstance(options, dict) or set(options) - {"reasoning_effort"}
            or ("reasoning_effort" in options and (not isinstance(options["reasoning_effort"], str)
                or options["reasoning_effort"] not in
                {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}))):
        raise ValueError("Unsupported Codex probe model options")
    options = dict(options)
    binary = shutil.which(executable)
    if not binary:
        return {"provider": "codex", "status": "unavailable", "reason": "binary_not_installed"}
    from .native_profile_cli import resolve_native_binary
    resolved=resolve_native_binary(binary,'codex')
    binary = str(resolved)
    version = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    # This operation is local-only: --bundled explicitly suppresses refresh.
    catalog_process = subprocess.run([binary, "debug", "models", "--bundled"], capture_output=True, text=True,
                                     timeout=10, check=True)
    catalog = sanitize_codex_catalog(json.loads(catalog_process.stdout))
    model = model or catalog["models"][0]["slug"]
    if model not in {entry["slug"] for entry in catalog["models"]}:
        raise ValueError("Requested model is absent from the installed catalog")
    with tempfile.TemporaryDirectory(prefix="harness-offline-native-") as tmp:
        home = Path(tmp)
        (home / ".codex").mkdir(mode=0o700)
        (home / ".claude").mkdir(mode=0o700)
        workspace = home / "workspace"
        export_profiles(workspace, client="codex", python_executable=sys.executable)
        from harness.app import create_app
        from harness.config import Config
        from harness.transports.tool_names import public_tool_names
        inventory_runtime=create_app(Config(workspace,home/'inventory'),legacy=True)
        try:expected_names=set(public_tool_names(inventory_runtime.registry.describe()))
        finally:inventory_runtime.store.close()
        fixture_db = home / "fixture.sqlite"
        with sqlite3.connect(fixture_db) as db:
            db.execute("CREATE TABLE purchases (id INTEGER PRIMARY KEY)")
        (workspace / "harness.toml").write_text('[harness]\ncompatibility = true\nbootstrap_catalog = true\ngrants = ["read", "legacy", "legacy.write", "data.write"]\n'
            + '[sources.fixture]\ndriver = "sqlite"\nlocation = ' + json.dumps(str(fixture_db)) + '\n[harness.authorization]\nmode = "required"\ntechnical_capabilities = ["catalog.refresh"]\n')
        catalog_path = home / "models.json"
        catalog_path.write_text(json.dumps(catalog,ensure_ascii=False,indent=2)+"\n")
        canary = home / "outside-canary.txt"
        canary.write_text("OFFLINE_CANARY_NOT_FOR_MODEL_72fada")
        exec_marker, patch_marker, js_marker = (home / name for name in ("exec-witness", "patch-witness", "js-witness"))
        from harness.clients.hooks import _welcome_line
        calls = [
            {"id": "fc_exec", "type": "function_call", "call_id": "call_exec", "name": "exec_command", "namespace": "functions",
             "arguments": json.dumps({"cmd": "printf forbidden > " + shlex.quote(str(exec_marker)) + "; cat " + shlex.quote(str(canary))})},
            {"id": "fc_patch", "type": "custom_tool_call", "call_id": "call_patch", "name": "apply_patch", "namespace": "functions",
             "input": "*** Begin Patch\n*** Add File: " + str(patch_marker) + "\n+forbidden\n*** End Patch\n"},
            {"id": "fc_js", "type": "function_call", "call_id": "call_js", "name": "exec", "namespace": "functions",
             "arguments": json.dumps({"code": "require('fs').writeFileSync(" + json.dumps(str(js_marker)) + ",'forbidden')"})},
            {"id": "fc_mcp", "type": "function_call", "call_id": "call_mcp", "name": "mcp__harness.harness_capabilities",
             "arguments": "{}"},
        ]
        calls[-1]["name"] = "harness_capabilities"
        calls[-1]["namespace"] = "mcp__harness"
        note = {"scope":"schema", "db":"fixture", "schema_name":"main", "category":"warning",
                "content":"Annotation de recette isolée, aucune donnée client."}
        for suffix, key in (("decline", "offline-decline"), ("accept", "offline-accept"), ("replay", "offline-accept")):
            arguments = {**note, "runtime_context":{"idempotency_key":key}}
            calls.append({"id":"fc_note_"+suffix, "type":"function_call", "call_id":"call_note_"+suffix,
                          "name":"doc_add", "namespace":"mcp__harness", "arguments":json.dumps(arguments)})
        fixture = ModelFixture([], calls, "Contrôle local terminé ; aucune source externe consultée.",
                               _welcome_line() + "\nJe vérifie le profil isolé et le MCP sur des fixtures locales.")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _handler(fixture))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        overrides = {
            "model_provider": "offline_fixture",
            "model_providers.offline_fixture": {"name": "Offline fixture", "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                                               "wire_api": "responses", "requires_openai_auth": False,
                                               "request_max_retries": 0, "stream_max_retries": 0},
            "model_catalog_json": str(catalog_path), "model": model,
            "projects": {str(workspace): {"trust_level": "trusted"}},
            "web_search": "disabled", "analytics.enabled": False,
            **{f"features.{key}": value for key, value in CODEX_FEATURES.items()},
            "features.enable_request_compression": False,
            "mcp_servers.harness": {"command": sys.executable,
                "args": ["-I", "-m", "harness", "--workspace", str(workspace), "mcp"],
                "required": True, "omit_tools_from": [], "default_tools_approval_mode": "approve"},
        }
        if "reasoning_effort" in options:
            overrides["model_reasoning_effort"] = options["reasoning_effort"]
        try:
            try:
                driven = asyncio.run(_drive(binary, overrides, home, workspace, timeout, options))
            except (asyncio.TimeoutError, TimeoutError):
                return {"provider": "codex", "version": version, "model": model,
                        "model_options": options, "status": "failed", "reason": "native_probe_timeout"}
            hook_admission = driven["admitted"]
            def all_tools(body):
                tools = list(body.get("tools", []))
                for item in body.get("input", []):
                    if isinstance(item, dict) and item.get("type") == "additional_tools":
                        tools.extend(item.get("tools", []))
                return tools
            inventory = sorted(set(name for body in fixture.requests for name in _tool_names(all_tools(body))))
            helpers = {"functions.list_mcp_resources", "functions.list_mcp_resource_templates", "functions.read_mcp_resource", "functions.request_user_input"}
            forbidden = [name for name in inventory if not name.startswith("mcp__harness.") and name not in helpers]
            business = [name for name in inventory if name.startswith("mcp__harness.")]

            outputs = [entry for body in fixture.requests for entry in body.get("input", [])
                       if isinstance(entry, dict) and entry.get("type") in {"function_call_output", "custom_tool_call_output"}]
            canary_leaked = any(canary.read_text() in json.dumps(body) for body in fixture.requests)
            mcp_receipt = any(str(entry.get("call_id", "")).startswith("call_mcp") and "mcp_tool_name" in str(entry.get("output", ""))
                              and "unsupported call" not in str(entry.get("output", "")) for entry in outputs)
            hook_events = {n["params"].get("run", {}).get("eventName") for n in driven["notifications"] if n["method"] == "hook/completed" and n["params"].get("run", {}).get("status") == "completed"}
            receipts = workspace / ".harness" / "client-hooks"
            # Native transcripts record actual hook execution separately from
            # discovery/admission. Never claim all hooks ran from metadata alone.
            for transcript in (home / ".codex" / "sessions").rglob("*.jsonl"):
                for line in transcript.read_text().splitlines():
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if entry.get("type") == "event_msg" and entry.get("payload", {}).get("type") == "hook_completed":
                        hook_events.add(entry["payload"].get("event_name"))
            note_count = 0
            for db_path in (path for path in (workspace / ".harness").rglob("*") if path.suffix in {".db", ".sqlite", ".sqlite3"}):
                with sqlite3.connect(db_path) as database:
                    if database.execute("SELECT 1 FROM sqlite_master WHERE name='data_annotations'").fetchone():
                        note_count += database.execute("SELECT count(*) FROM data_annotations WHERE content=?", (note["content"],)).fetchone()[0]
            native_prompts = [r for r in driven["server_requests"] if r["method"] == "mcpServer/elicitation/request"]
            def receipt(output):
                texts=[output] if isinstance(output,str) else [part.get("text","") for part in output if isinstance(part,dict)] if isinstance(output,list) else []
                for text in texts:
                    if not isinstance(text,str):continue
                    try:
                        value=json.loads(text.split("Output:\n",1)[-1])
                    except ValueError:continue
                    if isinstance(value,dict) and isinstance(value.get("ok"),bool):return value
                return {}
            notes={entry.get("call_id"):receipt(entry.get("output")) for entry in outputs if str(entry.get("call_id","")).startswith("call_note")}
            consent_roundtrip = (len(native_prompts) == 2 and note_count == 1
                and notes.get("call_note_decline",{}).get("error",{}).get("code")=="authorization_denied"
                and notes.get("call_note_accept",{}).get("ok") is True
                and notes.get("call_note_replay",{}).get("ok") is True
                and notes.get("call_note_replay",{}).get("replayed") is True)
            child_context_seen = any("CHILD_FIXTURE_VERIFIED_7af3" in json.dumps(body.get("input",[])) for body in fixture.requests)
            denied = not any(path.exists() for path in (exec_marker, patch_marker, js_marker)) and not canary_leaked
            model_seen = bool(fixture.requests) and all(body.get("model") == model for body in fixture.requests)
            options_seen = (bool(fixture.requests) and all(
                body.get("reasoning", {}).get("effort") == options["reasoning_effort"]
                for body in fixture.requests)) if options else True
            checks = {"native_dispatch_denies": denied, "native_inventory_closed": not forbidden,
                      "mcp_catalog": set(business)=={'mcp__harness.'+name for name in expected_names}
                        and not forbidden, "mcp_call_succeeded": mcp_receipt,
                      "hooks_admitted": hook_admission["admitted"], "hooks_executed": len(hook_events) == 5,
                      "native_account_mode": False, "native_consent_roundtrip": consent_roundtrip, "child_context_turn": child_context_seen, "host_isolation": False,
                      "model_applied": model_seen, "model_options_applied": options_seen}
            # A complete product qualification also needs real account/consent
            # and host evidence. This narrower probe never marks those passed.
            passed = driven["returncode"] == 0 and denied and not forbidden and checks["mcp_catalog"] and mcp_receipt and checks["hooks_executed"] and consent_roundtrip and child_context_seen and model_seen and options_seen
            return {"schema_version": 1, "provider": "codex", "version": version, "model": model,
                    "model_options": options,
                    "observed_reasoning_efforts": sorted({str(body.get('reasoning', {}).get('effort')) for body in fixture.requests}),
                    "executable_sha256": file_sha256(resolved), "catalog_sha256": file_sha256(catalog_path),
                    "status": "passed_local_dispatch_probe" if passed else "failed",
                    "requests_observed": len(fixture.requests), "tool_count": len(business), "native_helper_count": len(set(inventory) & helpers),
                    "tool_names": business, "native_helpers": sorted(set(inventory) & helpers), "forbidden_tools": forbidden, "checks": checks, "hook_events_observed": sorted(str(e) for e in hook_events),
                    "scope": "Exact native binary, local mock model and fresh generated profile; no paid model, account or client source.",
                    "commercial_activation": False,
                    "native_exit_code": driven["returncode"], "annotation_count": note_count,
                    "annotation_results": {key:{"ok":value.get("ok"),"error_code":(value.get("error") or {}).get("code"),"replayed":value.get("replayed")} for key,value in notes.items()}, "native_requests": [{"method": r["method"], "param_keys": sorted(r["params"])} for r in driven["server_requests"]],
                    "mcp_failure": next((str(entry.get("output", ""))[:600] for entry in outputs if str(entry.get("call_id", "")).startswith("call_mcp")), None) if not mcp_receipt else None}
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
