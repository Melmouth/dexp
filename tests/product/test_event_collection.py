"""Public event batching preserves live identity, sharing and document rights."""

from concurrent.futures import ThreadPoolExecutor
from threading import Thread
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from backend_test import env, signing, Providers, session  # noqa: F401
from harness.product.app import create_product_app


@pytest.fixture
def product(env):
    config, auth, token = env
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())
    with TestClient(app, base_url="https://testserver") as client:
        alice = auth.authenticate(token())
        store = app.state.product_store
        store.ensure_workspace("main", config.tenant_id, alice.user_id, sources=())
        created = session(client, token())
        assert created.status_code == 201, created.text
        yield SimpleNamespace(
            app=app, client=client, token=token, alice=alice, auth=auth, store=store, sid=created.json()["id"]
        )


def read(product, *, subject="alice", after=0):
    return product.client.get(
        f"/api/v1/sessions/{product.sid}/events",
        params={"after": after},
        headers={"Authorization": "Bearer " + product.token(subject)},
    )


def revoke_in_another_thread(action):
    errors = []

    def run():
        try:
            action()
        except BaseException as error:
            errors.append(error)

    worker = Thread(target=run)
    worker.start()
    worker.join(timeout=3)
    assert not worker.is_alive(), "A read batch blocked the independent authority writer"
    assert errors == []


def test_large_history_reuses_iam_and_keeps_exact_order_and_cursor(product, monkeypatch):
    with product.store.db() as db:
        for index in range(650):
            product.store._event(
                db,
                product.sid,
                "assistant.message",
                {"text": f"Established fact {index}", "message_id": f"fact-{index}"},
            )
    admin = product.app.state.admin
    original = admin._effective
    calls = []

    def effective(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(admin, "_effective", effective)
    first = read(product)
    assert first.status_code == 200, first.text
    # One evaluation plus a fresh conversation/identity fence. This must not
    # scale with the number of historical messages in the response.
    assert len(calls) <= 10, len(calls)
    first = first.json()
    assert len(first["events"]) == 500
    second = read(product, after=first["cursor"])
    assert second.status_code == 200, second.text
    rows = first["events"] + second.json()["events"]
    values = [row["payload"]["text"] for row in rows if row["type"] == "assistant.message"]
    assert values == [f"Established fact {index}" for index in range(650)]
    assert len({row["sequence"] for row in rows}) == len(rows)


def test_token_revocation_after_data_read_is_fenced_before_response(product, monkeypatch):
    product.store.event(product.sid, "assistant.message", {"text": "PRIVATE BATCH CONTENT"})
    history = product.app.state.presentation_history
    original = history.stream_events

    def intercepted(*args, **kwargs):
        rows = original(*args, **kwargs)
        revoke_in_another_thread(lambda: product.store.revoke(product.alice.user_id))
        return rows

    monkeypatch.setattr(history, "stream_events", intercepted)
    response = read(product)
    assert response.status_code == 401, response.text
    assert "PRIVATE BATCH CONTENT" not in response.text


def test_share_revocation_after_data_read_is_not_hidden_by_iam_evaluation(product, monkeypatch):
    bob = product.auth.authenticate(product.token("bob"))
    # Observe the actual second principal through the authenticated product.
    assert (
        product.client.get(
            "/api/v1/sessions", headers={"Authorization": "Bearer " + product.token("bob")}
        ).status_code
        == 200
    )
    product.store.set_member("main", product.alice.user_id, bob.user_id, "analyst", sources=())
    share = product.store.share_session(product.sid, product.alice.user_id, bob.user_id, "reader")
    product.store.event(product.sid, "assistant.message", {"text": "SHARED PRIVATE BATCH"})
    assert read(product, subject="bob").status_code == 200
    history = product.app.state.presentation_history
    original = history.stream_events

    def intercepted(*args, **kwargs):
        rows = original(*args, **kwargs)
        revoke_in_another_thread(
            lambda: product.store.share_session(
                product.sid,
                product.alice.user_id,
                bob.user_id,
                "reader",
                expected_revision=share["revision"],
                active=False,
            )
        )
        return rows

    monkeypatch.setattr(history, "stream_events", intercepted)
    response = read(product, subject="bob")
    assert response.status_code in (403, 404), response.text
    assert "SHARED PRIVATE BATCH" not in response.text


def test_parallel_readers_keep_private_audiences_and_new_request_rechecks_share(product):
    bob = product.auth.authenticate(product.token("bob"))
    assert (
        product.client.get(
            "/api/v1/sessions", headers={"Authorization": "Bearer " + product.token("bob")}
        ).status_code
        == 200
    )
    product.store.set_member("main", product.alice.user_id, bob.user_id, "analyst", sources=())
    share = product.store.share_session(product.sid, product.alice.user_id, bob.user_id, "reader")
    product.store.event(product.sid, "assistant.message", {"text": "Public shared finding"})
    with product.store.db() as db:
        product.store._event(
            db, product.sid, "assistant.message", {"text": "ALICE ONLY"}, audience=product.alice.user_id
        )
    with ThreadPoolExecutor(2) as pool:
        first, second = list(pool.map(lambda subject: read(product, subject=subject), ["alice", "bob"]))
    assert first.status_code == second.status_code == 200
    assert "ALICE ONLY" in first.text and "ALICE ONLY" not in second.text
    product.store.share_session(
        product.sid,
        product.alice.user_id,
        bob.user_id,
        "reader",
        expected_revision=share["revision"],
        active=False,
    )
    assert read(product, subject="bob").status_code in (403, 404)
    assert read(product).status_code == 200


def test_document_permission_change_during_collection_cannot_leak_old_metadata(product, monkeypatch):
    product.store.event(product.sid, "artifact.ready", {"name": "CONFIDENTIAL-REPORT.pdf", "id": "document"})
    admin = product.app.state.admin
    operator = product.auth.authenticate(product.token(groups=["analysts", "operators"]))
    permissions = sorted(admin.effective(product.alice.user_id, "main")["permissions"] - {"document.read"})

    def revoke_documents():
        state = admin.state(operator)
        admin.mutate(
            operator,
            "profile",
            "without-documents",
            {
                "label": "Without documents",
                "permissions": permissions,
                "expected_revision": state["revision"],
                "idempotency_key": "event-profile",
            },
        )
        state = admin.state(operator)
        admin.mutate(
            operator,
            "assignment",
            product.alice.user_id,
            {
                "workspace_id": "main",
                "profile_ids": ["without-documents"],
                "sources": [],
                "connections": [],
                "active": True,
                "expected_revision": state["revision"],
                "idempotency_key": "event-assignment",
            },
        )

    history = product.app.state.presentation_history
    original = history.stream_events
    changed = False

    def intercepted(*args, **kwargs):
        nonlocal changed
        rows = original(*args, **kwargs)
        if not changed:
            changed = True
            revoke_in_another_thread(revoke_documents)
        return rows

    monkeypatch.setattr(history, "stream_events", intercepted)
    response = read(product)
    assert response.status_code == 403, response.text
    assert "CONFIDENTIAL-REPORT.pdf" not in response.text
    second = read(product)
    assert second.status_code == 200, second.text
    assert "CONFIDENTIAL-REPORT.pdf" not in second.text
