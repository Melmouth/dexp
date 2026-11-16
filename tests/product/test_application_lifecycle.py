"""Fault injection against local app ownership; no source or model services."""

import asyncio
from dataclasses import replace
from threading import Event
import time

from fastapi.testclient import TestClient
import pytest

from backend_test import env as env, signing as signing, Providers
from harness.product.app import create_product_app
from harness.product.dispatch import DispatchHealth, DispatchStatus, renewed_dispatch_lease
from harness.product.store import ProductStore
from harness.product.task_leases import current_lease


class CompositionFailure(RuntimeError):
    pass


def reopen_state(config):
    # Keep the original exception/traceback alive: cleanup cannot rely on GC.
    reopened = ProductStore(config.state)
    reopened.close()


@pytest.mark.parametrize("stage", ["provider", "login", "routes"])
def test_failed_composition_releases_state_while_traceback_is_retained(env, monkeypatch, stage):
    config, auth, _ = env
    providers = Providers()
    kwargs = {}

    def reject(*args, **kwargs):
        raise CompositionFailure("composition rejected")

    if stage == "provider":
        providers.configure_runtime = reject
    elif stage == "login":
        kwargs["login_factory"] = reject
    else:
        from harness.product import frontend_routes

        monkeypatch.setattr(frontend_routes, "mount_frontend_routes", reject)
    with pytest.raises(CompositionFailure) as rejected:
        create_product_app(config, authenticator=auth, provider_manager=providers, **kwargs)
    assert rejected.value.__traceback__ is not None
    reopen_state(config)


def test_composition_cleanup_failure_preserves_original_and_still_releases_state(env, monkeypatch):
    from harness.product.runtime_bridge import RuntimeBridge

    config, auth, _ = env
    providers = Providers()

    def fail_bridge(self):
        raise RuntimeError("bridge cleanup failure")

    def reject(**kwargs):
        raise CompositionFailure("original composition failure")

    monkeypatch.setattr(RuntimeBridge, "close", fail_bridge)
    providers.configure_runtime = reject
    with pytest.raises(CompositionFailure, match="original composition failure") as rejected:
        create_product_app(config, authenticator=auth, provider_manager=providers)
    assert any("runtime bridge cleanup failed (RuntimeError)" in note for note in rejected.value.__notes__)
    reopen_state(config)


@pytest.mark.parametrize("component", ["catalog", "provider", "broker", "notifications", "bridge"])
def test_shutdown_failure_attempts_remaining_cleanup_and_releases_store(env, monkeypatch, component):
    config, auth, _ = env
    providers = Providers()
    app = create_product_app(config, authenticator=auth, provider_manager=providers)
    target = {
        "catalog": app.state.catalog_maintenance,
        "provider": providers,
        "broker": app.state.mcp_broker,
        "notifications": app.state.event_notifications,
        "bridge": app.state.runtime_bridge,
    }[component]

    def fail_sync():
        raise RuntimeError("injected shutdown failure")

    async def fail_async():
        raise RuntimeError("injected shutdown failure")

    monkeypatch.setattr(
        target, "close", fail_sync if component in {"notifications", "bridge"} else fail_async, raising=False
    )
    with pytest.raises(RuntimeError, match="injected shutdown failure"):
        with TestClient(app, base_url="https://testserver") as client:
            assert client.get("/health/live").status_code == 200
    reopen_state(config)


def test_failed_startup_recovery_still_releases_resources(env, monkeypatch):
    config, auth, _ = env
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())

    def fail_recovery():
        raise CompositionFailure("recovery rejected")

    monkeypatch.setattr(app.state.product_store, "recover", fail_recovery)
    with pytest.raises(CompositionFailure, match="recovery rejected"):
        with TestClient(app):
            pytest.fail("Startup failure must prevent serving requests")
    reopen_state(config)


def test_startup_failure_stays_authoritative_if_shutdown_also_fails(env, monkeypatch):
    config, auth, _ = env
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())

    def fail_recovery():
        raise CompositionFailure("original startup rejection")

    async def fail_broker():
        raise RuntimeError("additional broker shutdown rejection")

    monkeypatch.setattr(app.state.product_store, "recover", fail_recovery)
    monkeypatch.setattr(app.state.mcp_broker, "close", fail_broker)
    with pytest.raises(CompositionFailure, match="original startup rejection") as failure:
        with TestClient(app):
            pytest.fail("Startup failure must prevent serving requests")
    assert any("Additional product cleanup failure: RuntimeError" in note for note in failure.value.__notes__)
    reopen_state(config)


def test_shutdown_collects_multiple_failures_after_releasing_store(env, monkeypatch):
    config, auth, _ = env
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())

    async def fail_broker():
        raise RuntimeError("broker shutdown rejection")

    def fail_bridge():
        raise OSError("bridge shutdown rejection")

    monkeypatch.setattr(app.state.mcp_broker, "close", fail_broker)
    monkeypatch.setattr(app.state.runtime_bridge, "close", fail_bridge)
    with pytest.raises(ExceptionGroup) as failure:
        with TestClient(app, base_url="https://testserver") as client:
            assert client.get("/health/live").status_code == 200
    assert [type(error) for error in failure.value.exceptions] == [RuntimeError, OSError]
    reopen_state(config)


@pytest.mark.parametrize("component", ["background workers", "product turns", "authentication jobs"])
def test_unreaped_task_is_reported_after_other_resources_are_closed(env, monkeypatch, component):
    from harness.product import lifecycle

    config, auth, _ = env
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())
    original_drain = lifecycle.drain_tasks

    async def fast_drain(tasks, **kwargs):
        # Exercise both real drain phases without adding seconds to the suite.
        return await original_drain(tasks, **dict(kwargs, timeout=0.02))

    monkeypatch.setattr(lifecycle, "drain_tasks", fast_drain)

    async def run():
        entered, release = asyncio.Event(), asyncio.Event()
        owned = None
        started = []

        async def stubborn():
            started.append(asyncio.current_task())
            entered.set()
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    pass

        if component == "background workers":
            monkeypatch.setattr(app.state.dispatcher, "run", stubborn)
        try:
            with pytest.raises(TimeoutError, match=component):
                async with app.router.lifespan_context(app):
                    if component == "background workers":
                        await entered.wait()
                        owned = started[0]
                    else:
                        owned = asyncio.create_task(stubborn())
                        await entered.wait()
                        jobs = (
                            app.state.dispatcher.running
                            if component == "product turns"
                            else app.state.dispatcher.authentication_jobs
                        )
                        jobs["stubborn"] = owned
            reopen_state(config)
            assert not owned.done()
        finally:
            release.set()
            if owned is not None:
                await asyncio.wait_for(owned, timeout=1)

    asyncio.run(run())


def poll_readiness(client, expected):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        response = client.get("/health/ready")
        if response.status_code == expected:
            return response
        time.sleep(0.01)
    raise AssertionError(f"Readiness did not become {expected}: {response.json()}")


def test_dispatch_failure_is_not_ready_and_a_successful_retry_recovers(env, monkeypatch):
    config, auth, _ = env
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())
    store = app.state.product_store
    original = store.claim_dispatch
    unavailable = Event()

    def claim(*args, **kwargs):
        if unavailable.is_set():
            raise RuntimeError("private source credentials must never enter health diagnostics")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "claim_dispatch", claim)
    with TestClient(app, base_url="https://testserver") as client:
        assert poll_readiness(client, 200).json()["dispatch_status"] == "ready"
        unavailable.set()
        failed = poll_readiness(client, 503)
        assert failed.json() == {
            "status": "unavailable",
            "dispatch_status": "unavailable",
            "source_services_started": False,
            "model_request_performed": False,
        }
        assert client.get("/health/live").status_code == 200
        unavailable.clear()
        assert poll_readiness(client, 200).json()["dispatch_status"] == "ready"


def test_api_role_does_not_start_or_require_a_local_dispatcher(env, monkeypatch):
    config, auth, _ = env
    # Production configuration admits this role only with PostgreSQL. Exercise
    # its lifecycle locally after admission, without creating a remote service.
    config = replace(config)
    object.__setattr__(config, "execution_role", "api")
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())

    def unexpected_claim(*args, **kwargs):
        pytest.fail("API-only processes must not claim worker jobs")

    monkeypatch.setattr(app.state.product_store, "claim_dispatch", unexpected_claim)
    with TestClient(app, base_url="https://testserver") as client:
        response = client.get("/health/ready")
        assert response.status_code == 200
        assert response.json()["dispatch_status"] == "disabled"


def test_stalled_dispatch_heartbeat_cannot_remain_ready():
    health = DispatchHealth(True)
    health.status = DispatchStatus("ready", time.monotonic() - 31)
    assert health.snapshot() == {"status": "unavailable", "ready": False}
    health.update("ready")
    assert health.snapshot() == {"status": "ready", "ready": True}


def test_shared_lease_renews_cancels_on_lost_ownership_and_finishes_once():
    class LeaseStore:
        def __init__(self):
            self.calls = []

        def assert_dispatch(self, *identity):
            self.calls.append(("assert", identity))

        def renew_dispatch(self, *identity, ttl):
            self.calls.append(("renew", identity, ttl))
            raise RuntimeError("ownership lost")

        def finish_dispatch(self, *identity):
            self.calls.append(("finish", identity))

    async def run():
        store = LeaseStore()
        with pytest.raises(asyncio.CancelledError):
            async with renewed_dispatch_lease(store, "task", "worker", 3, ttl=1):
                assert current_lease() == (store, "task", "worker", 3)
                await asyncio.wait_for(asyncio.Event().wait(), timeout=3)
        assert current_lease() is None
        assert store.calls == [
            ("assert", ("task", "worker", 3)),
            ("renew", ("task", "worker", 3), 1),
            ("finish", ("task", "worker", 3)),
        ]

    asyncio.run(run())
