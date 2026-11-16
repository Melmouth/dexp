"""Closed native-worker policy, independent of model and business domain.

The model catalog is an administrator-owned capability catalog. Removing tools
from the prompt is not by itself proof: native_probe drives the real dispatcher.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Mapping

from harness.clients.security import business_approval_policy


class ProviderAdmissionError(RuntimeError):
    """Public errors contain stable categories, never native payloads or paths."""

    def __init__(self, code: str, message: str = "Le moteur n'est pas disponible dans ce profil."):
        self.code = code
        super().__init__(message)


CODEX_FEATURES = {
    "shell_tool": False,
    "apps": False,
    "plugins": False,
    "remote_plugin": False,
    "browser_use": False,
    "computer_use": False,
    "image_generation": False,
    "view_image": False,
    "multi_agent": False,
    "multi_agent_v2": False,
    "sleep_tool": False,
    "memories": False,
    "goals": False,
    "code_mode_host": False,
    "code_mode": False,
    "code_mode_only": False,
    "shell_snapshot": False,
    "skill_search": False,
    "hooks": True,
}

CLAUDE_DENIED_TOOLS = (
    "Bash", "PowerShell", "Write", "Edit", "MultiEdit", "NotebookEdit",
    "Read", "Glob", "Grep", "LS", "WebFetch", "WebSearch", "Computer", "Agent",
    "Task", "Skill", "ToolSearch", "NotebookRead",
)

# Deliberately exclude all credentials/proxy/API/model settings inherited from
# the operator process. Per-worker credentials are provisioned by native login.
_SAFE_ENV = frozenset({"PATH", "LANG", "LC_ALL", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR"})
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,256}\Z")


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def checked_file(path: Path, *, digest: str | None = None, maximum: int = 16 * 1024 * 1024) -> Path:
    path = Path(path)
    if (not path.is_absolute() or path.is_symlink() or path.resolve() != path
            or not path.is_file() or path.stat().st_size > maximum):
        raise ProviderAdmissionError("unsafe_profile_asset")
    # Reject writable-by-group/world profiles and executables. A path to an
    # executable owned by the service operator is not model-supplied authority.
    if path.stat().st_mode & 0o022:
        raise ProviderAdmissionError("unprotected_profile_asset")
    if digest is not None and file_sha256(path) != digest:
        raise ProviderAdmissionError("profile_asset_changed")
    return path


def sanitize_codex_catalog(document: Mapping) -> dict:
    if not isinstance(document, Mapping) or not isinstance(document.get("models"), list) or not document["models"]:
        raise ProviderAdmissionError("invalid_model_catalog")
    result = deepcopy(dict(document))
    seen = set()
    for model in result["models"]:
        if not isinstance(model, dict) or not isinstance(model.get("slug"), str) or model["slug"] in seen:
            raise ProviderAdmissionError("invalid_model_catalog")
        seen.add(model["slug"])
        # Public Codex model_catalog_json supports these optional capability
        # fields; exact binaries/model entries must be probed before admission.
        model["apply_patch_tool_type"] = None
        model["experimental_supported_tools"] = []
        model["node_repl_disabled"] = True
        model["tool_mode"] = "direct"
        model["supports_search_tool"] = False
        model["multi_agent_version"] = None
    return result


def verify_codex_catalog(document: Mapping, model: str) -> None:
    if sanitize_codex_catalog(document) != document:
        raise ProviderAdmissionError("native_tools_not_closed")
    if model not in {entry["slug"] for entry in document["models"]}:
        raise ProviderAdmissionError("model_not_qualified")


def codex_overrides(catalog: Path, *, model: str, mcp_url: str | None = None,
                    mcp_token_env: str = "HARNESS_WORKER_MCP_TOKEN") -> dict:
    result = {
        "model": model,
        "model_catalog_json": str(catalog),
        "sandbox_mode": "read-only",
        "approval_policy": business_approval_policy(),
        "approvals_reviewer": "user",
        "web_search": "disabled",
        "analytics.enabled": False,
        "check_for_update_on_startup": False,
        **{f"features.{name}": value for name, value in CODEX_FEATURES.items()},
    }
    if mcp_url is not None:
        if (not mcp_url.startswith(("https://", "http://127.0.0.1:", "http://localhost:"))
                or "@" in mcp_url or "?" in mcp_url or "#" in mcp_url
                or not _IDENTIFIER.fullmatch(mcp_token_env)):
            raise ProviderAdmissionError("invalid_mcp_endpoint")
        result["mcp_servers.harness"] = {
            "url": mcp_url, "bearer_token_env_var": mcp_token_env,
            "required": True, "startup_timeout_sec": 20, "default_tools_approval_mode": "approve",
        }
    return result


def native_environment(home: Path, provider: str, base: Mapping[str, str] | None = None,
                       *, mcp_token: str | None = None) -> dict[str, str]:
    if provider not in {"codex", "claude"}:
        raise ProviderAdmissionError("unknown_provider")
    base = os.environ if base is None else base
    result = {key: value for key, value in base.items() if key in _SAFE_ENV and isinstance(value, str)}
    result["PATH"] = result.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    result["HOME"] = str(home)
    result["LANG"] = "C.UTF-8"
    result["CODEX_HOME"] = str(home / ".codex")
    result["CLAUDE_CONFIG_DIR"] = str(home / ".claude")
    result["DISABLE_TELEMETRY"] = "1"
    result["DISABLE_ERROR_REPORTING"] = "1"
    result["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    if mcp_token is not None:
        if not isinstance(mcp_token, str) or not mcp_token or len(mcp_token) > 8192 or "\n" in mcp_token:
            raise ProviderAdmissionError("invalid_mcp_identity")
        result["HARNESS_WORKER_MCP_TOKEN"] = mcp_token
    return result


def worker_home(root: Path, binding: Mapping) -> Path:
    if binding.get("execution_path") != "remote":
        raise ProviderAdmissionError("local_fallback_forbidden")
    keys = ("user_id", "workspace_id", "provider", "account_id")
    values = []
    for key in keys:
        value = binding.get(key)
        if not isinstance(value, str) or not value or len(value) > 512:
            raise ProviderAdmissionError("invalid_worker_binding")
        values.append(value)
    if binding["provider"] not in {"codex", "claude"}:
        raise ProviderAdmissionError("unknown_provider")
    root = Path(root)
    if not root.is_absolute() or root.is_symlink() or root.resolve() != root:
        raise ProviderAdmissionError("unsafe_worker_root")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.stat().st_mode & 0o077:
        raise ProviderAdmissionError("unprotected_worker_root")
    name = hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()
    home = root / name
    if home.is_symlink():
        raise ProviderAdmissionError("unsafe_worker_home")
    home.mkdir(mode=0o700, exist_ok=True)
    if home.stat().st_mode & 0o077:
        raise ProviderAdmissionError("unprotected_worker_home")
    for child in (".codex", ".claude", "workspace"):
        path = home / child
        if path.is_symlink():
            raise ProviderAdmissionError("unsafe_worker_home")
        path.mkdir(mode=0o700, exist_ok=True)
    return home


def validate_native_workspace(home: Path, workspace: Path) -> Path:
    """Only the canonical main or a private server-derived child layout."""
    home, workspace = Path(home), Path(workspace)
    try:
        relative = workspace.relative_to(home)
        parts = relative.parts
        valid = parts == ('workspace',) or (len(parts) == 3 and parts[0] == 'delegates'
            and re.fullmatch(r'[a-f0-9]{64}', parts[1]) and parts[2] == 'workspace')
        if not valid or not home.is_absolute() or home.resolve(strict=True) != home:
            raise ValueError('Unexpected native workspace')
        for path in (home, *(home.joinpath(*parts[:index]) for index in range(1,len(parts)+1))):
            if path.is_symlink() or not path.is_dir():
                raise ValueError('Unsafe native workspace ancestor')
        if workspace.resolve(strict=True) != workspace:
            raise ValueError('Noncanonical native workspace')
        if len(parts) > 1:
            for path in (home/'delegates',workspace.parent,workspace):
                metadata=path.stat()
                if metadata.st_uid!=os.geteuid() or metadata.st_mode & 0o077:
                    raise ValueError('Delegated workspace must be private')
    except (OSError,TypeError,ValueError,RuntimeError):
        raise ProviderAdmissionError('unsafe_worker_workspace') from None
    return workspace


def native_workspace(home: Path, binding: Mapping) -> Path:
    """Separate delegated profiles while retaining the account's auth HOME."""
    home = Path(home)
    role = binding.get('role','main')
    if role == 'main':
        return validate_native_workspace(home,home/'workspace')
    session = binding.get('session_id')
    parent = binding.get('parent_task_id')
    if (role != 'subagent' or not isinstance(session,str) or not re.fullmatch(r'[a-f0-9]{32}',session)
            or not isinstance(parent,str) or not re.fullmatch(r'[a-f0-9]{32}',parent)):
        raise ProviderAdmissionError('invalid_worker_binding')
    name = hashlib.sha256(json.dumps(['delegated-workspace',session],separators=(',',':')).encode()).hexdigest()
    workspace=home/'delegates'/name/'workspace'
    if not home.is_absolute() or home.is_symlink() or home.resolve(strict=True)!=home:
        raise ProviderAdmissionError('unsafe_worker_workspace')
    for path in (home/'delegates',workspace.parent,workspace):
        if path.is_symlink():
            raise ProviderAdmissionError('unsafe_worker_workspace')
        path.mkdir(mode=0o700,exist_ok=True)
    return validate_native_workspace(home,workspace)
