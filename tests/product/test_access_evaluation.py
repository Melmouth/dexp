"""Operation-local facts remain revocable before any result is published."""
from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_admin_service import iam as iam, assign
from harness.product.store import ProductError


def subject(iam):
    service, _, _, _, bob, operator = iam
    assign(service, operator, bob.user_id, 'main', ['user'])
    return service, bob, operator


def test_repeated_checks_share_only_one_operation_and_finish_with_live_reads(iam, monkeypatch):
    service, bob, _ = subject(iam)
    reads = []
    original = service._effective
    def observed(actor, workspace):
        reads.append((actor, workspace))
        return original(actor, workspace)
    monkeypatch.setattr(service, '_effective', observed)
    for _ in range(2):
        with service.evaluation():
            for _ in range(10):
                assert 'conversation.execute' in service.require(bob.user_id, 'main', 'conversation.execute')['permissions']
    assert len(reads) == 4  # One current observation and one final revalidation per operation.


def test_revocation_during_guard_prevents_publication_and_cannot_leak_through_copied_context(iam):
    service, bob, operator = subject(iam)
    published = []
    with pytest.raises(ProductError) as denied:
        with service.evaluation():
            service.require(bob.user_id, 'main', 'conversation.execute')
            retained = copy_context()
            assign(service, operator, bob.user_id, 'main', ['viewer'])
        published.append('must never become visible')
    assert denied.value.code == 'authorization_changed'
    assert published == []
    # A ContextVar copy may outlive its parent and later run on the same thread.
    with pytest.raises(ProductError) as stale:
        retained.run(service.require, bob.user_id, 'main', 'conversation.execute')
    assert stale.value.code == 'permission_denied'


def test_context_copy_on_another_thread_never_borrows_inflight_authorization(iam):
    service, bob, operator = subject(iam)
    with pytest.raises(ProductError):
        with service.evaluation():
            service.require(bob.user_id, 'main', 'conversation.execute')
            copied = copy_context()
            assign(service, operator, bob.user_id, 'main', ['viewer'])
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(copied.run, service.require, bob.user_id, 'main', 'conversation.execute')
                with pytest.raises(ProductError) as denied:
                    future.result(timeout=5)
                assert denied.value.code == 'permission_denied'


def test_connection_ceiling_change_is_detected_even_without_permission_change(iam, monkeypatch):
    service, bob, _ = subject(iam)
    actual = service._configured_connections
    with pytest.raises(ProductError) as changed:
        with service.evaluation():
            service.require(bob.user_id, 'main', 'conversation.execute')
            # The live provider registry can change independently of IAM revision.
            original = service._effective
            def refreshed(actor, workspace):
                result = original(actor, workspace)
                return dict(result, connections=('newly-configured-connection',))
            monkeypatch.setattr(service, '_effective', refreshed)
    assert changed.value.code == 'authorization_changed'
    assert service._configured_connections == actual
