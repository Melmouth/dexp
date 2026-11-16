"""Atomic deduplication of presentation frames from a runtime event journal."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json


SCHEMA = """CREATE TABLE IF NOT EXISTS product_projection_receipts(
 id TEXT PRIMARY KEY,session_id TEXT NOT NULL REFERENCES sessions(id),
 task_id TEXT REFERENCES tasks(id),actor_id TEXT NOT NULL,
 consumer_id TEXT NOT NULL,runtime_run_id TEXT NOT NULL,
 runtime_sequence INTEGER NOT NULL CHECK(runtime_sequence>0),
 frame_index INTEGER NOT NULL CHECK(frame_index>=0),
 payload_hash TEXT NOT NULL CHECK(length(payload_hash)=64),
 event_sequence INTEGER NOT NULL REFERENCES events(sequence),created_at REAL NOT NULL)"""


@dataclass
class ProjectionFrame:
    consumer_id: str
    session_id: str
    task_id: str
    actor_id: str
    runtime_run_id: str
    runtime_sequence: int
    index: int = 0


_CURRENT = ContextVar("data_explorer_projection_frame", default=None)


@contextmanager
def delivery_scope(consumer_id, binding, event):
    frame = ProjectionFrame(
        consumer_id,
        binding["session_id"],
        binding["task_id"],
        binding["user_id"],
        event["run_id"],
        event["sequence"],
    )
    token = _CURRENT.set(frame)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def next_receipt(session_id, task_id, event_type, payload, audience):
    frame = _CURRENT.get()
    if frame is None:
        return None
    if session_id != frame.session_id or task_id != frame.task_id:
        raise ValueError("A projection frame cannot escape its bound conversation and task")
    index = frame.index
    frame.index += 1
    content = json.dumps(
        {"type": event_type, "payload": payload, "audience": audience},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    identity = json.dumps(
        [frame.consumer_id, frame.runtime_run_id, frame.runtime_sequence, index], separators=(",", ":")
    )
    return {
        "id": hashlib.sha256(identity.encode()).hexdigest(),
        "session_id": session_id,
        "task_id": task_id,
        "actor_id": frame.actor_id,
        "consumer_id": frame.consumer_id,
        "runtime_run_id": frame.runtime_run_id,
        "runtime_sequence": frame.runtime_sequence,
        "frame_index": index,
        "payload_hash": hashlib.sha256(content.encode()).hexdigest(),
    }


def existing(db, receipt):
    row = db.execute(
        "SELECT payload_hash,event_sequence FROM product_projection_receipts WHERE id=?", (receipt["id"],)
    ).fetchone()
    if row is None:
        return None
    if row["payload_hash"] != receipt["payload_hash"]:
        from .store import ProductError

        raise ProductError(
            "projection_receipt_conflict",
            "Une restitution enregistrée diffère de sa reprise ; aucune duplication n’est publiée.",
            409,
        )
    return row["event_sequence"]


def record(db, receipt, event_sequence, created_at):
    db.execute(
        """INSERT INTO product_projection_receipts(id,session_id,task_id,actor_id,consumer_id,
        runtime_run_id,runtime_sequence,frame_index,payload_hash,event_sequence,created_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        tuple(
            receipt[key]
            for key in (
                "id",
                "session_id",
                "task_id",
                "actor_id",
                "consumer_id",
                "runtime_run_id",
                "runtime_sequence",
                "frame_index",
                "payload_hash",
            )
        )
        + (event_sequence, created_at),
    )


def completion_receipt(consumer_id, binding, event):
    frame = 2147483647
    identity = json.dumps([consumer_id, event["run_id"], event["sequence"], frame], separators=(",", ":"))
    return {
        "id": hashlib.sha256(identity.encode()).hexdigest(),
        "session_id": binding["session_id"],
        "task_id": binding["task_id"],
        "actor_id": binding["user_id"],
        "consumer_id": consumer_id,
        "runtime_run_id": event["run_id"],
        "runtime_sequence": event["sequence"],
        "frame_index": frame,
        "payload_hash": hashlib.sha256(b"projection-event-complete@1").hexdigest(),
    }


def recover_orphaned_session(broker, session_id, actor_id, *, exclude_tasks=(), limit=64, after=None):
    """Repair interrupted presentation from journals under current source rights.

    No provider is admitted, no credential is loaded, and no capability handler
    is called. This technical reader uses original ownership and today's IAM.
    """
    from contextlib import nullcontext
    from harness.core import Runtime, StoreError
    from harness.context.results import CONTROLS
    from harness.knowledge import knowledge_scope
    from harness.persistence.security import state_scope
    from .projection import RuntimeProjection
    from .store import ProductError, fingerprint

    session = broker.store.session(session_id, actor_id)
    workspace = broker.config.workspace(session["workspace_id"])
    if workspace is None:
        raise ProductError("workspace_denied", "Cet espace est indisponible.", 403)
    admin = getattr(broker.store, "admin", None)
    knowledge = getattr(broker, "knowledge", None)
    if admin is not None:
        admin.require(actor_id, workspace.id, "conversation.read")
    after_time, after_run = after or (-1, "")
    with state_scope(actor_id=actor_id, workspace_id=workspace.id), broker.store.read_db() as db:
        rows = db.execute(
            """SELECT r.task_id,r.run_id,r.created_at,t.binding_id,b.content
            FROM product_runtime_runs r JOIN tasks t ON t.id=r.task_id
            JOIN bindings b ON b.id=t.binding_id
            WHERE r.session_id=? AND r.actor_user_id=? AND t.user_id=?
              AND (r.created_at>? OR (r.created_at=? AND r.run_id>?))
            ORDER BY r.created_at,r.run_id LIMIT ?""",
            (session_id, actor_id, actor_id, after_time, after_time, after_run, limit + 1),
        ).fetchall()
    recovered = denied = 0
    base = None
    for row in rows[:limit]:
        if row["task_id"] in exclude_tasks:
            continue
        if broker.closed:
            break
        binding = json.loads(row["content"])
        binding.update(
            session_id=session_id,
            task_id=row["task_id"],
            user_id=actor_id,
            workspace_id=workspace.id,
            runtime_scope=fingerprint({"tenant": broker.config.tenant_id, "workspace": workspace.id}),
        )
        if base is None:
            base = broker.bridge.runtime(workspace)
        consumer_id = "presentation:" + fingerprint(
            {
                key: binding.get(key)
                for key in ("runtime_scope", "workspace_id", "session_id", "task_id", "user_id")
            }
        )
        with base.store._lock:
            present = base.store._connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='runtime_event_consumers'"
            ).fetchone()
            cursor = (
                base.store._connection.execute(
                    "SELECT last_sequence FROM runtime_event_consumers WHERE consumer_id=? AND run_id=?",
                    (consumer_id, row["run_id"]),
                ).fetchone()
                if present
                else None
            )
            pending = base.store._connection.execute(
                "SELECT 1 FROM events WHERE run_id=? AND sequence>? LIMIT 1",
                (row["run_id"], cursor[0] if cursor else 0),
            ).fetchone()
        if not pending:
            continue
        runtime = Runtime(
            base.registry,
            base.store,
            grants=base.grants,
            authorization=base.authorization,
            max_result_bytes=base.max_result_bytes,
            max_stored_result_bytes=base.max_stored_result_bytes,
        )

        def validate(name, arguments, *, binding=binding):
            if broker.closed:
                raise StoreError("server_stopping", "Le service s’arrête.")
            current = broker.store.session(session_id, actor_id)
            if current["workspace_id"] != workspace.id:
                raise StoreError("projection_scope_denied", "Le périmètre de cette restitution a changé.")
            access = broker.store.authorize_session(session_id, actor_id)
            if admin is not None:
                admin.require(actor_id, workspace.id, "conversation.read")
            if knowledge is not None:
                knowledge.authorize_conversation(session_id, actor_id, purpose="history")
            if name is None or name in CONTROLS:
                return (
                    knowledge.context(actor_id, workspace.id, session_id, binding["task_id"], "human")
                    if knowledge
                    else broker.store.authorize_session(session_id, actor_id)
                )
            try:
                capability = base.registry.get(name)
            except KeyError:
                raise StoreError(
                    "projection_capability_unavailable", "Le contrat de ce résultat est indisponible."
                ) from None
            broker.store.authorize_capability(
                workspace.id,
                actor_id,
                capability,
                arguments,
                source_scope=access.get("effective_sources") if workspace.managed else None,
                configured_sources=workspace.sources,
                configured_policy_version=workspace.policy_version,
            )
            if (
                capability.read_only
                and capability.execution_guard
                and capability.execution_role != "assessment"
            ):
                with capability.execution_guard(arguments):
                    pass
            from .sql_scope import validate_sql_source_scope

            validate_sql_source_scope(
                base.data_service,
                name,
                arguments,
                access.get("effective_sources") if workspace.managed else workspace.sources,
            )
            documents = getattr(broker, "documents", None)
            if documents is not None and name.startswith(("repository.", "legacy.file_")):
                for key in ("path", "right", "ops_file"):
                    if isinstance(arguments.get(key), str):
                        documents.authorize_path(session_id, actor_id, arguments[key])
            return (
                knowledge.context(actor_id, workspace.id, session_id, binding["task_id"], "human")
                if knowledge
                else broker.store.authorize_session(session_id, actor_id)
            )

        def commit(proof, name, args, *, binding=binding):
            current = (
                knowledge.context(actor_id, workspace.id, session_id, binding["task_id"], "human")
                if knowledge
                else broker.store.authorize_session(session_id, actor_id)
            )
            if current != proof:
                raise StoreError("authorization_changed", "Le périmètre de restitution a changé.")
            if name is not None and name not in CONTROLS:
                capability = base.registry.get(name)
                if (
                    capability.read_only
                    and capability.execution_guard
                    and capability.execution_role != "assessment"
                ):
                    with capability.execution_guard(args):
                        pass

        try:
            context = (
                knowledge.context(actor_id, workspace.id, session_id, row["task_id"], "human")
                if knowledge is not None
                else None
            )
            with (
                state_scope(actor_id=actor_id, workspace_id=workspace.id),
                knowledge_scope(context) if context is not None else nullcontext(),
                base.source_access_policy.actor_scope(
                    store=broker.store,
                    workspace_id=workspace.id,
                    user_id=actor_id,
                    sources=tuple(context.sources) if context is not None else workspace.sources,
                    expires_at=broker.store.clock() + getattr(broker.config, "max_task_seconds", 300),
                    session_id=session_id,
                    read_only=True,
                )
                if getattr(base, "source_access_policy", None) is not None
                else nullcontext(),
            ):
                projection = RuntimeProjection(
                    broker.store,
                    runtime,
                    binding,
                    durable=True,
                    validate_authority=validate,
                    commit_authority=commit,
                ).attach()
                recovered += projection.recover([row["run_id"]])
        except (ProductError, StoreError, PermissionError):
            denied += 1
    return {
        "recovered": recovered,
        "denied_or_unavailable": denied,
        "more": len(rows) > limit,
        "scope": "own_persisted_tasks_under_current_authority",
        "next_cursor": [rows[limit - 1]["created_at"], rows[limit - 1]["run_id"]]
        if len(rows) > limit
        else None,
    }


class ProjectionRepairs:
    """Bounded asynchronous read repair; request latency never scans old runs."""

    def __init__(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import RLock

        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="presentation-repair")
        self.lock = RLock()
        self.entries = {}
        self.closed = False

    def submit(self, key, work):
        import time

        with self.lock:
            if self.closed:
                return {"status": "stopping"}
            entry = self.entries.get(key)
            if entry and not entry["future"].done():
                return {"status": "pending"}
            after = None
            if entry:
                try:
                    previous = entry["future"].result()
                except Exception as error:
                    previous = {"failed": True, "code": getattr(error, "code", "projection_repair_failed")}
                after = previous.get("next_cursor")
                if after is None and time.monotonic() - entry["submitted"] < 2:
                    return (
                        {"status": "failed", "code": previous["code"]}
                        if previous.get("failed")
                        else {"status": "restricted" if previous.get("denied_or_unavailable") else "current"}
                    )
            if key not in self.entries and len(self.entries) >= 512:
                completed = [identity for identity, value in self.entries.items() if value["future"].done()]
                if not completed:
                    return {"status": "capacity"}
                self.entries.pop(completed[0])
            future = self.executor.submit(work, after)
            self.entries[key] = {"future": future, "submitted": time.monotonic()}
            return {"status": "pending"}

    def close(self):
        from concurrent.futures import wait

        with self.lock:
            self.closed = True
            futures = [entry["future"] for entry in self.entries.values()]
            for future in futures:
                future.cancel()
        wait(futures, timeout=1)
        self.executor.shutdown(wait=False, cancel_futures=True)
