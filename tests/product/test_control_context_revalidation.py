"""MCP controls remain readable in provider history under current authority."""

import asyncio

import pytest

from harness.core import StoreError
from test_context_broker import rig, register_receipt  # noqa: F401


def test_current_control_receipt_survives_history_review_and_projection_without_a_base_contract(rig):
    r = rig

    async def scenario():
        try:
            await r.broker.prepare_model_context(r.binding)
            token = r.broker.bindings[r.broker._key(r.binding)]
            scoped = r.broker.identities[token]["result_delivery"].runtime
            with pytest.raises(KeyError):
                r.runtime.registry.get("harness.capabilities")
            receipt = register_receipt(
                r.store, r.config, scoped, r.binding, capability="harness.capabilities", arguments={}
            )
            stored = scoped.store.get_call(receipt.call_id)
            current = r.broker.revalidate_context_result(r.binding, {"call_id": receipt.call_id})
            assert current["ok"] is True and current["call_id"] == receipt.call_id
            observations = r.broker.methodology_snapshot(r.binding)
            assert any(item["call_id"] == receipt.call_id for item in observations)
            r.broker.recover_task(r.binding)
            assert scoped.store.get_call(receipt.call_id) == stored
            assert not r.calls
            r.store.revoke("alice")
            with pytest.raises(StoreError) as error:
                r.broker.revalidate_context_result(r.binding, {"call_id": receipt.call_id})
            assert error.value.code == "identity_expired"
        finally:
            await r.broker.close()

    asyncio.run(scenario())
