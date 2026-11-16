"""Explicit composition of trusted capability interceptors.

Transforms run once during server composition. Their resulting handlers retain
all runtime permissions, idempotence and execution guards; this pipeline is not
an alternate execution transport or a model-configurable extension mechanism.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable
import re

from harness.core import Capability


@dataclass(frozen=True)
class NamedInterceptor:
    name: str
    transform: Callable[[Capability], Capability]

    def __post_init__(self):
        if not isinstance(self.name, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,95}", self.name):
            raise ValueError("Interceptor names must be bounded server-owned identifiers")
        if not callable(self.transform):
            raise TypeError("An interceptor must be trusted executable composition code")


@dataclass(frozen=True)
class ComposedCapability:
    capability: Capability
    composition_order: tuple[str, ...]

    @property
    def handler_order(self):
        """Outermost-to-innermost wrapping order for handler interceptors."""
        return tuple(reversed(self.composition_order))


class CapabilityPipeline:
    def __init__(self, capability: Capability):
        if not isinstance(capability, Capability):
            raise TypeError("The pipeline requires an existing runtime capability")
        self.original = capability
        self._stages: list[NamedInterceptor] = []

    def then(self, name, transform, *, when=True):
        if type(when) is not bool:
            raise TypeError("Interceptor admission must be a trusted boolean")
        stage = NamedInterceptor(name, transform)
        if any(value.name == name for value in self._stages):
            raise ValueError("An interceptor may only be composed once per capability")
        if when:
            self._stages.append(stage)
        return self

    def build(self):
        capability = self.original
        for stage in self._stages:
            candidate = stage.transform(capability)
            if not isinstance(candidate, Capability):
                raise TypeError("An interceptor must return a runtime capability")
            if candidate.name != self.original.name:
                raise ValueError("An interceptor cannot replace the public capability identity")
            capability = candidate
        return ComposedCapability(capability, tuple(stage.name for stage in self._stages))


@dataclass(frozen=True)
class ProductCapabilityComposer:
    """The explicit product middleware policy, independent of model providers."""

    binding: dict
    knowledge: object | None
    documents: object | None
    outputs: object | None
    file_session: str
    validate_authority: Callable

    def build(self, capability):
        from .knowledge_capabilities import proposal_read_contract, proposal_contract
        from .document_outputs import FILE_PUBLICATIONS
        from harness.knowledge import PROPOSAL_NAMES, READ_NAMES, KnowledgeError
        from harness.core import StoreError
        from .tool_methodology import wrap

        name = capability.name
        pipeline = CapabilityPipeline(capability)
        pipeline.then(
            "knowledge.read_contract",
            proposal_read_contract,
            when=bool(self.knowledge and name in READ_NAMES),
        )

        def governed(cap):
            previous = cap.handler

            def handler(arguments, context):
                try:
                    handled, value = self.knowledge.intercept(
                        self.binding, name, arguments, context.idempotency_key
                    )
                except KnowledgeError as error:
                    raise StoreError(error.code, str(error)) from None
                return value if handled else previous(arguments, context)

            return replace(cap, handler=handler, cache_ttl=0)

        pipeline.then(
            "knowledge.authority", governed, when=bool(self.knowledge and name in PROPOSAL_NAMES | READ_NAMES)
        )
        pipeline.then(
            "knowledge.proposal_contract",
            proposal_contract,
            when=bool(self.knowledge and name in PROPOSAL_NAMES),
        )

        def document_read(cap):
            previous = cap.handler

            def handler(arguments, context):
                if self.outputs:
                    handled, value = self.outputs.intercept(name, arguments, context)
                    if handled:
                        return value
                if name != "repository.read":
                    handled, value = self.documents.intercept_file_call(
                        name, arguments, self.file_session, self.binding["user_id"]
                    )
                    if handled:
                        return value
                return previous(arguments, context)

            return replace(cap, handler=handler)

        pipeline.then(
            "documents.read",
            document_read,
            when=bool(
                self.documents
                and name
                in {"legacy.file_read", "legacy.file_search", "legacy.file_inspect", "repository.read"}
            ),
        )

        def collection(cap):
            previous = cap.handler
            return replace(
                cap,
                handler=lambda arguments, context: self.outputs.repository_collection(
                    name, arguments, context, previous
                ),
            )

        pipeline.then(
            "documents.collection",
            collection,
            when=bool(self.outputs and name in {"repository.list", "repository.search"}),
        )
        pipeline.then(
            "documents.publish",
            lambda cap: self.outputs.wrap_write(cap, self.validate_authority),
            when=bool(self.outputs and name in FILE_PUBLICATIONS),
        )
        pipeline.then(
            "methodology.observe",
            lambda cap: replace(cap, handler=wrap(self.knowledge, self.binding, name, cap.handler)),
            when=bool(self.knowledge),
        )

        def dependencies(cap):
            previous = cap.handler

            def handler(arguments, context):
                value = previous(arguments, context)
                try:
                    self.knowledge.record_dependencies(self.binding, getattr(value, "data", value))
                except KnowledgeError as error:
                    raise StoreError(error.code, str(error)) from None
                return value

            return replace(cap, handler=handler)

        pipeline.then("knowledge.dependencies", dependencies, when=bool(self.knowledge))
        pipeline.then(
            "knowledge.cache_scope", lambda cap: replace(cap, cache_ttl=0), when=bool(self.knowledge)
        )
        from harness.results import output_schema_for
        schema = output_schema_for(name, product=bool(self.knowledge))
        pipeline.then(
            "result.output_contract",
            lambda cap: replace(cap, output_schema=cap.output_schema or schema),
            when=schema is not None,
        )
        return pipeline.build()
