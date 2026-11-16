"""Merge only owned configuration, preserving user content and detecting edits."""
from __future__ import annotations

from copy import deepcopy
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile
import tomllib
from urllib.parse import urlsplit

from .policy import PERSONALITY, POLICY, PROCEDURE, ROLES
from .security import (CLAUDE_NATIVE_DENY, codex_permission_matches, codex_permission_value,
                       codex_permissions, profile_boundary)

MANIFEST = ".harness-client-profile.json"
EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")


class ExportConflict(ValueError):
    """A user-owned or locally edited value cannot be replaced safely."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _hash(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _safe_path(root, name):
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts:
        raise ExportConflict("Invalid managed path")
    path = root / relative
    for part in [path, *path.parents]:
        if part == root:
            break
        if part.is_symlink():
            raise ExportConflict(f"Refusing symbolic link in managed path: {name}")
    if path.exists() and not path.is_file():
        raise ExportConflict(f"Managed path is not a file: {name}")
    return path


def _block(current, content, previous, name, comment):
    start, end = (("# BEGIN HARNESS MANAGED", "# END HARNESS MANAGED") if comment
                  else ("<!-- BEGIN HARNESS MANAGED -->", "<!-- END HARNESS MANAGED -->"))
    desired = start + "\n" + content.rstrip() + "\n" + end
    if start in current or end in current:
        if current.count(start) != 1 or current.count(end) != 1:
            raise ExportConflict(f"Malformed managed block: {name}")
        left, right = current.index(start), current.index(end) + len(end)
        old = current[left:right]
        if right <= left or (previous and _hash(old.encode()) != previous.get("block_sha256")):
            raise ExportConflict(f"Edited managed block: {name}")
        if previous is None and old != desired:
            raise ExportConflict(f"Unowned managed block: {name}")
        result = current[:left] + desired + current[right:]
    elif previous:
        raise ExportConflict(f"Managed block was removed: {name}")
    else:
        result = current + ("\n" if current.endswith("\n") else "\n\n" if current else "") + desired + "\n"
    if comment:
        try:
            tomllib.loads(result)
        except tomllib.TOMLDecodeError as exc:
            raise ExportConflict(f"Conflicting TOML configuration: {name}") from exc
    return result, {"kind": "block", "block_sha256": _hash(desired.encode())}


def _parent(document, keys, name):
    node = document
    for key in keys[:-1]:
        node = node.setdefault(key, {})
        if not isinstance(node, dict):
            raise ExportConflict(f"Conflicting JSON configuration: {name}")
    return node, keys[-1]


def _merge_json(current, patches, previous, name):
    try:
        document = json.loads(current) if current else {}
    except ValueError as exc:
        raise ExportConflict(f"Invalid JSON configuration: {name}") from exc
    if not isinstance(document, dict):
        raise ExportConflict(f"Expected JSON object: {name}")
    for patch in (previous or {}).get("owned", []):
        node, key = _parent(document, patch["path"], name)
        if patch.get("append"):
            values = node.get(key)
            if not isinstance(values, list):
                raise ExportConflict(f"Edited managed hook: {name}")
            for item in patch["value"]:
                if values.count(item) != 1:
                    raise ExportConflict(f"Edited or duplicated managed hook: {name}")
                values.remove(item)
        elif node.get(key) != patch["value"]:
            raise ExportConflict(f"Edited managed configuration: {name}")
        else:
            del node[key]
    owned = []
    for patch in patches:
        node, key = _parent(document, patch["path"], name)
        ownership = deepcopy(patch)
        if patch.get("append"):
            values = node.setdefault(key, [])
            if not isinstance(values, list):
                raise ExportConflict(f"Expected hook array: {name}")
            ownership['value'] = []
            for item in patch["value"]:
                if item not in values:
                    values.append(deepcopy(item))
                    ownership['value'].append(deepcopy(item))
        else:
            if key in node and node[key] != patch["value"]:
                raise ExportConflict(f"Existing user configuration: {name}")
            node[key] = deepcopy(patch["value"])
        owned.append(ownership)
    return _json(document), {"kind": "json", "owned": owned}


def _native_permissions(current, mode, previous, name):
    """Place root TOML settings before tables without reformatting user content."""
    start, end = '# BEGIN HARNESS CLIENT PERMISSIONS', '# END HARNESS CLIENT PERMISSIONS'
    owned_hash = (previous or {}).get('native_block_sha256')
    if start in current or end in current:
        if not current.startswith(start + '\n') or current.count(start) != 1 or current.count(end) != 1:
            raise ExportConflict(f'Malformed native permissions block: {name}')
        right = current.index(end) + len(end)
        old = current[:right]
        if owned_hash is None or _hash(old.encode()) != owned_hash:
            raise ExportConflict(f'Edited native permissions block: {name}')
        current = current[right:].removeprefix('\n')
    elif owned_hash:
        raise ExportConflict(f'Native permissions block was removed: {name}')
    values = tomllib.loads(current)
    settings = codex_permissions(mode)
    if any(key in values for key in ('default_permissions', 'permissions')):
        raise ExportConflict('Permission profiles conflict with managed business sandbox settings')
    for key, value in settings.items():
        if key in values and not codex_permission_matches(values[key], value):
            raise ExportConflict(f'Existing user native permissions conflict: {name}')
    # Compatible pre-existing settings remain user-owned. Managed keys are only
    # those absent from the original TOML, so an export cannot seize ownership.
    body = ''.join(f'{key} = {codex_permission_value(value)}\n'
                   for key, value in settings.items() if key not in values)
    block = start + '\n' + body + end
    result = block + '\n' + current
    resolved = tomllib.loads(result)
    if any(not codex_permission_matches(resolved.get(key), value) for key, value in settings.items()):
        raise ExportConflict(f'Native permissions were not applied at the TOML root: {name}')
    return result, _hash(block.encode())


def _profile_files(root, client, python, mcp_url, token_env, profile_mode='business',governance=None):
    from . import git_hooks, playbooks, routing
    policy = POLICY + '\n\n' + profile_boundary(profile_mode,context=governance)
    files = {"AGENTS.md": ("block", policy), "PERSONALITY.md": ("full", PERSONALITY)}
    files.update(git_hooks.profile_files(root, python))
    files.update(routing.profile_files())
    files.update(playbooks.profile_files(client))
    skill = ("---\nname: harness-investigate\ndescription: Explain the Data Explorer investigation procedure "
             "only when the user explicitly asks about this procedure. Do not load for ordinary "
             "data questions; workspace instructions already define the workflow.\n---\n\n" + PROCEDURE)
    files[".agents/skills/harness-investigate/SKILL.md"] = ("full", skill)
    for provider in (("codex", "claude") if client == "both" else (client,)):
        hooks = {}
        for event in EVENTS:
            command = shlex.join([python, "-I", "-m", "harness.clients.hooks", "--workspace", str(root),
                                  "--client", provider, "--event", event])
            entry = {"hooks": [{"type": "command", "command": command, "timeout": 15}]}
            if event == "PostToolUse":
                entry["matcher"] = "mcp__harness__.*"
            hooks[event] = [entry]
        stdio = {"command": python, "args": ["-I", "-m", "harness", "--workspace", str(root), "mcp"]}
        if provider == "codex":
            fields = ({"url": mcp_url, "bearer_token_env_var": token_env} if mcp_url else stdio)
            config = "[mcp_servers.harness]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in fields.items())
            files[".codex/config.toml"] = ("toml", config)
            files[".codex/hooks.json"] = ("json", [
                {"path": ["hooks", event], "value": items, "append": True}
                for event, items in hooks.items()])
            for name, (description, instructions) in ROLES.items():
                values = {"name": name, "description": description, "developer_instructions": instructions}
                files[f".codex/agents/{name}.toml"] = (
                    "full", "".join(f"{key} = {json.dumps(value)}\n" for key, value in values.items()))
        else:
            files["CLAUDE.md"] = ("block", policy)
            config = ({"type": "http", "url": mcp_url,
                       "headers": {"Authorization": f"Bearer ${{{token_env}}}"}} if mcp_url
                      else {"type": "stdio", **stdio})
            files[".mcp.json"] = ("json", [{"path": ["mcpServers", "harness"], "value": config}])
            files[".claude/settings.json"] = ("json", [
                {"path": ["hooks", event], "value": items, "append": True}
                for event, items in hooks.items()])
            if profile_mode == 'business':
                files['.claude/settings.json'][1].extend([
                    {'path': ['permissions', 'deny'], 'value': list(CLAUDE_NATIVE_DENY), 'append': True},
                    {'path': ['permissions', 'disableBypassPermissionsMode'], 'value': 'disable'},
                ])
            files[".claude/skills/harness-investigate/SKILL.md"] = ("full", skill)
            for name, (description, instructions) in ROLES.items():
                files[f".claude/agents/{name}.md"] = (
                    "full", f"---\nname: {name}\ndescription: {description}\nmodel: inherit\n"
                    "tools: mcp__harness__*\n---\n\n"
                    + instructions + "\n")
    from . import governed
    if governed.active(governance):
        files=governed.exported_files(files,governance)
        for name in ('AGENTS.md','CLAUDE.md'):
            if name in files:files[name]=(files[name][0],files[name][1]+'\n\n'+profile_boundary(profile_mode,context=governance))
    return files


def _write_files(root, prepared, expected):
    """Publish a prevalidated set, restoring the prior set on ordinary I/O errors."""
    for name in prepared:
        path = _safe_path(root, name)
        current = path.read_bytes() if path.exists() else None
        if current != expected[name]:
            raise ExportConflict(f"File changed during profile operation: {name}")
    backups, written = {}, []
    with tempfile.TemporaryDirectory(prefix=".harness-export-", dir=root) as stage:
        for index, (content, mode) in enumerate(prepared.values()):
            if content is not None:
                staged = Path(stage) / str(index)
                staged.write_bytes(content)
                staged.chmod(mode)
        try:
            for index, (name, (content, mode)) in enumerate(prepared.items()):
                path = _safe_path(root, name)
                backups[name] = (path.read_bytes(), path.stat().st_mode & 0o777) if path.exists() else None
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(Path(stage) / str(index), path)
                written.append(name)
        except BaseException:
            for name in reversed(written):
                path, backup = root / name, backups[name]
                if backup is None:
                    path.unlink(missing_ok=True)
                else:
                    replacement = Path(stage) / "restore"
                    replacement.write_bytes(backup[0])
                    replacement.chmod(backup[1])
                    os.replace(replacement, path)
            raise


def _save_snapshot(snapshot, root, prepared, expected):
    snapshot = Path(snapshot).absolute()
    if snapshot.resolve().is_relative_to(root):
        raise ExportConflict("Rollback snapshots must be kept outside the client workspace")
    if snapshot.is_symlink() or snapshot.exists():
        raise ExportConflict("Rollback snapshot already exists")
    if not snapshot.parent.is_dir() or snapshot.parent.is_symlink():
        raise ExportConflict("Rollback snapshot requires an existing private directory")
    if os.name != "nt" and snapshot.parent.stat().st_mode & 0o077:
        raise ExportConflict("Rollback snapshot directory must be private (mode 0700)")
    files = {}
    for name, (content, mode) in prepared.items():
        path = _safe_path(root, name)
        before = expected[name]
        files[name] = {
            "before": None if before is None else {
                "content": base64.b64encode(before).decode("ascii"), "mode": path.stat().st_mode & 0o777},
            "after_sha256": _hash(content),
            "after_mode": mode,
        }
    data = _json({"version": 1, "workspace": str(root), "files": files}).encode()
    descriptor = os.open(snapshot, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        snapshot.unlink(missing_ok=True)
        raise


def _export_profiles(workspace, client="both", mcp_url=None, token_env="HARNESS_MCP_TOKEN",
                     python_executable=None, rollback_snapshot=None, profile_mode='business',
                     knowledge_workflow=None,product_permissions=(),agent_role='main',welcome_managed=False):
    """Export a local profile, with all conflicts checked before publishing files.

    Generated sections are owned, user sections are preserved. Each file is
    replaced atomically and an ordinary I/O error rolls back previously replaced
    files. A process/host crash across multiple replacements is detectable through
    the manifest; this is not a filesystem-wide transaction.
    """
    if client not in ("both", "codex", "claude"):
        raise ValueError("client must be both, codex, or claude")
    if type(welcome_managed) is not bool:
        raise ValueError('welcome_managed must be a server-selected boolean')
    profile_boundary(profile_mode)
    if not isinstance(token_env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_env):
        raise ValueError("token_env must be an environment variable name")
    if mcp_url:
        parsed = urlsplit(mcp_url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("MCP URL must be HTTP(S), without credentials, query, or fragment")
        try:
            parsed.port
        except ValueError as exc:
            raise ValueError("MCP URL has an invalid port") from exc
    root = Path(workspace).expanduser().resolve()
    if python_executable is not None and not Path(python_executable).is_absolute():
        raise ValueError("An explicit Python executable must be an absolute target path")
    python = os.path.abspath(python_executable or sys.executable)
    if python_executable is None and not Path(python).is_file():
        raise ValueError("Python executable does not exist")
    root.mkdir(parents=True, exist_ok=True)
    manifest_path = _safe_path(root, MANIFEST)
    old = {"version": 1, "files": {}}
    if manifest_path.exists():
        try:
            old = json.loads(manifest_path.read_text())
            if (old.get("version") != 1 or not isinstance(old.get("files"), dict)
                    or not all(isinstance(v, dict) for v in old["files"].values())):
                raise ValueError()
        except (ValueError, AttributeError) as exc:
            raise ExportConflict("Invalid client profile manifest") from exc
    prepared, expected, entries = {}, {}, deepcopy(old["files"])
    from . import governed
    governance={'knowledge_workflow':knowledge_workflow,'permissions':product_permissions,'role':agent_role,
                'welcome_managed':welcome_managed}
    files=_profile_files(root,client,python,mcp_url,token_env,profile_mode,governance)
    if not governed.active(governance) and governed.PROFILE_FILE in old['files']:
        files[governed.PROFILE_FILE]=('full',_json({'knowledge_workflow':'standalone'}))
    for name, (kind, value) in files.items():
        path = _safe_path(root, name)
        original = path.read_bytes() if path.exists() else None
        current = original.decode("utf-8") if original is not None else ""
        previous = old["files"].get(name)
        if previous and previous.get("kind") != {"toml": "block"}.get(kind, kind):
            raise ExportConflict(f"Inconsistent managed file kind: {name}")
        if kind in ("block", "toml"):
            output, entry = _block(current, value, previous, name, kind == "toml")
            if name == '.codex/config.toml':
                output, entry['native_block_sha256'] = _native_permissions(output, profile_mode, previous, name)
        elif kind == "json":
            output, entry = _merge_json(current, value, previous, name)
        else:
            if (previous and _hash(current.encode()) != previous.get("sha256")) or (
                    previous is None and path.exists() and current != value):
                raise ExportConflict(f"Edited or user-owned file: {name}")
            output, entry = value, {"kind": "full"}
        content = output.encode()
        entries[name] = {**entry, "sha256": _hash(content)}
        mode = 0o700 if name in ('.harness-hooks/git/pre-commit', '.harness-hooks/git/commit-msg') else 0o600
        if content != current.encode() or (mode == 0o700 and path.exists()
                                           and path.stat().st_mode & 0o777 != mode):
            prepared[name] = (content, mode)
            expected[name] = original
    manifest = _json({"version": 1, "files": entries}).encode()
    if not manifest_path.exists() or manifest_path.read_bytes() != manifest:
        prepared[MANIFEST] = (manifest, 0o600)
        expected[MANIFEST] = manifest_path.read_bytes() if manifest_path.exists() else None
    if rollback_snapshot is not None:
        _save_snapshot(rollback_snapshot, root, prepared, expected)
    _write_files(root, prepared, expected)
    return {"ok": True, "workspace": str(root), "client": client,
            "profile_mode": profile_mode,
            "transport": "http" if mcp_url else "stdio", "changed": list(prepared),
            "managed_files": sorted(entries), "manifest": str(manifest_path),
            "connection_verified": False,
            "interpreter_exists_locally": Path(python).is_file(),
            "activation": "Trust the workspace and review hooks in each client before use."}


def export_profiles(workspace, client="both", mcp_url=None, token_env="HARNESS_MCP_TOKEN",
                    python_executable=None, rollback_snapshot=None, profile_mode='business',
                    knowledge_workflow=None,product_permissions=(),agent_role='main',welcome_managed=False):
    """Serialize exports to a workspace; preserve all user-owned configuration."""
    root = Path(workspace).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    lock = root / ".harness-client-profile.lock"
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise ExportConflict("A client profile export is already locked; check the running installer") from exc
    try:
        os.close(descriptor)
        return _export_profiles(root,client,mcp_url,token_env,python_executable,rollback_snapshot,profile_mode,
                                knowledge_workflow,product_permissions,agent_role,welcome_managed)
    finally:
        lock.unlink()


def rollback_profiles(workspace, snapshot):
    """Restore an export's previous files only if all published bytes are unchanged."""
    root = Path(workspace).expanduser().resolve()
    snapshot = Path(snapshot)
    if snapshot.is_symlink():
        raise ExportConflict("Rollback snapshot cannot be a symbolic link")
    try:
        data = json.loads(snapshot.read_bytes())
        if (not isinstance(data, dict) or data.get("version") != 1 or data.get("workspace") != str(root)
                or not isinstance(data.get("files"), dict)):
            raise ValueError()
    except (ValueError, TypeError) as exc:
        raise ExportConflict("Invalid rollback snapshot") from exc
    lock = root / ".harness-client-profile.lock"
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise ExportConflict("A client profile operation is already locked") from exc
    try:
        os.close(descriptor)
        prepared, expected = {}, {}
        for name, item in data["files"].items():
            path = _safe_path(root, name)
            current = path.read_bytes() if path.exists() else None
            if (not isinstance(item, dict) or not isinstance(item.get("after_sha256"), str)
                    or not re.fullmatch(r"[a-f0-9]{64}", item["after_sha256"])
                    or "before" not in item or type(item.get("after_mode")) is not int
                    or not 0 <= item["after_mode"] <= 0o777):
                raise ExportConflict("Invalid rollback file metadata")
            before = item.get("before")
            if before is None:
                content, mode = None, 0o600
            else:
                try:
                    mode = before["mode"]
                    if type(mode) is not int or not 0 <= mode <= 0o777:
                        raise ValueError()
                    content = base64.b64decode(before["content"], validate=True)
                except (ValueError, KeyError, TypeError) as exc:
                    raise ExportConflict("Invalid rollback content") from exc
            current_mode = path.stat().st_mode & 0o777 if current is not None else None
            # An interrupted export may already have restored some or all files.
            if current == content and (current is None or current_mode == mode):
                continue
            if (current is None or _hash(current) != item["after_sha256"]
                    or current_mode != item["after_mode"]):
                raise ExportConflict(f"File changed since export; rollback refused: {name}")
            prepared[name], expected[name] = (content, mode), current
        _write_files(root, prepared, expected)
        return {"ok": True, "workspace": str(root), "restored": list(prepared)}
    finally:
        lock.unlink()
