"""Only direct admitted native children can share their live parent's slot."""

from dataclasses import asdict
import json
import os
import sqlite3
from types import SimpleNamespace
from uuid import uuid4

import pytest

from harness.persistence import PersistenceSettings, migration_context
from harness.persistence.security import state_scope
from harness.product.auth import Principal
from harness.product.store import ProductError, ProductStore, encode
from harness.product.task_leases import execution_lease


@pytest.fixture(params=["sqlite", "postgres"])
def family(tmp_path, request):
    now = [1000.0]
    settings = None
    if request.param == "postgres":
        keys = (
            "HARNESS_PERSISTENCE_TEST_DSN",
            "HARNESS_PERSISTENCE_TEST_MIGRATION_DSN",
            "HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE",
        )
        if not all(os.environ.get(key) for key in keys):
            pytest.skip("Explicit disposable PostgreSQL application and migration roles required")
        settings = PersistenceSettings(
            mode="postgres",
            dsn_env=keys[0],
            migration_dsn_env=keys[1],
            application_role=os.environ[keys[2]],
            namespace="native-family-" + uuid4().hex,
        )
    if settings:
        with migration_context():
            initial = ProductStore(tmp_path, persistence=settings, clock=lambda: now[0])
            initial.close()
    store = ProductStore(tmp_path, persistence=settings, clock=lambda: now[0])
    store.ensure_workspace("main", "tenant", "alice", sources=["a", "b"])
    workspace = SimpleNamespace(id="main", policy_version="1", profile="business")
    session = store.create_session("alice", workspace, "codex", "personal", "Question")
    context = {
        "principal": asdict(Principal("alice", "alice", "issuer", "Alice", (), 900, 2000)),
        "connection_mode": "native_subscription",
        "native_host_id": "host-a",
        "account_scope": "native-account",
    }
    parent, _ = store.create_task(
        session, "Question", "parent", per_user=20, total=20, dispatch_context=context
    )
    claimed = store.claim_dispatch("worker-a", "host-a", ttl=30)
    assert claimed and claimed["task"]["id"] == parent["id"]
    store.task_state(parent["id"], "running")
    child, _ = store.delegate(
        parent, workspace, "Read only", "child", per_user=20, total=20, dispatch_context=context
    )
    try:
        yield SimpleNamespace(
            store=store,
            parent=parent,
            child=child,
            claimed=claimed,
            workspace=workspace,
            context=context,
            session=session,
            now=now,
        )
    finally:
        store.close()


def claim_child(family):
    claim = family.store.claim_dispatch("worker-a", "host-a", ttl=60)
    assert claim and claim["task"]["id"] == family.child["id"]
    assert claim["context"]["_native_family_lease"]["parent_generation"] == family.claimed["generation"]
    family.store.task_state(family.child["id"], "running")
    return claim


def test_child_has_own_lease_and_cannot_release_or_extend_parent_account_slot(family):
    store = family.store
    claim = claim_child(family)
    with store.read_db() as db:
        before = dict(
            db.execute("SELECT * FROM native_account_leases WHERE scope=?", ("native-account",)).fetchone()
        )
    assert before["task_id"] == family.parent["id"]
    with execution_lease(store, family.child["id"], "worker-a", claim["generation"]):
        with state_scope(actor_id="alice", workspace_id="main"):
            store.validate_dispatch(family.child["id"], "worker-a", claim["generation"])
            store.event(
                family.child["session_id"], "assistant.message", {"text": "Read only"}, family.child["id"]
            )
    store.renew_dispatch(family.child["id"], "worker-a", claim["generation"], ttl=60)
    store.task_state(family.child["id"], "completed")
    store.finish_dispatch(family.child["id"], "worker-a", claim["generation"])
    with store.read_db() as db:
        after = dict(
            db.execute("SELECT * FROM native_account_leases WHERE scope=?", ("native-account",)).fetchone()
        )
    assert before == after
    store.assert_dispatch(family.parent["id"], "worker-a", family.claimed["generation"])


@pytest.mark.parametrize(
    "changed",
    ["cancel", "parent_expiry", "parent_generation", "slot_owner", "slot_generation", "slot_expiry"],
)
def test_parent_fence_is_rechecked_after_child_was_claimed(family, changed):
    store = family.store
    claim = claim_child(family)
    with store.db() as db:
        if changed == "cancel":
            db.execute("UPDATE task_dispatch SET cancel_requested=1 WHERE task_id=?", (family.parent["id"],))
        elif changed == "parent_expiry":
            db.execute("UPDATE task_dispatch SET expires_at=? WHERE task_id=?", (999, family.parent["id"]))
        elif changed == "parent_generation":
            db.execute(
                "UPDATE task_dispatch SET generation=generation+1 WHERE task_id=?", (family.parent["id"],)
            )
            db.execute(
                "UPDATE native_account_leases SET generation=generation+1 WHERE scope=?", ("native-account",)
            )
        elif changed == "slot_owner":
            db.execute(
                "UPDATE native_account_leases SET owner=? WHERE scope=?", ("another-worker", "native-account")
            )
        elif changed == "slot_generation":
            db.execute(
                "UPDATE native_account_leases SET generation=generation+1 WHERE scope=?", ("native-account",)
            )
        else:
            db.execute("UPDATE native_account_leases SET expires_at=? WHERE scope=?", (999, "native-account"))
    with pytest.raises(ProductError) as refused:
        store.assert_dispatch(family.child["id"], "worker-a", claim["generation"])
    assert refused.value.code == "task_ownership_lost"
    with execution_lease(store, family.child["id"], "worker-a", claim["generation"]):
        with state_scope(actor_id="alice", workspace_id="main"):
            with pytest.raises(ProductError) as refused:
                store.event(
                    family.child["session_id"], "assistant.message", {"text": "Forbidden"}, family.child["id"]
                )
    assert refused.value.code == "task_ownership_lost"


@pytest.mark.parametrize(
    "changed", ["worker", "host", "account", "actor", "workspace", "provider", "sources"]
)
def test_another_scope_cannot_borrow_parent_slot(family, changed):
    store = family.store
    owner = "worker-b" if changed == "worker" else "worker-a"
    host = "host-b" if changed == "host" else "host-a"
    if store.is_postgres and changed in ("workspace", "sources"):
        # PostgreSQL's existing immutable-identity trigger is a stronger first
        # fence: the adversarial corruption itself is refused before dispatch.
        with store.read_db() as db:
            before_workspace = db.execute(
                "SELECT workspace_id FROM sessions WHERE id=?", (family.child["session_id"],)
            ).fetchone()[0]
            before_sources = db.execute(
                "SELECT sources_json FROM collab_session_scopes WHERE session_id=?",
                (family.child["session_id"],),
            ).fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError, match="SQLSTATE 23514"):
            with store.db() as db:
                if changed == "workspace":
                    db.execute(
                        "UPDATE sessions SET workspace_id=? WHERE id=?", ("other", family.child["session_id"])
                    )
                else:
                    db.execute(
                        "UPDATE collab_session_scopes SET sources_json=? WHERE session_id=?",
                        ('["a"]', family.child["session_id"]),
                    )
        with store.read_db() as db:
            assert (
                db.execute(
                    "SELECT workspace_id FROM sessions WHERE id=?", (family.child["session_id"],)
                ).fetchone()[0]
                == before_workspace
            )
            assert (
                db.execute(
                    "SELECT sources_json FROM collab_session_scopes WHERE session_id=?",
                    (family.child["session_id"],),
                ).fetchone()[0]
                == before_sources
            )
        return
    if changed in ("account", "actor", "workspace", "provider", "sources"):
        with store.db() as db:
            if changed == "account":
                db.execute(
                    "UPDATE task_dispatch SET account_scope=? WHERE task_id=?",
                    ("other-account", family.child["id"]),
                )
            elif changed == "actor":
                db.execute("UPDATE tasks SET user_id=? WHERE id=?", ("bob", family.child["id"]))
            elif changed == "workspace":
                # Session workspace is a relation to the configured id, not a FK
                # allowing this test to accidentally grant an outside scope.
                db.execute(
                    "UPDATE sessions SET workspace_id=? WHERE id=?", ("other", family.child["session_id"])
                )
            elif changed == "provider":
                binding = store.binding(family.child["binding_id"])
                binding["provider"] = "claude"
                db.execute(
                    "UPDATE bindings SET content=? WHERE id=?", (encode(binding), family.child["binding_id"])
                )
            else:
                db.execute(
                    "UPDATE collab_session_scopes SET sources_json=? WHERE session_id=?",
                    ('["a"]', family.child["session_id"]),
                )
    assert store.claim_dispatch(owner, host) is None


def test_unrelated_task_still_waits_for_parent_exclusive_slot(family):
    store = family.store
    other = store.create_session("alice", family.workspace, "codex", "personal", "Other")
    unrelated, _ = store.create_task(
        other, "Other", "unrelated", per_user=20, total=20, dispatch_context=family.context
    )
    child = claim_child(family)
    assert store.claim_dispatch("worker-a", "host-a") is None
    store.task_state(family.child["id"], "completed")
    store.finish_dispatch(family.child["id"], "worker-a", child["generation"])
    assert store.claim_dispatch("worker-a", "host-a") is None
    store.task_state(family.parent["id"], "completed")
    store.finish_dispatch(family.parent["id"], "worker-a", family.claimed["generation"])
    claim = store.claim_dispatch("worker-b", "host-a")
    assert claim and claim["task"]["id"] == unrelated["id"]


def test_caller_cannot_inject_a_family_reference_into_dispatch_context(family):
    context = {**family.context, "_native_family_lease": {"parent_task_id": family.parent["id"]}}
    with pytest.raises(ProductError) as refused:
        family.store.enqueue_dispatch(family.child["id"], context)
    assert refused.value.code == "dispatch_context_invalid"


def test_task_generation_is_an_exact_integer_and_child_cannot_borrow_parent_task_lease(family):
    store = family.store
    claim = claim_child(family)
    for generation in (True, float(claim["generation"])):
        with pytest.raises(ProductError) as refused:
            store.assert_dispatch(family.child["id"], "worker-a", generation)
        assert refused.value.code == "task_ownership_lost"
    if store.is_postgres:
        with execution_lease(store, family.parent["id"], "worker-a", family.claimed["generation"]):
            with state_scope(actor_id="alice", workspace_id="main"):
                with pytest.raises(ProductError) as refused:
                    store.validate_dispatch(family.child["id"], "worker-a", claim["generation"])
                assert refused.value.code == "task_ownership_lost"
