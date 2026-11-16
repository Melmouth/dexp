"""Catalog, knowledge, lineage and measurements sharing canonical resource IDs."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from contextlib import contextmanager, nullcontext
import json
import hashlib
from pathlib import Path
import sqlite3
from harness.persistence import connect
from uuid import uuid4

from .sources import Source, identifier, parse_resource, resource_id
from .annotations import ANNOTATION_CATEGORIES, install_category_guards, validate_category
from .knowledge_read_model import annotations_for_resources
from .relation_identity import relation_identity, relation_identity_for


_RESOURCE_PROJECTION_REVISION = 1


def now():
    return datetime.now(timezone.utc).isoformat()


class DataService:
    def __init__(
        self,
        workspace: Path,
        sources: list[Source] = (),
        *,
        connectors=(),
        access_policy=None,
        persistence=None,
    ):
        from harness.connectors import ConnectorRegistry, SqlConnector
        from harness.graph import GraphStore
        from harness.access import SourceAccessPolicy
        from dataclasses import replace
        from copy import copy

        from harness.persistence import PersistenceSettings, register_tree

        self.persistence = PersistenceSettings.parse(persistence)
        if persistence is not None:
            register_tree(Path(workspace), self.persistence)
        self.access_policy = access_policy or SourceAccessPolicy()
        self.workspace = Path(workspace).resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.path = self.workspace / "catalog.sqlite3"
        # Installed catalog adapters may defer their derived projections until
        # all resource observations are materialized in this same transaction.
        self._projection_context = nullcontext
        self.connector_registry = ConnectorRegistry()
        for connector in [*(SqlConnector(source) for source in sources), *connectors]:
            if isinstance(connector, SqlConnector):
                connector = copy(connector)
                connector.source = replace(connector.source, access_policy=self.access_policy)
            self.connector_registry.bind(connector)
        self.sources = {
            item["name"]: self.connector_registry.get(item["name"]).source
            for item in self.connector_registry.describe()
            if isinstance(getattr(self.connector_registry.get(item["name"]), "source", None), Source)
        }
        with self._connect() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS resources(
                id TEXT PRIMARY KEY, source TEXT NOT NULL, namespace TEXT NOT NULL,
                name TEXT NOT NULL, columns_json TEXT NOT NULL, observed_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active');
              CREATE TABLE IF NOT EXISTS annotations(
                id TEXT PRIMARY KEY, resource TEXT NOT NULL REFERENCES resources(id),
                kind TEXT NOT NULL, text TEXT NOT NULL, status TEXT NOT NULL,
                provenance TEXT NOT NULL, created_at TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS relations(
                id TEXT PRIMARY KEY, source TEXT NOT NULL REFERENCES resources(id),
                target TEXT NOT NULL REFERENCES resources(id), kind TEXT NOT NULL,
                details_json TEXT NOT NULL, provenance TEXT NOT NULL, created_at TEXT NOT NULL,
                identity TEXT NOT NULL,
                UNIQUE(source, target, kind, identity));
              CREATE TABLE IF NOT EXISTS thresholds(
                resource TEXT NOT NULL REFERENCES resources(id), column_name TEXT NOT NULL,
                min_completeness REAL NOT NULL CHECK(min_completeness BETWEEN 0 AND 100),
                PRIMARY KEY(resource, column_name));
              CREATE INDEX IF NOT EXISTS annotation_resource ON annotations(resource);
              CREATE INDEX IF NOT EXISTS relation_target ON relations(target);
            """)
            install_category_guards(db)
            if "status" not in {row[1] for row in db.execute("PRAGMA table_info(resources)")}:
                db.execute("ALTER TABLE resources ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
            for name, declaration in (
                ("kind", "TEXT NOT NULL DEFAULT 'dataset'"),
                ("metadata_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("graph_managed", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in {row[1] for row in db.execute("PRAGMA table_info(resources)")}:
                    db.execute(f"ALTER TABLE resources ADD COLUMN {name} {declaration}")
            db.execute(
                "CREATE INDEX IF NOT EXISTS methodology_resource_name ON resources(name,namespace,kind,source)"
            )
            if "identity" not in {row[1] for row in db.execute("PRAGMA table_info(relations)")}:
                rows = [dict(row) for row in db.execute("SELECT * FROM relations")]
                if not db.in_transaction:
                    db.execute("BEGIN")
                db.execute("ALTER TABLE relations RENAME TO relations_previous")
                db.execute("""CREATE TABLE relations(
                    id TEXT PRIMARY KEY, source TEXT NOT NULL REFERENCES resources(id),
                    target TEXT NOT NULL REFERENCES resources(id), kind TEXT NOT NULL,
                    details_json TEXT NOT NULL, provenance TEXT NOT NULL, created_at TEXT NOT NULL,
                    identity TEXT NOT NULL, UNIQUE(source,target,kind,identity))""")
                for row in rows:
                    db.execute(
                        "INSERT INTO relations VALUES(?,?,?,?,?,?,?,?)",
                        (
                            *[
                                row[key]
                                for key in (
                                    "id",
                                    "source",
                                    "target",
                                    "kind",
                                    "details_json",
                                    "provenance",
                                    "created_at",
                                )
                            ],
                            relation_identity(row["kind"], json.loads(row["details_json"])),
                        ),
                    )
                db.execute("DROP TABLE relations_previous")
                db.execute("CREATE INDEX IF NOT EXISTS relation_target ON relations(target)")
        self.graph_store = GraphStore(self.path)
        self._upgrade_resource_projection()
        from .search import ensure_index

        with self._connect() as db:
            db.execute("BEGIN")
            ensure_index(db)
            from .relationships import install, RelationshipService

            install(db)
        self.relationships = RelationshipService(self)
        from harness.knowledge import KnowledgeService

        self.knowledge = KnowledgeService(
            self._connect,
            resource_resolver=self._resource,
            execution_domain_resolver=lambda uri: (
                self.connector_registry.get(parse_resource(uri)[0]).execution_domain
            ),
            temporal_normalization_resolver=lambda uri: getattr(
                self.connector_registry.get(parse_resource(uri)[0]), "temporal_timezone", None
            ),
        )

    def _upgrade_resource_projection(self):
        """Rebuild derived metadata once from committed local observations.

        This migration neither rediscovers sources nor rewrites observations or
        knowledge. Existing search/column triggers remain active; compatibility
        knowledge projection is suspended for this metadata-only repair.
        """
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT value FROM graph_meta WHERE key='resource_projection_revision'"
            ).fetchone()
            revision = int(row["value"]) if row else 0
            if revision == _RESOURCE_PROJECTION_REVISION:
                return
            if revision < 0 or revision > _RESOURCE_PROJECTION_REVISION:
                raise ValueError("Unsupported stored resource projection revision")
            latest = db.execute(
                "SELECT payload_json FROM graph_snapshots ORDER BY applied_at DESC LIMIT 1"
            ).fetchone()
            if latest is not None:
                snapshot = self.graph_store.read_payload(json.loads(latest["payload_json"]), connection=db)
                guarded = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='shared_catalog_guard'"
                ).fetchone()
                owns_guard = guarded and not db.execute("SELECT 1 FROM shared_catalog_guard").fetchone()
                if owns_guard:
                    db.execute("INSERT INTO shared_catalog_guard VALUES(1)")
                self._project_resources(db, snapshot)
                if owns_guard:
                    db.execute("DELETE FROM shared_catalog_guard WHERE id=1")
            db.execute(
                "INSERT INTO graph_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                ("resource_projection_revision", str(_RESOURCE_PROJECTION_REVISION)),
            )

    @contextmanager
    def _connect(self):
        connection = connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        from harness.knowledge.context import apply_context

        try:
            with connection:
                apply_context(connection)
                yield connection
        finally:
            connection.close()

    def _source(self, name: str) -> Source:
        self.access_policy.require(name)
        if name not in self.sources:
            raise ValueError(f"Unknown source: {name}")
        return self.sources[name]

    def _resource(self, value: str, connection=None):
        if connection is not None:
            row = connection.execute("SELECT * FROM resources WHERE id=?", (value,)).fetchone()
        else:
            with self._connect() as db:
                row = db.execute("SELECT * FROM resources WHERE id=?", (value,)).fetchone()
        if row is None:
            raise ValueError("Resource is not catalogued; run data.refresh first")
        from harness.knowledge import peek_context, KnowledgeError

        actor = peek_context()
        if actor is not None and not self._knowledge_resource_allowed(row, actor):
            raise KnowledgeError(
                "knowledge_source_denied", "This resource is outside your authorized sources.", 403
            )
        source_names = [row["source"]]
        if actor is not None and not row["source"]:
            source_names = sorted(
                {
                    observation["connector"]
                    for observation in json.loads(row["metadata_json"]).get("observations", [])
                }
            )
        for source_name in source_names:
            self.access_policy.require(source_name)
        return self.sources.get(row["source"]), row["namespace"], row["name"], dict(row)

    @staticmethod
    def _knowledge_resource_allowed(row, actor):
        from .visibility import resource_allowed

        return resource_allowed(row, actor)

    def connectors(self):
        from harness.knowledge import peek_context

        actor = peek_context()
        return {
            "connectors": [
                item
                for item in self.connector_registry.describe()
                if actor is None or item["name"] in actor.sources
            ]
        }

    def snapshots(
        self, source: str = "", snapshot_id: str = "", page_index: int = 0, offset: int = 0, limit: int = 200
    ):
        if (
            type(page_index) is not int
            or page_index < 0
            or type(offset) is not int
            or offset < 0
            or type(limit) is not int
            or not 1 <= limit <= 200
        ):
            raise ValueError("Invalid snapshot page bounds")
        if source:
            self.connector_registry.get(source)
        if snapshot_id:
            if not source:
                raise ValueError("source is required when selecting a snapshot ID")
            snapshot = self.graph_store.get_snapshot(source, snapshot_id)
            from harness.graph import GraphGeneration

            if not isinstance(snapshot, GraphGeneration):
                return {"snapshot": snapshot.to_dict()}
            if page_index >= len(snapshot.pages):
                raise ValueError("Snapshot page index is outside the generation")
            page = snapshot.pages[page_index]
            total = len(page.nodes) + len(page.edges)
            if offset > total:
                raise ValueError("Snapshot offset is outside the page")
            stop = min(total, offset + limit)
            node_start = min(offset, len(page.nodes))
            node_stop = min(stop, len(page.nodes))
            edge_start = max(0, offset - len(page.nodes))
            edge_stop = max(0, stop - len(page.nodes))
            continuation = (
                {
                    "source": source,
                    "snapshot_id": snapshot_id,
                    "page_index": page_index,
                    "offset": stop,
                    "limit": limit,
                }
                if stop < total
                else {
                    "source": source,
                    "snapshot_id": snapshot_id,
                    "page_index": page_index + 1,
                    "offset": 0,
                    "limit": limit,
                }
                if page_index + 1 < len(snapshot.pages)
                else None
            )
            return {
                "snapshot": snapshot.storage_manifest(),
                "page": {
                    "index": page_index,
                    "sha256": page.digest,
                    "nodes": [node.to_dict() for node in page.nodes[node_start:node_stop]],
                    "edges": [edge.to_dict() for edge in page.edges[edge_start:edge_stop]],
                    "offset": offset,
                    "returned": stop - offset,
                    "total": total,
                },
                "next_arguments": continuation,
                "complete": continuation is None,
                "semantics": "One slice of an immutable complete generation; page slices are not partial source observations.",
            }
        return {"snapshots": self.graph_store.snapshots(connector=source or None)}

    @staticmethod
    def _schema_info(row):
        metadata = json.loads(row["metadata_json"])
        if row["kind"] != "dataset":
            status, date = "not_applicable", None
        elif "properties.columns" in metadata.get("conflicts", {}):
            status, date = "conflicting", None
        elif "columns" in metadata.get("properties", {}):
            status = "current" if row["status"] == "active" else "missing"
            dates = [
                item["observed_at"]
                for item in metadata.get("observations", [])
                if "columns" in item["node"]["properties"]
                and (item["status"] == "active" or row["status"] == "missing")
            ]
            date = max(dates, default=None)
        elif metadata.get("historical_schema") is not None or (
            not row["graph_managed"] and row["columns_json"] != "[]"
        ):
            status = "historical"
            date = metadata.get("historical_schema", {}).get("observed_at", row["observed_at"])
        else:
            status, date = "unknown", None
        return {"schema_status": status, "columns_observed_at": date}

    def _project_graph(self, connection, snapshot, receipt):
        with self._projection_context(connection):
            self._project_resources(connection, snapshot)
        from .relationships import ingest_observations

        ingest_observations(connection, snapshot)

    def _project_resources(self, connection, snapshot):
        """Materialize the common graph in the existing knowledge catalog atomically.

        Graph observations remain the authority for imported metadata; manual
        annotations and relations retain their independent provenance and lifetime.
        """
        from urllib.parse import urlsplit, unquote

        nodes = self.graph_store.nodes(include_missing=True, connection=connection)
        previous_records = {}
        for offset in range(0, len(nodes), 300):
            identifiers = [node["id"] for node in nodes[offset : offset + 300]]
            marks = ",".join("?" for _ in identifiers)
            cursor = connection.cursor()
            cursor.row_factory = sqlite3.Row
            try:
                previous_records.update(
                    {
                        row["id"]: dict(row)
                        for row in cursor.execute(
                            f"SELECT * FROM resources WHERE id IN ({marks})", identifiers
                        )
                    }
                )
            finally:
                cursor.close()
        pending = []

        def publish():
            if not pending:
                return
            connection.executemany(
                """INSERT INTO resources
                (id,source,namespace,name,columns_json,observed_at,status,kind,metadata_json,graph_managed)
                VALUES(?,?,?,?,?,?,?,?,?,1)
                ON CONFLICT(id) DO UPDATE SET source=excluded.source,namespace=excluded.namespace,
                  name=excluded.name,columns_json=excluded.columns_json,observed_at=excluded.observed_at,
                  status=excluded.status,kind=excluded.kind,metadata_json=excluded.metadata_json,graph_managed=1""",
                pending,
            )
            pending.clear()

        for node in nodes:
            if node["kind"] == "dataset":
                source, namespace, name = parse_resource(node["id"])
            else:
                # URNs have no authority. Their producer remains in observations;
                # a refresh by another producer must not change this identity.
                source = unquote(urlsplit(node["id"]).netloc)
                namespace, name = node.get("namespace") or "", node.get("name") or node["id"]
            properties = node.get("properties", {})
            columns = properties.get("columns", [])
            previous = previous_records.get(node["id"])
            if previous is not None:
                historical = json.loads(previous["metadata_json"]).get("historical_schema")
                if not previous["graph_managed"] and previous["columns_json"] != "[]":
                    historical = {
                        "columns": json.loads(previous["columns_json"]),
                        "observed_at": previous["observed_at"],
                        "provenance": "pre-connector catalog",
                    }
                if historical is not None:
                    node["historical_schema"] = historical
                    if "columns" not in properties and "properties.columns" not in node.get("conflicts", {}):
                        columns = historical["columns"]
            observations = node.get("observations", [])
            observed = max((item["observed_at"] for item in observations), default=snapshot.observed_at)
            pending.append(
                (
                    node["id"],
                    source,
                    namespace,
                    name,
                    json.dumps(columns),
                    observed,
                    node["status"],
                    node["kind"],
                    json.dumps(node, ensure_ascii=False),
                )
            )
            if len(pending) >= 300:
                publish()
        publish()

    def ingest(self, snapshot: dict):
        from harness.graph import observation_from_dict

        observation = observation_from_dict(snapshot)
        return self._ingest_observation(observation)

    def _ingest_observation(self, observation, *, materialization=None):
        self.access_policy.require(observation.connector)
        connector = self.connector_registry.get(observation.connector)
        if "discover" not in connector.capabilities:
            raise ValueError("Connector does not declare metadata discovery")
        receipt = self.graph_store.ingest(
            observation, project=self._project_graph, materialization=materialization
        )
        datasets = [node.id for node in observation.nodes if node.kind == "dataset"]
        with self._connect() as db:
            missing = [
                row["id"]
                for row in db.execute(
                    "SELECT id,metadata_json FROM resources WHERE graph_managed=1 AND kind='dataset' AND status='missing'"
                )
                if any(
                    item["connector"] == observation.connector
                    for item in json.loads(row["metadata_json"]).get("observations", [])
                )
            ]
        return {
            **receipt,
            "source": observation.connector,
            "resources": datasets,
            "count": len(datasets),
            "node_count": len(observation.nodes),
            "missing_resources": sorted(missing),
            "observed_at": observation.observed_at,
        }

    def refresh(self, source: str):
        self.access_policy.require(source)
        connector = self.connector_registry.get(source)
        if "discover" not in connector.capabilities:
            raise ValueError("Connector does not declare metadata discovery")
        # No writes before a complete, validated observation is available.
        snapshot = connector.discover()
        if snapshot.connector != source:
            raise ValueError("Snapshot producer does not match the requested connector")
        return self._ingest_observation(
            snapshot, materialization=getattr(connector, "materialization_contract", None)
        )

    def search(self, query: str = "", limit: int = 30):
        from .search import coverage, find, find_scoped
        from harness.knowledge import peek_context

        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        with self._connect() as db:
            db.execute("BEGIN")
            actor = peek_context()
            rows, terms, expanded = (
                find_scoped(db, query, limit, self.knowledge, actor) if actor else find(db, query, limit)
            )
            discoverable = {
                item.name
                for item in self.connector_registry
                if "discover" in item.capabilities and (actor is None or item.name in actor.sources)
            }
            catalog = coverage(db, discoverable, sources=actor.sources if actor else None, actor=actor)
        result = []
        for row in rows[:limit]:
            metadata = json.loads(row["metadata_json"])
            properties = metadata.get("properties", {})
            result.append(
                {
                    "resource": row["id"],
                    "kind": row["kind"],
                    "name": row["name"],
                    "namespace": row["namespace"],
                    "dataset": row["id"] if row["kind"] == "dataset" else properties.get("dataset"),
                    "columns": json.loads(row["columns_json"]),
                    **self._schema_info(row),
                    "observed_at": row["observed_at"],
                    "status": row["status"],
                    "description": properties.get("description") or properties.get("comment"),
                    "conflicts": metadata.get("conflicts", {}),
                    "historical_schema": metadata.get("historical_schema"),
                    "search_rank": row["search_rank"],
                }
            )
        return {
            "matches": result,
            "truncated": len(rows) > limit,
            "catalog": catalog,
            "retrieval": {
                "engine": (
                    "authorized_keyword_prefix"
                    if actor
                    else "postgres_fts_rank"
                    if getattr(db, "is_postgres", False)
                    else "fts5_bm25"
                ),
                "terms": terms,
                "expanded_terms": expanded,
                "semantics": "Keyword and abbreviation retrieval; ranking is not proof of business equivalence.",
            },
        }

    def annotate(
        self, resource: str, text: str, kind: str = "tip", provenance: str = "", confirmed: bool = False
    ):
        self._reject_governed_write()
        self.access_policy.require(self._resource(resource)[3]["source"], mutation=True)
        if not text.strip() or not provenance.strip():
            raise ValueError("Annotation text and provenance are required")
        validate_category(kind)
        annotation_id = uuid4().hex
        status = "confirmed" if confirmed else "proposed"
        with self._connect() as db:
            db.execute(
                "INSERT INTO annotations VALUES(?,?,?,?,?,?,?)",
                (annotation_id, resource, kind, text, status, provenance, now()),
            )
        return {"id": annotation_id, "resource": resource, "status": status}

    def confirm(self, annotation_id: str):
        self._reject_governed_write()
        with self._connect() as db:
            row = db.execute(
                "SELECT r.source FROM annotations a JOIN resources r ON r.id=a.resource WHERE a.id=?",
                (annotation_id,),
            ).fetchone()
            if row is not None:
                self.access_policy.require(row["source"], mutation=True)
            cursor = db.execute("UPDATE annotations SET status='confirmed' WHERE id=?", (annotation_id,))
            if cursor.rowcount != 1:
                raise ValueError("Unknown annotation")
        return {"id": annotation_id, "status": "confirmed"}

    def relate(self, source: str, target: str, kind: str, provenance: str, details: dict | None = None):
        self._reject_governed_write()
        _, _, _, left = self._resource(source)
        _, _, _, right = self._resource(target)
        for row in (left, right):
            self.access_policy.require(row["source"], mutation=True)
        if kind not in ("lineage", "join") or not provenance.strip():
            raise ValueError("Relation kind must be lineage or join, and provenance is required")
        if kind == "join" and (
            left["kind"] not in ("dataset", "column") or right["kind"] not in ("dataset", "column")
        ):
            raise ValueError("Join endpoints must be datasets or columns")
        if source == target and kind != "join":
            raise ValueError("A lineage relation must connect distinct resources")
        relation_id = uuid4().hex
        identity = relation_identity(kind, details or {})
        with self._connect() as db:
            identity = relation_identity_for(db, source, target, kind, details or {}) or identity
            db.execute(
                """INSERT INTO relations VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(source,target,kind,identity) DO UPDATE SET details_json=excluded.details_json,
                  provenance=excluded.provenance,created_at=excluded.created_at""",
                (relation_id, source, target, kind, json.dumps(details or {}), provenance, now(), identity),
            )
            row = db.execute(
                "SELECT id FROM relations WHERE source=? AND target=? AND kind=? AND identity=?",
                (source, target, kind, identity),
            ).fetchone()
        return {"id": row[0], "source": source, "target": target, "kind": kind}

    def _edges_for(self, resource, direction, kinds, connection, limit=5001, visibility_cache=None):
        graph = self.graph_store.edges_for(
            resource, direction, kinds=kinds, limit=limit, connection=connection
        )
        predicate = {
            "upstream": "r.target=?",
            "downstream": "r.source=?",
            "both": "(r.source=? OR r.target=?)",
        }[direction]
        parameters = [resource, resource] if direction == "both" else [resource]
        marks = ",".join("?" for _ in kinds)
        rows = connection.execute(
            f"""SELECT r.* FROM relations r
            JOIN resources s ON s.id=r.source AND s.status='active'
            JOIN resources t ON t.id=r.target AND t.status='active'
            WHERE {predicate} AND r.kind IN ({marks}) ORDER BY r.id LIMIT ?""",
            [*parameters, *kinds, limit],
        )
        from harness.knowledge import peek_context

        actor = peek_context()
        manual = []
        for row in rows:
            if actor is not None and row["kind"] == "join":
                # Historical business rows require an explicit canonical reprise;
                # flags in the legacy projection are never 0.8 authorization.
                continue
            item = dict(row)
            item.update(properties=json.loads(item["details_json"]), connector=None, status="active")
            manual.append(item)
        if actor is not None:
            from .visibility import authorized_ids

            endpoints = {edge[side] for edge in [*graph, *manual] for side in ("source", "target")}
            cache = visibility_cache if visibility_cache is not None else {}
            unseen = endpoints - cache.keys()
            permitted = authorized_ids(connection, unseen, actor)
            cache.update({identifier: identifier in permitted for identifier in unseen})
            allowed = {identifier for identifier in endpoints if cache.get(identifier)}
            graph = [edge for edge in graph if edge["source"] in allowed and edge["target"] in allowed]
            manual = [edge for edge in manual if edge["source"] in allowed and edge["target"] in allowed]
            if "join" in kinds:
                for item in self.knowledge.visible_in_db(
                    connection, kind="relation", resources={resource}, context=actor
                ):
                    definition = item["content"]
                    if direction == "upstream" and definition["target"] != resource:
                        continue
                    if direction == "downstream" and definition["source"] != resource:
                        continue
                    manual.append(
                        {
                            "id": item["id"],
                            "source": definition["source"],
                            "target": definition["target"],
                            "kind": "join",
                            "properties": definition,
                            "connector": None,
                            "status": "active",
                            "revision": item["revision"],
                            "knowledge": item,
                            "dependency": item["dependency"],
                        }
                    )
        return [*graph, *manual]

    @staticmethod
    def _reject_governed_write():
        from harness.knowledge import KnowledgeError, peek_context

        if peek_context() is not None:
            raise KnowledgeError(
                "knowledge_workflow_required",
                "Use the private knowledge proposal and authenticated human decision workflow.",
                403,
            )

    def _lineage_view(self, resource, direction, depth, connection):
        self._resource(resource, connection)
        if direction not in ("upstream", "downstream") or type(depth) is not int or not 1 <= depth <= 25:
            raise ValueError("Invalid direction or depth (1..25)")
        max_nodes, max_edges = 1000, 5000
        visited, queue, edges, included = {resource}, deque([(resource, 0)]), [], set()
        end = "source" if direction == "upstream" else "target"
        distances, reasons, frontier = {resource: 0}, set(), {}
        visibility_cache = {}

        def omitted(current, reason):
            reasons.add(reason)
            frontier.setdefault(current, set()).add(reason)

        while queue:
            current, distance = queue.popleft()
            rows = self._edges_for(
                current,
                direction,
                ("lineage", "reads", "writes"),
                connection,
                visibility_cache=visibility_cache,
            )
            if len(rows) > max_edges:
                omitted(current, "adjacency_limit")
            for row in rows:
                identity = (row.get("connector"), row["id"])
                if identity in included:
                    continue
                if distance == depth:
                    omitted(current, "depth_limit")
                    continue
                if len(edges) >= max_edges:
                    omitted(current, "edge_limit")
                    continue
                if row[end] not in visited and len(visited) >= max_nodes:
                    omitted(current, "node_limit")
                    continue
                edges.append(row)
                included.add(identity)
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
        }

    def lineage(self, resource: str, direction: str = "upstream", depth: int = 5):
        with self._connect() as db:
            db.execute("BEGIN")
            return self._lineage_view(resource, direction, depth, db)

    def _graph_view(self, resource, direction, depth, connection):
        view = self._lineage_view(resource, direction, depth, connection)
        nodes = []
        # Batch reads avoid opening one SQLite connection for every graph node.
        records = {}
        for offset in range(0, len(view["resources"]), 400):
            batch = view["resources"][offset : offset + 400]
            marks = ",".join("?" for _ in batch)
            records.update(
                {
                    row["id"]: dict(row)
                    for row in connection.execute(f"SELECT * FROM resources WHERE id IN ({marks})", batch)
                }
            )
        for identifier in view["resources"]:
            row = records[identifier]
            observation = json.loads(row["metadata_json"])
            node = observation or {
                "id": identifier,
                "kind": row["kind"],
                "name": row["name"],
                "namespace": row["namespace"],
                "status": row["status"],
                "properties": {"columns": json.loads(row["columns_json"])},
                "observations": [],
                "conflicts": {},
            }
            node.update(self._schema_info(row))
            nodes.append(node)
        return {
            "schema_version": 1,
            **view,
            "nodes": nodes,
            "semantics": "Dependency traversal uses lineage, reads and writes only; joins are independent associations.",
        }

    def graph(self, resource: str, direction: str = "upstream", depth: int = 5):
        with self._connect() as db:
            db.execute("BEGIN")
            return self._graph_view(resource, direction, depth, db)

    def describe(self, resource: str):
        """One observed object, without following edges or enriching private KM."""
        _, _, _, row = self._resource(resource)
        metadata = json.loads(row["metadata_json"])
        properties = metadata.get("properties", {})
        return {
            "resource": resource,
            "metadata": {
                "resource": resource,
                "kind": row["kind"],
                "name": row["name"],
                "source": row["source"],
                "namespace": row["namespace"],
                "description": properties.get("description") or properties.get("comment"),
                "observed_at": row["observed_at"],
                "status": row["status"],
                "columns": json.loads(row["columns_json"]),
                **self._schema_info(row),
            },
        }

    def threshold(self, resource: str, column: str, min_completeness: float):
        _, _, _, row = self._resource(resource)
        self.access_policy.require(row["source"], mutation=True)
        if column not in {c["name"] for c in json.loads(row["columns_json"])}:
            raise ValueError("Unknown column")
        if isinstance(min_completeness, bool) or not 0 <= min_completeness <= 100:
            raise ValueError("Completeness threshold must be between 0 and 100")
        with self._connect() as db:
            db.execute(
                "INSERT INTO thresholds VALUES(?,?,?) ON CONFLICT(resource,column_name) DO UPDATE SET min_completeness=excluded.min_completeness",
                (resource, column, min_completeness),
            )
        return {"resource": resource, "column": column, "min_completeness": min_completeness}

    def _profiler(self, resource: str, row: dict):
        # Resource IDs select the named measurement source, not the producer
        # which happened to describe that resource in an ETL snapshot.
        try:
            connector = self.connector_registry.get(row["source"])
        except ValueError:
            return None
        if row["kind"] != "dataset" or "profile" not in connector.capabilities:
            return None
        admitted = getattr(connector, 'supports_profile', None)
        if admitted is not None and not admitted(resource):
            return None
        return connector

    def profile(self, resource: str):
        _, _, _, row = self._resource(resource)
        if row["status"] != "active":
            raise ValueError("Resource is missing from the current observations; refresh metadata first")
        connector = self._profiler(resource, row)
        if connector is None:
            raise ValueError("Resource has no connector supporting live profiling")
        measurement = connector.profile(resource)
        if not isinstance(measurement, dict) or measurement.get("resource") != resource:
            raise ValueError("Connector returned a measurement for the wrong resource")
        total = measurement.get("row_count")
        columns, non_null = measurement.get("columns"), measurement.get("non_null")
        if (
            type(total) is not int
            or total < 0
            or not isinstance(columns, list)
            or not isinstance(non_null, dict)
        ):
            raise ValueError("Connector returned an invalid measurement")
        if any(
            not isinstance(column, dict) or not isinstance(column.get("name"), str) or not column["name"]
            for column in columns
        ):
            raise ValueError("Connector returned invalid measurement columns")
        names = [column["name"] for column in columns]
        if len(names) != len(set(names)) or set(non_null) != set(names):
            raise ValueError("Measurement columns and counts do not match")
        if any(type(count) is not int or not 0 <= count <= total for count in non_null.values()):
            raise ValueError("Connector returned invalid non-null counts")
        from harness.graph.models import timestamp

        observed_at = timestamp(measurement.get("observed_at"))
        profile_sql = measurement.get("sql")
        if "sql" in measurement and not isinstance(profile_sql, str):
            raise ValueError("Measurement SQL must be a string when supplied")
        query_evidence = measurement.get("query_evidence")
        if "query_evidence" in measurement:
            if (
                not isinstance(query_evidence, dict)
                or set(query_evidence) != {"sql", "returned_rows", "truncated", "population"}
                or not isinstance(query_evidence["sql"], str)
                or not query_evidence["sql"].strip()
                or len(query_evidence["sql"]) > 1_000_000
                or ("sql" in measurement and query_evidence["sql"] != profile_sql)
                or type(query_evidence["returned_rows"]) is not int
                or not 0 <= query_evidence["returned_rows"] <= 5_000_000
                or type(query_evidence["truncated"]) is not bool
                or type(query_evidence["population"]) is not int
                or query_evidence["population"] != total
            ):
                raise ValueError("Connector returned invalid query evidence")
            query_evidence = dict(query_evidence)
            profile_sql = query_evidence["sql"]
        with self._connect() as db:
            thresholds = dict(
                db.execute(
                    "SELECT column_name,min_completeness FROM thresholds WHERE resource=?", (resource,)
                )
            )
        metrics = []
        for column in columns:
            count = non_null[column["name"]]
            completeness = 100 * count / total if total else None
            minimum = thresholds.get(column["name"])
            verdict = (
                "unknown"
                if completeness is None or minimum is None
                else ("pass" if completeness >= minimum else "fail")
            )
            metrics.append(
                {
                    "column": column["name"],
                    "non_null": count,
                    "nulls": total - count,
                    "completeness_pct": completeness,
                    "min_completeness": minimum,
                    "verdict": verdict,
                }
            )
        return {
            "resource": resource,
            "connector": connector.name,
            "row_count": total,
            "columns": columns,
            "non_null": non_null,
            "observed_at": observed_at,
            **({"sql": profile_sql} if profile_sql is not None else {}),
            **({"query_evidence": query_evidence} if query_evidence is not None else {}),
            "status": "measured",
            "metrics": metrics,
            "scope": "Exact row count and completeness only; no freshness or referential score implied",
        }

    def investigate(self, resource: str, depth: int = 5, measure: str = "auto"):
        if measure not in ("auto", "never", "required"):
            raise ValueError("measure must be auto, never or required")
        with self._connect() as db:
            db.execute("BEGIN")
            _, _, _, row = self._resource(resource, db)
            graph = self._graph_view(resource, "upstream", depth, db)
            relevant = graph["resources"]
            annotations = annotations_for_resources(db, relevant)
            joined = self._edges_for(resource, "both", ("join",), db)
            joins, joins_truncated = joined[:5000], len(joined) > 5000
        lineage = {key: graph[key] for key in ("resource", "direction", "resources", "edges", "truncated")}
        if measure == "never":
            profile = {"status": "not_requested", "reason": "metadata_only", "metrics": [], "row_count": None}
        elif self._profiler(resource, row) is None:
            if measure == "required":
                raise ValueError("Resource has no connector supporting required live profiling")
            profile = {"status": "unavailable", "reason": "unsupported", "metrics": [], "row_count": None}
        else:
            # A real measurement failure is an error, not an invented unknown
            # result. Explicit metadata-only investigations remain possible.
            profile = self.profile(resource)
        return {
            "resource": resource,
            "metadata": graph["nodes"][graph["resources"].index(resource)],
            "profile": profile,
            "lineage": lineage,
            "graph": graph,
            "annotations": annotations,
            "joins": joins,
            "joins_truncated": joins_truncated,
            "findings": [metric for metric in profile["metrics"] if metric["verdict"] == "fail"],
            "limitations": [
                "Observations retain their provenance and possible conflicts; lineage is not causal proof.",
                "Missing measurements do not establish data quality.",
                "Proposed annotations require human confirmation.",
            ],
        }

    def query(self, source: str, sql: str, limit: int = 100):
        from harness.connectors import require_capability

        self.access_policy.require(source)
        if type(limit) is not int or not 1 <= limit <= 10000:
            raise ValueError("limit must be between 1 and 10000")
        connector = self.connector_registry.get(source)
        require_capability(connector, "query")
        return {"source": source, **connector.query(sql, limit=limit), "observed_at": now()}

    def import_legacy(self, path: str, source_map: dict | None = None):
        """Import recovered catalog knowledge atomically, without reading live sources.

        Unknown/unmapped sources are reported. No lineage is invented from joins.
        Existing native observations and user annotations are preserved.
        """
        self._reject_governed_write()
        legacy_path = Path(path)
        if not legacy_path.is_absolute():
            raise ValueError("Legacy catalog path must be absolute")
        legacy_path = legacy_path.resolve()
        if not legacy_path.is_file() or legacy_path == self.path:
            raise ValueError("A distinct existing legacy catalog is required")
        mapping = source_map or {}
        origin = "legacy:" + hashlib.sha256(str(legacy_path).encode()).hexdigest()[:16]
        connection = connect(legacy_path.as_uri() + "?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            columns = (
                [dict(r) for r in connection.execute("SELECT * FROM column_metadata")]
                if "column_metadata" in tables
                else []
            )
            joins = (
                [dict(r) for r in connection.execute("SELECT * FROM join_catalog")]
                if "join_catalog" in tables
                else []
            )
            notes = (
                [dict(r) for r in connection.execute("SELECT * FROM data_annotations WHERE active=1")]
                if "data_annotations" in tables
                else []
            )
        finally:
            connection.close()
        imported = {"resources": 0, "joins": 0, "annotations": 0}
        skipped = []

        def resolve(db_name, schema, table):
            name = mapping.get(db_name, db_name)
            source = self.sources.get(name)
            connector = self.connector_registry.get(name) if source is not None else None
            namespaces = getattr(connector, 'namespaces', (source.namespace,) if source else ())
            if source is None or schema not in namespaces:
                skipped.append(
                    {
                        "source": db_name,
                        "schema": schema,
                        "table": table,
                        "reason": "Source/schema not configured",
                    }
                )
                return None
            return resource_id(name, schema, table)

        grouped = {}
        for col in columns:
            rid = resolve(col["db"], col["schema_name"], col["table_name"])
            if rid:
                grouped.setdefault(rid, []).append(col)
        with self._connect() as db:
            for rid, cols in grouped.items():
                name, schema, table = parse_resource(rid)
                payload = [
                    {
                        "name": col["column_name"],
                        "type": col["data_type"],
                        "comment": col.get("column_comment") or col.get("comment_fr") or "",
                        "provenance": origin,
                    }
                    for col in cols
                ]
                db.execute(
                    "INSERT OR IGNORE INTO resources(id,source,namespace,name,columns_json,observed_at) VALUES(?,?,?,?,?,?)",
                    (rid, name, schema, table, json.dumps(payload), cols[0].get("indexed_at") or now()),
                )
                imported["resources"] += 1
            known = {r[0] for r in db.execute("SELECT id FROM resources")}
            for join in joins:
                source = resolve(join.get("source_db", "dwh"), join["source_schema"], join["source_table"])
                target = resolve(join.get("target_db", "dwh"), join["target_schema"], join["target_table"])
                if source not in known or target not in known:
                    skipped.append({"join": join["id"], "reason": "Endpoint absent from catalog"})
                    continue
                db.execute(
                    "INSERT OR IGNORE INTO relations VALUES(?,?,?,?,?,?,?,?)",
                    (
                        f"{origin}:join:{join['id']}",
                        source,
                        target,
                        "join",
                        json.dumps(join),
                        origin,
                        join.get("created_at") or now(),
                        relation_identity("join", join),
                    ),
                )
                imported["joins"] += 1
            for note in notes:
                if note["scope"] == "schema":
                    targets = [
                        row[0]
                        for row in db.execute(
                            "SELECT id FROM resources WHERE kind='dataset' AND source=? AND namespace=?",
                            (mapping.get(note["db"], note["db"]), note["schema_name"]),
                        )
                    ]
                else:
                    targets = [resolve(note["db"], note["schema_name"], note["table_name"])]
                for rid in targets:
                    if rid not in known:
                        skipped.append({"annotation": note["id"], "reason": "Resource absent from catalog"})
                        continue
                    # Legacy creation defaulted confirmations to 1, even without
                    # a human vote. Only an attributed confirmation is evidence.
                    status = (
                        "confirmed"
                        if note.get("confirmed_by", "").strip() and note.get("confirmations", 0) > 0
                        else "proposed"
                    )
                    provenance = json.dumps({"origin": origin, "legacy": note}, ensure_ascii=False)
                    db.execute(
                        "INSERT OR IGNORE INTO annotations VALUES(?,?,?,?,?,?,?)",
                        (
                            f"{origin}:annotation:{note['id']}:{rid}",
                            rid,
                            note["category"],
                            note["content"],
                            status,
                            provenance,
                            note.get("created_at") or now(),
                        ),
                    )
                    imported["annotations"] += 1
        return {
            "origin": origin,
            "imported": imported,
            "skipped": skipped,
            "resources": sorted(grouped),
            "semantics": "Counts describe recognized entries; import is idempotent and preserves existing native records.",
        }

    def register(self, registry):
        from harness.core import Capability, Failure, Result
        from harness.core.semantics import standard_semantics
        import inspect

        for name, method, write, permission in (
            ("refresh", self.refresh, True, "data.write"),
            ("ingest", self.ingest, True, "data.ingest"),
            ("connectors", self.connectors, False, "read"),
            ("snapshots", self.snapshots, False, "read"),
            ("graph", self.graph, False, "read"),
            ("search", self.search, False, "read"),
            ("profile", self.profile, False, "read"),
            ("query", self.query, False, "read"),
            ("investigate", self.investigate, False, "read"),
            ("lineage", self.lineage, False, "read"),
            ("annotate", self.annotate, True, "data.write"),
            ("confirm", self.confirm, True, "data.approve"),
            ("relate", self.relate, True, "data.write"),
            ("threshold", self.threshold, True, "data.write"),
            ("import_legacy", self.import_legacy, True, "data.import"),
        ):
            properties, required = {}, []
            for parameter in inspect.signature(method).parameters.values():
                kind = str(parameter.annotation)
                types = {
                    "int": "integer",
                    "float": "number",
                    "bool": "boolean",
                    "dict": "object",
                    "dict | None": "object",
                }
                properties[parameter.name] = {"type": types.get(kind, "string")}
                if parameter.default is inspect.Parameter.empty:
                    required.append(parameter.name)
                elif parameter.default is not None:
                    properties[parameter.name]["default"] = parameter.default
            if name == "investigate":
                properties["measure"]["enum"] = ["auto", "never", "required"]
            # Confirmation is deliberately a separate permission; ordinary knowledge
            # writers cannot smuggle a confirmation into annotation creation.
            if name == "annotate":
                properties.pop("confirmed", None)
                properties["kind"]["enum"] = list(ANNOTATION_CATEGORIES)
                properties["kind"]["description"] = (
                    "Fixed business annotation category; use tip for practical advice."
                )
            schema = {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            }

            def handler(arguments, context, method=method, name=name, write=write):
                context.check_cancelled()
                try:
                    result = method(**arguments)
                except ValueError as exc:
                    return Result(ok=False, error=Failure("invalid_data_request", str(exc)))
                resources = result.get("resources", [result["resource"]] if "resource" in result else [])
                context.record_evidence(result, source=f"data.{name}", resources=resources)
                if write:
                    context.emit("catalog.changed", {"operation": name, "resources": resources})
                return result

            registry.register(
                Capability(
                    f"data.{name}",
                    f"{name.capitalize()} resources through the shared data catalog",
                    handler,
                    input_schema=schema,
                    permission=permission,
                    read_only=not write,
                    mutation_class="technical"
                    if name in ("refresh", "ingest", "import_legacy")
                    else "knowledge",
                    invalidates=("catalog",) if write else (),
                    cache_tags=("catalog",),
                    cache_ttl=0,
                    semantics=standard_semantics("data." + name),
                    execution_guard=lambda arguments, name=name: self._access_guard(name, arguments),
                )
            )

    @contextmanager
    def _access_guard(self, name, arguments):
        aliases = []
        if name in ("query", "refresh", "snapshots"):
            aliases.append(arguments.get("source", ""))
        if name == "ingest":
            aliases.append(arguments.get("snapshot", {}).get("connector", ""))
        if name in ("profile", "investigate", "describe", "graph", "lineage", "annotate", "threshold"):
            aliases.append(self._resource(arguments["resource"])[3]["source"])
        if name == "relate":
            aliases.extend(self._resource(arguments[key])[3]["source"] for key in ("source", "target"))
        with self.access_policy.operation(
            tuple(aliases), mutation=name in ("annotate", "threshold", "relate")
        ):
            yield
