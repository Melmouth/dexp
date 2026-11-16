"""Provider-independent admission and native agent lifecycle.

An installed binary or an operator boolean is not a qualification receipt.
Providers start disabled. Commercial authorization and technical evidence are
separate, explicit inputs; fixtures never activate real subscription accounts.
"""
from __future__ import annotations

import asyncio
from functools import wraps
import inspect
from dataclasses import dataclass, field, replace
import hashlib
import json
from pathlib import Path
import sys
import re
import os
import time
import threading
from typing import Awaitable, Callable, Mapping
from urllib.parse import urlsplit

from .native_policy import (ProviderAdmissionError, checked_file, file_sha256,
                            verify_codex_catalog, worker_home, native_workspace)
from .lifecycle import drain_tasks
from .native_process import retrieve_cleanup
from .native_versions import codex_auth_protocol
from .api_connections import APIConnection, APIProfile, endpoint

Emit = Callable[[str, dict], Awaitable[None]]
ConsentHandler = Callable[[dict, dict], Awaitable[dict]]
PROVIDERS = ("codex", "claude")
_STATES = frozenset({"disabled", "qualification_only", "pilot_authorized", "production_authorized", "private_local_demo"})
PRIVATE_LOCAL_DEMO_DEPLOYMENT = "private_local_demo_loopback"


def _registry_port(method):
    @wraps(method)
    def invoke(self, *args, **kwargs):
        with self._sync_guard:
            return method(self, *args, **kwargs)
    return invoke


@dataclass(frozen=True)
class ProviderAccount:
    user_id: str
    workspace_id: str
    provider: str
    account_id: str
    label: str
    # Hash of native, non-secret account metadata. Never a token or password.
    native_identity_sha256: str | None
    native_workspace_id: str | None = None
    connection_status: str = "configured_requires_native_verification"
    verified_at: int | None = None
    native_host_id: str | None = None

    def __post_init__(self):
        for key in ("user_id", "workspace_id", "provider", "account_id", "label"):
            value = getattr(self, key)
            if (not isinstance(value, str) or not value or len(value) > 512
                    or any(ord(character) < 32 for character in value)):
                raise ProviderAdmissionError("invalid_provider_account")
        if self.connection_status not in {"configured_requires_native_verification","connected","disconnected","needs_reauthentication"}:
            raise ProviderAdmissionError("invalid_provider_account")
        if self.provider not in PROVIDERS or (self.native_identity_sha256 is not None and (not isinstance(self.native_identity_sha256,str) or not re.fullmatch(r"[a-f0-9]{64}", self.native_identity_sha256))):
            raise ProviderAdmissionError("invalid_provider_account")
        if self.native_workspace_id is not None and (not isinstance(self.native_workspace_id, str)
                or not self.native_workspace_id or len(self.native_workspace_id) > 256):
            raise ProviderAdmissionError("invalid_native_workspace")
        if self.native_host_id is not None and (not isinstance(self.native_host_id, str) or not self.native_host_id
                or len(self.native_host_id)>256 or any(ord(c)<32 for c in self.native_host_id)):
            raise ProviderAdmissionError('invalid_native_host')

    def matches(self, binding: Mapping) -> bool:
        return all(binding.get(key) == getattr(self, key)
                   for key in ("user_id", "workspace_id", "provider", "account_id"))


@dataclass(frozen=True)
class ProviderProfile:
    provider: str
    executable: Path
    executable_sha256: str
    version: str
    model: str
    state: str = "disabled"
    catalog: Path | None = None
    catalog_sha256: str | None = None
    qualification: Path | None = None
    qualification_sha256: str | None = None
    commercial_authorization_reference: str | None = None
    deployment: str = "dedicated_remote_backend_per_enterprise"
    # The canonical exported profile manifest must be checked before native
    # startup by the configured workspace admission callback.
    profile_version: str = "business-v1"
    native_auth_protocol: str | None = None
    native_workspace_id: str | None = None
    settings: Mapping = field(default_factory=dict)
    model_options: Mapping = field(default_factory=dict)

    def __post_init__(self):
        if self.provider not in PROVIDERS or self.state not in _STATES:
            raise ProviderAdmissionError("invalid_provider_profile")
        if not isinstance(self.executable_sha256,str) or not re.fullmatch(r"[a-f0-9]{64}",self.executable_sha256):
            raise ProviderAdmissionError("binary_checksum_required")
        for name in ("catalog_sha256","qualification_sha256"):
            value=getattr(self,name)
            if value is not None and (not isinstance(value,str) or not re.fullmatch(r"[a-f0-9]{64}",value)):
                raise ProviderAdmissionError("invalid_profile_checksum")
        for name in ("model","version","profile_version","deployment"):
            value=getattr(self,name)
            if not isinstance(value,str) or not value or len(value)>256 or any(ord(c)<32 for c in value):
                raise ProviderAdmissionError("invalid_provider_profile")
        if not isinstance(self.settings,Mapping) or set(self.settings)-{"mcp_tool_names"}:
            raise ProviderAdmissionError("unknown_provider_setting")
        allowed_options = {'codex': {'reasoning_effort'}, 'claude': {'effort'}}[self.provider]
        allowed_efforts = ({'none','minimal','low','medium','high','xhigh','max','ultra'}
                           if self.provider=='codex' else {'low','medium','high','max'})
        if (not isinstance(self.model_options,Mapping) or set(self.model_options)-allowed_options
                or any(not isinstance(v,str) or v not in allowed_efforts for v in self.model_options.values())):
            raise ProviderAdmissionError('invalid_model_options')
        names=self.settings.get("mcp_tool_names",[])
        if not isinstance(names,list) or any(not isinstance(name,str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}",name) for name in names) or len(names)!=len(set(names)):
            raise ProviderAdmissionError("invalid_mcp_catalog_manifest")
        for name in ("native_auth_protocol","native_workspace_id","commercial_authorization_reference"):
            value=getattr(self,name)
            if value is not None and (not isinstance(value,str) or not value or len(value)>2048 or any(ord(c)<32 for c in value)):
                raise ProviderAdmissionError("invalid_provider_profile")
        for name in ("executable","catalog","qualification"):
            value=getattr(self,name)
            if value is not None:object.__setattr__(self,name,Path(value))

    def verify(self, *, private_local_demo: bool = False):
        if self.provider not in PROVIDERS or self.state not in _STATES:
            raise ProviderAdmissionError("invalid_provider_profile")
        if self.state == "disabled":
            raise ProviderAdmissionError("provider_disabled")
        demo = self.state == "private_local_demo"
        if demo and not private_local_demo:
            raise ProviderAdmissionError("private_demo_context_required")
        expected_auth_protocol = codex_auth_protocol(self.version)
        if demo and (self.provider != "codex" or self.deployment != PRIVATE_LOCAL_DEMO_DEPLOYMENT
                     or self.commercial_authorization_reference is not None
                     or expected_auth_protocol is None
                     or self.native_auth_protocol != expected_auth_protocol):
            raise ProviderAdmissionError("invalid_private_demo_profile")
        checked_file(self.executable, digest=self.executable_sha256, maximum=512 * 1024 * 1024)
        with self.executable.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                raise ProviderAdmissionError("native_linux_binary_required")
        if self.provider == "codex":
            if not self.catalog or not self.catalog_sha256:
                raise ProviderAdmissionError("catalog_not_admitted")
            checked_file(self.catalog, digest=self.catalog_sha256)
            verify_codex_catalog(json.loads(self.catalog.read_text()), self.model)
        if self.state == "qualification_only":
            # Actual account turns cannot use this state. Offline native_probe
            # owns the localhost-only model endpoint; this manager never does.
            raise ProviderAdmissionError("qualification_only")
        if not demo and not self.commercial_authorization_reference:
            raise ProviderAdmissionError("commercial_authorization_missing")
        if not self.qualification or not self.qualification_sha256:
            raise ProviderAdmissionError("native_qualification_missing")
        checked_file(self.qualification, digest=self.qualification_sha256)
        proof = json.loads(self.qualification.read_text())
        expected = {"provider": self.provider, "version": self.version,
                    "executable_sha256": self.executable_sha256, "model": self.model}
        if self.model_options or 'model_options' in proof:
            expected['model_options'] = dict(self.model_options)
        if not demo:
            expected.update(deployment=self.deployment, profile_version=self.profile_version)
        if any(proof.get(k) != v for k, v in expected.items()):
            raise ProviderAdmissionError("qualification_scope_mismatch")
        if self.model_options and any(proof.get('checks',{}).get(key) is not True for key in ('model_applied','model_options_applied')):
            raise ProviderAdmissionError('model_options_not_qualified')
        required = ("native_dispatch_denies", "mcp_catalog", "hooks_executed", "native_consent_roundtrip")
        required += ("native_inventory_closed", "mcp_call_succeeded") if demo else ("native_account_mode", "host_isolation")
        if any(proof.get("checks", {}).get(key) is not True for key in required):
            raise ProviderAdmissionError("native_qualification_incomplete")
        if self.provider == "codex" and proof.get("catalog_sha256") != self.catalog_sha256:
            raise ProviderAdmissionError("catalog_qualification_mismatch")
        if demo:
            # An offline receipt authorizes only the measured native tool boundary.
            # It is never rewritten into account, host or commercial evidence.
            from harness.product_release import product_manifest
            current_count = product_manifest().get('standalone_mcp_tools')
            if type(current_count) is not int or current_count < 1:
                raise ProviderAdmissionError('private_demo_qualification_incomplete')
            # Historical receipts remain valid for their exact old catalogue.
            # admit_catalog still refuses using one with an expanded live set.
            allowed_counts = {78, current_count}
            measured_count = proof.get('tool_count')
            tools = self.settings.get("mcp_tool_names", [])
            qualified_tools = proof.get("tool_names", [])
            hooks = {"sessionStart", "userPromptSubmit", "preToolUse", "postToolUse", "stop"}
            helpers = {"functions.list_mcp_resources", "functions.list_mcp_resource_templates",
                       "functions.read_mcp_resource", "functions.request_user_input"}
            if (proof.get("status") != "passed_local_dispatch_probe"
                    or proof.get("commercial_activation") is not False
                    or proof.get("checks", {}).get("native_account_mode") is not False
                    or proof.get("checks", {}).get("host_isolation") is not False
                    or type(measured_count) is not int or measured_count not in allowed_counts
                    or not isinstance(tools, (list, tuple)) or len(tools) != measured_count
                    or not isinstance(qualified_tools, list) or len(qualified_tools) != measured_count
                    or len(set(tools)) != measured_count or len(set(qualified_tools)) != measured_count
                    or set(qualified_tools) != {"mcp__harness." + name for name in tools}
                    or proof.get("forbidden_tools") != []
                    or set(proof.get("hook_events_observed", [])) != hooks
                    or set(proof.get("native_helpers", [])) != helpers):
                raise ProviderAdmissionError("private_demo_qualification_incomplete")
        return proof


class ProviderManager:
    def __init__(self, *, profiles: Mapping[str, ProviderProfile] | None = None,
                 accounts: list[ProviderAccount] | None = None, workers_root: Path | None = None,
                 mcp_url: str | None = None, consent_handler: ConsentHandler | None = None,
                 mcp_identity: Callable[[dict], str] | None = None,
                 workspace_admission: Callable[[dict], None] | None = None,
                 maximum_workers: int = 16, turn_timeout: float = 3600,
                 private_local_demo: bool = False, frontend_catalog=None,
                 api_connections=None, api_allowed_endpoints=None,
                 connection_admission=None, account_registry=None, native_host_id=None,
                 connection_scope=None):
        # Trusted launcher construction only: from_file deliberately does not
        # accept this field in JSON, and production app construction defaults off.
        if type(private_local_demo) is not bool:
            raise ProviderAdmissionError("invalid_private_demo_context")
        self._private_local_demo = private_local_demo
        self.profiles = dict(profiles or {})
        connections = list(api_connections or [])
        if any(not isinstance(item, APIConnection) for item in connections):
            raise ProviderAdmissionError('invalid_api_connections')
        self.api_connections = {item.id: item for item in connections}
        if len(self.api_connections) != len(connections) or len(connections) > 64:
            raise ProviderAdmissionError('duplicate_api_connection')
        if not isinstance(api_allowed_endpoints or [], (tuple, list)):
            raise ProviderAdmissionError('invalid_api_allowed_endpoints')
        self.api_allowed_endpoints = frozenset(endpoint(value, allow_insecure_loopback=True)
                                                for value in (api_allowed_endpoints or []))
        self.connection_admission = connection_admission
        self.connection_scope = connection_scope
        self.account_registry = account_registry
        self.native_host_id = native_host_id
        from .frontend_catalog import validate_catalog_config
        self.frontend_catalog = validate_catalog_config(frontend_catalog)
        if private_local_demo and any(name != "codex" or profile.state != "private_local_demo"
                                      for name, profile in self.profiles.items()):
            raise ProviderAdmissionError("invalid_private_demo_context")
        self.accounts = list(accounts or [])
        self._account_snapshot = {}
        self.workers_root = workers_root
        self.mcp_url, self.consent_handler = mcp_url, consent_handler
        self.mcp_identity, self.workspace_admission = mcp_identity, workspace_admission
        self._async_mcp_identity = None
        self.maximum_workers, self.turn_timeout = maximum_workers, turn_timeout
        self._running: dict[str, object] = {}
        self._turn_reservations = set()
        self._sync_guard = threading.RLock()
        self._bootstrap_locks: dict[str, asyncio.Lock] = {}
        self._logins = {}
        self._login_guard = asyncio.Lock()
        self._login_reservations = {}
        self._login_tasks = set()
        self._closing = False
        self._close_task = None
        self._check_demo_mcp(mcp_url)
        self._load_accounts()
        self._load_connections()
        if not isinstance(maximum_workers, int) or isinstance(maximum_workers, bool) or not 1 <= maximum_workers <= 1024:
            raise ValueError("maximum_workers must be between 1 and 1024")
        if isinstance(turn_timeout,bool) or not isinstance(turn_timeout,(int,float)) or not 0 < turn_timeout <= 86400:
            raise ValueError("turn_timeout must be positive and bounded")
        seen = set()
        for account in self.accounts:
            key = (account.user_id, account.workspace_id, account.provider, account.account_id)
            if key in seen or account.provider not in PROVIDERS:
                raise ProviderAdmissionError("duplicate_or_invalid_account")
            seen.add(key)

    @classmethod
    def from_file(cls, path: Path, **overrides):
        path = checked_file(Path(path))
        document = json.loads(path.read_text())
        allowed = {"schema_version", "profiles", "accounts", "workers_root", "mcp_url", "maximum_workers", "turn_timeout", "frontend_catalog", "api_connections", "api_allowed_endpoints"}
        if (not isinstance(document, dict) or set(document) - allowed
                or document.get("schema_version") != 1 or not isinstance(document.get("profiles", {}), dict)):
            raise ProviderAdmissionError("invalid_provider_manifest")
        profiles = {}
        fields = set(ProviderProfile.__dataclass_fields__)
        for name, value in document.get("profiles", {}).items():
            if name not in PROVIDERS or not isinstance(value, dict) or set(value) - fields or value.get("provider", name) != name:
                raise ProviderAdmissionError("invalid_provider_profile")
            value = {**value, "provider": name}
            for field_name in ("executable", "catalog", "qualification"):
                if value.get(field_name) is not None:
                    value[field_name] = Path(value[field_name])
            if not isinstance(value.get("settings", {}), dict) or set(value.get("settings", {})) - {"mcp_tool_names"}:
                raise ProviderAdmissionError("unknown_provider_setting")
            try:
                profiles[name] = ProviderProfile(**value)
            except (TypeError, ValueError):
                raise ProviderAdmissionError("invalid_provider_profile") from None
        account_values = document.get("accounts", [])
        if not isinstance(account_values, list):
            raise ProviderAdmissionError("invalid_provider_accounts")
        try:
            accounts = [ProviderAccount(**value) for value in account_values]
        except (TypeError, ValueError):
            raise ProviderAdmissionError("invalid_provider_accounts") from None
        connection_values = document.get('api_connections', [])
        if not isinstance(connection_values, list):
            raise ProviderAdmissionError('invalid_api_connections')
        try:
            api_connections = [APIConnection(**value) for value in connection_values]
        except (TypeError, ValueError):
            raise ProviderAdmissionError('invalid_api_connections') from None
        kwargs = {key: document[key] for key in ("mcp_url", "maximum_workers", "turn_timeout", "frontend_catalog", "api_allowed_endpoints") if key in document}
        kwargs['api_connections'] = api_connections
        if document.get("workers_root"):
            kwargs["workers_root"] = Path(document["workers_root"])
        kwargs.update(overrides)
        return cls(profiles=profiles, accounts=accounts, **kwargs)

    def configure_runtime(self, mcp_url=None, mcp_identity=None, workspace_admission=None,
                          connection_admission=None, account_registry=None, native_host_id=None, **kwargs):
        if mcp_url is not None:
            self._check_demo_mcp(mcp_url)
            self.mcp_url = mcp_url
        if mcp_identity is not None:
            self.mcp_identity = mcp_identity
            self._async_mcp_identity = None
        if workspace_admission is not None:
            self.workspace_admission = workspace_admission
        if connection_admission is not None:
            self.connection_admission = connection_admission
        if account_registry is not None:
            self.account_registry = account_registry
            self._load_accounts()
            self._load_connections()
        if native_host_id is not None:
            self.native_host_id = native_host_id
        if kwargs:
            raise TypeError("Unknown runtime configuration")

    def _check_demo_mcp(self, url):
        if self._private_local_demo and url is not None:
            try:
                parsed = urlsplit(url)
                valid = (parsed.scheme in {"http", "https"}
                         and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
                         and parsed.port is not None and not parsed.username and not parsed.password
                         and not parsed.query and not parsed.fragment)
            except (TypeError, ValueError):
                valid = False
            if not valid:
                raise ProviderAdmissionError("private_demo_loopback_required")

    def _verify_profile(self, profile):
        if isinstance(profile, APIProfile):
            return profile.connection.verify(self.api_allowed_endpoints, require_credential=True)
        self._check_demo_mcp(self.mcp_url)
        return profile.verify(private_local_demo=self._private_local_demo)

    def _account_state_path(self):
        if self.workers_root is None:
            return None
        root=Path(self.workers_root)
        if not root.is_absolute() or root.is_symlink() or root.resolve()!=root:
            raise ProviderAdmissionError("unsafe_worker_root")
        root.mkdir(parents=True,exist_ok=True,mode=0o700)
        if root.stat().st_mode & 0o077:
            raise ProviderAdmissionError("unprotected_worker_root")
        return root/"provider-accounts.json"

    @_registry_port
    def _load_accounts(self):
        if self.account_registry is not None:
            from dataclasses import asdict
            values = self.account_registry.load_provider_accounts()
            if values is not None:
                self.accounts = [ProviderAccount(**value) for value in values]
                self._account_snapshot = {self._account_key(value): asdict(value) for value in self.accounts}
            else:
                bootstrap = getattr(self.account_registry, 'bootstrap_provider_accounts', None)
                if callable(bootstrap):
                    bootstrap([asdict(value) for value in self.accounts])
                    self._load_accounts()
                else:
                    self._save_accounts()
            return
        path=self._account_state_path()
        if path is None or not path.exists():
            return
        checked_file(path)
        values=json.loads(path.read_text())
        if not isinstance(values,list):
            raise ProviderAdmissionError("invalid_provider_accounts")
        known={(a.user_id,a.workspace_id,a.provider,a.account_id):a for a in self.accounts}
        for value in values:
            account=ProviderAccount(**value)
            key=(account.user_id,account.workspace_id,account.provider,account.account_id)
            if key in known and known[key].native_identity_sha256 not in (None,account.native_identity_sha256):
                raise ProviderAdmissionError("native_account_changed")
            known[key]=account
        self.accounts=list(known.values())

    @_registry_port
    def _load_connections(self):
        if self.account_registry is None:
            return
        from dataclasses import asdict
        values = self.account_registry.load_provider_connections()
        if values is None:
            bootstrap = getattr(self.account_registry, 'bootstrap_provider_connections', None)
            if callable(bootstrap):
                bootstrap([asdict(value) for value in self.api_connections.values()])
                self._load_connections()
            else:
                self.account_registry.save_provider_connections([asdict(value) for value in self.api_connections.values()])
        else:
            connections = [APIConnection(**value) for value in values]
            self.api_connections = {value.id: value for value in connections}
            if len(connections) != len(self.api_connections):
                raise ProviderAdmissionError('duplicate_api_connection')

    @_registry_port
    def _save_accounts(self):
        if self.account_registry is not None:
            from dataclasses import asdict
            upsert = getattr(self.account_registry, 'upsert_provider_account', None)
            if callable(upsert):
                for account in self.accounts:
                    value = asdict(account)
                    if self._account_snapshot.get(self._account_key(account)) != value:
                        upsert(value)
                self._load_accounts()
            else:
                self.account_registry.save_provider_accounts([asdict(account) for account in self.accounts])
            return
        path=self._account_state_path()
        if path is None:
            raise ProviderAdmissionError("worker_host_not_admitted")
        from dataclasses import asdict
        temporary=path.with_suffix('.tmp')
        if temporary.exists() or temporary.is_symlink():
            raise ProviderAdmissionError("account_registry_busy")
        fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        try:
            with os.fdopen(fd,'w') as output:
                json.dump([asdict(account) for account in self.accounts],output,ensure_ascii=False)
                output.flush();os.fsync(output.fileno())
            os.replace(temporary,path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _account_key(account):
        return (account.user_id, account.workspace_id, account.provider, account.account_id)

    def _login_account(self,binding):
        from .native_auth import login_scope
        login_scope(binding)
        try:
            account = self.authorize_binding(binding)
            self._native_affinity(account)
            return account
        except ProviderAdmissionError as error:
            if error.code!='account_not_provisioned':raise
        account=ProviderAccount(binding['user_id'],binding['workspace_id'],binding['provider'],
                                binding['account_id'],'Mon compte',None,native_workspace_id=self.profiles[binding['provider']].native_workspace_id,
                                native_host_id=self.native_host_id or binding.get('native_host_id'))
        self.accounts.append(account)
        self._save_accounts()
        return account

    def _login_profile(self,binding,*,disconnect=False):
        profile=self.profiles.get(binding.get('provider'))
        if profile is None:
            raise ProviderAdmissionError('provider_not_configured')
        demo = profile.state == 'private_local_demo'
        if demo:
            self._verify_profile(profile)
        elif not disconnect and (profile.state not in {'pilot_authorized','production_authorized'} or not profile.commercial_authorization_reference):
            raise ProviderAdmissionError('provider_login_not_authorized')
        checked_file(profile.executable,digest=profile.executable_sha256,maximum=512*1024*1024)
        if profile.native_auth_protocol != 'codex-app-server-device-code-v1' or profile.provider!='codex':
            raise ProviderAdmissionError('native_login_not_qualified')
        if not profile.native_workspace_id and not (demo and self._private_local_demo):
            raise ProviderAdmissionError('native_workspace_not_configured', 'L’organisation du fournisseur doit être configurée par l’opérateur.')
        return profile

    async def _prune_logins(self):
        from .native_auth import cancel_native_login
        now=time.time()
        for login_id,state in tuple(self._logins.items()):
            if state.status in {'failed','cancelled','expired'}:
                await state.rpc.close()
            if state.expires_at<=now:
                await cancel_native_login(state)
                state.status='expired'
                self._logins.pop(login_id,None)

    def _invoke_blocking(self, method, *args, **kwargs):
        # Native registry/file ports used to run serially on the event loop.
        # Keep that ordering while moving their potentially slow I/O off it.
        with self._sync_guard:
            return method(*args, **kwargs)

    async def _blocking(self, method, *args, **kwargs):
        return await asyncio.to_thread(self._invoke_blocking, method, *args, **kwargs)

    async def _identity(self, binding):
        # MCP activation owns asyncio tasks. Its callback must finalize on the
        # event loop; an async implementation can offload its database prepare.
        callback = self._async_mcp_identity or self.mcp_identity
        value = callback(binding)
        return await value if inspect.isawaitable(value) else value

    def set_async_mcp_identity(self, callback):
        self._async_mcp_identity = callback

    def _reserve_turn(self, task_id, *, native=False):
        if self._closing:
            raise ProviderAdmissionError('server_stopping')
        if (not isinstance(task_id, str) or not task_id
                or task_id in self._running or task_id in self._turn_reservations):
            raise ProviderAdmissionError('invalid_or_running_task')
        occupied = (len(self._running) + len(self._turn_reservations) + len(self._login_reservations)
                    + sum(not state.rpc.closed for state in self._logins.values()))
        if occupied >= self.maximum_workers:
            if native:
                raise ProviderAdmissionError('worker_capacity_reached', 'Le serveur a atteint sa capacité de travail.')
            raise ProviderAdmissionError('worker_capacity_reached')
        # No await between checking and reserving: parallel preparations and
        # native logins count against the same process admission limit.
        self._turn_reservations.add(task_id)

    def _activate_turn(self, task_id, driver):
        if self._closing:
            raise ProviderAdmissionError('server_stopping')
        self._running[task_id] = driver
        self._turn_reservations.discard(task_id)

    def _prepare_turn(self, binding):
        account = self.authorize_binding(binding)
        profile = self.profile_for_binding(binding)
        if profile is None:
            raise ProviderAdmissionError('provider_not_configured')
        self._verify_profile(profile)
        return account, profile

    def _record_native_verification(self, binding, native):
        account = self.authorize_binding(binding)
        digest = native_identity_sha256(native)
        if account.native_identity_sha256 not in (None, digest):
            return False
        replacement = replace(account, native_identity_sha256=digest, connection_status='connected',
                              verified_at=int(time.time()), native_host_id=self.native_host_id or account.native_host_id)
        self.accounts = [replacement if current == account else current for current in self.accounts]
        self._save_accounts()
        return True

    def _record_native_logout(self, binding):
        account = self.authorize_binding(binding)
        self.accounts = [replace(current, connection_status='disconnected') if current == account else current
                         for current in self.accounts]
        self._save_accounts()

    async def start_login(self,binding):
        if self._closing:
            raise ProviderAdmissionError('server_stopping')
        from .native_auth import begin_codex_login,login_scope
        await self._prune_logins()
        profile=await self._blocking(self._login_profile,binding)
        scope=login_scope(binding)
        async with self._login_guard:
            if self._closing:
                raise ProviderAdmissionError('server_stopping')
            for state in self._logins.values():
                if state.scope==scope and state.status=='pending':
                    return state.public()
            future=self._login_reservations.get(scope)
            owner=future is None
            if owner:
                occupied=(sum(not state.rpc.closed for state in self._logins.values())+len(self._running)
                          +len(self._turn_reservations)+len(self._login_reservations))
                if occupied>=self.maximum_workers:
                    raise ProviderAdmissionError('login_capacity_reached')
                future=asyncio.get_running_loop().create_future()
                # Retrieve an unobserved exception if no duplicate caller waits;
                # waiting callers still receive the same failure.
                future.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
                self._login_reservations[scope]=future
        if not owner:
            return await asyncio.shield(future)
        caller = asyncio.current_task()
        self._login_tasks.add(caller)
        try:
            await self._blocking(self._login_account,binding)
            home=await self._blocking(worker_home,self.workers_root,binding)
            if self._closing:
                raise ProviderAdmissionError('server_stopping')
            state=await begin_codex_login(profile,home,binding)
            async with self._login_guard:
                self._logins[state.id]=state
                self._login_reservations.pop(scope,None)
                future.set_result(state.public())
            return state.public()
        except BaseException as error:
            async with self._login_guard:
                self._login_reservations.pop(scope,None)
                if not future.done():
                    if isinstance(error,asyncio.CancelledError):future.cancel()
                    else:future.set_exception(error)
            raise
        finally:
            self._login_tasks.discard(caller)

    def _login_state(self,binding,login_id):
        from .native_auth import login_scope
        state=self._logins.get(login_id)
        if state is None or state.scope!=login_scope(binding):
            raise ProviderAdmissionError('login_not_found')
        return state

    async def login_status(self,binding,login_id):
        from .native_auth import cancel_native_login
        state=self._login_state(binding,login_id)
        async with state.lock:
            if state.status=='pending' and time.time()>=state.expires_at:
                await cancel_native_login(state)
                state.status='expired'
            if state.status=='connected' and not state.verified:
                native=(await state.rpc.call('account/read',{'refreshToken':False})).get('account')
                if not isinstance(native,dict) or native.get('type')!='chatgpt':
                    state.status='failed';state.error_code='subscription_login_required'
                else:
                    if not await self._blocking(self._record_native_verification,binding,native):
                        state.status='failed';state.error_code='account_changed_requires_readmission'
                state.verified=True
                await state.rpc.close()
            if state.status in {'failed','cancelled','expired'}:
                await state.rpc.close()
            return state.public()

    async def cancel_login(self,binding,login_id):
        from .native_auth import cancel_native_login
        state=self._login_state(binding,login_id)
        async with state.lock:
            await cancel_native_login(state)
        return True

    async def complete_login_callback(self,binding,login_id,callback_url):
        self._login_state(binding,login_id)
        raise ProviderAdmissionError('callback_relay_not_supported','Utilisez le parcours de connexion officiel par code.')

    async def logout(self,binding):
        if self._closing:
            raise ProviderAdmissionError('server_stopping')
        profile=await self._blocking(self._login_profile,binding,disconnect=True)
        self._native_affinity(await self._blocking(self.authorize_binding,binding))
        home=await self._blocking(worker_home,self.workers_root,binding)
        from .native_process import NativeRPC
        from .native_policy import native_environment
        environment=await self._blocking(native_environment,home,'codex')
        rpc=NativeRPC([str(profile.executable),'app-server','--stdio','--strict-config'],
                      cwd=home/'workspace',env=environment)
        try:
            await rpc.start()
            await rpc.call('initialize',{'clientInfo':{'name':'data-harness','version':'1'}})
            await rpc.notify('initialized')
            await rpc.call('account/logout')
        finally:
            await rpc.close()
        await self._blocking(self._record_native_logout,binding)
        return {'status':'disconnected','account_id':binding['account_id']}

    def set_consent_handler(self, handler: ConsentHandler):
        self.consent_handler = handler

    def _native_affinity(self, account):
        if account.native_host_id and self.native_host_id and account.native_host_id != self.native_host_id:
            raise ProviderAdmissionError('native_host_affinity_mismatch',
                'Ce compte doit être utilisé sur son hôte de connexion autorisé.')

    def set_connection_admission(self, handler):
        self.connection_admission = handler

    def set_connection_scope(self, handler):
        """Install the server's persisted workspace scope authority."""
        self.connection_scope = handler

    def status(self, user_id: str | None = None, workspace_id: str | None = None) -> dict:
        if self.account_registry is not None:
            self._load_accounts()
            self._load_connections()
        result = {}
        for name in PROVIDERS:
            profile = self.profiles.get(name)
            state, reason = "disabled", "provider_not_configured"
            if profile:
                state = profile.state
                try:
                    self._verify_profile(profile)
                    reason = "native_verification_required"
                except (ProviderAdmissionError, ValueError, OSError) as error:
                    reason = getattr(error, "code", "invalid_provider_profile")
                    if reason not in {"qualification_only", "provider_disabled"}:
                        state = "unavailable"
            visible = [a for a in self.accounts if a.provider == name and user_id is not None
                       and workspace_id is not None and a.user_id == user_id and a.workspace_id == workspace_id]
            result[name] = {"status": state, "reason": reason, "accounts": [
                {"account_id": a.account_id, "label": a.label,
                 "status": a.connection_status, "last_verified_at": a.verified_at,
                 "verification_scope": "last_native_login_only_next_turn_readmitted"} for a in visible]}
        for connection in self.api_connections.values():
            if user_id is None or workspace_id is None or not self._connection_in_scope(connection, user_id, workspace_id):
                continue
            value = result.setdefault(connection.driver, {'status': 'configured', 'reason': 'api_access_not_verified', 'accounts': [], 'connections': []})
            value.setdefault('connections', []).append({**connection.public(), 'workspace_ids': [workspace_id]})
        return {"providers": result}

    def _connection_in_scope(self, connection, user_id, workspace_id, tenant_id=None):
        tenant_id = tenant_id or getattr(self, 'tenant_id', None)
        binding = {'user_id': user_id, 'workspace_id': workspace_id, 'tenant_id': tenant_id}
        if not self._connection_scope_allowed(connection, binding):
            return False
        if self.connection_admission is not None:
            from .store import ProductError
            try:
                result = self.connection_admission({'user_id': user_id, 'workspace_id': workspace_id,
                                                    'tenant_id': tenant_id}, connection)
                if result is False:
                    return False
            except (ProviderAdmissionError, PermissionError):
                return False
            except ProductError as error:
                if error.status in (403, 404):
                    return False
                raise
        return True

    def _connection_scope_allowed(self, connection, binding):
        user_id, workspace_id = binding.get('user_id'), binding.get('workspace_id')
        tenant_id = binding.get('tenant_id') or getattr(self, 'tenant_id', None)
        if not connection.in_identity_scope(user_id, tenant_id):
            return False
        if self.connection_scope is None:
            return connection.in_scope(user_id, workspace_id, tenant_id)
        from .store import ProductError
        try:
            # The callback resolves the persisted workspace/template itself;
            # client binding fields cannot assert a delegated parent.
            return self.connection_scope({**binding, 'tenant_id': tenant_id}, connection) is True
        except (ProviderAdmissionError, PermissionError):
            return False
        except ProductError as error:
            if error.status in (403, 404):
                return False
            raise

    def public_connections(self, user_id, workspace_id, tenant_id=None):
        self._load_connections()
        return {'connections': [{**connection.public(), 'workspace_ids': [workspace_id]} for connection in self.api_connections.values()
                if self._connection_in_scope(connection, user_id, workspace_id, tenant_id)]}

    def capabilities(self) -> dict:
        return {"protocol_version": "1", "execution_path": "remote", "mcp": "harness",
                "native_operational_tools": False, "arbitrary_native_execution": False, "automatic_api_fallback": False,
                "native_transport_helpers": ["list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource"],
                "unsupported_native_helpers": ["request_user_input"],
                "providers": self.status()["providers"],
                "delegation": {"available": False, "reason": "separate_role_qualification_required"}}

    def authorize_binding(self, binding: Mapping) -> ProviderAccount | APIConnection:
        if binding.get("execution_path") != "remote":
            raise ProviderAdmissionError("local_fallback_forbidden")
        if self.account_registry is not None:
            self._load_connections()
        connection_id = binding.get('connection_id') or (binding.get('selection') or {}).get('connection_id')
        if connection_id:
            connection = self.api_connections.get(connection_id)
            if (connection is None or connection.driver != binding.get('provider')
                    or not self._connection_scope_allowed(connection, binding)):
                raise ProviderAdmissionError('api_connection_denied')
            if binding.get('account_id'):
                raise ProviderAdmissionError('api_native_account_conflict')
            if self.connection_admission is not None:
                if self.connection_admission(binding, connection) is False:
                    raise ProviderAdmissionError('api_connection_denied')
            connection.verify(self.api_allowed_endpoints, require_credential=True)
            self.profile_for_binding(binding)
            return connection
        if self.account_registry is not None:
            self._load_accounts()
        for account in self.accounts:
            if account.matches(binding):
                if binding.get('selection') is not None:
                    self.profile_for_binding(binding)
                return account
        raise ProviderAdmissionError("account_not_provisioned")

    def profile_for_binding(self, binding):
        from .frontend_catalog import profile_for_binding
        return profile_for_binding(self, binding)

    def model_catalog(self, user_id, workspace_id):
        self._load_connections()
        from .frontend_catalog import model_catalog
        return model_catalog(self, user_id, workspace_id)

    async def send(self, binding: dict, message: str, emit: Emit) -> dict:
        if self._closing:
            raise ProviderAdmissionError('server_stopping')
        account, profile = await self._blocking(self._prepare_turn, binding)
        provider = binding["provider"]
        if isinstance(profile, APIProfile):
            return await self._send_api(binding, message, emit, profile)
        self._native_affinity(account)
        if account.connection_status in ('disconnected', 'needs_reauthentication'):
            raise ProviderAdmissionError('subscription_login_required', 'Reconnectez ce compte avant de reprendre.')
        demo = profile.state == "private_local_demo" and self._private_local_demo
        if demo and (account.connection_status != "connected" or account.native_identity_sha256 is None):
            raise ProviderAdmissionError("subscription_login_required", "Connectez votre compte ChatGPT pour cette démonstration privée.")
        if (self.workers_root is None or self.mcp_url is None or self.mcp_identity is None
                or self.workspace_admission is None):
            raise ProviderAdmissionError("worker_host_not_admitted")
        task_id = binding.get("task_id")
        if not isinstance(task_id, str) or not task_id or task_id in self._running or task_id in self._turn_reservations:
            raise ProviderAdmissionError("invalid_or_running_task")
        await self._prune_logins()
        self._reserve_turn(task_id, native=True)
        driver = None
        try:
            home = await self._blocking(worker_home, self.workers_root, binding)
            workspace = await self._blocking(native_workspace,home,binding)
            await self._blocking(self.workspace_admission, binding)
            from harness.clients.export import export_profiles
            lock = self._bootstrap_locks.setdefault(str(home), asyncio.Lock())
            async with lock:
                await self._blocking(export_profiles, workspace, client=provider, mcp_url=self.mcp_url,
                                     token_env='HARNESS_WORKER_MCP_TOKEN', python_executable=sys.executable,
                                     profile_mode='business',knowledge_workflow=binding.get('knowledge_workflow'),
                                     product_permissions=binding.get('permissions',()),agent_role=binding.get('role','main'),
                                     welcome_managed=binding.get('welcome_managed') is True)
                from .native_hooks import prepare_hook_journal
                await self._blocking(prepare_hook_journal,self.workers_root,home,workspace)
            token = await self._identity(binding)
            if self._closing:
                raise ProviderAdmissionError('server_stopping')
            if provider == 'codex':
                from .native_codex import CodexDriver
                driver = CodexDriver(profile, account, home, self.mcp_url, token, self.consent_handler,
                                     private_local_demo=demo,workspace=workspace,bootstrap_lock=lock)
            else:
                from .native_claude import ClaudeDriver
                driver = ClaudeDriver(profile, account, home, self.mcp_url, token, self.consent_handler,workspace=workspace)
            self._activate_turn(task_id, driver)
            return await asyncio.wait_for(driver.send(binding, message, emit), self.turn_timeout)
        except asyncio.TimeoutError:
            raise ProviderAdmissionError("provider_turn_timeout", "Le travail a atteint son échéance serveur.") from None
        finally:
            self._turn_reservations.discard(task_id)
            self._running.pop(task_id, None)
            if driver is not None:
                await driver.close()

    async def _send_api(self, binding, message, emit, profile):
        if self.mcp_url is None or self.mcp_identity is None or self.workspace_admission is None:
            raise ProviderAdmissionError('worker_host_not_admitted')
        task_id = binding.get('task_id')
        if not isinstance(task_id, str) or not task_id or task_id in self._running or task_id in self._turn_reservations:
            raise ProviderAdmissionError('invalid_or_running_task')
        await self._prune_logins()
        self._reserve_turn(task_id)
        driver = None
        try:
            await self._blocking(self.workspace_admission, binding)
            token = await self._identity(binding)
            if self._closing:
                raise ProviderAdmissionError('server_stopping')
            from .api_engine import APIEngine
            driver = APIEngine(profile, self.mcp_url, token, self.consent_handler,
                               admission=lambda: self._invoke_blocking(self.authorize_binding, binding))
            self._activate_turn(task_id, driver)
            return await asyncio.wait_for(driver.send(binding, message, emit), self.turn_timeout)
        except asyncio.TimeoutError:
            raise ProviderAdmissionError('provider_turn_timeout', 'Le travail a atteint son échéance serveur.') from None
        finally:
            self._turn_reservations.discard(task_id)
            self._running.pop(task_id, None)
            if driver is not None:
                await driver.close()

    async def cancel(self, task_id: str) -> bool:
        driver = self._running.get(task_id)
        if driver is None:
            return False
        await driver.cancel()
        return True

    async def close(self):
        if self._close_task is not None and self._close_task.done() and (
                self._close_task.cancelled() or self._close_task.exception() is not None):
            self._close_task = None
        if self._close_task is None:
            self._closing = True
            self._close_task = asyncio.create_task(self._close())
            self._close_task.add_done_callback(retrieve_cleanup)
        await asyncio.shield(self._close_task)

    async def _close(self):
        from .native_auth import cancel_native_login
        owners = {task for task in self._login_tasks if task is not asyncio.current_task()}
        for task in owners:
            task.cancel()
        # Driver and login cleanup run together, so one stalled native reply
        # cannot delay starting the termination of another owned process.
        tasks = {asyncio.create_task(driver.close()) for driver in tuple(self._running.values())}
        tasks.update(asyncio.create_task(cancel_native_login(state)) for state in tuple(self._logins.values()))
        pending = await drain_tasks(tasks | owners, timeout=1.5, component="native providers")
        failed = any(task.cancelled() or task.exception() is not None for task in tasks if task.done())
        failed = failed or any(not task.cancelled() and task.exception() is not None
                               for task in owners if task.done())
        if pending or failed:
            raise ProviderAdmissionError('native_shutdown_incomplete')
        self._running.clear()


def native_identity_sha256(metadata: Mapping) -> str:
    """Stable public metadata fingerprint; never parse or collect OAuth tokens."""
    return hashlib.sha256(json.dumps(dict(metadata), sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False).encode()).hexdigest()
