"""Transactional storage of independent connector observations.

An entity can have several observers. Refreshing one observer cannot overwrite
another one's evidence. Conflicting properties are exposed, never resolved by
arrival order. A projection hook runs inside the graph transaction.
"""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from harness.persistence import connect

from .models import EDGE_KINDS, GraphSnapshot, LINEAGE_KINDS, NODE_KINDS, SCHEMA_VERSION
from .generations import GraphGeneration, GENERATION_FORMAT, observation_from_dict


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _rows(connection, sql, parameters=()):
    cursor = connection.cursor()
    cursor.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in cursor.execute(sql, parameters).fetchall()]
    finally:
        cursor.close()


def _compatible_columns(offered):
    """Merge complementary assertions about the same ordered physical columns.

    A missing field is not a contradictory observation. Explicit unknown
    nullability, primary-key knowledge and comments can be enriched by a known
    value. Column additions/removals/order changes and actual field conflicts
    remain conflicts, including explicit empty schemas. Original producer
    observations are retained unchanged by the caller.
    """
    values = [columns for row, columns in offered]
    if any(not isinstance(columns, list) for columns in values):
        return None
    names = [tuple(column.get("name") for column in columns) for columns in values]
    if any(order != names[0] for order in names[1:]):
        return None
    result = []
    for position in range(len(names[0])):
        columns = [value[position] for value in values]
        merged = {}
        for key in sorted({key for column in columns for key in column}):
            candidates = [column[key] for column in columns if key in column]
            if key in ("nullable", "primary_key", "comment") and any(
                value is not None for value in candidates
            ):
                candidates = [value for value in candidates if value is not None]
            distinct = {_json(value) for value in candidates}
            if len(distinct) != 1:
                return None
            merged[key] = candidates[0]
        result.append(merged)
    return result


class GraphStore:
    def __init__(self, path: Path | str, *, persistence=None):
        from harness.persistence import PersistenceSettings, register_tree

        if persistence is not None:
            register_tree(Path(path).parent, PersistenceSettings.parse(persistence))
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._using(write=True) as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS graph_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            metadata = _rows(connection, "SELECT value FROM graph_meta WHERE key='schema_version'")
            if metadata and metadata[0]["value"] != str(SCHEMA_VERSION):
                raise ValueError("Unsupported stored graph schema version")
            connection.execute(
                "INSERT OR IGNORE INTO graph_meta VALUES('schema_version', ?)", (str(SCHEMA_VERSION),)
            )
            for statement in (
                """CREATE TABLE IF NOT EXISTS graph_snapshots(
                    connector TEXT NOT NULL, snapshot_id TEXT NOT NULL,
                    observed_at TEXT NOT NULL, applied_at TEXT NOT NULL,
                    complete INTEGER NOT NULL CHECK(complete IN (0,1)),
                    digest TEXT NOT NULL, payload_json TEXT NOT NULL, receipt_json TEXT NOT NULL,
                    PRIMARY KEY(connector,snapshot_id))""",
                """CREATE TABLE IF NOT EXISTS graph_nodes(
                    connector TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL, snapshot_id TEXT NOT NULL,
                    observed_at TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('active','missing')),
                    PRIMARY KEY(connector,id),
                    FOREIGN KEY(connector,snapshot_id) REFERENCES graph_snapshots(connector,snapshot_id))""",
                """CREATE TABLE IF NOT EXISTS graph_edges(
                    connector TEXT NOT NULL, id TEXT NOT NULL, source TEXT NOT NULL,
                    target TEXT NOT NULL, kind TEXT NOT NULL, payload_json TEXT NOT NULL,
                    snapshot_id TEXT NOT NULL, observed_at TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('active','missing')),
                    PRIMARY KEY(connector,id),
                    FOREIGN KEY(connector,snapshot_id) REFERENCES graph_snapshots(connector,snapshot_id))""",
                """CREATE TABLE IF NOT EXISTS graph_snapshot_pages(
                    connector TEXT NOT NULL, snapshot_id TEXT NOT NULL,
                    page_index INTEGER NOT NULL CHECK(page_index>=0),
                    digest TEXT NOT NULL CHECK(length(digest)=64), payload_json TEXT NOT NULL,
                    PRIMARY KEY(connector,snapshot_id,page_index),
                    FOREIGN KEY(connector,snapshot_id) REFERENCES graph_snapshots(connector,snapshot_id))""",
                "CREATE INDEX IF NOT EXISTS graph_node_identity ON graph_nodes(id,status)",
                "CREATE INDEX IF NOT EXISTS graph_edge_source ON graph_edges(source,kind,status)",
                "CREATE INDEX IF NOT EXISTS graph_edge_target ON graph_edges(target,kind,status)",
                "CREATE INDEX IF NOT EXISTS graph_snapshot_clock ON graph_snapshots(connector,observed_at)",
            ):
                connection.execute(statement)

    @contextmanager
    def _using(self, connection=None, *, write=False):
        if connection is not None:
            yield connection
            return
        connection = connect(self.path, timeout=10, isolation_level=None)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        try:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def ingest(self, snapshot: GraphSnapshot, project=None, *, connection=None, materialization=None) -> dict:
        if not isinstance(snapshot, (GraphSnapshot, GraphGeneration)):
            raise ValueError("ingest requires a validated GraphSnapshot")
        if project is not None and not callable(project):
            raise ValueError("project must be callable")
        snapshot.validate()
        with self._using(connection, write=True) as connection:
            previous = _rows(
                connection,
                "SELECT digest,receipt_json,payload_json FROM graph_snapshots "
                "WHERE connector=? AND snapshot_id=?",
                (snapshot.connector, snapshot.snapshot_id),
            )
            if previous:
                if previous[0]["digest"] != snapshot.digest:
                    raise ValueError("Snapshot ID was already used with different content")
                if isinstance(snapshot, GraphGeneration):
                    stored = self.read_payload(json.loads(previous[0]["payload_json"]), connection=connection)
                    if stored.digest != snapshot.digest:
                        raise ValueError("Stored generation failed replay integrity validation")
                return {**json.loads(previous[0]["receipt_json"]), "replayed": True}
            latest = _rows(
                connection,
                "SELECT MAX(observed_at) AS observed_at FROM graph_snapshots WHERE connector=?",
                (snapshot.connector,),
            )[0]["observed_at"]
            if latest and snapshot.observed_at <= latest:
                allowed = False
                if snapshot.observed_at == latest and materialization is not None:
                    from harness.connectors.contracts import MaterializationContract

                    if not isinstance(materialization, MaterializationContract):
                        raise ValueError("Rematerialization requires trusted collector authority")
                    head = _rows(
                        connection,
                        "SELECT snapshot_id,receipt_json FROM graph_snapshots WHERE connector=? "
                        "AND observed_at=? ORDER BY applied_at DESC,snapshot_id DESC LIMIT 1",
                        (snapshot.connector, latest),
                    )[0]
                    previous = json.loads(head["receipt_json"]).get("materialization")
                    same_artifact = (
                        (
                            previous.get("artifact_sha256") == materialization.artifact_sha256
                            and previous.get("revision", 0) < materialization.revision
                        )
                        if previous
                        else (head["snapshot_id"] == materialization.predecessor_snapshot_id)
                    )
                    allowed = (
                        materialization.connector == snapshot.connector
                        and materialization.snapshot_id == snapshot.snapshot_id
                        and same_artifact
                    )
                if not allowed:
                    raise ValueError(
                        "A new snapshot must be strictly newer than the previous connector observation"
                    )

            def selected(table, fields, identifiers, suffix=""):
                result = []
                identities = sorted(set(identifiers))
                for offset in range(0, len(identities), 300):
                    batch = identities[offset : offset + 300]
                    marks = ",".join("?" for _ in batch)
                    result.extend(
                        _rows(
                            connection,
                            f"SELECT DISTINCT {fields} FROM {table} WHERE id IN ({marks}) " + suffix,
                            batch,
                        )
                    )
                return result

            node_kinds = {node.id: node.kind for node in snapshot.nodes}
            for row in selected("graph_nodes", "id,kind", node_kinds):
                if row["kind"] != node_kinds[row["id"]]:
                    raise ValueError("An existing node ID cannot change its entity kind")
            edge_definitions = {edge.id: (edge.source, edge.target, edge.kind) for edge in snapshot.edges}
            for row in selected("graph_edges", "id,source,target,kind", edge_definitions):
                if tuple(row[key] for key in ("source", "target", "kind")) != edge_definitions[row["id"]]:
                    raise ValueError("An existing edge ID cannot change its endpoints or kind")
            receipt = {
                "connector": snapshot.connector,
                "snapshot_id": snapshot.snapshot_id,
                "schema_version": snapshot.schema_version,
                "observed_at": snapshot.observed_at,
                "complete": snapshot.complete,
                "nodes": len(snapshot.nodes),
                "edges": len(snapshot.edges),
                "missing_nodes": [],
                "missing_edges": [],
                "content_sha256": snapshot.digest,
                "replayed": False,
            }
            generation = isinstance(snapshot, GraphGeneration)
            if materialization is not None:
                from dataclasses import asdict
                from harness.connectors.contracts import MaterializationContract

                if (
                    not isinstance(materialization, MaterializationContract)
                    or materialization.connector != snapshot.connector
                    or materialization.snapshot_id != snapshot.snapshot_id
                ):
                    raise ValueError("Materialization authority does not match the observation")
                receipt["materialization"] = asdict(materialization)
            if generation:
                receipt["pages"] = len(snapshot.pages)
            connection.execute(
                "INSERT INTO graph_snapshots VALUES(?,?,?,?,?,?,?,?)",
                (
                    snapshot.connector,
                    snapshot.snapshot_id,
                    snapshot.observed_at,
                    datetime.now(timezone.utc).isoformat(),
                    int(snapshot.complete),
                    snapshot.digest,
                    _json(snapshot.storage_manifest()) if generation else snapshot.canonical_json(),
                    _json(receipt),
                ),
            )
            if generation:
                for index, page in enumerate(snapshot.pages):
                    connection.execute(
                        "INSERT INTO graph_snapshot_pages VALUES(?,?,?,?,?)",
                        (snapshot.connector, snapshot.snapshot_id, index, page.digest, page.canonical_json()),
                    )
            if snapshot.complete:
                for table, objects, missing_key in (
                    ("graph_nodes", snapshot.nodes, "missing_nodes"),
                    ("graph_edges", snapshot.edges, "missing_edges"),
                ):
                    present = {item.id for item in objects}
                    receipt[missing_key] = sorted(
                        row["id"]
                        for row in _rows(
                            connection,
                            f"SELECT id FROM {table} WHERE connector=? AND status='active'",
                            (snapshot.connector,),
                        )
                        if row["id"] not in present
                    )
                    connection.execute(
                        f"UPDATE {table} SET status='missing' WHERE connector=?", (snapshot.connector,)
                    )
            for offset in range(0, len(snapshot.nodes), 300):
                connection.executemany(
                    """INSERT INTO graph_nodes VALUES(?,?,?,?,?,?, 'active')
                    ON CONFLICT(connector,id) DO UPDATE SET payload_json=excluded.payload_json,
                    snapshot_id=excluded.snapshot_id,observed_at=excluded.observed_at,status='active' """,
                    [
                        (
                            snapshot.connector,
                            node.id,
                            node.kind,
                            _json(node.to_dict()),
                            snapshot.snapshot_id,
                            snapshot.observed_at,
                        )
                        for node in snapshot.nodes[offset : offset + 300]
                    ],
                )
            endpoints = {endpoint for edge in snapshot.edges for endpoint in (edge.source, edge.target)}
            active = {}
            for row in selected("graph_nodes", "id,kind", endpoints, "AND status='active'"):
                if row["id"] in active and active[row["id"]] != row["kind"]:
                    raise ValueError("An active edge endpoint has conflicting entity kinds")
                active[row["id"]] = row["kind"]
            for edge in snapshot.edges:
                if edge.source not in active or edge.target not in active:
                    raise ValueError("An edge endpoint is absent from the active graph")
                if edge.kind in ("reads", "writes", "join"):
                    left, right = active[edge.source], active[edge.target]
                    data_kinds = {"dataset", "column"}
                    valid = (
                        (left in data_kinds and right == "operation")
                        if edge.kind == "reads"
                        else (left == "operation" and right in data_kinds)
                        if edge.kind == "writes"
                        else left in data_kinds and right in data_kinds
                    )
                    if not valid:
                        raise ValueError("Edge endpoint kinds do not match its declared relationship")
            for offset in range(0, len(snapshot.edges), 300):
                connection.executemany(
                    """INSERT INTO graph_edges VALUES(?,?,?,?,?,?,?,?, 'active')
                    ON CONFLICT(connector,id) DO UPDATE SET payload_json=excluded.payload_json,
                    snapshot_id=excluded.snapshot_id,observed_at=excluded.observed_at,status='active' """,
                    [
                        (
                            snapshot.connector,
                            edge.id,
                            edge.source,
                            edge.target,
                            edge.kind,
                            _json(edge.to_dict()),
                            snapshot.snapshot_id,
                            snapshot.observed_at,
                        )
                        for edge in snapshot.edges[offset : offset + 300]
                    ],
                )
            if project is not None:
                project(connection, snapshot, receipt)
            connection.execute(
                "UPDATE graph_snapshots SET receipt_json=? WHERE connector=? AND snapshot_id=?",
                (_json(receipt), snapshot.connector, snapshot.snapshot_id),
            )
            return receipt

    @staticmethod
    def _node(observations) -> dict:
        active = [row for row in observations if row["status"] == "active"]
        considered = active or observations
        payloads = [(row, json.loads(row["payload_json"])) for row in considered]
        result = {
            "id": observations[0]["id"],
            "status": "active" if active else "missing",
            "properties": {},
            "conflicts": {},
            "observations": [],
        }
        for row in observations:
            result["observations"].append(
                {key: row[key] for key in ("connector", "snapshot_id", "observed_at", "status")}
                | {"node": json.loads(row["payload_json"])}
            )
        for field_name in ("kind", "name", "namespace"):
            values = {payload[field_name] for row, payload in payloads}
            result[field_name] = next(iter(values)) if len(values) == 1 else None
            if len(values) > 1:
                result["conflicts"][field_name] = [
                    {"connector": row["connector"], "value": payload[field_name]} for row, payload in payloads
                ]
        keys = sorted({key for row, payload in payloads for key in payload["properties"]})
        for key in keys:
            offered = [
                (row, payload["properties"][key]) for row, payload in payloads if key in payload["properties"]
            ]
            values = {_json(value) for row, value in offered}
            if len(values) == 1:
                result["properties"][key] = offered[0][1]
            else:
                if key == "columns":
                    compatible = _compatible_columns(offered)
                    if compatible is not None:
                        result["properties"][key] = compatible
                        continue
                result["conflicts"]["properties." + key] = [
                    {"connector": row["connector"], "value": value} for row, value in offered
                ]
        return result

    def get_node(self, id: str, *, connection=None) -> dict:
        with self._using(connection) as db:
            rows = _rows(db, "SELECT * FROM graph_nodes WHERE id=? ORDER BY connector", (id,))
            if not rows:
                raise ValueError("Unknown graph resource")
            return self._node(rows)

    def nodes(self, kind: str | None = None, include_missing: bool = False, *, connection=None) -> list[dict]:
        if kind is not None and (not isinstance(kind, str) or kind not in NODE_KINDS):
            raise ValueError("Unsupported node kind")
        if type(include_missing) is not bool:
            raise ValueError("include_missing must be boolean")
        with self._using(connection) as db:
            grouped = {}
            for row in _rows(db, "SELECT * FROM graph_nodes ORDER BY id,connector"):
                grouped.setdefault(row["id"], []).append(row)
            nodes = [self._node(rows) for rows in grouped.values()]
            return [
                node
                for node in nodes
                if (include_missing or node["status"] == "active") and (kind is None or node["kind"] == kind)
            ]

    @staticmethod
    def _edge(row, active_nodes):
        edge = json.loads(row["payload_json"])
        edge.update({key: row[key] for key in ("connector", "snapshot_id", "observed_at", "status")})
        edge["observation_status"] = row["status"]
        absent = [endpoint for endpoint in (row["source"], row["target"]) if endpoint not in active_nodes]
        if row["status"] == "active" and absent:
            edge["status"] = "unresolved"
            edge["unresolved_endpoints"] = sorted(set(absent))
        return edge

    def edges(self, include_missing: bool = False, *, connection=None) -> list[dict]:
        if type(include_missing) is not bool:
            raise ValueError("include_missing must be boolean")
        with self._using(connection) as db:
            active = {
                row["id"] for row in _rows(db, "SELECT DISTINCT id FROM graph_nodes WHERE status='active'")
            }
            edges = [
                self._edge(row, active)
                for row in _rows(db, "SELECT * FROM graph_edges ORDER BY connector,id")
            ]
            return [edge for edge in edges if include_missing or edge["status"] == "active"]

    def edges_for(
        self, resource: str, direction: str = "both", *, kinds=None, limit: int = 5001, connection=None
    ) -> list[dict]:
        """Read a bounded adjacency list, including only currently resolved edges."""
        if not isinstance(resource, str) or not resource:
            raise ValueError("resource must be a nonempty string")
        if direction not in ("upstream", "downstream", "both"):
            raise ValueError("direction must be upstream, downstream or both")
        if type(limit) is not int or not 1 <= limit <= 50001:
            raise ValueError("limit must be between 1 and 50001")
        if kinds is None:
            kinds = EDGE_KINDS
        if not isinstance(kinds, (list, tuple, set, frozenset)) or any(
            not isinstance(kind, str) or kind not in EDGE_KINDS for kind in kinds
        ):
            raise ValueError("kinds must be a collection of supported edge kinds")
        if not kinds:
            return []
        kinds = sorted(set(kinds))
        if direction == "both":
            predicate, arguments = "(edge.source=? OR edge.target=?)", [resource, resource]
        else:
            endpoint = "target" if direction == "upstream" else "source"
            predicate, arguments = f"edge.{endpoint}=?", [resource]
        arguments.extend(kinds)
        arguments.append(limit)
        query = f"""SELECT edge.* FROM graph_edges AS edge WHERE {predicate}
            AND edge.status='active' AND edge.kind IN ({",".join("?" for kind in kinds)})
            AND EXISTS(SELECT 1 FROM graph_nodes AS node WHERE node.id=edge.source AND node.status='active')
            AND EXISTS(SELECT 1 FROM graph_nodes AS node WHERE node.id=edge.target AND node.status='active')
            ORDER BY edge.connector,edge.id LIMIT ?"""
        with self._using(connection) as db:
            return [self._edge(row, {row["source"], row["target"]}) for row in _rows(db, query, arguments)]

    def traverse(
        self,
        resource: str,
        direction: str = "upstream",
        depth: int = 5,
        *,
        max_nodes: int = 1000,
        max_edges: int = 5000,
    ) -> dict:
        if direction not in ("upstream", "downstream") or type(depth) is not int or not 1 <= depth <= 25:
            raise ValueError("Invalid graph direction or depth (1..25)")
        if type(max_nodes) is not int or not 1 <= max_nodes <= 10000:
            raise ValueError("max_nodes must be between 1 and 10000")
        if type(max_edges) is not int or not 1 <= max_edges <= 50000:
            raise ValueError("max_edges must be between 1 and 50000")
        with self._using() as db:
            self.get_node(resource, connection=db)
            end = "source" if direction == "upstream" else "target"
            visited, queue, edges, seen_edges = {resource}, deque([(resource, 0)]), [], set()
            distances, reasons, frontier = {resource: 0}, set(), {}

            def omitted(current, reason):
                reasons.add(reason)
                frontier.setdefault(current, set()).add(reason)

            while queue:
                current, distance = queue.popleft()
                # Every query is bounded, including high-degree boundary nodes.
                records = self.edges_for(
                    current, direction, kinds=LINEAGE_KINDS, limit=max_edges - len(edges) + 1, connection=db
                )
                if len(records) > max_edges - len(edges):
                    omitted(current, "edge_limit")
                for row in records:
                    identity = (row["connector"], row["id"])
                    if distance == depth:
                        if identity not in seen_edges:
                            omitted(current, "depth_limit")
                        continue
                    if identity in seen_edges:
                        continue
                    if len(edges) >= max_edges:
                        omitted(current, "edge_limit")
                        continue
                    if row[end] not in visited and len(visited) >= max_nodes:
                        omitted(current, "node_limit")
                        continue
                    edges.append(row)
                    seen_edges.add(identity)
                    if row[end] not in visited:
                        visited.add(row[end])
                        distances[row[end]] = distance + 1
                        queue.append((row[end], distance + 1))
            return {
                "resource": resource,
                "direction": direction,
                "resources": sorted(visited),
                "edges": edges,
                "truncated": bool(reasons),
                "depth": depth,
                "depth_unit": "graph_edges",
                "depth_reached": max(distances.values()),
                "distances_in_graph_edges": distances,
                "truncation_reasons": sorted(reasons),
                "frontier": [
                    {"resource": key, "depth": distances[key], "reasons": sorted(value)}
                    for key, value in sorted(frontier.items())
                ],
                "complete_within_depth": not (reasons - {"depth_limit"}),
                "max_nodes": max_nodes,
                "max_edges": max_edges,
                "edge_kinds": sorted(LINEAGE_KINDS),
            }

    def snapshots(self, connector: str | None = None, *, connection=None) -> list[dict]:
        with self._using(connection) as db:
            query = "SELECT connector,snapshot_id,observed_at,applied_at,complete,digest,receipt_json FROM graph_snapshots"
            args = ()
            if connector is not None:
                query += " WHERE connector=?"
                args = (connector,)
            rows = _rows(db, query + " ORDER BY connector,observed_at,snapshot_id", args)
            return [
                {key: value for key, value in row.items() if key != "receipt_json"}
                | {
                    "complete": bool(row["complete"]),
                    "receipt": json.loads(row["receipt_json"]),
                    "schema_version": SCHEMA_VERSION,
                }
                for row in rows
            ]

    def read_payload(self, payload, *, connection=None):
        """Read one admitted manifest and verify all bounded stored pages."""
        if not isinstance(payload, dict) or payload.get("format") != GENERATION_FORMAT:
            return observation_from_dict(payload)
        fields = {
            "format",
            "schema_version",
            "connector",
            "snapshot_id",
            "observed_at",
            "complete",
            "pages",
            "content_sha256",
        }
        if set(payload) != fields or not isinstance(payload["pages"], list):
            raise ValueError("Stored graph generation manifest is invalid")
        from .generations import MAX_GENERATION_PAGES

        if not 1 <= len(payload["pages"]) <= MAX_GENERATION_PAGES:
            raise ValueError("Stored graph generation page count is invalid")
        with self._using(connection) as db:
            rows = _rows(
                db,
                "SELECT page_index,digest,payload_json FROM graph_snapshot_pages "
                "WHERE connector=? AND snapshot_id=? ORDER BY page_index",
                (payload["connector"], payload["snapshot_id"]),
            )
            if len(rows) != len(payload["pages"]):
                raise ValueError("Stored graph generation is incomplete")
            pages = []
            for index, (row, declared) in enumerate(zip(rows, payload["pages"])):
                if not isinstance(declared, dict) or set(declared) != {
                    "index",
                    "snapshot_id",
                    "sha256",
                    "nodes",
                    "edges",
                }:
                    raise ValueError("Stored graph generation page manifest is invalid")
                page = GraphSnapshot.from_dict(json.loads(row["payload_json"]))
                if (
                    row["page_index"] != index
                    or declared
                    != {
                        "index": index,
                        "snapshot_id": page.snapshot_id,
                        "sha256": page.digest,
                        "nodes": len(page.nodes),
                        "edges": len(page.edges),
                    }
                    or row["digest"] != page.digest
                ):
                    raise ValueError("Stored graph generation page failed its integrity check")
                pages.append(page)
            generation = GraphGeneration(
                payload["connector"],
                payload["snapshot_id"],
                payload["observed_at"],
                tuple(pages),
                payload["complete"],
                payload["schema_version"],
            )
            if generation.digest != payload["content_sha256"]:
                raise ValueError("Stored graph generation failed its integrity check")
            return generation

    def snapshot_page(self, connector, snapshot_id, page_index, *, connection=None):
        if type(page_index) is not int or page_index < 0:
            raise ValueError("Snapshot page index must be a nonnegative integer")
        snapshot = self.get_snapshot(connector, snapshot_id, connection=connection)
        pages = snapshot.pages if isinstance(snapshot, GraphGeneration) else (snapshot,)
        if page_index >= len(pages):
            raise ValueError("Snapshot page index is outside the observation")
        return {
            "snapshot_id": snapshot_id,
            "content_sha256": snapshot.digest,
            "page_index": page_index,
            "pages": len(pages),
            "page": pages[page_index].to_dict(),
            "next_page": page_index + 1 if page_index + 1 < len(pages) else None,
        }

    def get_snapshot(self, connector: str, snapshot_id: str, *, connection=None) -> GraphSnapshot:
        """Recover the original validated observation, not a reconstructed current view."""
        if not isinstance(connector, str) or not isinstance(snapshot_id, str):
            raise ValueError("connector and snapshot_id must be strings")
        with self._using(connection) as db:
            rows = _rows(
                db,
                "SELECT payload_json,digest FROM graph_snapshots WHERE connector=? AND snapshot_id=?",
                (connector, snapshot_id),
            )
            if not rows:
                raise ValueError("Unknown graph snapshot")
            snapshot = self.read_payload(json.loads(rows[0]["payload_json"]), connection=db)
            if snapshot.digest != rows[0]["digest"]:
                raise ValueError("Stored graph snapshot failed its integrity check")
            return snapshot
