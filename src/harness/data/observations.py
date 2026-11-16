"""Fresh connector observations in an isolated graph view, without catalog writes.

This layer knows connector capabilities and the interchange contract, never a
source application. Model arguments cannot select a transport or claim freshness.
"""

from __future__ import annotations

import base64
from contextlib import closing, contextmanager
from copy import copy
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import sqlite3
from harness.persistence import connect, is_postgres
from tempfile import TemporaryDirectory

from harness.core import Failure, Result
from harness.core.store import StoreError, redact
from harness.graph import GraphSnapshot, GraphGeneration
from harness.graph.signals import SIGNAL_KEY, is_sensitive_field, validate_public_text


class ObservationError(ValueError):
    def __init__(self, code, message, *, connector="", stage="", error_type=""):
        super().__init__(message)
        self.code = code
        self.details = {
            key: value
            for key, value in (("connector", connector), ("stage", stage), ("error_type", error_type))
            if value
        }


def _validate_public_observation(value, *, depth=0):
    """Check every public string before direct or encoded evidence publication.

    Structural graph-v1 properties may be opaque to semantic consumers, but a
    newly collected observation still cannot publish credentials through them.
    Existing stored metadata is not reclassified or rewritten here.
    """
    if depth > 40:
        raise ValueError("Connector public observation exceeds its nesting bound")
    if isinstance(value, str):
        validate_public_text(value, "Connector public observation text", maximum=1_000_000, empty=True)
    elif isinstance(value, dict):
        for key, child in value.items():
            validate_public_text(key, "Connector public observation key", maximum=4096)
            if is_sensitive_field(key) and not (
                child is None or type(child) is bool or isinstance(child, str) and child in ("", "[REDACTED]")
            ):
                raise ValueError("Connector observation contains a non-redacted private field")
            _validate_public_observation(child, depth=depth + 1)
    elif isinstance(value, list):
        for child in value:
            _validate_public_observation(child, depth=depth + 1)


def _checked_snapshot(value, connector, started, finished):
    if not isinstance(value, (GraphSnapshot, GraphGeneration)):
        raise ValueError("observe must return a validated graph observation")
    value.validate()
    if value.connector != connector.name or not value.complete:
        raise ValueError("Fresh observations require a complete matching producer")
    observed = datetime.fromisoformat(value.observed_at)
    # Permit second-precision producers; a persisted or future artifact is not a
    # fresh source observation merely because it was returned during this call.
    if not started - timedelta(seconds=1) <= observed <= finished + timedelta(seconds=1):
        raise ValueError("Fresh observation time must describe this collection")
    public = value.to_dict()
    _validate_public_observation(public)
    return value


def _record(snapshot, context):
    metadata = {
        "connector": snapshot.connector,
        "snapshot_id": snapshot.snapshot_id,
        "observed_at": snapshot.observed_at,
        "sha256": snapshot.digest,
        "nodes": len(snapshot.nodes),
        "edges": len(snapshot.edges),
        "complete": snapshot.complete,
        "scope": "Fresh read, not catalog publication",
    }
    generation = isinstance(snapshot, GraphGeneration)
    if generation:
        metadata["format"] = "graph-generation-v1"
    payload = {"observation": snapshot.to_dict(), "collection": dict(metadata)}
    references = []
    canonical_order = False
    maximum = context.runtime.max_result_bytes
    if len(json.dumps(payload, ensure_ascii=False).encode()) <= maximum and redact(payload) == payload:
        references.append(context.record_evidence(payload, source="connector.observation"))
    else:
        # Keep the complete normalized signal in bounded evidence fragments. The
        # canonical bytes were checked for private fields before encoding. This
        # also preserves harmless redacted placeholders in opaque properties:
        # journal redaction must not change bytes covered by the snapshot digest.
        if maximum < 4096:
            raise ValueError("Evidence limit cannot contain observation metadata")
        raw = snapshot.canonical_json().encode()
        canonical_order = True
        width = (maximum - 2048) * 3 // 4
        count = (len(raw) + width - 1) // width
        for index in range(count):
            context.check_cancelled()
            references.append(
                context.record_evidence(
                    {
                        "collection": dict(metadata),
                        "encoding": "base64-utf8",
                        "part": index,
                        "parts": count,
                        "content": base64.b64encode(raw[index * width : (index + 1) * width]).decode("ascii"),
                    },
                    source="connector.observation.fragment",
                )
            )
    metadata["evidence_ids"] = references
    # Exact positions come from the object actually journalled. Fragmented
    # snapshots use canonical node ordering, ordinary observations preserve
    # source ordering. This transient index is stripped before model delivery.
    if generation:
        pages = payload["observation"]["pages"]
        node_locations = [
            (node, f"/observation/pages/{page_index}/nodes/{index}/properties/")
            for page_index, page in enumerate(pages)
            for index, node in enumerate(
                sorted(page["nodes"], key=lambda node: node["id"]) if canonical_order else page["nodes"]
            )
        ]
    else:
        nodes = payload["observation"]["nodes"]
        if canonical_order:
            nodes = sorted(nodes, key=lambda node: node["id"])
        node_locations = [
            (node, "/observation/nodes/" + str(index) + "/properties/") for index, node in enumerate(nodes)
        ]
    locations = {}
    for node, base in node_locations:
        properties = node["properties"]
        if SIGNAL_KEY in properties and "expressions" in properties:
            fields = {
                str(index): base + "expressions/" + str(index) + "/expression"
                for index, entry in enumerate(properties["expressions"])
                if entry.get("language") == "sql"
            }
        else:
            fields = {"0": base + "expression"} if properties.get("language") == "sql" else {}
        if fields:
            locations[node["id"]] = fields
    metadata["_sql_locations"] = locations
    return metadata


def _sql_evidence_access(data, scope, context):
    """Expose immutable SQL references, never a second source consultation."""
    collections = {(item["connector"], item["snapshot_id"]): item for item in scope.get("collections", [])}

    def visit(value):
        if isinstance(value, dict):
            if value.get("sql_truncated") is True:
                collection = collections.get((value.get("connector"), value.get("snapshot_id")))
                if collection and collection.get("evidence_ids"):
                    path = (
                        collection.get("_sql_locations", {})
                        .get(value.get("operation_id"), {})
                        .get(str(value.get("expression_index")))
                    )
                    if path:
                        reference = {
                            "tool": "harness_read_result",
                            "arguments": {
                                "result_id": context.call_id,
                                "evidence_id": collection["evidence_ids"][0],
                                "path": path,
                            },
                            "sql_sha256": value["sha256"],
                            "observation_sha256": collection["sha256"],
                            "source_refreshed": False,
                        }
                        value["sql_journal_reference"] = reference
                        value["sql_continuation"] = reference
            for child in tuple(value.values()):
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(data)
    return {
        key: (
            [{field: value for field, value in item.items() if field != "_sql_locations"} for item in values]
            if key == "collections"
            else values
        )
        for key, values in scope.items()
    }


def _observer_scope(service, name, arguments):
    """Scope an exact operation inspection to its recorded contributing sources.

    Names, external aliases and data lineage may involve unknown or shared
    producers, so those requests retain collection across the configured scope.
    Never infer ownership from a URI scheme, application or connector name.
    """
    if name != "etl_inspect_processor":
        return None
    identifier = arguments["processor_id"]
    with closing(connect(service.path.as_uri() + "?mode=ro", uri=True)) as db, db:
        db.execute("BEGIN")
        known = db.execute(
            "SELECT 1 FROM graph_nodes WHERE id=? AND kind='operation' AND status='active' LIMIT 1",
            (identifier,),
        ).fetchone()
        if not known:
            return None
        contributors = db.execute(
            "SELECT connector FROM graph_nodes WHERE id=? AND status='active' "
            "UNION SELECT connector FROM graph_edges WHERE (source=? OR target=?) AND status='active'",
            (identifier, identifier, identifier),
        ).fetchall()
    return frozenset(row[0] for row in contributors)


@contextmanager
def observed_catalog(service, context, *, observer_names=None):
    """Yield a private source-consistent view and trusted fresh snapshot identities.

    Collection failure does not fall back silently to old facts. Closed protected
    sources retain only their explicitly labelled recorded metadata. The private
    SQLite backup is removed after the call; annotations and persistent catalogs
    are never refreshed as a side effect of a read tool.
    """
    configured = [c for c in service.connector_registry if "observe" in c.capabilities]
    observers = [c for c in configured if observer_names is None or c.name in observer_names]
    eligible = tuple(c.name for c in observers if service.access_policy.allowed(c.name))
    skipped = [
        {"connector": c.name, "reason": "source_access_closed"} for c in observers if c.name not in eligible
    ]
    skipped += [
        {"connector": c.name, "reason": "outside_requested_operation_scope"}
        for c in configured
        if observer_names is not None and c.name not in observer_names
    ]
    if not eligible:
        yield service, (), {"mode": "recorded", "not_refreshed": skipped}
        return
    snapshots, receipts = [], []
    with service.access_policy.operation(eligible):
        for connector in observers:
            if connector.name not in eligible:
                continue
            context.check_cancelled()
            started = datetime.now(timezone.utc)
            try:
                snapshot = _checked_snapshot(
                    connector.observe(), connector, started, datetime.now(timezone.utc)
                )
            except StoreError:
                raise
            except Exception as exc:
                # No transport error body, URL, configuration or credentials are
                # exposed by the orchestration layer.
                raise ObservationError(
                    "source_observation_failed",
                    "La lecture actuelle de la source a échoué ; aucune ancienne observation ne la remplace.",
                    connector=connector.name,
                    stage="collection",
                    error_type=type(exc).__name__,
                ) from None
            context.check_cancelled()
            try:
                receipts.append(_record(snapshot, context))
            except StoreError:
                raise
            except Exception as exc:
                raise ObservationError(
                    "source_observation_evidence_failed",
                    "La nouvelle observation ne peut pas être conservée comme preuve.",
                    connector=connector.name,
                    stage="evidence",
                    error_type=type(exc).__name__,
                ) from None
            snapshots.append(snapshot)
        if is_postgres(service.path):
            from harness.persistence.connection import borrowed_connection

            with closing(connect(service.path)) as db:
                db.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
                try:
                    tables = (
                        "graph_snapshots",
                        "graph_snapshot_pages",
                        "graph_nodes",
                        "graph_edges",
                        "resources",
                        "annotations",
                        "relations",
                    )
                    for table in tables:
                        db.execute(
                            f'CREATE TEMP TABLE {table} (LIKE "{db._schema}".{table} INCLUDING DEFAULTS INCLUDING GENERATED INCLUDING IDENTITY INCLUDING INDEXES) ON COMMIT DROP'
                        )
                        columns = ",".join(
                            '"' + column[0] + '"' for column in db._columns(table) if not column[4]
                        )
                        db.execute(
                            f'INSERT INTO {table}({columns}) SELECT {columns} FROM "{db._schema}".{table}'
                        )
                        for name, _type, _null, _default, _generated, identity, _primary in db._columns(
                            table
                        ):
                            if identity:
                                with db._raw.cursor() as cursor:
                                    cursor.execute("SELECT pg_get_serial_sequence(%s,%s)", (table, name))
                                    sequence = cursor.fetchone()[0]
                                    cursor.execute(f'SELECT coalesce(max("{name}"),0) FROM {table}')
                                    highest = cursor.fetchone()[0]
                                    cursor.execute(
                                        "SELECT setval(%s,%s,%s)", (sequence, max(highest, 1), highest > 0)
                                    )
                    view = copy(service)
                    with borrowed_connection(service.path, db):
                        for snapshot in snapshots:
                            view.graph_store.ingest(
                                snapshot,
                                connection=db,
                                project=lambda connection, observed, _receipt: view._project_resources(
                                    connection, observed
                                ),
                            )
                        yield (
                            view,
                            tuple((s.connector, s.snapshot_id) for s in snapshots),
                            {
                                "mode": "fresh",
                                "collections": receipts,
                                "not_refreshed": skipped,
                                "catalog_published": False,
                                "consistency": "Each connector observation is scoped separately; no cross-source transaction is claimed.",
                            },
                        )
                finally:
                    db.rollback()
            return
        with TemporaryDirectory(prefix="harness-observation-") as directory:
            path = Path(directory) / "catalog.sqlite3"
            try:
                with closing(sqlite3.connect(service.path.as_uri() + "?mode=ro", uri=True)) as source, source:
                    with closing(sqlite3.connect(path)) as target, target:
                        source.backup(target, pages=128, progress=lambda *_: context.check_cancelled())
                path.chmod(0o600)
                view = copy(service)
                view.path = path
                view.graph_store = copy(service.graph_store)
                view.graph_store.path = path
                with view._connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    for snapshot in snapshots:
                        context.check_cancelled()
                        view.graph_store.ingest(
                            snapshot,
                            connection=db,
                            project=lambda connection, observed, _receipt: view._project_resources(
                                connection, observed
                            ),
                        )
            except StoreError:
                raise
            except Exception as exc:
                raise ObservationError(
                    "source_observation_overlay_failed",
                    "Les observations courantes ne peuvent pas être rapprochées du catalogue.",
                    stage="projection",
                    error_type=type(exc).__name__,
                ) from None
            yield (
                view,
                tuple((s.connector, s.snapshot_id) for s in snapshots),
                {
                    "mode": "fresh",
                    "collections": receipts,
                    "not_refreshed": skipped,
                    "catalog_published": False,
                    "consistency": "Each connector observation is scoped separately; no cross-source transaction is claimed.",
                },
            )


class ObservedCanonicalAdapter:
    """Wrap a read within the existing runtime/tracing path and named MCP tools."""

    def __init__(self, adapter, context):
        self.adapter, self.context, self.service = adapter, context, adapter.service

    def call(self, name, arguments):
        from harness.core.registry import ValidationError

        try:
            self.adapter.validate_request(name, arguments)
        except (ValueError, TypeError, ValidationError) as exc:
            return Result(ok=False, error=Failure("invalid_arguments", str(exc)))
        name = name.removeprefix("legacy.")

        def admitted(view=None, fresh=()):
            adapter = copy(self.adapter)
            adapter.service = view or self.service
            adapter.fresh_snapshots = frozenset(fresh)
            adapter.result_budget_bytes = self.context.runtime.max_result_bytes
            return adapter

        if (
            name == "etl_snapshot_info"
            or name == "etl_inspect_processor"
            and arguments.get("sql_selection") is not None
        ):
            return admitted().call(name, arguments)
        try:
            observers = _observer_scope(self.service, name, arguments)
            with observed_catalog(self.service, self.context, observer_names=observers) as (
                view,
                fresh,
                scope,
            ):
                adapter = admitted(view, fresh)
                result = adapter.call(name, arguments)
                if result.ok and isinstance(result.data, dict) and (fresh or scope["not_refreshed"]):
                    result.data["observation_scope"] = _sql_evidence_access(result.data, scope, self.context)
                return result
        except ObservationError as exc:
            return Result(ok=False, error=Failure(exc.code, str(exc), details=exc.details))
