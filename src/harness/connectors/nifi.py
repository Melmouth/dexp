"""NiFi source adapter: explicit REST observations or a local versioned flow export."""

from __future__ import annotations

from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
import ipaddress
from pathlib import Path
import re
from urllib.parse import quote, urlsplit

from harness.graph.models import timestamp

from .base import CONNECTOR_API_VERSION, validate_name
from .nifi_transport import NiFiReadError, NiFiReader, decode_json


_BOUNDS = {
    "timeout_seconds": (1, 120),
    "collection_timeout_seconds": (1, 1800),
    "max_response_bytes": (1024, 32 * 1024 * 1024),
    "max_total_bytes": (1024, 256 * 1024 * 1024),
    "max_requests": (1, 10000),
    "max_groups": (1, 2000),
    "max_depth": (0, 100),
    "max_nodes": (1, 10000),
    "max_edges": (1, 50000),
}
_FIELDS = {
    "driver",
    "location",
    "mappings",
    "root_group",
    "include_sql",
    "sql_dialect",
    "controller_service_mappings",
    "token_env",
    "username_env",
    "password_env",
    "allow_insecure_http",
    "ca_file",
    "client_certificate",
    "client_key",
    "public_properties",
    "observed_at",
    *_BOUNDS,
}


def is_live_location(location):
    return location.startswith(("https://", "http://"))


def _string(value, field, maximum=4096):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > maximum
        or any(ord(c) < 32 for c in value)
    ):
        raise ValueError(f"NiFi {field} must be a bounded nonempty string")
    return value


def identifier(value):
    return _string(value, "component identifier", 256)


def validate_settings(name, settings):
    """Validate configuration without opening files, credentials or sockets."""
    validate_name(name)
    if set(settings) - _FIELDS:
        raise ValueError("Unknown NiFi connector setting")
    location = _string(settings.get("location"), "location")
    live = is_live_location(location)
    if "://" in location and not live:
        raise ValueError("NiFi location must be an HTTPS API origin or a local flow-export path")
    for key in ("include_sql", "allow_insecure_http"):
        if key in settings and type(settings[key]) is not bool:
            raise ValueError(f"NiFi {key} must be boolean")
    if live:
        parsed = urlsplit(location)
        try:
            parsed.port
            if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError()
        except ValueError:
            raise ValueError("NiFi API location must not contain credentials, query or fragment") from None
        if parsed.scheme == "http":
            try:
                local = ipaddress.ip_address(parsed.hostname).is_loopback
            except ValueError:
                local = parsed.hostname == "localhost"
            if not settings.get("allow_insecure_http") or not local:
                raise ValueError(
                    "NiFi HTTP requires explicit local-loopback qualification; use HTTPS remotely"
                )
    elif any(
        key in settings
        for key in (
            "token_env",
            "username_env",
            "password_env",
            "ca_file",
            "client_certificate",
            "client_key",
            "allow_insecure_http",
        )
    ):
        raise ValueError("NiFi export files cannot declare live credentials or TLS settings")
    if settings.get("token_env") and (settings.get("username_env") or settings.get("password_env")):
        raise ValueError("NiFi bearer and username/password authentication are mutually exclusive")
    if bool(settings.get("username_env")) != bool(settings.get("password_env")):
        raise ValueError("NiFi username_env and password_env must be supplied together")
    for field in ("token_env", "username_env", "password_env"):
        if field in settings:
            value = settings[field]
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
                raise ValueError("NiFi credentials must be environment-variable names, never literal values")
    for field in ("ca_file", "client_certificate", "client_key"):
        if field in settings:
            value = _string(settings[field], field)
            if "://" in value:
                raise ValueError("NiFi certificate settings must be local paths")
    if settings.get("client_key") and not settings.get("client_certificate"):
        raise ValueError("NiFi client_key requires client_certificate")
    for field, (minimum, maximum) in _BOUNDS.items():
        if field in settings and (
            type(settings[field]) is not int or not minimum <= settings[field] <= maximum
        ):
            raise ValueError(f"NiFi {field} is outside its supported bounds")
    identifier(settings.get("root_group", "root"))
    if "sql_dialect" in settings:
        _string(settings["sql_dialect"], "sql_dialect", 64)
        from .relation_observations import DIALECTS

        if settings["sql_dialect"] not in DIALECTS | {"oracle"}:
            raise ValueError("NiFi sql_dialect must name an explicitly supported parser dialect")
    if "observed_at" in settings:
        if live:
            raise ValueError("Live NiFi observations use their actual collection time")
        timestamp(settings["observed_at"])
    mappings = settings.get("mappings", [])
    if not isinstance(mappings, list):
        raise ValueError("NiFi mappings must be a list")
    origins, destinations = set(), set()
    for mapping in mappings:
        if not isinstance(mapping, dict) or set(mapping) != {"database", "schema", "source"}:
            raise ValueError("Each NiFi mapping requires database, schema and source")
        database = _string(mapping["database"], "mapping database")
        schema = _string(mapping["schema"], "mapping schema")
        validate_name(mapping["source"])
        if (database, schema) in origins or (mapping["source"], schema) in destinations:
            raise ValueError("NiFi database/schema mappings must be unambiguous")
        origins.add((database, schema))
        destinations.add((mapping["source"], schema))
    services = settings.get("controller_service_mappings", {})
    if not isinstance(services, dict):
        raise ValueError("NiFi controller_service_mappings must be an object")
    for service, database in services.items():
        identifier(service)
        _string(database, "controller database")
    properties = settings.get("public_properties", [])
    if (
        not isinstance(properties, list)
        or len(properties) > 256
        or any(not isinstance(p, str) or not p or len(p) > 256 for p in properties)
        or len(set(properties)) != len(properties)
    ):
        raise ValueError("NiFi public_properties must be a bounded list of distinct property names")


def factory(name, settings, workspace):
    return NiFiConnector(name, settings, workspace)


def resolve_settings(settings, workspace):
    """Freeze local export/TLS paths without contacting the configured API."""
    from .contracts import resolve_local_settings

    fields = ("ca_file", "client_certificate", "client_key")
    if not is_live_location(settings["location"]):
        fields += ("location",)
    return resolve_local_settings(settings, workspace, fields)


class NiFiConnector:
    """The only NiFi-specific boundary: collect, classify and translate signals.

    ``observe`` never persists. An artifact snapshot cannot claim a fresh live
    observation. ``discover`` is used by the shared transactional ingestion path.
    """

    api_version = CONNECTOR_API_VERSION
    discovery_scope = (
        "NiFi process-group scope, classified configuration, SQL dependencies and record transfers; "
        "unresolved dynamic names and unsupported column transformations stay explicit. "
        "No source SQL, script or NiFi flow is executed or modified."
    )

    def __init__(self, name, settings, workspace=Path(".")):
        validate_settings(name, settings)
        self.name, self.settings = name, deepcopy(settings)
        self.workspace = Path(workspace)
        self.live = is_live_location(settings["location"])
        self.capabilities = frozenset({"discover", "observe"} if self.live else {"discover"})
        self.path = None if self.live else Path(settings["location"])
        if self.path is not None and not self.path.is_absolute():
            self.path = self.workspace / self.path
        for key in ("ca_file", "client_certificate", "client_key"):
            if key in self.settings and not Path(self.settings[key]).is_absolute():
                self.settings[key] = str(self.workspace / self.settings[key])

    def _live_groups(self):
        reader = NiFiReader(self.settings)
        pending, seen, groups = deque([(self.settings.get("root_group", "root"), 0, None, None)]), set(), []
        while pending:
            requested, depth, summary, parent_id = pending.popleft()
            if requested in seen:
                continue
            if depth > self.settings.get("max_depth", 25) or len(groups) >= self.settings.get(
                "max_groups", 1000
            ):
                raise NiFiReadError(
                    "NiFi process-group enumeration exceeds configured bounds; previous snapshot retained"
                )
            payload = reader.get("/flow/process-groups/" + quote(identifier(requested), safe=""))
            entity = payload.get("processGroupFlow")
            if not isinstance(entity, dict) or not isinstance(entity.get("flow"), dict):
                raise NiFiReadError("NiFi flow response is missing processGroupFlow.flow")
            actual = identifier(entity.get("id") or requested)
            if entity.get("permissions", {}).get("canRead") is False:
                raise NiFiReadError("NiFi process-group read permission was denied")
            seen.update((requested, actual))
            services = reader.get(
                "/flow/process-groups/"
                + quote(actual, safe="")
                + "/controller-services?includeAncestorGroups=true&includeDescendantGroups=false&includeReferencingComponents=false"
            )
            if not isinstance(services.get("controllerServices"), list):
                raise NiFiReadError("NiFi controller-service response is incomplete")
            group = {**deepcopy(summary or {}), **deepcopy(entity)}
            group["id"] = actual
            breadcrumb = entity.get("breadcrumb", {})
            breadcrumb = breadcrumb.get("breadcrumb", breadcrumb) if isinstance(breadcrumb, dict) else {}
            summary_component = summary.get("component", summary) if isinstance(summary, dict) else {}
            group["name"] = (
                summary_component.get("name") or breadcrumb.get("name") or entity.get("name") or actual
            )
            if parent_id:
                group["parentGroupId"] = parent_id
            group["flow"]["controllerServices"] = services["controllerServices"]
            # Processor DTOs normally include config. Fetch a complete DTO only
            # when an authenticated flow response explicitly omitted it.
            processors = group["flow"].get("processors", [])
            if not isinstance(processors, list):
                raise NiFiReadError("NiFi processors must be an array")
            for index, processor in enumerate(processors):
                component = processor.get("component", {})
                if processor.get("permissions", {}).get("canRead") is False:
                    raise NiFiReadError("NiFi processor read permission was denied")
                if not isinstance(component.get("config"), dict):
                    pid = identifier(component.get("id") or processor.get("id"))
                    replacement = reader.get("/processors/" + quote(pid, safe=""))
                    if not isinstance(replacement.get("component"), dict):
                        raise NiFiReadError("NiFi processor detail response is incomplete")
                    processors[index] = replacement
            groups.append(group)
            for child in group["flow"].get("processGroups", []):
                component = child.get("component", child)
                child_id = identifier(component.get("id") or child.get("id"))
                if child_id not in seen:
                    pending.append((child_id, depth + 1, child, actual))
        return groups

    def discover(self):
        from .nifi_signal import translate

        if self.live:
            groups = self._live_groups()
            observed = datetime.now(timezone.utc).isoformat()
            return translate(self.name, groups, self.settings, observed, origin="live")
        with self.path.open("rb") as stream:
            maximum = self.settings.get("max_total_bytes", 64 * 1024 * 1024)
            raw = stream.read(maximum + 1)
        if len(raw) > maximum:
            raise NiFiReadError("NiFi flow export exceeds the configured byte limit")
        payload = decode_json(raw)
        observed = (
            self.settings.get("observed_at")
            or datetime.fromtimestamp(self.path.stat().st_mtime, timezone.utc).isoformat()
        )
        return translate(self.name, payload, self.settings, observed, origin="artifact")

    def observe(self):
        if not self.live:
            raise NiFiReadError("A NiFi export file cannot provide a fresh live observation")
        return self.discover()

    @property
    def metadata_contract(self):
        from .contracts import MetadataContract

        return MetadataContract(
            "live" if self.live and not self.settings.get("observed_at") else "artifact",
            self.settings.get("sql_dialect", "postgres"),
        )

    @property
    def artifact_paths(self):
        return {} if self.live else {"location": self.path}

    def with_artifacts(self, paths):
        if self.live or set(paths) != {"location"}:
            raise ValueError("Flow capture requires one local artifact")
        settings = dict(self.settings, location=str(paths["location"]))
        return type(self)(self.name, settings)
