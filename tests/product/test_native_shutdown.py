"""Real owned subprocesses only; no provider, login, account or model traffic."""
import asyncio
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest

from harness.product import native_auth
from harness.product.native_claude import ClaudeDriver
from harness.product.native_policy import ProviderAdmissionError, file_sha256, native_environment
from harness.product.native_process import NativeRPC, terminate_owned_process
from harness.product.providers import ProviderManager, ProviderProfile


STUB = ('import json,signal,time\n'
        'signal.signal(signal.SIGTERM,signal.SIG_IGN)\n'
        'print(json.dumps({"method":"unit_ready","params":{}}),flush=True)\n'
        'while True:time.sleep(1)\n')


async def rpc_for(tmp_path):
    ready = asyncio.Event()
    async def notification(method, params):
        if method == "unit_ready": ready.set()
    rpc = NativeRPC([sys.executable, "-u", "-c", STUB], cwd=tmp_path,
                    env=native_environment(tmp_path, "codex"), on_notification=notification)
    await rpc.start()
    await asyncio.wait_for(ready.wait(), 2)
    return rpc


def test_rpc_close_cancellation_then_retry_reaps_term_ignoring_owned_process(tmp_path):
    async def scenario():
        rpc = await rpc_for(tmp_path)
        try:
            started = time.monotonic()
            closing = asyncio.create_task(rpc.close())
            await asyncio.sleep(.03)
            closing.cancel()
            with pytest.raises(asyncio.CancelledError): await closing
            await asyncio.wait_for(rpc.close(), 2)
            assert time.monotonic() - started < 2
            assert rpc.process.returncode is not None and rpc._close_task.done()
            assert all(task.done() for task in (rpc.reader_task, rpc.stderr_task, rpc.exit_task))
            await rpc.close()
            with pytest.raises(ProviderAdmissionError): await rpc.start()
        finally:
            await terminate_owned_process(rpc.process)
    asyncio.run(scenario())


def test_pending_login_cancel_rpc_cannot_delay_native_process_shutdown(tmp_path):
    async def scenario():
        rpc = await rpc_for(tmp_path)
        manager = ProviderManager()
        state = native_auth.NativeLogin("unit-flow", ("u", "w", "codex", "a"), rpc,
            time.time() + 600, provider_login_id="no-real-login")
        manager._logins[state.id] = state
        try:
            started = time.monotonic()
            await asyncio.wait_for(manager.close(), 2)
            assert time.monotonic() - started < 2
            assert state.status == "cancelled" and rpc.process.returncode is not None
            assert not rpc.pending and rpc.closed
            await manager.close()
            with pytest.raises(ProviderAdmissionError) as error:
                await manager.start_login({})
            assert error.value.code == "server_stopping"
        finally:
            await terminate_owned_process(rpc.process)
    asyncio.run(scenario())


def test_shutdown_cancels_login_being_created_before_its_state_was_registered(tmp_path, monkeypatch):
    entered = asyncio.Event()
    captured = []
    async def blocked_begin(profile, home, binding):
        rpc = await rpc_for(tmp_path)
        captured.append(rpc)
        entered.set()
        try:
            await rpc.call("initialize", {})
        finally:
            await rpc.close()
    monkeypatch.setattr(native_auth, "begin_codex_login", blocked_begin)
    binary = Path(sys.executable).resolve()
    profile = ProviderProfile("codex", binary, file_sha256(binary), "unit-only", "unit-only",
        state="pilot_authorized", commercial_authorization_reference="unit-only-not-real",
        native_auth_protocol="codex-app-server-device-code-v1", native_workspace_id="unit-only")
    manager = ProviderManager(profiles={"codex": profile}, workers_root=tmp_path / "workers")
    binding = {"user_id": "unit", "workspace_id": "unit", "provider": "codex",
               "account_id": "unit", "execution_path": "remote"}
    async def scenario():
        starting = asyncio.create_task(manager.start_login(binding))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert manager._login_tasks and not manager._logins
            await asyncio.wait_for(manager.close(), 2)
            assert starting.done() and starting.cancelled()
            assert captured[0].process.returncode is not None
            assert not manager._login_tasks and not manager._login_reservations
        finally:
            starting.cancel()
            await asyncio.gather(starting, return_exceptions=True)
            for rpc in captured: await terminate_owned_process(rpc.process)
    asyncio.run(scenario())


def test_claude_close_is_reentrant_after_caller_cancellation(tmp_path):
    async def scenario():
        driver = ClaudeDriver(SimpleNamespace(), None, tmp_path, "http://127.0.0.1:1/mcp", "unit-only")
        driver.process = await asyncio.create_subprocess_exec(sys.executable, "-u", "-c", STUB,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
        await asyncio.wait_for(driver.process.stdout.readline(), 2)
        try:
            closing = asyncio.create_task(driver.close())
            await asyncio.sleep(.03)
            closing.cancel()
            with pytest.raises(asyncio.CancelledError): await closing
            await asyncio.wait_for(driver.close(), 2)
            assert driver.closed and driver.process.returncode is not None
            await driver.close()
        finally:
            await terminate_owned_process(driver.process)
    asyncio.run(scenario())


def test_provider_shutdown_does_not_report_success_when_native_cleanup_failed():
    class FailedDriver:
        async def close(self): raise ProviderAdmissionError("native_shutdown_timeout")
    manager = ProviderManager()
    manager._running["unit"] = FailedDriver()
    async def scenario():
        with pytest.raises(ProviderAdmissionError) as error: await manager.close()
        assert error.value.code == "native_shutdown_incomplete"
        assert "unit" in manager._running
        with pytest.raises(ProviderAdmissionError): await manager.close()
    asyncio.run(scenario())


def test_inflight_login_cleanup_failure_is_not_silently_accepted():
    async def scenario():
        manager = ProviderManager()
        started = asyncio.Event()
        async def failing_login_owner():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise ProviderAdmissionError("native_shutdown_timeout") from None
        owner = asyncio.create_task(failing_login_owner())
        await started.wait()
        manager._login_tasks.add(owner)
        with pytest.raises(ProviderAdmissionError) as error:
            await manager.close()
        assert error.value.code == "native_shutdown_incomplete"
    asyncio.run(scenario())
