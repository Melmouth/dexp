from dataclasses import replace

import pytest

from harness.core import Capability
from harness.product.capability_pipeline import CapabilityPipeline


def test_named_interceptors_apply_in_declared_order_and_wrap_in_reverse():
    events = []
    original = Capability(
        "example.read",
        "Read",
        lambda arguments, context: events.append("handler") or {"ok": True},
        permission="data.read",
    )

    def interceptor(name):
        def transform(capability):
            previous = capability.handler

            def handler(arguments, context):
                events.append(name + ".before")
                result = previous(arguments, context)
                events.append(name + ".after")
                return result

            return replace(capability, handler=handler)

        return transform

    composed = (
        CapabilityPipeline(original)
        .then("documents.read", interceptor("documents"))
        .then("methodology.observe", interceptor("methodology"))
        .then("authority.track", interceptor("authority"))
        .build()
    )
    assert composed.composition_order == ("documents.read", "methodology.observe", "authority.track")
    assert composed.handler_order == ("authority.track", "methodology.observe", "documents.read")
    assert composed.capability.handler({}, None) == {"ok": True}
    assert events == [
        "authority.before",
        "methodology.before",
        "documents.before",
        "handler",
        "documents.after",
        "methodology.after",
        "authority.after",
    ]
    assert (
        composed.capability.permission == "data.read" and original.handler is not composed.capability.handler
    )


def test_pipeline_preserves_guards_and_optional_admission():
    guard = lambda *args: None
    original = Capability(
        "example.write",
        "Write",
        lambda a, c: None,
        permission="document.write",
        read_only=False,
        execution_guard=guard,
        prepare_action=lambda value: value,
        action_permissions=lambda value: ("document.read",),
    )
    composed = (
        CapabilityPipeline(original)
        .then("documents.write", lambda cap: replace(cap, cache_ttl=0))
        .then("unused", lambda cap: pytest.fail("A disabled stage must not execute"), when=False)
        .build()
    )
    assert composed.composition_order == ("documents.write",)
    assert composed.capability.execution_guard is guard
    assert composed.capability.prepare_action is original.prepare_action
    assert composed.capability.action_permissions is original.action_permissions
    assert not composed.capability.read_only


def test_invalid_or_identity_replacing_stage_is_refused():
    original = Capability("example.read", "Read", lambda a, c: None)
    with pytest.raises(ValueError):
        CapabilityPipeline(original).then("same", lambda cap: cap).then("same", lambda cap: cap)
    with pytest.raises(TypeError):
        CapabilityPipeline(original).then("string", "module.from.user")
    with pytest.raises(TypeError):
        CapabilityPipeline(original).then("invalid", lambda cap: {"handler": cap.handler}).build()
    with pytest.raises(ValueError):
        CapabilityPipeline(original).then("rename", lambda cap: replace(cap, name="different")).build()
    with pytest.raises(TypeError):
        CapabilityPipeline(original).then("condition", lambda cap: cap, when="user")


def test_failed_composition_preserves_original_and_does_not_run_later_stages():
    original = Capability("example.read", "Read", lambda a, c: None)

    def denied(cap):
        raise PermissionError("closed")

    with pytest.raises(PermissionError, match="closed"):
        CapabilityPipeline(original).then("authority", denied).then(
            "late", lambda cap: pytest.fail("must not compose after refusal")
        ).build()
    assert original.permission == "read"
