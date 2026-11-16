"""Server-side catalog lifecycle; connector dispatch never belongs to a model."""

from __future__ import annotations

import hashlib
import json
from contextlib import nullcontext
from datetime import datetime, timezone
import time
from uuid import uuid4

from harness.core import Capability, Failure, Result
from .catalog_freshness import clock_freshness


def _ready(status):
    return isinstance(status, dict) and (
        status.get("status") == "unconfigured"
        or (status.get("status") == "ready" and status.get("initialized") is True)
        or (status.get("status") == "restricted" and status.get("accessible_initialized") is True)
    )


def _content_version(payload):
    payload = dict(payload)
    if "format" in payload:
        from harness.graph import observation_from_dict

        observation = observation_from_dict(payload)
        payload = {
            "schema_version": observation.schema_version,
            "connector": observation.connector,
            "complete": observation.complete,
            "nodes": [node.to_dict() for node in observation.nodes],
            "edges": [edge.to_dict() for edge in observation.edges],
        }
    payload.pop("snapshot_id", None)
    payload.pop("observed_at", None)
    for name in ("nodes", "edges"):
        payload[name] = sorted(payload[name], key=lambda item: item["id"])
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class CatalogOrchestrator:
    def __init__(self, service, settings, *, clock=time.time):
        self.service = service
        self.clock = clock
        self.signature = hashlib.sha256(
            json.dumps(
                {"sources": settings, "protected_sources": service.access_policy.protected_sources},
                sort_keys=True,
            ).encode()
        ).hexdigest()
        service._catalog_configuration_version = self.signature
        with service._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS catalog_runtime_state(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )

    def status(self, connection=None):
        if connection is None:
            with self.service._connect() as db:
                return self.status(db)
        required = {c.name for c in self.service.connector_registry if "discover" in c.capabilities}
        blocked = {name for name in required if not self.service.access_policy.allowed(name)}
        observed = {
            r[0]
            for r in connection.execute("""SELECT s.connector FROM graph_snapshots s
            WHERE s.complete=1 AND s.observed_at=(SELECT max(latest.observed_at)
            FROM graph_snapshots latest WHERE latest.connector=s.connector)""")
        }
        signature = connection.execute(
            "SELECT value FROM catalog_runtime_state WHERE key='configuration'"
        ).fetchone()
        counts = dict(
            connection.execute("SELECT kind,count(*) FROM resources WHERE status='active' GROUP BY kind")
        )
        clocks = connection.execute("""SELECT min(observed_at),max(observed_at) FROM
            (SELECT max(observed_at) AS observed_at FROM graph_snapshots GROUP BY connector)""").fetchone()
        source_clocks = []
        current_sources = set()
        for source in sorted(required - blocked):
            row = connection.execute(
                "SELECT value FROM catalog_runtime_state WHERE key=?", ("source-clock:" + source,)
            ).fetchone()
            value = json.loads(row[0]) if row else {}
            if (
                value.get("configuration_version") == self.signature
                or not value.get("configuration_version")
                and signature is not None
                and signature[0] == self.signature
            ):
                current_sources.add(source)
            observation_at = value.get("source_observed_at")
            if observation_at is None:
                latest = connection.execute(
                    "SELECT max(observed_at) FROM graph_snapshots WHERE connector=?", (source,)
                ).fetchone()
                observation_at = latest[0] if latest else None
            value = dict(value, source_observed_at=observation_at)
            freshness, _ = clock_freshness(value, self.clock())
            source_clocks.append(dict(value, source=source, freshness=freshness))
        complete = required <= observed and required <= current_sources
        accessible_complete = required - blocked <= observed and required - blocked <= current_sources
        return {
            "status": "unconfigured"
            if not required
            else "restricted"
            if blocked and accessible_complete
            else "ready"
            if complete
            else "partial"
            if observed
            else "uninitialized",
            "initialized": bool(required) and complete and not blocked,
            "resources_by_kind": counts,
            "accessible_initialized": accessible_complete,
            "locked_sources": sorted(blocked),
            "oldest_observation": clocks[0],
            "newest_observation": clocks[1],
            "source_clocks": source_clocks,
            "knowledge": {
                "annotations": connection.execute("SELECT count(*) FROM annotations").fetchone()[0],
                "relations": connection.execute("SELECT count(*) FROM relations").fetchone()[0],
            },
            "limits": ["Catalog observations are not live source availability or data-quality checks."],
        }

    def refresh(
        self,
        context,
        *,
        sources=None,
        publication_guard=None,
        policy=None,
        maintenance_receipt=None,
        delivery_directory=None,
    ):
        """Discover first, then publish all validated observations in one transaction."""
        eligible = frozenset(
            connector.name
            for connector in self.service.connector_registry
            if "discover" in connector.capabilities and self.service.access_policy.allowed(connector.name)
        )
        if sources is not None:
            requested = frozenset(sources)
            if not requested or not requested <= eligible:
                raise ValueError("Maintenance source must be configured, discoverable and authorized")
            eligible = requested
        # Freeze admission before discovery: an activation halfway through a
        # public refresh must not add an unleased protected backend to the job.
        with self.service.access_policy.operation(tuple(eligible)):
            if maintenance_receipt and maintenance_receipt.get("reconcile_required"):
                reconciled = self._reconcile(context, eligible, maintenance_receipt, publication_guard)
                if reconciled is not None:
                    return reconciled
            return self._refresh(
                context,
                eligible,
                publication_guard=publication_guard,
                policy=policy,
                maintenance_receipt=maintenance_receipt,
                global_refresh=sources is None,
                delivery_directory=delivery_directory,
            )

    def invalidate(self, source):
        """Operator-only invalidation of one freshness assurance, never its data."""
        connector = self.service.connector_registry.get(source)
        if "discover" not in connector.capabilities:
            raise ValueError("The source does not provide a catalog observation")
        self.service.access_policy.require(source)
        with self.service.access_policy.operation((source,)), self.service._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            key = "source-clock:" + source
            row = db.execute("SELECT value FROM catalog_runtime_state WHERE key=?", (key,)).fetchone()
            value = json.loads(row[0]) if row else {}
            if not isinstance(value, dict):
                raise ValueError("The persisted catalog clock is invalid")
            # Repeated operator commands have no additional state effect.
            value.setdefault("invalidated_at", datetime.fromtimestamp(self.clock(), timezone.utc).isoformat())
            value["invalidation_reason"] = "operator_invalidated"
            db.execute("INSERT INTO catalog_runtime_state(key,value) VALUES(?,?) "
                       "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (key, json.dumps(value, sort_keys=True)))
            return {"source": source, "freshness": "stale", "invalidated_at": value["invalidated_at"],
                    "catalog": self.status(db), "observations_preserved": True}

    @staticmethod
    def _maintenance_receipt(job, version):
        return {key: job[key] for key in ("workspace_id", "connector", "generation", "policy_hash")} | {
            "content_version": version
        }

    def _reconcile(self, context, eligible, job, publication_guard):
        if eligible != frozenset((job["connector"],)):
            raise ValueError("Reconciliation requires one exact source scope")
        attempted = False
        try:
            with (
                publication_guard() if publication_guard else nullcontext() as check,
                self.service._connect() as db,
            ):
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT value FROM catalog_runtime_state WHERE key=?",
                    ("source-clock:" + job["connector"],),
                ).fetchone()
                if row is None:
                    return None
                value = json.loads(row[0])
                receipt = value.get("maintenance_receipt", {})
                if (
                    receipt.get("generation") != job.get("previous_generation")
                    or value.get("configuration_version") != self.signature
                    or receipt.get("workspace_id") != job["workspace_id"]
                    or receipt.get("connector") != job["connector"]
                    or receipt.get("policy_hash") != job["policy_hash"]
                    or receipt.get("content_version") != value.get("content_version")
                ):
                    return None
                latest = db.execute(
                    "SELECT payload_json FROM graph_snapshots WHERE connector=? ORDER BY observed_at DESC,applied_at DESC,snapshot_id DESC LIMIT 1",
                    (job["connector"],),
                ).fetchone()
                if (
                    latest is None
                    or _content_version(
                        self.service.graph_store.read_payload(json.loads(latest[0]), connection=db).to_dict()
                    )
                    != value["content_version"]
                ):
                    return None
                value["maintenance_receipt"] = self._maintenance_receipt(job, value["content_version"])
                value["last_reconciled_at"] = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat()
                db.execute(
                    "INSERT OR REPLACE INTO catalog_runtime_state VALUES(?,?)",
                    ("source-clock:" + job["connector"], json.dumps(value, sort_keys=True)),
                )
                if check:
                    check()
                context.check_cancelled()
                attempted = True
                status = self.status(db)
        except Exception as exc:
            return self._publication_failure(context, exc, attempted)
        result = {
            "catalog": status,
            "published": False,
            "reconciliation_only": True,
            "reconciled_generation": job["previous_generation"],
            "changed_sources": [],
            "revalidated_sources": [],
        }
        context.invalidate(
            "catalog",
            "legacy",
            *(
                f"catalog:source:{source}"
                for source in sorted(set(value.get("scope_sources", ())) | {job["connector"]})
            ),
        )
        context.record_evidence(result, source="catalog.refresh.reconciled")
        return result

    def _publication_failure(self, context, error, commit_attempted):
        uncertain = bool(commit_attempted)
        context.emit(
            "catalog.refresh_failed",
            {"stage": "reconciliation" if uncertain else "publication", "error_type": type(error).__name__},
        )
        return Result(
            ok=False,
            data={
                "catalog": self.status(),
                "published": None if uncertain else False,
                "reconciliation_required": uncertain,
            },
            error=Failure(
                "catalog_publication_outcome_uncertain" if uncertain else "catalog_publication_failed",
                "Catalog publication outcome requires reconciliation; its transaction result is not confirmed."
                if uncertain
                else "Catalog publication failed and was rolled back.",
                details={"error_type": type(error).__name__},
            ),
        )

    def _assert_admission(self, eligible, global_refresh):
        if global_refresh and eligible != frozenset(
            c.name
            for c in self.service.connector_registry
            if "discover" in c.capabilities and self.service.access_policy.allowed(c.name)
        ):
            raise ValueError("The global catalog admission scope changed during refresh")

    def _refresh(
        self,
        context,
        eligible,
        *,
        publication_guard=None,
        policy=None,
        maintenance_receipt=None,
        global_refresh=True,
        delivery_directory=None,
    ):
        snapshots = []
        materializations = {}
        changed_sources = []
        affected_sources = set(eligible)
        commit_attempted = False
        attempted = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat()
        try:
            for connector in self.service.connector_registry:
                context.check_cancelled()
                if "discover" not in connector.capabilities:
                    continue
                if connector.name not in eligible:
                    continue
                from .file_delivery import frozen_delivery, validate_delivery

                with frozen_delivery(connector, policy, now=self.clock(), directory=delivery_directory) as (
                    collector,
                    delivery,
                ):
                    collection_started = datetime.now(timezone.utc)
                    snapshot = collector.discover()
                    snapshot.validate()
                    collection_finished = datetime.now(timezone.utc)
                    from harness.connectors.contracts import metadata_contract

                    if metadata_contract(collector).origin == "live":
                        observed = datetime.fromisoformat(snapshot.observed_at)
                        from datetime import timedelta

                        if not (
                            collection_started - timedelta(seconds=1)
                            <= observed
                            <= collection_finished + timedelta(seconds=1)
                        ):
                            raise ValueError(
                                "A live metadata clock must describe this actual source collection"
                            )
                if validate_delivery(connector, policy, now=self.clock()) != delivery:
                    raise ValueError("The delivery head changed during collection")
                if snapshot.connector != connector.name:
                    raise ValueError("Snapshot producer differs from configured producer")
                if not snapshot.complete:
                    context.emit(
                        "catalog.refresh_failed", {"stage": "discovery", "reason": "incomplete_observation"}
                    )
                    return Result(
                        ok=False,
                        data={"catalog": self.status(), "published": False},
                        error=Failure(
                            "catalog_discovery_incomplete",
                            "Catalog discovery was incomplete; previous observations were preserved.",
                        ),
                    )
                snapshots.append((connector, snapshot, delivery))
                materializations[connector.name] = getattr(collector, "materialization_contract", None)
        except Exception as exc:
            context.emit("catalog.refresh_failed", {"stage": "discovery", "error_type": type(exc).__name__})
            return Result(
                ok=False,
                data={"catalog": self.status(), "published": False},
                error=Failure(
                    "catalog_discovery_failed",
                    "Catalog discovery failed; previous observations were preserved.",
                    details={"error_type": type(exc).__name__},
                ),
            )
        try:
            self._assert_admission(eligible, global_refresh)
            with (
                publication_guard() if publication_guard else nullcontext() as check_publication,
                self.service._connect() as db,
            ):
                db.execute("BEGIN IMMEDIATE")
                for connector, snapshot, delivery in snapshots:
                    context.check_cancelled()
                    row = db.execute(
                        "SELECT value FROM catalog_runtime_state WHERE key=?",
                        ("source-clock:" + snapshot.connector,),
                    ).fetchone()
                    previous = json.loads(row[0]) if row else {}
                    version = _content_version(snapshot.to_dict())
                    latest = db.execute(
                        """SELECT payload_json,observed_at,applied_at FROM graph_snapshots
                        WHERE connector=? ORDER BY observed_at DESC,applied_at DESC,snapshot_id DESC LIMIT 1""",
                        (snapshot.connector,),
                    ).fetchone()
                    unchanged = (
                        latest is not None
                        and _content_version(
                            self.service.graph_store.read_payload(
                                json.loads(latest[0]), connection=db
                            ).to_dict()
                        )
                        == version
                    )
                    if not unchanged:
                        self.service.graph_store.ingest(
                            snapshot,
                            project=self.service._project_graph,
                            connection=db,
                            materialization=materializations.get(connector.name),
                        )
                        changed_sources.append(snapshot.connector)
                    from harness.connectors.contracts import metadata_contract

                    metadata = metadata_contract(connector)
                    live = metadata.origin == "live"
                    contract = getattr(policy, "delivery_contract", "auto")
                    if contract == "auto":
                        contract = "live_observation" if live else "snapshot_only"
                    if contract == "live_observation" and not live:
                        raise ValueError("Artifact rereading is not a live authoritative observation")
                    published_at = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat()
                    checked = (
                        (delivery["head_checked_at"] if delivery else published_at)
                        if contract in ("live_observation", "current_delivery")
                        else None
                    )
                    retained = (
                        previous
                        if previous.get("content_version") == version
                        else {
                            "source_observed_at": latest[1] if latest else None,
                            "published_at": latest[2] if latest else None,
                        }
                    )
                    from .sources import parse_resource

                    scope_sources = sorted(
                        {parse_resource(node.id)[0] for node in snapshot.nodes if node.kind == "dataset"}
                    )
                    affected_sources.update(scope_sources)
                    value = {
                        "content_version": version,
                        "configuration_version": self.signature,
                        "scope_sources": scope_sources,
                        "published_snapshot_id": json.loads(latest[0])["snapshot_id"]
                        if unchanged
                        else snapshot.snapshot_id,
                        "source_observed_at": retained.get("source_observed_at")
                        if unchanged
                        else snapshot.observed_at,
                        "published_at": retained.get("published_at") if unchanged else published_at,
                        "authoritative_checked_at": checked,
                        "last_attempt_at": attempted,
                        "delivery_read_at": published_at if contract == "current_delivery" else None,
                        "delivery_expires_at": delivery["expires_at"] if delivery else None,
                        "last_attempt_status": "revalidated" if unchanged else "published",
                        "delivery_contract": contract,
                        "max_age_seconds": getattr(policy, "max_age_seconds", 900),
                        "delivery_origin_verified": contract == "current_delivery",
                        "limits": (
                            [
                                "Only the configured authoritative metadata delivery head was checked; source data freshness was not measured."
                            ]
                            if contract == "current_delivery"
                            else ["Artifact observation age is unchanged by rereading."]
                            if contract == "snapshot_only"
                            else []
                        ),
                    }
                    if maintenance_receipt:
                        value["maintenance_receipt"] = self._maintenance_receipt(maintenance_receipt, version)
                    db.execute(
                        "INSERT OR REPLACE INTO catalog_runtime_state VALUES(?,?)",
                        ("source-clock:" + snapshot.connector, json.dumps(value, sort_keys=True)),
                    )
                previous_configuration = db.execute(
                    "SELECT value FROM catalog_runtime_state WHERE key='configuration'"
                ).fetchone()
                current_clock_count = 0
                for producer in self.service.connector_registry:
                    if "discover" not in producer.capabilities:
                        continue
                    row = db.execute(
                        "SELECT value FROM catalog_runtime_state WHERE key=?",
                        ("source-clock:" + producer.name,),
                    ).fetchone()
                    if row is not None and json.loads(row[0]).get("configuration_version") == self.signature:
                        current_clock_count += 1
                if (
                    previous_configuration is not None
                    and previous_configuration[0] == self.signature
                    or current_clock_count
                    == sum("discover" in c.capabilities for c in self.service.connector_registry)
                ):
                    db.execute(
                        "INSERT OR REPLACE INTO catalog_runtime_state VALUES('configuration',?)",
                        (self.signature,),
                    )
                status = self.status(db)
                if not _ready(status) and (
                    global_refresh
                    or eligible
                    == frozenset(
                        c.name
                        for c in self.service.connector_registry
                        if "discover" in c.capabilities and self.service.access_policy.allowed(c.name)
                    )
                ):
                    raise ValueError("Published observations do not cover the configured catalog")
                if check_publication:
                    check_publication()
                for connector, _snapshot, delivery in snapshots:
                    if validate_delivery(connector, policy, now=self.clock()) != delivery:
                        raise ValueError("The delivery head changed before publication")
                self._assert_admission(eligible, global_refresh)
                context.check_cancelled()
                commit_attempted = True
        except Exception as exc:
            return self._publication_failure(context, exc, commit_attempted)
        result = {
            "catalog": status,
            "published": bool(changed_sources),
            "changed_sources": changed_sources,
            "revalidated_sources": sorted(eligible - set(changed_sources)),
            "scope": "Observed schemas, documentation and lineage; learned knowledge was preserved.",
        }
        context.record_evidence(result, source="catalog.refresh")
        context.invalidate(*(f"catalog:source:{source}" for source in sorted(affected_sources)))
        context.emit("catalog.changed", {"operation": "refresh_catalog", "sources": sorted(affected_sources)})
        return result

    def register(self, registry):
        from harness.core.semantics import standard_semantics

        schema = {"type": "object", "properties": {}, "additionalProperties": False}
        registry.register(
            Capability(
                "catalog.status",
                "Catalog readiness, observation dates and coverage",
                lambda arguments, context: self.status(),
                input_schema=schema,
                semantics=standard_semantics("catalog.status"),
            )
        )
        registry.register(
            Capability(
                "catalog.refresh",
                "Refresh the shared schema and lineage catalog",
                lambda arguments, context: self.refresh(context),
                input_schema=schema,
                permission="data.write",
                read_only=False,
                invalidates=("catalog", "legacy"),
                semantics=standard_semantics("catalog.refresh"),
                mutation_class="technical",
            )
        )


def initialize_catalog(runtime):
    """Explicit service startup preflight. No calls occur merely by importing code."""
    run = runtime.create_run("Initialize the shared catalog before serving model requests")
    try:
        status = runtime.call("catalog.status", {}, run_id=run)
        result = status
        if status.ok and not _ready(status.data):
            result = runtime.call(
                "catalog.refresh", {}, run_id=run, idempotency_key="catalog-startup-" + uuid4().hex
            )
            if result.ok:
                # Validate the published state, not merely the refresh receipt.
                # An apparently successful refresh can still leave partial data.
                status = runtime.call("catalog.status", {}, run_id=run)
                if not status.ok:
                    result = status
        if not result.ok:
            raise RuntimeError("Catalog initialization failed: " + result.error.code)
        if not _ready(status.data):
            raise RuntimeError("Catalog initialization failed: catalog_not_ready")
        return result
    finally:
        runtime.complete(run)
