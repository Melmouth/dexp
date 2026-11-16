"""Explicit connector capabilities; no model or application-specific contract."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from harness.graph import GraphSnapshot, GraphGeneration


CONNECTOR_API_VERSION = 1
CAPABILITIES = frozenset({"discover", "observe", "query", "profile", "relation_session"})


@runtime_checkable
class Connector(Protocol):
    """A named metadata producer. Measurement capabilities are optional.

    Creating or registering a connector must not contact its source. ``discover``
    collects a snapshot; persistence, permissions and idempotence belong to the
    application runtime. Plugins run as trusted local Python code.
    """

    name: str
    capabilities: frozenset[str]

    def discover(self) -> GraphSnapshot | GraphGeneration: ...


class QueryConnector(Connector, Protocol):
    def query(self, sql: str, parameters=(), limit: int = 100) -> dict: ...


class ObservationConnector(Connector, Protocol):
    """Optional fresh, read-only observation through the same interchange graph.

    ``observe`` performs source I/O only when explicitly invoked. Its observation
    time is collection time, not a historical execution date. It returns a complete
    producer observation and never publishes it or changes source configuration.
    The runtime records evidence; persistent discovery retains its separate write
    permission and idempotence. Artifact readers must not advertise this capability.
    """

    def observe(self) -> GraphSnapshot | GraphGeneration: ...


class TypedQueryConnector(QueryConnector, Protocol):
    """Optional private execution path for typed SQL tools and bounded exports.

    Return columns, raw Python rows, truncated and total (an exact result-row
    count or None). A missing total must never be replaced by a lower bound.
    This does not introduce a public MCP capability or change ``query`` v1.
    """

    def query_rows(
        self,
        sql: str,
        parameters=(),
        max_rows: int = 500,
        timeout_seconds: int = 120,
        include_total: bool = True,
    ) -> dict: ...


class ProfilingConnector(Connector, Protocol):
    def profile(self, resource: str) -> dict: ...


class RelationQueryConnector(QueryConnector, Protocol):
    """Optional backend-only repeatable read session for declarative relations.

    Dialect and co-location domain come from trusted connector configuration,
    never from a model argument or ingested graph property. The context manager
    yields a read-only session with columns(namespace, table), query(...),
    snapshot_id and executed-query receipts. A metadata-only connector need not
    implement this extension. No public MCP connector tool is introduced.
    """

    relation_dialect: str
    execution_domain: str

    def relation_session(self): ...


class UnsupportedCapability(ValueError):
    """The source does not declare a requested operation; no call was attempted."""


def validate_name(name: str) -> None:
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name):
        raise ValueError("Connector name must contain 1 to 128 letters, digits, underscores or dashes")


def validate_connector(connector: Connector) -> None:
    validate_name(getattr(connector, "name", None))
    version = getattr(connector, "api_version", CONNECTOR_API_VERSION)
    if type(version) is not int or version != CONNECTOR_API_VERSION:
        raise ValueError("Unsupported connector api_version; expected 1")
    capabilities = getattr(connector, "capabilities", None)
    if not isinstance(capabilities, frozenset) or not capabilities <= CAPABILITIES:
        raise ValueError("Connector capabilities must be a frozenset of supported operations")
    if "discover" not in capabilities:
        raise ValueError("A connector must declare metadata discovery")
    from .contracts import metadata_contract

    metadata_contract(connector)
    if getattr(connector, "identity_contract", None) is not None:
        from .identity import source_identity

        source_identity(connector)
    for operation in capabilities:
        if not callable(getattr(connector, operation, None)):
            raise ValueError(f"Connector declares {operation} without implementing it")
    if "relation_session" in capabilities:
        if "query" not in capabilities or getattr(connector, "relation_dialect", "") not in (
            "sqlite",
            "postgres",
        ):
            raise ValueError("Relation sessions require query capability and a supported explicit dialect")
        domain = getattr(connector, "execution_domain", None)
        if not isinstance(domain, str) or not domain or len(domain) > 256:
            raise ValueError("Relation sessions require a bounded trusted execution domain")


def require_capability(connector: Connector, operation: str) -> None:
    if operation not in connector.capabilities:
        raise UnsupportedCapability(f"Connector {connector.name} does not support {operation}")
