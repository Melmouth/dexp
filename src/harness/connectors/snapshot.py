"""Portable metadata-only connector for the versioned graph exchange format."""

from __future__ import annotations

import json
from pathlib import Path

from .base import CONNECTOR_API_VERSION, validate_name


MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Snapshot JSON contains duplicate object keys")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("Snapshot JSON contains a non-finite number")


class MetadataSnapshotConnector:
    """Reads an explicit local file; it never interprets code, SQL or URLs.

    The producing application translates its own metadata into the canonical
    snapshot. This connector validates that interchange format without making
    application-specific assumptions or claiming live-source coverage.
    """

    api_version = CONNECTOR_API_VERSION
    capabilities = frozenset({"discover"})
    discovery_scope = (
        "Producer-declared canonical metadata; completeness is scoped to this producer. "
        "No live source or SQL measurement is performed."
    )

    def __init__(self, name: str, path: Path, *, max_bytes: int = MAX_SNAPSHOT_BYTES):
        validate_name(name)
        if type(max_bytes) is not int or max_bytes < 1:
            raise ValueError("Snapshot size limit must be a positive integer")
        self.name = name
        self.path = Path(path)
        self.max_bytes = max_bytes

    def discover(self):
        from harness.graph import observation_from_dict

        if not self.path.is_file():
            raise ValueError("Snapshot location must be an existing regular file")
        with self.path.open("rb") as stream:
            payload = stream.read(self.max_bytes + 1)
        if len(payload) > self.max_bytes:
            raise ValueError("Snapshot exceeds the configured size limit")
        try:
            value = json.loads(
                payload.decode("utf-8"), object_pairs_hook=_object, parse_constant=_invalid_constant
            )
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise ValueError("Snapshot must contain valid UTF-8 JSON") from exc
        snapshot = observation_from_dict(value)
        if snapshot.connector != self.name:
            raise ValueError("Snapshot producer differs from the configured connector")
        from harness.relations import validate_definition

        canonical = snapshot.to_dict()
        edge_sets = (
            [page["edges"] for page in canonical["pages"]] if "pages" in canonical else [canonical["edges"]]
        )
        for edge in (edge for edges in edge_sets for edge in edges):
            properties = edge["properties"]
            if "relation_definition" not in properties:
                continue
            definition = validate_definition(properties["relation_definition"])
            if (
                edge["kind"] != "join"
                or definition["source"] != edge["source"]
                or definition["target"] != edge["target"]
            ):
                raise ValueError("Snapshot relation definition must match its join endpoints")
            properties["relation_definition"] = definition
        snapshot = observation_from_dict(canonical)
        return snapshot

    @property
    def metadata_contract(self):
        from .contracts import MetadataContract

        return MetadataContract("artifact")

    @property
    def artifact_paths(self):
        return {"location": self.path}

    def with_artifacts(self, paths):
        if set(paths) != {"location"}:
            raise ValueError("Snapshot capture requires one exact artifact")
        return type(self)(self.name, paths["location"], max_bytes=self.max_bytes)
