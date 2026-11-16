"""Trusted backend ports for metadata lifecycle, independent of adapter classes.

Declaring a port never performs IO. Credentials and executable import paths are
not part of these public descriptors; factories remain registered trusted code.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Protocol
import re


@dataclass(frozen=True)
class MetadataContract:
    origin: str = "unspecified"
    dialect: str | None = None

    def __post_init__(self):
        if self.origin not in ("live", "artifact", "unspecified"):
            raise ValueError("Unsupported metadata origin contract")
        if self.dialect is not None:
            from .relation_observations import DIALECTS, dialect_name

            if dialect_name(self.dialect) not in DIALECTS:
                raise ValueError("Unsupported metadata SQL dialect")


@dataclass(frozen=True)
class MaterializationContract:
    """Trusted collector authority to re-interpret the exact same source artifact.

    This is never read from an ingestion payload or model argument. Historical
    observations are retained; the artifact's source clock is not advanced.
    """

    connector: str
    artifact_sha256: str
    revision: int
    snapshot_id: str
    predecessor_snapshot_id: str

    def __post_init__(self):
        from .base import validate_name

        validate_name(self.connector)
        if (
            not isinstance(self.artifact_sha256, str)
            or not re.fullmatch("[a-f0-9]{64}", self.artifact_sha256)
            or type(self.revision) is not int
            or not 2 <= self.revision <= 1000000
            or any(
                not isinstance(value, str) or not value or len(value) > 512
                for value in (self.snapshot_id, self.predecessor_snapshot_id)
            )
        ):
            raise ValueError("Invalid trusted materialization contract")


class ArtifactConnector(Protocol):
    """Capture exact admitted bytes through an adapter-owned immutable clone."""

    @property
    def artifact_paths(self) -> Mapping[str, Path]: ...

    def with_artifacts(self, paths: Mapping[str, Path]): ...


def metadata_contract(connector) -> MetadataContract:
    value = getattr(connector, "metadata_contract", None)
    if value is None:
        # observe explicitly promises a fresh read in Connector API v1. Merely
        # having discover never establishes a live or authoritative source.
        value = MetadataContract(
            "live" if "observe" in connector.capabilities else "unspecified",
            getattr(connector, "sql_dialect", None),
        )
    if not isinstance(value, MetadataContract):
        raise ValueError("Connector metadata_contract must be a MetadataContract")
    if value.dialect is None and getattr(connector, "query_dialect", None) is None:
        # API v1 trusted backends historically declared their SQL dialect on
        # source.driver. Preserve only an explicit supported declaration when
        # neither modern dialect port supplies one; never infer PostgreSQL.
        legacy_dialect = getattr(getattr(connector, "source", None), "driver", None)
        if legacy_dialect in ("sqlite", "postgres"):
            return MetadataContract(value.origin, legacy_dialect)
    return value


def artifact_paths(connector):
    value = getattr(connector, "artifact_paths", None)
    if metadata_contract(connector).origin != "artifact" or not isinstance(value, Mapping):
        raise ValueError("This connector does not declare an immutable artifact capture port")
    if not value or "location" not in value or not callable(getattr(connector, "with_artifacts", None)):
        raise ValueError("Connector artifact capture port is incomplete")
    if set(value) - {"location", "run_results"} or any(not isinstance(path, Path) for path in value.values()):
        raise ValueError("Connector artifact paths must be declared local Paths")
    return dict(value)


def file_delivery_settings(settings, location, run_results=None):
    """Configuration-only adapter for a single canonical metadata artifact."""
    if run_results is not None:
        raise ValueError("This artifact connector does not accept run results")
    return dict(settings, location=str(location))


def resolve_local_settings(settings, workspace, fields):
    """Resolve only path fields explicitly declared by trusted adapter code."""
    result = dict(settings)
    for field in fields:
        if result.get(field):
            location = Path(result[field])
            result[field] = str((location if location.is_absolute() else Path(workspace) / location).resolve())
    return result


def dbt_delivery_settings(settings, location, run_results=None):
    result = dict(settings, location=str(location))
    result.pop("run_results", None)
    if run_results is not None:
        result["run_results"] = str(run_results)
    return result
