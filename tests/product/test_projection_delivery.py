"""Presentation replays journals and never re-executes successful source actions."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from harness.core import Capability, Registry, Runtime
from harness.core.event_delivery import DurableEventConsumer
from harness.product.config import Workspace
from harness.product.projection import RuntimeProjection
from harness.product.store import ProductError, ProductStore, fingerprint


def build(tmp_path):
    product = ProductStore(tmp_path / "product")
    workspace = Workspace("main")
    session = product.create_session("alice", workspace, "codex", "personal", "Test")
    task, _ = product.create_task(session, "Read sources", "request", per_user=10, total=20)
    binding = {
        "workspace_id": "main",
        "session_id": session["id"],
        "task_id": task["id"],
        "user_id": "alice",
        "runtime_scope": fingerprint({"tenant": "test", "workspace": "main"}),
    }
    effects = []
    registry = Registry()
    registry.register(Capability("fixture.read", "Read", lambda a, c: effects.append(1) or {"measured": 42}))
    runtime = Runtime(registry, tmp_path / "runtime.sqlite3")
    return product, runtime, binding, effects


def run_bound(product, runtime, binding):
    run = runtime.create_run("Read")
    product.bind_runtime_run(binding["runtime_scope"], run, binding)
    return run


def test_cursor_is_per_consumer_and_run_and_does_not_skip_other_work(tmp_path):
    runtime = Runtime(Registry(), tmp_path / "runtime.sqlite3")
    first = runtime.create_run("first")
    second = runtime.create_run("second")
    runtime.emit("example", {"n": 1}, first)
    runtime.emit("example", {"n": 2}, second)
    seen = []
    consumer = DurableEventConsumer(
        runtime.store, "consumer", lambda event: seen.append(event["run_id"]), run_id=first
    )
    consumer.replay(first)
    with pytest.raises(PermissionError):
        consumer.replay(second)
    another = []
    independent = DurableEventConsumer(
        runtime.store, "consumer", lambda event: another.append(event["run_id"]), run_id=second
    )
    independent.replay(second)
    assert seen and all(value == first for value in seen)
    assert another and all(value == second for value in another)
    assert consumer.cursor(first) > 0 and independent.cursor(second) > 0
    runtime.store.close()


def test_partial_frame_failure_replays_once_without_reexecuting_source(tmp_path, monkeypatch):
    product, runtime, binding, effects = build(tmp_path)
    allowed = True

    def authorize(name, args):
        if not allowed:
            raise ProductError("identity_revoked", "Revoked", 403)

    projection = RuntimeProjection(
        product, runtime, binding, durable=True, validate_authority=authorize
    ).attach()
    run = run_bound(product, runtime, binding)
    real_event = product._event
    fail_once = True

    def failing_event(db, session, event_type, payload, *args, **kwargs):
        nonlocal fail_once
        if event_type == "tool.completed" and fail_once:
            fail_once = False
            raise RuntimeError("fixture subscriber storage failure after first frame")
        return real_event(db, session, event_type, payload, *args, **kwargs)

    monkeypatch.setattr(product, "_event", failing_event)
    result = runtime.call("fixture.read", {}, run_id=run)
    assert result.ok and effects == [1]
    before = product.events(binding["session_id"])
    assert len([value for value in before if value["type"] == "tool.started"]) == 1
    assert not any(value["type"] == "tool.completed" for value in before)
    projection.recover()
    after = product.events(binding["session_id"])
    assert len([value for value in after if value["type"] == "tool.started"]) == 1
    assert len([value for value in after if value["type"] == "tool.completed"]) == 1
    assert len([value for value in after if value["type"] == "internal_identifiers"]) == 3
    assert effects == [1]
    sequences = [value["sequence"] for value in after]
    projection.recover()
    assert [value["sequence"] for value in product.events(binding["session_id"])] == sequences
    allowed = False
    with pytest.raises(ProductError, match="Revoked"):
        projection.recover()
    assert effects == [1]
    runtime.store.close()
    product.close()


def test_restart_after_durable_source_completion_reconstructs_activity(tmp_path):
    product, runtime, binding, effects = build(tmp_path)
    run = run_bound(product, runtime, binding)
    result = runtime.call("fixture.read", {}, run_id=run)
    assert result.ok and effects == [1]
    runtime.store.close()
    restored = Runtime(Registry(), tmp_path / "runtime.sqlite3")
    projection = RuntimeProjection(
        product, restored, binding, durable=True, validate_authority=lambda name, args: None
    ).attach()
    assert projection.recover() > 0
    events = product.events(binding["session_id"])
    started = [value for value in events if value["type"] == "tool.started"]
    finished = [value for value in events if value["type"] == "tool.completed"]
    assert len(started) == len(finished) == 1
    assert finished[0]["payload"]["first_sequence"] == started[0]["sequence"]
    assert finished[0]["payload"]["duration_ms"] >= 0 and effects == [1]
    projection.recover()
    assert len(product.events(binding["session_id"])) == len(events)
    restored.store.close()
    product.close()


def test_another_task_or_revoked_source_is_never_replayed(tmp_path):
    product, runtime, binding, effects = build(tmp_path)
    run = run_bound(product, runtime, binding)
    runtime.call("fixture.read", {}, run_id=run)

    def no_source(name, args):
        if name == "fixture.read":
            raise ProductError("source_scope_denied", "Source revoked", 403)

    projection = RuntimeProjection(
        product, runtime, binding, durable=True, validate_authority=no_source
    ).attach()
    with pytest.raises(ProductError, match="Source revoked"):
        projection.recover()
    assert not any(value["type"].startswith("tool.") for value in product.events(binding["session_id"]))
    product.task_state(binding["task_id"], "completed")
    session = product.session(binding["session_id"], "alice")
    other, _ = product.create_task(session, "Other", "other", per_user=10, total=20)
    foreign = dict(binding, task_id=other["id"])
    second = RuntimeProjection(
        product, runtime, foreign, durable=True, validate_authority=lambda n, a: None
    ).attach()
    with pytest.raises(ProductError) as raised:
        second.recover([run])
    assert raised.value.code == "projection_scope_denied"
    assert effects == [1]
    runtime.store.close()
    product.close()


def test_two_projectors_cannot_duplicate_committed_frames(tmp_path):
    product, runtime, binding, effects = build(tmp_path)
    run = run_bound(product, runtime, binding)
    runtime.call("fixture.read", {}, run_id=run)
    projections = [
        RuntimeProjection(
            product, runtime, binding, durable=True, validate_authority=lambda n, a: None
        ).attach()
        for _ in range(2)
    ]
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda value: value.recover(), projections))
    events = product.events(binding["session_id"])
    assert sum(value["type"] == "tool.started" for value in events) == 1
    assert sum(value["type"] == "tool.completed" for value in events) == 1
    assert effects == [1]
    runtime.store.close()
    product.close()


def test_orphan_repair_does_not_need_active_identity_or_reexecute_handler(tmp_path):
    from types import SimpleNamespace
    from harness.product.projection_delivery import recover_orphaned_session

    product, runtime, binding, effects = build(tmp_path)
    runtime.data_service = None
    run = run_bound(product, runtime, binding)
    runtime.call("fixture.read", {}, run_id=run)
    product.task_state(binding["task_id"], "interrupted")
    broker = SimpleNamespace(
        store=product,
        config=SimpleNamespace(tenant_id="test", workspace=lambda identity: Workspace("main")),
        bridge=SimpleNamespace(runtime=lambda workspace: runtime),
        closed=False,
        identities={},
    )
    result = recover_orphaned_session(broker, binding["session_id"], "alice")
    assert result["recovered"] > 0
    assert (
        len([event for event in product.events(binding["session_id"]) if event["type"] == "tool.completed"])
        == 1
    )
    assert effects == [1] and broker.identities == {}
    second = recover_orphaned_session(broker, binding["session_id"], "alice")
    assert second["recovered"] == 0
    runtime.store.close()
    product.close()


def test_reconnect_repair_queue_is_bounded_and_does_not_wait_for_work():
    import threading, time
    from harness.product.projection_delivery import ProjectionRepairs

    gate = threading.Event()
    started = threading.Event()
    calls = []

    def work(cursor):
        calls.append(cursor)
        started.set()
        gate.wait(2)
        return {"next_cursor": None}

    repairs = ProjectionRepairs()
    try:
        before = time.monotonic()
        assert repairs.submit(("session", "actor"), work)["status"] == "pending"
        assert time.monotonic() - before < 0.5
        assert started.wait(1)
        for _ in range(3):
            assert repairs.submit(("session", "actor"), work)["status"] == "pending"
        assert calls == [None]
    finally:
        gate.set()
        repairs.close()


def test_orphan_repair_handles_scoped_controls_without_recreating_catalogue(tmp_path):
    from types import SimpleNamespace
    from harness.product.projection_delivery import recover_orphaned_session

    product, base, binding, effects = build(tmp_path)
    base.data_service = None
    calls = []
    scoped_registry = Registry()
    scoped_registry.register(
        Capability(
            "harness.capabilities",
            "Discover",
            lambda a, c: (
                calls.append(1) or {"tools": [{"name": "no-longer-admitted", "schema": {"private": True}}]}
            ),
        )
    )
    scoped = Runtime(scoped_registry, base.store)
    run = run_bound(product, scoped, binding)
    assert scoped.call("harness.capabilities", {}, run_id=run).ok
    with pytest.raises(KeyError):
        base.registry.get("harness.capabilities")
    product.task_state(binding["task_id"], "interrupted")
    broker = SimpleNamespace(
        store=product,
        config=SimpleNamespace(tenant_id="test", workspace=lambda identity: Workspace("main")),
        bridge=SimpleNamespace(runtime=lambda workspace: base),
        closed=False,
        identities={},
    )
    result = recover_orphaned_session(broker, binding["session_id"], "alice")
    assert result["recovered"] > 0 and result["denied_or_unavailable"] == 0
    finished = [event for event in product.events(binding["session_id"]) if event["type"] == "tool.completed"]
    assert len(finished) == 1
    assert finished[0]["payload"]["details"]["result"]["data"] == {"kind": "capability_discovery"}
    assert calls == [1] and effects == [] and broker.identities == {}
    base.store.close()
    product.close()


def test_crash_after_product_commit_before_runtime_ack_has_no_duplicate_frames(tmp_path, monkeypatch):
    product, runtime, binding, effects = build(tmp_path)
    projection = RuntimeProjection(
        product, runtime, binding, durable=True, validate_authority=lambda name, args: None
    ).attach()
    run = run_bound(product, runtime, binding)
    ack = projection.consumer._ack
    failed = False

    def crash(run_id, sequence):
        nonlocal failed
        event = runtime.store.events(run_id, after=sequence - 1, limit=1)[0]
        if event["topic"] == "call.completed" and not failed:
            failed = True
            raise RuntimeError("Crash after durable product commit")
        return ack(run_id, sequence)

    monkeypatch.setattr(projection.consumer, "_ack", crash)
    result = runtime.call("fixture.read", {}, run_id=run)
    assert result.ok and effects == [1] and failed
    before = product.events(binding["session_id"])
    assert sum(value["type"] == "tool.completed" for value in before) == 1
    projection.recover()
    assert product.events(binding["session_id"]) == before
    assert effects == [1]
    runtime.store.close()
    product.close()


def test_revocation_between_planning_and_commit_rolls_back_all_source_frames(tmp_path):
    product, runtime, binding, effects = build(tmp_path)
    run = run_bound(product, runtime, binding)
    runtime.call("fixture.read", {}, run_id=run)
    allowed = True

    def validate(name, args):
        return "authorized-proof"

    def commit(proof, name, args):
        assert proof == "authorized-proof"
        if not allowed:
            raise ProductError("authorization_changed", "Source revoked before commit", 403)

    projection = RuntimeProjection(
        product, runtime, binding, durable=True, validate_authority=validate, commit_authority=commit
    ).attach()
    allowed = False
    with pytest.raises(ProductError, match="Source revoked before commit"):
        projection.recover()
    assert not any(value["type"].startswith("tool.") for value in product.events(binding["session_id"]))
    allowed = True
    projection.recover()
    assert sum(value["type"] == "tool.completed" for value in product.events(binding["session_id"])) == 1
    assert effects == [1]
    runtime.store.close()
    product.close()
