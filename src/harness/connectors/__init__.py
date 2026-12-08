"""Connector registration and built-in adapters, independent of client and LLM."""

from pathlib import Path
import re

from .base import (
    CAPABILITIES,
    CONNECTOR_API_VERSION,
    Connector,
    ObservationConnector,
    ProfilingConnector,
    RelationQueryConnector,
    QueryConnector,
    UnsupportedCapability,
    require_capability,
    validate_connector,
    validate_name,
)
from .dbt import DbtConnector
from .nifi import NiFiConnector
from .registry import ConnectorRegistry
from .snapshot import MetadataSnapshotConnector
from .sql import SqlConnector
from .contracts import MetadataContract, ArtifactConnector, metadata_contract
from .identity import ConnectorIdentityError, source_identity


def _validate_sql(name, settings):
    if set(settings) - {
        "driver",
        "location",
        "schema",
        "schema_sources",
        "schemas",
        "include_view_sql",
        "relation_timeout_seconds",
        "temporal_timezone",
    }:
        raise ValueError(
            "Unknown SQL source setting; expected driver, location, schema, schemas, schema_sources, include_view_sql, relation_timeout_seconds or temporal_timezone"
        )
    location = settings.get("location")
    if not isinstance(location, str) or not location.strip() or "\x00" in location:
        raise ValueError("Each SQL source must declare a nonempty location string")
    if settings["driver"] == "postgres" and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", location):
        raise ValueError("PostgreSQL location must name a DSN environment variable; never embed credentials")
    schema = settings.get("schema", "")
    if not isinstance(schema, str) or "\x00" in schema:
        raise ValueError("Source schema must be a string without NUL characters")
    if settings["driver"] == "sqlite" and schema not in ("", "main"):
        raise ValueError("SQLite sources expose only the main schema")
    include_view_sql = settings.get('include_view_sql', False)
    if type(include_view_sql) is not bool:
        raise ValueError('include_view_sql must be a boolean')
    if include_view_sql and settings['driver'] != 'postgres':
        raise ValueError('include_view_sql is only supported for PostgreSQL')
    namespaces = settings.get('schemas')
    if 'schemas' in settings:
        if namespaces == 'accessible' and settings['driver'] == 'postgres':
            pass
        elif (settings['driver'] != 'postgres' or not isinstance(namespaces, list)
                or not 1 <= len(namespaces) <= 64
                or any(not isinstance(item, str) or not item or '\x00' in item or len(item) > 256 for item in namespaces)
                or len(set(namespaces)) != len(namespaces) or (schema or 'public') not in namespaces):
            raise ValueError('schemas must be accessible or a PostgreSQL namespace allowlist including the primary schema')
    timeout = settings.get("relation_timeout_seconds", 120)
    if type(timeout) is not int or not 1 <= timeout <= 120:
        raise ValueError("relation_timeout_seconds must be an integer between 1 and 120")
    from harness.data.sources import temporal_timezone

    zone = temporal_timezone(settings.get("temporal_timezone"))
    if zone is not None and settings["driver"] != "postgres":
        raise ValueError("temporal_timezone normalization requires PostgreSQL")
    mappings = settings.get("schema_sources", {})
    if not isinstance(mappings, dict):
        raise ValueError("schema_sources must map schema names to connector names")
    if mappings and settings["driver"] != "postgres":
        raise ValueError("schema_sources is only supported for PostgreSQL")
    for namespace, alias in mappings.items():
        if not isinstance(namespace, str) or not namespace or "\x00" in namespace:
            raise ValueError("schema_sources requires nonempty schema names without NUL")
        validate_name(alias)
    if mappings.get(schema or "public", name) != name:
        raise ValueError("Schema mapping conflicts with this SQL connector identity")


def _sql_factory(name, settings, workspace):
    from harness.data.sources import Source

    location = settings["location"]
    if settings["driver"] == "sqlite" and not Path(location).is_absolute():
        location = str(workspace / location)
    return SqlConnector(
        Source(
            name,
            settings["driver"],
            location,
            settings.get("schema", ""),
            relation_timeout_seconds=settings.get("relation_timeout_seconds", 120),
            temporal_timezone=settings.get("temporal_timezone"),
        ),
        schema_sources=settings.get("schema_sources"),
        schemas=settings.get("schemas"),
        include_view_sql=settings.get("include_view_sql", False),
    )


def _resolve_sql(settings, workspace):
    from .contracts import resolve_local_settings

    return resolve_local_settings(settings, workspace, ("location",) if settings["driver"] == "sqlite" else ())


def _validate_snapshot(name, settings):
    if set(settings) - {"driver", "location"}:
        raise ValueError("Unknown snapshot setting; expected driver or location")
    location = settings.get("location")
    if not isinstance(location, str) or not location.strip() or "\x00" in location:
        raise ValueError("Snapshot location must be a nonempty local path")
    if "://" in location:
        raise ValueError("Snapshot location must be a local path, not a URL")


def _snapshot_factory(name, settings, workspace):
    location = Path(settings["location"])
    return MetadataSnapshotConnector(name, location if location.is_absolute() else workspace / location)


def default_registry() -> ConnectorRegistry:
    from .dbt import factory as dbt_factory, validate_settings as validate_dbt
    from .nifi import factory as nifi_factory, validate_settings as validate_nifi, resolve_settings as resolve_nifi
    from .contracts import file_delivery_settings, dbt_delivery_settings, resolve_local_settings

    registry = ConnectorRegistry()
    for kind in ("sqlite", "postgres"):
        registry.register(kind, _sql_factory, validate_settings=_validate_sql, resolve_settings=_resolve_sql)
    registry.register(
        "snapshot",
        _snapshot_factory,
        validate_settings=_validate_snapshot,
        delivery_settings=file_delivery_settings,
        artifact_composition=True,
        resolve_settings=lambda settings, workspace: resolve_local_settings(settings, workspace, ("location",)),
    )
    registry.register(
        "dbt", dbt_factory, validate_settings=validate_dbt, delivery_settings=dbt_delivery_settings,
        artifact_composition=True,
        resolve_settings=lambda settings, workspace: resolve_local_settings(settings, workspace, ("location", "run_results")),
    )
    registry.register("nifi", nifi_factory, validate_settings=validate_nifi, resolve_settings=resolve_nifi)
    from .powerbi import factory as powerbi_factory, validate_settings as validate_powerbi
    from .composite import factory as composite_factory, validate_settings as validate_composite
    for kind, adapter, validator in (
        ("powerbi", powerbi_factory, validate_powerbi),
        ("composite", lambda name, settings, workspace: composite_factory(
            name, settings, workspace, registry=registry), validate_composite),
    ):
        registry.register(kind, adapter, validate_settings=validator,
            delivery_settings=file_delivery_settings,
            artifact_composition=kind == 'powerbi',
            resolve_settings=lambda settings, workspace: resolve_local_settings(settings, workspace, ("location",)))
    registry.set_collector_factory(default_registry)
    return registry


__all__ = [
    "CAPABILITIES",
    "CONNECTOR_API_VERSION",
    "Connector",
    "ConnectorRegistry",
    "MetadataContract",
    "ArtifactConnector",
    "metadata_contract",
    "ConnectorIdentityError",
    "source_identity",
    "DbtConnector",
    "NiFiConnector",
    "MetadataSnapshotConnector",
    "ObservationConnector",
    "ProfilingConnector",
    "QueryConnector",
    "RelationQueryConnector",
    "SqlConnector",
    "UnsupportedCapability",
    "default_registry",
    "require_capability",
    "validate_connector",
]
