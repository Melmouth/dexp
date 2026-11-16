"""Bound cleanup of tasks owned by the product process.

``wait_for`` waits for cancellation to finish and therefore cannot bound a
cleanup coroutine which is itself waiting inside a shielded library context.
The two waits here bound both the graceful phase and the cancellation phase.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
import logging


logger = logging.getLogger(__name__)


async def drain_tasks(tasks, *, timeout=1.0, cancel=False, component="product"):
    tasks = set(tasks)
    if not tasks:
        return set()
    if cancel:
        for task in tasks:
            if not task.done():
                task.cancel()
    done, pending = await asyncio.wait(tasks, timeout=timeout)
    if pending:
        for task in pending:
            task.cancel()
        cancelled, pending = await asyncio.wait(pending, timeout=timeout)
        done.update(cancelled)
    for task in done:
        if not task.cancelled():
            # Retrieve failures without logging payloads, prompts or credentials.
            error = task.exception()
            if error is not None:
                logger.warning("%s cleanup failed (%s)", component, type(error).__name__)
    if pending:
        logger.error("%s cleanup exceeded its shutdown deadline (%d tasks)", component, len(pending))
        for task in pending:
            # A late failure must still be retrieved after the bounded caller exits.
            task.add_done_callback(_retrieve)
    return pending


def _retrieve(task):
    if not task.cancelled():
        task.exception()


async def bounded_cleanup(awaitable, *, timeout=1.0, component="product"):
    return await drain_tasks([asyncio.create_task(awaitable)], timeout=timeout, component=component)


class CompositionResources:
    """Release synchronous resources when application construction is rejected.

    Composition starts no asynchronous workers or native processes. Their
    ownership begins in the application lifespan, after all routes are mounted.
    """

    def __init__(self):
        self._closers: list[tuple[str, Callable]] = []

    def own(self, component: str, closer: Callable) -> None:
        self._closers.append((component, closer))

    def rejected(self, original: BaseException) -> None:
        for component, closer in reversed(self._closers):
            try:
                closer()
            except BaseException as error:
                # Keep the construction failure authoritative and omit payloads.
                original.add_note(f"{component} cleanup failed ({type(error).__name__})")
        self._closers.clear()


class ShutdownSequence:
    """Attempt every cleanup and report failures after ownership is released."""

    def __init__(self):
        self.failures: list[BaseException] = []

    async def attempt(self, component: str, operation: Callable, *, threaded=False):
        try:
            if threaded:
                return await asyncio.to_thread(operation)
            return await operation()
        except BaseException as error:
            error.add_note(f"Product shutdown component: {component}")
            self.failures.append(error)

    async def bounded(self, component: str, operation: Callable, *, timeout: float):
        async def close():
            task = asyncio.create_task(operation())
            pending = await drain_tasks([task], timeout=timeout, component=component)
            if pending:
                raise TimeoutError(f"{component} cleanup exceeded its shutdown deadline")
            if task.cancelled():
                # Cooperative cancellation is the existing bounded-stop
                # contract. An explicit failure or an unreaped task is not.
                return
            # drain_tasks retrieves/logs only the type; failure still reaches
            # this owner instead of becoming an apparently successful stop.
            task.result()

        await self.attempt(component, close)

    async def drain(self, component: str, tasks, *, timeout: float, cancel=False):
        owned = tuple(tasks)

        async def close():
            pending = await drain_tasks(owned, timeout=timeout, cancel=cancel, component=component)
            if pending:
                raise TimeoutError(f"{component} cleanup exceeded its shutdown deadline")
            failures = [task.exception() for task in owned if not task.cancelled()]
            failures = [error for error in failures if error is not None]
            if len(failures) == 1:
                raise failures[0]
            if failures:
                raise BaseExceptionGroup(f"{component} cleanup failed", failures)

        await self.attempt(component, close)

    def finish(self, original: BaseException | None = None):
        if original is not None:
            for failure in self.failures:
                original.add_note("Additional product cleanup failure: " + type(failure).__name__)
            return
        if len(self.failures) == 1:
            raise self.failures[0]
        if self.failures:
            raise BaseExceptionGroup("Product shutdown failed", self.failures)


@asynccontextmanager
async def application_lifespan(
    *,
    store,
    providers,
    bridge,
    broker,
    notifications,
    catalog_maintenance,
    dispatcher,
    native_auth_coordinator,
    stopping,
    running,
    authentication_jobs,
    distributed,
):
    """Start owned workers only after composition; release all resources on exit."""
    dispatch_task = None
    catalog_task = None
    original = None
    try:
        if not distributed:
            await asyncio.to_thread(store.recover)
        if dispatcher.health.enabled:
            dispatch_task = asyncio.create_task(dispatcher.run())
            if catalog_maintenance.enabled:
                catalog_task = asyncio.create_task(catalog_maintenance.run(stopping))
        yield
    except BaseException as error:
        original = error
        raise
    finally:
        stopping.set()
        cleanup = ShutdownSequence()
        await cleanup.attempt("catalog maintenance", catalog_maintenance.close)
        background = [task for task in (catalog_task, dispatch_task) if task is not None]
        await cleanup.drain("background workers", background, cancel=True, timeout=2.0)
        coordinator = native_auth_coordinator()
        if coordinator is not None:
            await cleanup.bounded("native authentication", coordinator.close, timeout=3.0)
        # A failed interruption write must not prevent cancellation or closing
        # the provider, broker, notifications, runtime and state authority.
        snapshot = list(running.items())
        for task_id, task in snapshot:
            if not distributed:
                await cleanup.attempt(
                    "turn interruption",
                    lambda task_id=task_id: asyncio.to_thread(
                        store.task_state, task_id, "interrupted", "server_stopping"
                    ),
                )
            task.cancel()
        await cleanup.drain("product turns", [task for _, task in snapshot], timeout=2.0)
        await cleanup.drain(
            "authentication jobs", list(authentication_jobs.values()), cancel=True, timeout=2.0
        )
        closer = getattr(providers, "close", None)
        if callable(closer):
            await cleanup.bounded("providers", closer, timeout=3.0)
        await cleanup.attempt("MCP broker", broker.close)
        await cleanup.attempt("event notifications", notifications.close, threaded=True)
        await cleanup.attempt("runtime bridge", bridge.close, threaded=True)
        await cleanup.attempt("product store", store.close, threaded=True)
        cleanup.finish(original)
