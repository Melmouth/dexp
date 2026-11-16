"""Versioned descriptions of capability effects and server-produced observations.

These declarations belong to trusted capability implementations. Neither a
model argument nor a public tool name can declare that a measurement occurred.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import re

ROLES = frozenset(
    {"other", "metadata", "measurement", "knowledge_read", "proposal", "assessment", "artifact"}
)
FAMILIES = frozenset({"none", "data", "document", "usage"})
CLAIMS = frozenset(
    {
        "observation",
        "count",
        "amount",
        "relation_effects",
        "transformation_effects",
        "freshness",
        "quality",
        "document_structure",
        "sql_expression",
        "capitalization",
    }
)
ADAPTERS = frozenset(
    {"none", "metadata", "sql", "profile", "quality", "relation", "usage", "document", "structured"}
)


@dataclass(frozen=True)
class CapabilitySemantics:
    schema_version: int = 1
    role: str = "other"
    family: str = "none"
    supports: tuple[str, ...] = ()
    output_contract: str = "harness.result@1"
    observation_adapter: str = "none"
    discovery_only: bool = False

    def __post_init__(self):
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported capability semantics version")
        if self.role not in ROLES or self.family not in FAMILIES or self.observation_adapter not in ADAPTERS:
            raise ValueError("Unknown capability semantics")
        if (
            not isinstance(self.supports, tuple)
            or len(self.supports) != len(set(self.supports))
            or not set(self.supports) <= CLAIMS
        ):
            raise ValueError("Invalid supported observation claims")
        if not isinstance(self.output_contract, str) or not re.fullmatch(
            r"[a-z][a-z0-9_.-]{0,95}@[1-9][0-9]{0,3}", self.output_contract
        ):
            raise ValueError("A versioned output contract identifier is required")
        if type(self.discovery_only) is not bool:
            raise ValueError("Discovery scope must be an explicit boolean")

    def describe(self):
        result = asdict(self)
        result["supports"] = list(self.supports)
        return result


def parse_semantics(value):
    if value is None or isinstance(value, CapabilitySemantics):
        return value
    if not isinstance(value, dict) or set(value) - set(CapabilitySemantics.__dataclass_fields__):
        raise ValueError("Invalid capability semantics descriptor")
    fields = dict(value)
    supports = fields.get("supports", ())
    if not isinstance(supports, (list, tuple)):
        raise ValueError("Supported claims must be an array")
    fields["supports"] = tuple(supports)
    return CapabilitySemantics(**fields)


def standard_semantics(name):
    """Declarations for the standard ports; unknown plugins must opt in."""
    if not isinstance(name, str):
        return None
    if name in {"data.query"}:
        return CapabilitySemantics(
            role="measurement",
            family="data",
            supports=("observation", "count", "amount"),
            output_contract="harness.query@1",
            observation_adapter="sql",
        )
    if name in {"data.profile", "data.investigate"}:
        return CapabilitySemantics(
            role="measurement",
            family="data",
            supports=("observation", "count", "quality"),
            output_contract="harness.profile@1",
            observation_adapter="profile",
        )
    if name in {"data.annotate", "data.relate", "knowledge.propose"}:
        return CapabilitySemantics(role="proposal", family="data", supports=("capitalization",))
    if name in {"evidence.assess"}:
        return CapabilitySemantics(role="assessment", output_contract="harness.assessment@1")
    if name.startswith("repository."):
        return CapabilitySemantics(
            role="metadata",
            family="document",
            supports=("document_structure",),
            output_contract="harness.repository@1",
            observation_adapter="metadata",
        )
    if name.startswith(("data.", "catalog.")):
        return CapabilitySemantics(
            role="metadata",
            family="data",
            supports=("sql_expression",)
            if name in {"data.graph", "data.lineage"}
            else ("document_structure",),
            output_contract="harness.catalog@1",
            observation_adapter="metadata",
            discovery_only=name in {"data.search", "data.connectors", "catalog.status"},
        )
    if name == "document.render":
        return CapabilitySemantics(role="artifact", family="document", output_contract="harness.artifact@1")
    return None
