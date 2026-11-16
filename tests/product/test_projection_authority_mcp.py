"""Scoped MCP controls and metadata retain authorized durable presentation."""

from backend_test import env, signing  # noqa: F401
from test_document_creation_policy import document_product  # noqa: F401


def test_scoped_controls_and_source_guards_project_without_subscriber_failures(document_product):
    product = document_product

    async def plan(mcp, _binding):
        control = await product.provider.call(mcp, "harness_capabilities", {}, "scoped-control")
        assert control["ok"], control
        metadata = await product.provider.call(
            mcp,
            "describe_schema",
            {"db": "business", "schema": "main", "table": "orders"},
            "scoped-source-metadata",
        )
        assert metadata["ok"], metadata

    events = product.execute(plan)
    completed = [event for event in events if event["type"] == "tool.completed"]
    assert {event["payload"]["name"] for event in completed} >= {"harness_capabilities", "describe_schema"}
    assert sum(event["payload"]["name"] == "harness_capabilities" for event in completed) == 1
    assert sum(event["payload"]["name"] == "describe_schema" for event in completed) == 1
    runtime = product.app.state.runtime_bridge.runtime(product.workspace)
    failures = [event for event in runtime.store.events(limit=1000) if event["topic"] == "subscriber.failed"]
    assert failures == []
    # The source policy remains explicitly scoped; presenting the receipt did
    # not turn actor-less calls into authorized access.
    import pytest
    from harness.access import SourceAccessDenied

    assert runtime.source_access_policy.actor_scoped
    with pytest.raises(SourceAccessDenied):
        runtime.source_access_policy.require("business")


def test_collaboration_and_activation_can_be_read_inside_a_writer_fence(tmp_path):
    """The commit fence must not open a second SQLite writer and wait 15s."""
    from harness.product.store import ProductStore
    from harness.product.config import Workspace
    from harness.access import SourceAccessPolicy, SourceAccessDenied
    from harness.core import Capability, Registry, Runtime
    from harness.product.projection import RuntimeProjection
    from harness.product.store import fingerprint
    from contextlib import contextmanager
    import pytest

    clock = [1000.0]
    store = ProductStore(tmp_path / "product", clock=lambda: clock[0])
    store.ensure_workspace("main", "tenant", "alice", sources=["protected"])
    workspace = Workspace("main", managed=True, sources=("protected",))
    session = store.create_session("alice", workspace, "codex", "account", "Read")
    task, _ = store.create_task(session, "Read", "request", per_user=1, total=2)
    binding = store.binding(session["binding_id"]) | {
        "task_id": task["id"],
        "runtime_scope": fingerprint({"tenant": "tenant", "workspace": "main"}),
    }
    policy = SourceAccessPolicy({"protected": "identity_only"})
    policy.require_actor_scope()

    @contextmanager
    def actor():
        with policy.actor_scope(
            store=store,
            workspace_id="main",
            user_id="alice",
            sources=("protected",),
            expires_at=2000,
            session_id=session["id"],
            read_only=True,
        ):
            yield

    store.activate_source("main", "alice", "protected", ttl_seconds=10, session_id=session["id"])
    with store.db(), actor():
        assert store.collaboration_enabled("main")
        assert store.source_activation("main", "alice", "protected", session_id=session["id"])["active"]
        policy.require("protected")
        # An in-flight reader may be drained while another thread owns the
        # publication fence. It must finish rather than wait for a second
        # SQLite writer until busy_timeout expires during shutdown.
        from threading import Event
        from harness.product.projection_delivery import ProjectionRepairs

        completed = Event()
        repairs = ProjectionRepairs()

        def read_current_activation(_cursor):
            with actor():
                policy.require("protected")
            completed.set()
            return {"next_cursor": None}

        try:
            repairs.submit((session["id"], "alice"), read_current_activation)
            assert completed.wait(2), "A read-only repair waited for the publication writer"
        finally:
            repairs.close()

    @contextmanager
    def guard(arguments):
        with policy.operation(("protected",)):
            yield

    calls = []
    registry = Registry()
    registry.register(
        Capability(
            "protected.read", "Read", lambda a, c: calls.append(1) or {"value": 42}, execution_guard=guard
        )
    )
    runtime = Runtime(registry, tmp_path / "runtime.sqlite3")
    runtime.source_access_policy = policy
    run = runtime.create_run("Read")
    store.bind_runtime_run(binding["runtime_scope"], run, binding)

    def validate(name, args):
        if name is not None:
            policy.require("protected")
        return "current-source-rights"

    def commit(proof, name, args):
        assert proof == "current-source-rights"
        if name is not None:
            policy.require("protected")

    projection = RuntimeProjection(
        store, runtime, binding, durable=True, validate_authority=validate, commit_authority=commit
    )
    projection.authority_scope = actor
    projection.attach()
    try:
        with actor():
            assert runtime.call("protected.read", {}, run_id=run).ok
        completed = [event for event in store.events(session["id"]) if event["type"] == "tool.completed"]
        assert len(completed) == 1
        assert not any(event["topic"] == "subscriber.failed" for event in runtime.store.events(run))
        clock[0] = 1010
        with actor(), pytest.raises(SourceAccessDenied):
            policy.require("protected")
        assert calls == [1]
    finally:
        runtime.store.close()
        store.close()
