"""Own worker claims and renewable leases without changing execution authority."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
import time

from .auth import Principal
from .config import ProductConfig
from .store import ProductError, ProductStore
from .task_leases import execution_lease


@dataclass(frozen=True)
class DispatchStatus:
    state: str
    checked_at: float


class DispatchHealth:
    """Publish only fixed health codes, never failed claim payloads or errors."""

    def __init__(self, enabled: bool):
        self.enabled = enabled
        self.status = DispatchStatus("starting" if enabled else "disabled", time.monotonic())

    def update(self, state: str) -> None:
        self.status = DispatchStatus(state, time.monotonic())

    def snapshot(self) -> dict:
        status = self.status
        # A stuck claim or an unexpectedly dead dispatcher must not stay ready.
        state = status.state
        if self.enabled and state == "ready" and time.monotonic() - status.checked_at > 30:
            state = "unavailable"
        return {"status": state, "ready": state in {"disabled", "ready"}}


@asynccontextmanager
async def renewed_dispatch_lease(
    store: ProductStore,
    task_id: str,
    owner: str,
    generation: int,
    *,
    ttl: int,
    revalidate: Callable[[], Awaitable[None]] | None = None,
):
    """Fence writes, renew ownership, and cancel execution when renewal fails."""
    current = asyncio.current_task()

    async def renew():
        try:
            while True:
                await asyncio.sleep(max(1, ttl / 3))
                await asyncio.to_thread(store.renew_dispatch, task_id, owner, generation, ttl=ttl)
                if revalidate is not None:
                    await revalidate()
        except asyncio.CancelledError:
            raise
        except Exception:
            current.cancel()

    renewer = asyncio.create_task(renew())
    try:
        with execution_lease(store, task_id, owner, generation):
            await asyncio.to_thread(store.assert_dispatch, task_id, owner, generation)
            yield
    finally:
        renewer.cancel()
        await asyncio.gather(renewer, return_exceptions=True)
        await asyncio.to_thread(store.finish_dispatch, task_id, owner, generation)


class ProductDispatcher:
    """Compose claim routing with existing turn, document and login services."""

    def __init__(
        self,
        config: ProductConfig,
        store: ProductStore,
        providers,
        *,
        worker_id: str,
        stopping: asyncio.Event,
        running: dict,
        authentication_jobs: dict,
        execute_turn: Callable[..., Awaitable],
        workspace_for: Callable,
        jobs,
        documents,
        native_auth: Callable,
        distributed: bool,
    ):
        self.config = config
        self.store = store
        self.providers = providers
        self.worker_id = worker_id
        self.stopping = stopping
        self.running = running
        self.authentication_jobs = authentication_jobs
        self.execute_turn = execute_turn
        self.workspace_for = workspace_for
        self.jobs = jobs
        self.documents = documents
        self.native_auth = native_auth
        self.distributed = distributed
        self.health = DispatchHealth(config.execution_role in {"combined", "worker"})

    async def _revalidate_turn(self, task, session, user):
        await asyncio.to_thread(self.workspace_for, user, session["workspace_id"])
        await asyncio.to_thread(self.store.authorize_session, session["id"], user.user_id, write=True)
        binding = await asyncio.to_thread(self.store.binding, task["binding_id"])
        if binding.get("connection_id"):
            await asyncio.to_thread(
                self.store.can_use_connection, user.user_id, session["workspace_id"], binding["connection_id"]
            )
        if await asyncio.to_thread(self.store.revoked, user):
            raise ProductError("identity_revoked", "Votre connexion a été révoquée.", 401)

    async def run_turn(self, task, session, user, lease=None):
        if lease is None:
            return await self.execute_turn(task, session, user)
        owner, generation = lease
        try:
            async with renewed_dispatch_lease(
                self.store,
                task["id"],
                owner,
                generation,
                ttl=self.config.worker_lease_seconds,
                revalidate=lambda: self._revalidate_turn(task, session, user),
            ):
                await self.execute_turn(task, session, user, lease)
        except ProductError as error:
            if error.code != "task_ownership_lost":
                raise
        finally:
            self.running.pop(task["id"], None)

    async def run_document(self, claim):
        from .documents import DocumentProcessor

        task_id = claim["task"]["id"]
        try:
            # Keep terminal job writes fenced, including cancellation/failure.
            async with renewed_dispatch_lease(
                self.store, task_id, self.worker_id, claim["generation"], ttl=self.config.worker_lease_seconds
            ):
                try:
                    await asyncio.to_thread(self.jobs.finish, task_id, "running")
                    result = await asyncio.to_thread(
                        DocumentProcessor(self.documents).handle, claim["context"]["payload"]
                    )
                    await asyncio.to_thread(
                        self.jobs.finish,
                        task_id,
                        "completed" if result["status"] == "ready" else "failed",
                        result.get("error_code"),
                    )
                except asyncio.CancelledError:
                    try:
                        await asyncio.to_thread(
                            self.jobs.finish, task_id, "interrupted", "processing_interrupted"
                        )
                    except ProductError:
                        pass
                    raise
                except Exception as error:
                    try:
                        await asyncio.to_thread(
                            self.jobs.finish,
                            task_id,
                            "failed",
                            getattr(error, "code", "document_extraction_failed"),
                        )
                    except ProductError:
                        pass
        finally:
            self.running.pop(task_id, None)

    async def _authenticate(self, claim):
        try:
            await self.native_auth().execute(claim)
        finally:
            self.authentication_jobs.pop(claim["id"], None)

    async def claim_once(self) -> bool:
        """A successful empty or capacity-limited poll is a healthy worker."""
        capacity = min(
            self.config.max_concurrent_total,
            getattr(self.providers, "maximum_workers", self.config.max_concurrent_total),
        )
        if len(self.running) + len(self.authentication_jobs) >= capacity:
            return False
        authentication = (
            (
                await asyncio.to_thread(
                    self.store.claim_native_login,
                    self.worker_id,
                    self.config.native_host_id,
                    ttl=self.config.worker_lease_seconds,
                )
            )
            if self.distributed
            else None
        )
        if authentication:
            from .native_process import retrieve_cleanup

            job = asyncio.create_task(self._authenticate(authentication))
            self.authentication_jobs[authentication["id"]] = job
            job.add_done_callback(retrieve_cleanup)
            return True
        claim = await asyncio.to_thread(
            self.store.claim_dispatch,
            self.worker_id,
            self.config.native_host_id,
            ttl=self.config.worker_lease_seconds,
            background_only=not self.distributed,
        )
        if not claim:
            return False
        task = claim["task"]
        if claim["context"].get("job_kind") == "document.extract":
            execution = self.run_document(claim)
        else:
            values = dict(claim["context"]["principal"])
            values["groups"] = tuple(values["groups"])
            user = Principal(**values)
            session = await asyncio.to_thread(self.store.session, task["session_id"], user.user_id)
            execution = self.run_turn(task, session, user, (self.worker_id, claim["generation"]))
        self.running[task["id"]] = asyncio.create_task(execution)
        return True

    async def run(self):
        try:
            while not self.stopping.is_set():
                try:
                    claimed = await self.claim_once()
                    self.health.update("ready")
                    if claimed:
                        continue
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self.health.update("unavailable")
                    await asyncio.sleep(0.5)
                try:
                    await asyncio.wait_for(self.stopping.wait(), timeout=0.2)
                except asyncio.TimeoutError:
                    pass
        finally:
            self.health.update("stopped" if self.stopping.is_set() else "unavailable")
