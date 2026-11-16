"""Bounded pages collected as one immutable, atomically published generation.

Snapshot v1 page limits remain unchanged. Page boundaries have no deletion or
publication semantics: completeness belongs to the enclosing generation only.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json

from .models import GraphSnapshot, MAX_NODES, MAX_EDGES, MAX_SNAPSHOT_BYTES, timestamp


GENERATION_FORMAT = "graph-generation-v1"
MAX_GENERATION_PAGES = 128
MAX_GENERATION_NODES = 100000
MAX_GENERATION_EDGES = 500000
MAX_GENERATION_BYTES = 128 * 1024 * 1024


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


@dataclass(frozen=True)
class GraphGeneration:
    connector: str
    snapshot_id: str
    observed_at: str
    pages: tuple[GraphSnapshot, ...]
    complete: bool = True
    schema_version: int = 1

    def __post_init__(self):
        # Validate identity, time and boolean/version contract using the v1 type.
        identity = GraphSnapshot(
            self.connector, self.snapshot_id, self.observed_at, (), (), self.complete, self.schema_version
        )
        object.__setattr__(self, "observed_at", identity.observed_at)
        if not isinstance(self.pages, (tuple, list)) or not 1 <= len(self.pages) <= MAX_GENERATION_PAGES:
            raise ValueError("Generation requires a bounded, nonempty sequence of pages")
        pages = tuple(self.pages)
        page_ids, node_ids, edge_ids = set(), set(), set()
        nodes, edges, size = [], [], 0
        for page in pages:
            if not isinstance(page, GraphSnapshot):
                raise ValueError("Generation pages must be validated Snapshot v1 objects")
            if (
                page.connector != self.connector
                or page.observed_at != self.observed_at
                or page.complete
                or page.snapshot_id in page_ids
                or page.snapshot_id == self.snapshot_id
            ):
                raise ValueError(
                    "Generation page identity, clock or completeness differs from its generation"
                )
            page_ids.add(page.snapshot_id)
            for items, seen, collected in ((page.nodes, node_ids, nodes), (page.edges, edge_ids, edges)):
                for item in items:
                    if item.id in seen:
                        raise ValueError("Generation contains duplicate object IDs across pages")
                    seen.add(item.id)
                    collected.append(item)
            size += len(page.canonical_json().encode())
            if (
                len(nodes) > MAX_GENERATION_NODES
                or len(edges) > MAX_GENERATION_EDGES
                or size > MAX_GENERATION_BYTES
            ):
                raise ValueError("Generation exceeds its total collection limit")
        object.__setattr__(self, "pages", pages)
        object.__setattr__(self, "nodes", tuple(nodes))
        object.__setattr__(self, "edges", tuple(edges))
        if len(self.canonical_json().encode()) > MAX_GENERATION_BYTES:
            raise ValueError("Generation exceeds its total serialized collection limit")

    def validate(self):
        return self

    def to_dict(self):
        return {
            "format": GENERATION_FORMAT,
            "schema_version": self.schema_version,
            "connector": self.connector,
            "snapshot_id": self.snapshot_id,
            "observed_at": self.observed_at,
            "complete": self.complete,
            "pages": [page.to_dict() for page in self.pages],
        }

    def canonical_json(self):
        value = self.to_dict()
        value["pages"] = [json.loads(page.canonical_json()) for page in self.pages]
        return _json(value)

    @property
    def digest(self):
        return hashlib.sha256(self.canonical_json().encode()).hexdigest()

    def storage_manifest(self):
        return {
            "format": GENERATION_FORMAT,
            "schema_version": self.schema_version,
            "connector": self.connector,
            "snapshot_id": self.snapshot_id,
            "observed_at": self.observed_at,
            "complete": self.complete,
            "content_sha256": self.digest,
            "pages": [
                {
                    "index": index,
                    "snapshot_id": page.snapshot_id,
                    "sha256": page.digest,
                    "nodes": len(page.nodes),
                    "edges": len(page.edges),
                }
                for index, page in enumerate(self.pages)
            ],
        }

    @classmethod
    def from_dict(cls, value):
        fields = {"format", "schema_version", "connector", "snapshot_id", "observed_at", "complete", "pages"}
        if not isinstance(value, dict) or set(value) != fields or value["format"] != GENERATION_FORMAT:
            raise ValueError("Invalid graph generation envelope")
        if not isinstance(value["pages"], list) or not 1 <= len(value["pages"]) <= MAX_GENERATION_PAGES:
            raise ValueError("Invalid graph generation page count")
        arguments = {key: value[key] for key in fields - {"format", "pages"}}
        return cls(**arguments, pages=tuple(GraphSnapshot.from_dict(page) for page in value["pages"]))


def observation_from_dict(value):
    return (
        GraphGeneration.from_dict(value)
        if isinstance(value, dict) and "format" in value
        else GraphSnapshot.from_dict(value)
    )


def build_observation(connector, snapshot_id, observed_at, nodes, edges, *, complete=True):
    """Keep small snapshots byte-compatible; page larger complete collections."""
    nodes, edges = tuple(nodes), tuple(edges)
    from .models import MAX_NODES as node_limit, MAX_EDGES as edge_limit, MAX_SNAPSHOT_BYTES as byte_limit

    if len(nodes) <= node_limit and len(edges) <= edge_limit:
        try:
            return GraphSnapshot(connector, snapshot_id, observed_at, nodes, edges, complete)
        except ValueError as error:
            if str(error) != "Snapshot exceeds the 16 MiB serialized size limit":
                raise
    if len(nodes) > MAX_GENERATION_NODES or len(edges) > MAX_GENERATION_EDGES:
        raise ValueError("Generation exceeds its total collection limit")
    if len(snapshot_id) > 480:
        raise ValueError("Generation snapshot ID leaves no room for page identities")
    pages, page_nodes, page_edges, size = [], [], [], 1024

    def finish():
        nonlocal page_nodes, page_edges, size
        if len(pages) >= MAX_GENERATION_PAGES:
            raise ValueError("Generation exceeds its page count limit")
        pages.append(
            GraphSnapshot(
                connector,
                f"{snapshot_id}:page:{len(pages)}",
                observed_at,
                tuple(page_nodes),
                tuple(page_edges),
                False,
            )
        )
        page_nodes, page_edges, size = [], [], 1024

    for kind, values, limit in (("nodes", nodes, node_limit), ("edges", edges, edge_limit)):
        for item in values:
            width = len(_json(item.to_dict()).encode()) + 1
            current = page_nodes if kind == "nodes" else page_edges
            if len(current) >= limit or size + width > byte_limit:
                finish()
                current = page_nodes if kind == "nodes" else page_edges
            current.append(item)
            size += width
    if page_nodes or page_edges:
        finish()
    return GraphGeneration(connector, snapshot_id, timestamp(observed_at), tuple(pages), complete)
