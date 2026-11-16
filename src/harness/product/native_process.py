"""Bounded JSON-RPC transport for official agent subprocesses.

No shell expansion, inherited operator home or stderr payload is exposed.
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
from typing import Awaitable, Callable

from .native_policy import ProviderAdmissionError
from .lifecycle import drain_tasks
from .execution_errors import (
    NativeEventFailure, NonCriticalNativeEvent, NONCRITICAL_NOTIFICATIONS, native_failure,
)

MAX_FRAME = 8 * 1024 * 1024
NATIVE_TERM_TIMEOUT = 0.5
NATIVE_KILL_TIMEOUT = 0.5


def signal_owned_process(process, sig):
    """Signal only the new session created for this exact subprocess handle."""
    if process is not None:
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass


async def terminate_owned_process(process):
    if process is None:
        return
    waiter = asyncio.create_task(process.wait())
    try:
        signal_owned_process(process, signal.SIGTERM)
        done, _ = await asyncio.wait({waiter}, timeout=NATIVE_TERM_TIMEOUT)
        # Also terminate descendants that retained native stdout/stderr after
        # their session leader exited. Every native process owns a new session.
        signal_owned_process(process, signal.SIGKILL)
        if not done:
            done, _ = await asyncio.wait({waiter}, timeout=NATIVE_KILL_TIMEOUT)
        if not done:
            raise ProviderAdmissionError("native_shutdown_timeout")
        waiter.result()
    finally:
        if process.returncode is None:
            signal_owned_process(process, signal.SIGKILL)
        if not waiter.done():
            waiter.cancel()


def retrieve_cleanup(task):
    if not task.cancelled():
        task.exception()


class NativeRPC:
    def __init__(self, command: list[str], *, cwd, env: dict[str, str], timeout: float = 30,
                 on_notification: Callable[[str, dict], Awaitable[None]] | None = None,
                 on_request: Callable[[str, dict], Awaitable[dict]] | None = None,
                 on_protocol_error: Callable[[dict], None] | None = None,
                 on_disconnect: Callable[[str], Awaitable[None]] | None = None,
                 on_diagnostic: Callable[[dict], Awaitable[None]] | None = None):
        if not command or any(not isinstance(v, str) or "\x00" in v for v in command):
            raise ProviderAdmissionError("invalid_native_command")
        self.command, self.cwd, self.env = command, str(cwd), env
        self.timeout, self.on_notification, self.on_request = timeout, on_notification, on_request
        self.on_protocol_error = on_protocol_error
        self.on_disconnect = on_disconnect
        self.on_diagnostic = on_diagnostic
        self.failure = None
        self.diagnostics = []
        self.disconnect_notified = False
        self.process = None
        self.pending = {}
        self.sequence = 0
        self.reader_task = self.stderr_task = self.exit_task = None
        self.request_tasks: set[asyncio.Task] = set()
        self._write_lock = asyncio.Lock()
        self.closed = False
        self._close_task = None

    async def start(self):
        if self.closed:
            raise ProviderAdmissionError("native_disconnected")
        if self.process is not None:
            return
        try:
            self.process = await asyncio.create_subprocess_exec(
                *self.command, cwd=self.cwd, env=self.env, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                limit=MAX_FRAME + 1, start_new_session=True,
            )
        except OSError:
            raise ProviderAdmissionError("native_start_failed") from None
        if self.closed:
            await terminate_owned_process(self.process)
            raise ProviderAdmissionError("native_disconnected")
        self.reader_task = asyncio.create_task(self._read())
        self.stderr_task = asyncio.create_task(self._discard_stderr())
        self.exit_task = asyncio.create_task(self._watch_exit())

    async def _disconnected(self,code):
        if self.closed or self.disconnect_notified:
            return
        self.disconnect_notified=True
        failure = code if isinstance(code, NativeEventFailure) else NativeEventFailure(code, phase='process_exit')
        self.failure = self.failure or failure
        for future in tuple(self.pending.values()):
            if not future.done():
                future.set_exception(self.failure)
        if self.on_disconnect is not None:
            # Existing login/probe callbacks consume a stable code only. The
            # driver can read failure metadata without exposing native payloads.
            await self.on_disconnect(self.failure.code)

    async def _diagnose(self, value):
        self.diagnostics.append(value)
        del self.diagnostics[:-100]
        if self.on_diagnostic is not None:
            await self.on_diagnostic(value)

    async def _watch_exit(self):
        await self.process.wait()
        await self._disconnected("native_disconnected")

    async def _discard_stderr(self):
        # Drain bounded chunks to prevent a filled pipe. Native diagnostics may
        # contain prompts, URLs or credentials: never log/store them by default.
        while await self.process.stderr.read(4096):
            pass

    async def write(self, frame: dict):
        payload = json.dumps(frame, ensure_ascii=False, allow_nan=False).encode() + b"\n"
        if len(payload) > MAX_FRAME:
            raise ProviderAdmissionError("native_frame_too_large")
        if self.closed or self.process is None or self.process.returncode is not None:
            raise ProviderAdmissionError("native_disconnected")
        async with self._write_lock:
            self.process.stdin.write(payload)
            await self.process.stdin.drain()

    async def notify(self, method: str, params: dict | None = None):
        await self.write({"method": method, "params": params or {}})

    async def call(self, method: str, params: dict | None = None):
        self.sequence += 1
        identifier = self.sequence
        future = asyncio.get_running_loop().create_future()
        self.pending[identifier] = future
        try:
            await self.write({"id": identifier, "method": method, "params": params or {}})
            return await asyncio.wait_for(future, self.timeout)
        except asyncio.TimeoutError:
            raise ProviderAdmissionError("native_request_timeout") from None
        finally:
            self.pending.pop(identifier, None)

    async def _answer(self, frame):
        try:
            if self.on_request is None:
                raise ProviderAdmissionError("native_request_not_supported")
            params = frame.get("params", {})
            if not isinstance(params, dict):
                raise ProviderAdmissionError("invalid_native_request")
            params = {**params, "_native_request_id": str(frame["id"])}
            result = await self.on_request(frame["method"], params)
            await self.write({"id": frame["id"], "result": result})
        except asyncio.CancelledError:
            raise
        except Exception:
            try:
                await self.write({"id": frame["id"], "error": {
                    "code": -32603, "message": "Request unavailable under the active policy"}})
            except Exception:
                pass

    async def _read(self):
        failure = NativeEventFailure('native_disconnected', phase='process_exit')
        phase, method = 'decode_frame', None
        try:
            while line := await self.process.stdout.readline():
                phase, method = 'decode_frame', None
                if len(line) > MAX_FRAME:
                    failure = NativeEventFailure('native_frame_too_large', phase=phase)
                    break
                frame = json.loads(line)
                if not isinstance(frame, dict):
                    failure = NativeEventFailure('invalid_native_frame', phase=phase)
                    break
                if 'method' in frame and not isinstance(frame['method'], str):
                    failure = NativeEventFailure('invalid_native_frame', phase=phase)
                    break
                if "method" in frame and "id" in frame:
                    phase, method = 'request', frame['method']
                    if len(self.request_tasks) >= 32:
                        failure = NativeEventFailure('native_request_overload', phase=phase, method=method)
                        break
                    task = asyncio.create_task(self._answer(frame))
                    self.request_tasks.add(task)
                    task.add_done_callback(self.request_tasks.discard)
                elif "method" in frame:
                    phase, method = 'notification', frame['method']
                    if self.on_notification is not None:
                        try:
                            params = frame.get('params', {})
                            if not isinstance(params, dict):
                                if isinstance(method, str) and method in NONCRITICAL_NOTIFICATIONS:
                                    raise NonCriticalNativeEvent(method=method, exception='TypeError')
                                raise NativeEventFailure('invalid_native_notification', phase=phase, method=method)
                            await self.on_notification(method, params)
                        except NonCriticalNativeEvent as exc:
                            # Only parser-marked telemetry may be ignored. A
                            # permission or persistence exception from emit is
                            # never downgraded because its event is optional.
                            if method not in NONCRITICAL_NOTIFICATIONS:
                                raise NativeEventFailure('invalid_native_notification', phase=phase,
                                                         method=method, exception=exc)
                            phase = 'diagnostic'
                            await self._diagnose({'code': 'native_notification_ignored',
                                'severity': 'warning', 'diagnostic': exc.diagnostic})
                elif frame.get("id") in self.pending:
                    phase = 'protocol_response'
                    future = self.pending[frame["id"]]
                    if not future.done():
                        if "error" in frame:
                            if self.on_protocol_error is not None:
                                self.on_protocol_error(frame["error"])
                            future.set_exception(ProviderAdmissionError("native_rpc_refused"))
                        else:
                            future.set_result(frame.get("result", {}))
        except asyncio.CancelledError:
            raise
        except (ValueError, TypeError, OSError, asyncio.LimitOverrunError) as exc:
            # A valid frame whose callback failed is distinct from undecodable
            # JSON. Preserve the phase instead of calling every error a frame.
            if phase == 'decode_frame':
                failure = NativeEventFailure('invalid_native_frame', phase=phase, exception=exc)
            else:
                failure = native_failure(exc, phase=phase, method=method)
        except Exception as exc:
            failure = native_failure(exc, phase=phase, method=method)
        finally:
            if failure.code != 'native_disconnected':
                self.failure = failure
                try:
                    await self._diagnose({'code': failure.code, 'severity': 'error',
                        'diagnostic': failure.diagnostic})
                except Exception:
                    # The original failure remains authoritative if the same
                    # emission boundary cannot persist its diagnostic either.
                    pass
            await self._disconnected(failure)

    async def close(self):
        if self._close_task is not None and self._close_task.done() and (
                self._close_task.cancelled() or self._close_task.exception() is not None):
            self._close_task = None
        if self._close_task is None:
            self.closed = True
            self._close_task = asyncio.create_task(self._close())
            self._close_task.add_done_callback(retrieve_cleanup)
        try:
            # Caller cancellation cannot strand a TERM-only process or make a
            # later close incorrectly return before the owned process is reaped.
            await asyncio.shield(self._close_task)
        except asyncio.CancelledError:
            signal_owned_process(self.process, signal.SIGKILL)
            raise

    async def _close(self):
        self.closed = True
        for future in self.pending.values():
            if not future.done():
                future.set_exception(ProviderAdmissionError("native_disconnected"))
        try:
            await terminate_owned_process(self.process)
        finally:
            tasks = [task for task in (self.reader_task, self.stderr_task, self.exit_task, *self.request_tasks)
                     if task is not None and task is not asyncio.current_task()]
            pending = await drain_tasks(tasks, timeout=0.1, cancel=True, component="native transport")
            if pending:
                raise ProviderAdmissionError("native_shutdown_incomplete")
