"""All final answers commit under current IAM, including non-document answers."""

from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import threading
import time

from fastapi.testclient import TestClient
import pytest

from backend_test import Providers, env, headers, session, signing  # noqa: F401
from test_knowledge_authority import system as knowledge_system  # noqa: F401
from harness.product.answer_publication import publication_precondition
from harness.product.app import create_product_app
from harness.product.store import ProductError, ProductStore


@pytest.fixture
def publication(env):
    config, auth, token = env
    config = replace(config, workspaces=(replace(config.workspaces[0], sources=("warehouse",)),))
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())
    with TestClient(app, base_url="https://testserver") as client:
        credential = token()
        sid = session(client, credential).json()["id"]
        store, admin = app.state.product_store, app.state.admin
        actor = auth.authenticate(credential)
        binding = store.binding(store.session(sid, actor.user_id)["binding_id"])
        binding.update(principal_issued_at=actor.issued_at, turn_expires_at=time.time() + 60)
        yield store, admin, binding


def guard(publication, binding=None):
    store, admin, current = publication
    return publication_precondition(
        binding or current, {"decision": "complete", "state": {"file_scope": None}}, admin, store
    )


def test_sql_answer_does_not_require_document_read_right(publication):
    store, admin, binding = publication
    with admin._db(write=True) as database:
        for row in database.execute("SELECT id,permissions FROM authz_profiles").fetchall():
            permissions = [
                value for value in json.loads(row["permissions"]) if not value.startswith("document.")
            ]
            database.execute(
                "UPDATE authz_profiles SET permissions=? WHERE id=?", (json.dumps(permissions), row["id"])
            )
    assert "document.read" not in admin.effective(binding["user_id"], binding["workspace_id"])["permissions"]
    sequence = store.event(
        binding["session_id"],
        "assistant.final",
        {"text": "Observation vérifiée."},
        precondition=guard(publication),
    )
    assert (
        next(event for event in store.events(binding["session_id"]) if event["sequence"] == sequence)["type"]
        == "assistant.final"
    )


@pytest.mark.parametrize(
    "changed,code",
    [
        ("identity", "identity_revoked"),
        ("sources", "session_source_scope_denied"),
        ("permission", "permission_denied"),
        ("binding", "binding_expired"),
        ("deadline", "deadline_exceeded"),
        ("deleted", "not_found"),
    ],
)
def test_non_document_final_rechecks_authority_inside_the_writer(publication, changed, code):
    store, admin, binding = publication
    current = dict(binding)
    if changed == "identity":
        store.revoke(binding["user_id"])
    elif changed == "sources":
        with admin._db(write=True) as database:
            database.execute(
                "UPDATE authz_assignments SET sources=? WHERE user_id=?", ("[]", binding["user_id"])
            )
    elif changed == "permission":
        with admin._db(write=True) as database:
            for row in database.execute("SELECT id,permissions FROM authz_profiles").fetchall():
                permissions = [
                    value for value in json.loads(row["permissions"]) if value != "conversation.execute"
                ]
                database.execute(
                    "UPDATE authz_profiles SET permissions=? WHERE id=?", (json.dumps(permissions), row["id"])
                )
    elif changed == "binding":
        current["binding_id"] = "old-binding"
    elif changed == "deadline":
        current["turn_expires_at"] = 0
    else:
        store.delete_session(binding["session_id"], binding["user_id"])
    before = store.events(binding["session_id"])
    notifications = []
    unsubscribe = store.subscribe(notifications.append)
    try:
        with pytest.raises(ProductError) as error:
            store.event(
                binding["session_id"],
                "assistant.final",
                {"text": "Must stay unpublished."},
                precondition=guard(publication, current),
            )
        assert error.value.code == code
        assert store.events(binding["session_id"]) == before
        assert notifications == []
    finally:
        unsubscribe()


def test_non_document_guard_never_borrows_another_read_connection(publication, monkeypatch):
    store, _, binding = publication
    expected = guard(publication)

    @contextmanager
    def forbidden():
        raise AssertionError("Publication IAM borrowed a second connection")
        yield

    monkeypatch.setattr(store, "read_db", forbidden)
    store.event(
        binding["session_id"], "assistant.final", {"text": "Observation vérifiée."}, precondition=expected
    )


def test_revocation_between_last_emission_check_and_final_commit_stops_the_turn(env, monkeypatch):
    config, auth, token = env
    original = ProductStore.event
    raced = threading.Event()

    def event(store, sid, event_type, payload, *args, **kwargs):
        if event_type == "assistant.final" and not raced.is_set():
            with store.read_db() as database:
                actor = database.execute("SELECT user_id FROM sessions WHERE id=?", (sid,)).fetchone()[
                    "user_id"
                ]
            store.revoke(actor)
            raced.set()
        return original(store, sid, event_type, payload, *args, **kwargs)

    monkeypatch.setattr(ProductStore, "event", event)
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())
    with TestClient(app, base_url="https://testserver") as client:
        credential = token()
        sid = session(client, credential).json()["id"]
        response = client.post(
            f"/api/v1/sessions/{sid}/messages",
            headers=headers(credential),
            json={"text": "Bonjour.", "idempotency_key": "final-commit-revocation"},
        )
        assert response.status_code == 202
        assert raced.wait(5)
        store = app.state.product_store
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            events = store.events(sid)
            if any(event["type"] == "task.failed" for event in events):
                break
            time.sleep(0.01)
        assert not any(event["type"] == "assistant.final" for event in events)
        assert any(event["type"] == "task.failed" for event in events)
        assert any(
            event["type"] == "error" and event["payload"]["code"] == "identity_revoked" for event in events
        )


def test_two_replicas_serialize_identity_revocation_with_final_commit(knowledge_system):
    """The explicit PG recipe runs this with distinct non-owner connections."""
    authority, store, _, binding = knowledge_system
    binding = {**binding, "principal_issued_at": store.clock() - 1, "turn_expires_at": store.clock() + 60}
    precondition = publication_precondition(binding, {"state": {}}, authority.admin, store)
    replica = ProductStore(store.state, persistence=store.persistence) if store.is_postgres else store
    attempted, finished = threading.Event(), threading.Event()
    future = None

    def revoke():
        attempted.set()
        replica.revoke(binding["user_id"])
        finished.set()

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:

            def inside_writer(database):
                nonlocal future
                precondition(database)
                future = pool.submit(revoke)
                assert attempted.wait(3)
                assert not finished.wait(0.05), "Revocation committed before the authorized answer"

            inside_writer.shared_resources = precondition.shared_resources
            sequence = store.event(
                binding["session_id"],
                "assistant.final",
                {"text": "Authorized at commit."},
                precondition=inside_writer,
            )
            future.result(timeout=5)
        assert any(event["sequence"] == sequence for event in store.events(binding["session_id"]))
        with pytest.raises(ProductError, match="révoquée"):
            store.event(
                binding["session_id"],
                "assistant.final",
                {"text": "Must not publish after revocation."},
                precondition=precondition,
            )
    finally:
        if replica is not store:
            replica.close()


def test_two_replicas_cannot_admit_a_child_after_answer_scope_is_sealed(knowledge_system):
    authority, store, _, binding = knowledge_system
    parent = store.task(binding["task_id"], binding["user_id"])
    workspace = authority.admin.workspace(binding["workspace_id"])
    replica = ProductStore(store.state, persistence=store.persistence) if store.is_postgres else store
    barrier = threading.Barrier(2)

    def close():
        barrier.wait(timeout=5)
        return store.seal_childless(parent["id"])

    def delegate():
        barrier.wait(timeout=5)
        try:
            replica.delegate(
                parent, workspace, "Read an authorized detail.", "concurrent-child", per_user=4, total=4
            )
            return True
        except ProductError as error:
            assert error.code == "delegation_closed"
            return False

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            sealed, delegated = pool.submit(close), pool.submit(delegate)
            assert sealed.result(timeout=10) is not delegated.result(timeout=10)
    finally:
        if replica is not store:
            replica.close()
