"""Official provider authentication in the private native worker.

Only the native device verification URL and short user code cross the UI
boundary. OAuth access/refresh tokens remain entirely in the official binary.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import secrets
import asyncio
import time
from urllib.parse import urlsplit

from .native_policy import ProviderAdmissionError, native_environment
from .native_process import NativeRPC
from .lifecycle import drain_tasks


@dataclass
class NativeLogin:
    id: str
    scope: tuple
    rpc: NativeRPC
    expires_at: float
    provider_login_id: str | None = None
    status: str = "pending"
    auth_url: str | None = None
    user_code: str | None = None
    error_code: str | None = None
    verified: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock,repr=False)

    def public(self):
        result = {"login_id":self.id,"status":self.status,"expires_at":int(self.expires_at)}
        if self.status == "pending":
            if self.auth_url:result["auth_url"]=self.auth_url
            if self.user_code:result["user_code"]=self.user_code
        if self.error_code:result["error_code"]=self.error_code
        return result


def login_scope(binding):
    fields=("user_id","workspace_id","provider","account_id")
    values=tuple(binding.get(key) for key in fields)
    if any(not isinstance(value,str) or not value or len(value)>512 for value in values):
        raise ProviderAdmissionError("invalid_login_scope")
    if binding.get("execution_path") != "remote":
        raise ProviderAdmissionError("local_fallback_forbidden")
    return values


async def begin_codex_login(profile, home, binding, *, rpc_factory=None):
    rpc_factory = NativeRPC if rpc_factory is None else rpc_factory
    state = None
    async def notification(method, params):
        if method == "account/login/completed" and state is not None and state.status == "pending":
            if params.get("loginId") != state.provider_login_id:
                return
            state.status = "connected" if params.get("success") is True else "failed"
            if state.status == "failed":state.error_code="native_login_failed"
    async def disconnected(code):
        if state is not None and state.status=='pending':
            state.status='failed'
            state.error_code=code
    from .native_codex import toml_value
    command=[str(profile.executable),"app-server","--stdio","--strict-config"]
    if profile.state == "private_local_demo":
        command += ["-c", "forced_login_method=\"chatgpt\""]
    if profile.native_workspace_id:
        command += ["-c", "forced_chatgpt_workspace_id="+toml_value(profile.native_workspace_id)]
    rpc=rpc_factory(command,
                    cwd=home/"workspace",env=native_environment(home,"codex"),on_notification=notification,on_disconnect=disconnected)
    state=NativeLogin(secrets.token_urlsafe(32),login_scope(binding),rpc,time.time()+600)
    try:
        await rpc.start()
        await rpc.call("initialize",{"clientInfo":{"name":"data-harness","version":"1"},
                                     "capabilities":{"experimentalApi":True}})
        await rpc.notify("initialized")
        response=await rpc.call("account/login/start",{"type":"chatgptDeviceCode"})
        if response.get("type") != "chatgptDeviceCode":
            raise ProviderAdmissionError("native_device_login_not_supported")
        url=response.get("verificationUrl")
        code=response.get("userCode")
        login_id=response.get("loginId")
        parsed=urlsplit(url) if isinstance(url,str) else None
        if (parsed is None or parsed.scheme!="https" or parsed.hostname not in {"auth.openai.com","chatgpt.com","auth0.openai.com"}
                or parsed.username or parsed.password or parsed.fragment or parsed.port not in (None,443)
                or not isinstance(code,str) or not 1<=len(code)<=64 or any(ord(c)<32 for c in code)
                or not isinstance(login_id,str) or not login_id):
            raise ProviderAdmissionError("invalid_native_login_response")
        state.provider_login_id, state.auth_url, state.user_code=login_id,url,code
        return state
    except BaseException:
        await rpc.close()
        raise


async def cancel_native_login(state):
    pending = state.status == "pending"
    if pending:
        state.status = "cancelled"
    try:
        if pending:
            # A dead or stalled native login cannot consume the 30s RPC timeout
            # during server shutdown. Closing its owned process is authoritative.
            task = asyncio.create_task(state.rpc.call("account/login/cancel", {"loginId": state.provider_login_id}))
            await drain_tasks({task}, timeout=0.15, component="native login cancellation")
    finally:
        await state.rpc.close()
