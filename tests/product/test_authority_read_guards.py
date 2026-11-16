"""A coherent read guard never grants an action after an authority change."""

from contextlib import contextmanager
from dataclasses import replace
from threading import Thread
from types import SimpleNamespace

import pytest

from harness.core import Capability, Registry, Runtime, StoreError
from harness.product.store import ProductError, fingerprint
from harness.product.runtime_bridge import MCPBroker
from test_knowledge_authority import system as governed_system  # noqa: F401


def independent_change(action):
    errors = []

    def run():
        try:
            action()
        except BaseException as error:
            errors.append(error)

    thread = Thread(target=run)
    thread.start()
    thread.join(timeout=3)
    assert not thread.is_alive() and not errors, errors


@pytest.mark.parametrize("governed_system", ["sqlite"], indirect=True)
@pytest.mark.parametrize("boundary", ["inside_first", "between_units"])
def test_tool_only_permission_is_rechecked_and_exit_failure_keeps_its_code(
    governed_system, tmp_path, monkeypatch, boundary
):
    import harness.product.access_evaluation as evaluations

    authority, store, data, original = governed_system
    store.admin = authority.admin
    effects = []
    registry = Registry()
    registry.register(
        Capability(
            "fixture.modify",
            "A trusted test-side operation",
            lambda args, ctx: effects.append(1) or {"done": True},
            permission="fixture.write",
            read_only=False,
            mutation_class="technical",
        )
    )
    runtime = Runtime(
        registry,
        tmp_path / "journal.sqlite3",
        grants=("read", "fixture.write"),
        authorization={"mode": "required", "technical_capabilities": ["fixture.modify"]},
    )
    runtime.data_service = data
    binding = {
        **original,
        "role": "main",
        "principal_issued_at": store.clock() - 1,
        "principal_expires_at": store.clock() + 300,
    }
    configured = replace(
        authority.config,
        workspaces=(replace(authority.config.workspace("space"), capabilities=("read", "fixture.write")),),
    )
    broker = MCPBroker(
        configured, SimpleNamespace(admit=lambda binding: None, runtime=lambda ws: runtime), store
    )
    broker.knowledge = authority
    prepared = broker._prepare_identity(binding, broker._key(binding))
    scoped = prepared[0]._harness_runtime_projection.runtime
    scope = fingerprint({"tenant": authority.config.tenant_id, "workspace": "space"})

    def call(key):
        run = scoped.create_run("Trusted operation")
        store.bind_runtime_run(scope, run, binding)
        return scoped.call("fixture.modify", {}, run_id=run, idempotency_key=key)

    try:
        assert call("before").ok and effects == [1]
        admin = authority.admin
        owner = SimpleNamespace(user_id="alice")
        permissions = sorted(admin.effective("alice", "space")["permissions"] - {"workspace.manage"})

        def revoke():
            state = admin.state(owner)
            admin.mutate(
                owner,
                "profile",
                "no-operation",
                {
                    "label": "Without operation",
                    "permissions": permissions,
                    "expected_revision": state["revision"],
                    "idempotency_key": "guard-profile",
                },
            )
            state = admin.state(owner)
            admin.mutate(
                owner,
                "assignment",
                "alice",
                {
                    "workspace_id": "space",
                    "profile_ids": ["no-operation"],
                    "sources": ["business"],
                    "connections": [],
                    "active": True,
                    "expected_revision": state["revision"],
                    "idempotency_key": "guard-assignment",
                },
            )

        pending = [False]
        changed = [False]
        real = store.authorize_capability

        def checked(ws, actor, capability, *args, **kwargs):
            value = real(ws, actor, capability, *args, **kwargs)
            if capability.name == "fixture.modify" and not changed[0]:
                pending[0] = True
                if boundary == "inside_first":
                    changed[0] = True
                    independent_change(revoke)
            return value

        monkeypatch.setattr(store, "authorize_capability", checked)
        real_fresh = evaluations.fresh

        @contextmanager
        def fresh():
            if boundary == "between_units" and pending[0] and not changed[0]:
                changed[0] = True
                independent_change(revoke)
            with real_fresh():
                yield

        monkeypatch.setattr(evaluations, "fresh", fresh)
        # Exercise the exact MCP admission callback, before Runtime's separate
        # rejection/projection guards can legitimately perform another check.
        validator = prepared[0]._harness_runtime_projection.validate_authority
        with pytest.raises(StoreError) as refused:
            validator("fixture.modify", {})
        assert changed[0]
        assert refused.value.code == (
            "authorization_changed" if boundary == "inside_first" else "permission_denied"
        )
        assert effects == [1]
    finally:
        runtime.store.close()


@pytest.mark.parametrize("governed_system", ["sqlite"], indirect=True)
@pytest.mark.parametrize("change", ["token", "share", "sources"])
def test_context_own_read_unit_checks_current_scope_after_it_closes(governed_system, monkeypatch, change):
    authority, store, _, binding = governed_system
    share = store.share_session(binding["session_id"], "alice", "bob", "reader")
    actor = "bob"
    principal = SimpleNamespace(user_id=actor, issued_at=store.clock() - 1, expires_at=store.clock() + 300)
    original = authority._context
    changed = False

    def context(*args, **kwargs):
        nonlocal changed
        value = original(*args, **kwargs)
        if not changed:
            changed = True
            if change == "token":
                independent_change(lambda: store.revoke(actor))
            elif change == "share":
                independent_change(
                    lambda: store.share_session(
                        binding["session_id"],
                        "alice",
                        actor,
                        "reader",
                        expected_revision=share["revision"],
                        active=False,
                    )
                )
            else:
                independent_change(
                    lambda: store.set_member(
                        "space", "alice", actor, "analyst", sources=[], expected_revision=1
                    )
                )
        return value

    monkeypatch.setattr(authority, "_context", context)
    with pytest.raises(ProductError):
        authority.context(principal, "space", binding["session_id"], caller="human")
    assert changed


@pytest.mark.parametrize("governed_system", ["sqlite"], indirect=True)
def test_cancelled_worker_lease_between_read_phases_admits_no_handler(governed_system, tmp_path, monkeypatch):
    import harness.product.access_evaluation as evaluations
    from harness.product.task_leases import execution_lease

    authority, store, data, original = governed_system
    now = store.clock()
    store.enqueue_dispatch(
        original["task_id"],
        {"principal": {"user_id": "alice", "expires_at": now + 300}, "connection_mode": "enterprise_api"},
    )
    claim = store.claim_dispatch("guard-worker", "guard-host", ttl=30)
    assert claim and claim["task"]["id"] == original["task_id"]
    effects = []
    registry = Registry()
    registry.register(Capability("fixture.read", "Read", lambda a, c: effects.append(1) or {"observed": 1}))
    runtime = Runtime(registry, tmp_path / "leased-journal.sqlite3")
    runtime.data_service = data
    binding = {
        **original,
        "principal_issued_at": now - 1,
        "principal_expires_at": now + 300,
        "lease_owner": "guard-worker",
        "lease_generation": claim["generation"],
    }
    broker = MCPBroker(
        authority.config, SimpleNamespace(admit=lambda b: None, runtime=lambda w: runtime), store
    )
    broker.knowledge = authority
    prepared = broker._prepare_identity(binding, broker._key(binding))
    ready = [False]
    cancelled = [False]
    original_check = store.authorize_capability

    def checked(ws, actor, capability, *args, **kwargs):
        value = original_check(ws, actor, capability, *args, **kwargs)
        if capability.name == "fixture.read":
            ready[0] = True
        return value

    monkeypatch.setattr(store, "authorize_capability", checked)
    real_fresh = evaluations.fresh

    @contextmanager
    def fresh():
        if ready[0] and not cancelled[0]:
            cancelled[0] = True
            independent_change(lambda: store.cancel_dispatch(original["task_id"]))
        with real_fresh():
            yield

    monkeypatch.setattr(evaluations, "fresh", fresh)
    try:
        with execution_lease(store, original["task_id"], "guard-worker", claim["generation"]):
            with pytest.raises(StoreError) as refused:
                prepared[0]._harness_runtime_projection.validate_authority("fixture.read", {})
        assert refused.value.code == "task_ownership_lost"
        assert cancelled[0] and effects == []
    finally:
        runtime.store.close()

@pytest.mark.parametrize("governed_system", ["sqlite"], indirect=True)
def test_knowledge_audience_revoked_between_guard_snapshots_admits_no_handler(
    governed_system, tmp_path, monkeypatch
):
    import harness.product.access_evaluation as evaluations
    from test_knowledge_authority import accepted, proposal

    authority, store, data, binding = governed_system
    binding = {**binding, "principal_issued_at": store.clock() - 1,
        "principal_expires_at": store.clock() + 300}
    service = authority.service("space")
    item = accepted(authority, proposal(authority, binding))
    context = authority.context("alice", "space", binding["session_id"], binding["task_id"], "model")
    authority.record_dependencies(binding, service.get(item["id"], purpose="exploit", context=context))
    item = service.certify(item["id"], expected_revision=item["state_revision"],
        idempotency_key="certify-guard", context=authority.context("steward", "space"))
    store.share_session(binding["session_id"], "alice", "bob", "reader")
    effects = []
    registry = Registry()
    registry.register(Capability("fixture.read", "Read", lambda a, c: effects.append(1) or {}))
    runtime = Runtime(registry, tmp_path / "km-journal.sqlite3")
    runtime.data_service = data
    broker = MCPBroker(authority.config, SimpleNamespace(admit=lambda b: None, runtime=lambda w: runtime), store)
    broker.knowledge = authority
    prepared = broker._prepare_identity(binding, broker._key(binding))
    armed = [False]
    changed = [False]
    real_authorize = store.authorize_capability
    def checked(ws, actor, capability, *args, **kwargs):
        value = real_authorize(ws, actor, capability, *args, **kwargs)
        if capability.name == "fixture.read": armed[0] = True
        return value
    monkeypatch.setattr(store, "authorize_capability", checked)
    real_fresh = evaluations.fresh
    @contextmanager
    def fresh():
        if armed[0] and not changed[0]:
            changed[0] = True
            independent_change(lambda: service.change_policy(item["id"],
                policy={"consult": ["alice"], "exploit": ["alice"]},
                expected_revision=item["state_revision"], idempotency_key="restrict-guard",
                context=authority.context("steward", "space")))
        with real_fresh(): yield
    monkeypatch.setattr(evaluations, "fresh", fresh)
    try:
        with pytest.raises(StoreError) as refused:
            prepared[0]._harness_runtime_projection.validate_authority("fixture.read", {})
        assert refused.value.code == "conversation_knowledge_denied"
        assert changed[0] and effects == []
    finally:
        runtime.store.close()


@pytest.mark.parametrize("guard_kind", ["composed", "wrapper", "absent", "assessment"])
def test_result_read_trusts_only_its_exact_composed_guard_and_never_runs_handler(
    tmp_path, monkeypatch, guard_kind
):
    from test_context_broker import create_broker, binding_context, register_receipt
    from test_runtime_privacy import session_task
    from harness.product.config import ProductConfig, Workspace
    from harness.product.store import ProductStore

    store = ProductStore(tmp_path / "product")
    config = ProductConfig(state=tmp_path / "product", tenant_id="company", workspaces=(
        Workspace("main", capabilities=("read",), users=("alice", "bob")),))
    handlers = []
    source_guards = []
    @contextmanager
    def source_guard(arguments):
        source_guards.append("enter")
        yield
        source_guards.append("exit")
    registry = Registry()
    registry.register(Capability("example.read", "Read fixture",
        lambda a, c: handlers.append(1) or {"observed": True}, execution_guard=source_guard))
    runtime = Runtime(registry, tmp_path / "read-journal.sqlite3")
    runtime.data_service = SimpleNamespace(sources={}, access_policy=None)
    broker = create_broker(store, config, runtime)
    session, task, binding = session_task(store)
    binding = binding_context(store, binding)
    scoped = broker._prepare_identity(binding, broker._key(binding))[0]._harness_runtime_projection.runtime
    try:
        result = register_receipt(store, config, scoped, binding)
        row = scoped.store.get_call(result.call_id)
        original = scoped.registry.get("example.read")
        if guard_kind == "wrapper":
            @contextmanager
            def wrapper(arguments):
                with original.execution_guard(arguments): yield
            scoped.registry._capabilities[original.name] = replace(original, execution_guard=wrapper)
        elif guard_kind in ("absent", "assessment"):
            scoped.registry._capabilities[original.name] = replace(original,
                execution_guard=None if guard_kind == "absent" else original.execution_guard,
                execution_role="assessment" if guard_kind == "assessment" else original.execution_role)
        checks = []
        real = store.authorize_capability
        def checked(*args, **kwargs):
            checks.append(1)
            return real(*args, **kwargs)
        monkeypatch.setattr(store, "authorize_capability", checked)
        source_guards.clear()
        assert scoped.result_delivery.authorize_result(row, result).ok
        assert len(checks) == (8 if guard_kind == "wrapper" else 4)
        assert source_guards == ([] if guard_kind in ("absent", "assessment") else ["enter", "exit"])
        assert handlers == [1]
    finally:
        runtime.store.close()
        store.close()
