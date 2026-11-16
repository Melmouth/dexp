"""Named analytical capabilities resolved through their declared connector.

SQL adapters share the analytical read-plan executor. Profile-only connectors
provide their own observations without acquiring an implicit SQL dependency.
"""

from __future__ import annotations

from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import sqlite3
from harness.persistence import connect

from harness.core import Failure, Result, StoreError
from harness.analysis.errors import AnalysisError
from harness.core.registry import ValidationError, validate
from .contracts import input_schema
from .metadata import _Unavailable, _View


@lru_cache(maxsize=None)
def _contract(name="profile_table"):
    return input_schema(
        next(
            tool
            for tool in json.loads(Path(__file__).with_name("tool-manifest.json").read_text())
            if tool["name"] == name
        )
    )


class CanonicalMeasurements:
    def __init__(self, service, *, quality_monitoring=None):
        self.service = service
        self.quality_monitoring = dict(quality_monitoring or {})

    @staticmethod
    def _native(connector):
        return "profile" in connector.capabilities

    def handles(self, name, arguments):
        from .sqlite_measurements import TOOLS

        if name != "profile_table" and name not in TOOLS and name != "quality_overview":
            return False
        requested = arguments.get("db", "dwh")
        try:
            connector = self.service.connector_registry.get(requested)
        except ValueError:
            return any(
                self._native(item) if name == "profile_table" else self._portable(item)
                for item in self.service.connector_registry
            )
        return self._native(connector) if name == "profile_table" else self._portable(connector)

    @staticmethod
    def _portable(connector):
        # Unsupported declared dialects fail in this adapter before source I/O;
        # a source never falls through into a different implementation.
        return "query" in connector.capabilities

    def _portable_call(self, name, arguments):
        from .sqlite_measurements import QualitySettings, execute
        from harness.knowledge import peek_context

        requested = arguments.get("db", "dwh")
        if name == "quality_overview":
            from .quality_observations import overview

            self.service.access_policy.require(requested)
            with self.service._connect() as db:
                return overview(
                    self.service, requested, self.quality_monitoring.get(requested), QualitySettings(db)
                )
        if name == "infra_check":
            try:
                connector = self.service.connector_registry.get(requested)
            except ValueError:
                raise _Unavailable("database_not_found", "Select an exact configured source alias.") from None
            actor = peek_context()
            if actor is not None and connector.name not in actor.sources:
                raise _Unavailable("source_access_denied", "The source is outside the authorized scope.")
            self.service.access_policy.require(connector.name)
            if (
                getattr(connector, "query_dialect", None) == "postgres"
                and "relation_session" in connector.capabilities
            ):
                from harness.connectors.postgres_diagnostics import diagnose

                with (
                    self.service.access_policy.operation((connector.name,)),
                    connector.relation_session() as session,
                ):
                    return diagnose(session, connector.name)
            return Result(
                ok=False,
                error=Failure(
                    "unsupported_connector_capability",
                    "PostgreSQL infrastructure diagnostics are unavailable for this connector.",
                    details={
                        "tool": name,
                        "query_dialect": getattr(connector, "query_dialect", None),
                        "supported_dialects": ["postgres"],
                        "source_queries_executed": 0,
                    },
                ),
            )
        schema = arguments.get(
            "schema", arguments.get("schema1", arguments.get("source_schema", arguments.get("child_schema")))
        )
        table = arguments.get(
            "table", arguments.get("table1", arguments.get("source_table", arguments.get("child_table")))
        )
        with closing(connect(self.service.path.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            from harness.knowledge.context import apply_context

            apply_context(db)
            view = _View(self.service, db)

            def resolve(namespace, dataset):
                aliases = view.scope(requested, namespace)
                clause, parameters = view.predicates(aliases, namespace)
                rows = db.execute(
                    f"SELECT id,source FROM resources WHERE {clause} AND name=? ORDER BY source,id",
                    [*parameters, dataset],
                ).fetchall()
                exact = [row for row in rows if row["source"] == requested]
                rows = exact or rows
                if not rows:
                    raise _Unavailable(
                        "table_not_found", "The requested table is not an active authorized catalog object."
                    )
                if len(rows) != 1:
                    raise _Unavailable("ambiguous_table", "Select the exact source alias for this table.")
                self.service._resource(rows[0]["id"], connection=db)
                return rows[0]["id"], rows[0]["source"]

            resource, alias = resolve(schema, table)
            connector = self.service.connector_registry.get(alias)
            dialect = getattr(connector, "query_dialect", None)
            if dialect not in {"sqlite", "postgres"} or "relation_session" not in connector.capabilities:
                raise _Unavailable(
                    "unsupported_connector_capability",
                    "This analytical operation requires a declared supported read-snapshot connector.",
                    tool=name,
                    supported_dialects=["sqlite", "postgres"],
                )
            second = None
            if name in {"find_join_columns", "check_cardinality", "check_orphans"}:
                namespace, dataset = (
                    ("schema2", "table2")
                    if name == "find_join_columns"
                    else (
                        ("target_schema", "target_table")
                        if name == "check_cardinality"
                        else ("parent_schema", "parent_table")
                    )
                )
                second, second_alias = resolve(arguments[namespace], arguments[dataset])
                if second_alias != alias:
                    raise _Unavailable(
                        "unsupported_connector_capability",
                        "The metadata comparison requires the same declared source.",
                    )
            with self.service.access_policy.operation((alias,)), connector.relation_session() as session:
                if name == "find_join_columns":
                    # Column data come from the physical read snapshot, not a
                    # PostgreSQL information_schema or a stale graph estimate.
                    left = session.columns(schema, table)
                    right = session.columns(arguments["schema2"], arguments["table2"])
                    if not left or not right:
                        raise _Unavailable("table_not_found", "A compared physical table no longer exists.")
                    types = {column["name"]: column["type"] for column in right}
                    matches = [
                        [column["name"], column["type"], types[column["name"]]]
                        for column in left
                        if column["name"] in types
                    ]
                    result = {
                        "columns": ["column_name", "type_table1", "type_table2"],
                        "rows": matches[:1000],
                        "truncated": len(matches) > 1000,
                        "total": len(matches),
                    }
                    return Result(
                        data={
                            "format": "connector_measurement",
                            "schema_version": 1,
                            "tool": name,
                            "db": alias,
                            "resources": [resource, second],
                            "dialect": dialect,
                            "blocks": [{"label": "Colonnes communes", **result}],
                            "claim_availability": {
                                "schema_version": 1,
                                "claims": {"observation": False, "freshness": False, "quality": False},
                            },
                            "measurements": {"matching_columns": result["rows"]},
                            "source_state": {"read_snapshot": session.snapshot_id},
                            "metadata_source": "physical_columns_in_connector_read_snapshot",
                            "limitations": [
                                "Same-name physical columns are candidates, not validated relationships.",
                                "This metadata comparison does not execute a business-data query.",
                            ],
                            "_execution_receipts": list(session.receipts),
                        }
                    )
                if dialect == "postgres":
                    from harness.connectors.postgres_analysis import PostgresAnalysis
                    from .sqlite_measurements import execute_analysis

                    analysis = PostgresAnalysis(
                        session,
                        alias,
                        schema,
                        table,
                        resource,
                        QualitySettings(db),
                        temporal_timezone=getattr(connector, "temporal_timezone", None),
                    )
                    if name == "quality_score":
                        supplied, extra_receipts, observed = {}, [], None
                        if alias in self.quality_monitoring:
                            from .quality_observations import read_monitoring, score_inputs

                            rows, extra_receipts, observed = read_monitoring(
                                self.service, self.quality_monitoring[alias], target=(schema, table)
                            )
                            supplied["freshness"], supplied["volume"] = score_inputs(
                                rows[0] if rows else None
                            )
                        data = execute_analysis(analysis, name, arguments, supplied=supplied)
                        data["_execution_receipts"].extend(extra_receipts)
                        if observed is not None:
                            data["monitoring_observation"] = observed
                            data["limitations"].append(
                                "Monitoring and business-table observations have separate read snapshots; no cross-source transaction is implied."
                            )
                        self._quality_history(data, resource, QualitySettings(db))
                        return Result(data=data)
                    data = execute_analysis(analysis, name, arguments)
                    if second is not None:
                        data["resources"].append(second)
                    result = Result(data=data)
                    return self._enrich_profile(result, resource) if name == "profile_table" else result
                data = execute(session, name, arguments, alias, schema, table, resource, QualitySettings(db))
                if name == "quality_score":
                    self._quality_history(data, resource, QualitySettings(db))
                if second is not None:
                    data["resources"].append(second)
                return Result(data=data)

    def _quality_history(self, data, resource, settings):
        from harness.analysis.quality import QualityEngine
        from harness.analysis.quality_history import relationship_history

        history, dependencies = relationship_history(self.service, resource, QualityEngine(settings))
        data["historical_referential"] = history
        data["knowledge_dependencies"] = dependencies
        if history["observations"]:
            data["limitations"].append(
                "Recorded relationship checks retain their original scope and date; their historical score is not credited as a current source measurement."
            )

    def _enrich_profile(self, result, resource):
        """Bounded authorized knowledge and catalog documentation, never inferred."""
        if not result.ok or not isinstance(result.data, dict):
            return result
        from harness.data.knowledge_read_model import annotations_for_resources

        metadata = self.service.describe(resource)["metadata"]
        with self.service._connect() as connection:
            connection.execute("BEGIN")
            annotations = annotations_for_resources(connection, [resource])
            relations = self.service._edges_for(resource, "both", ("join",), connection, limit=101)
        result.data["documentation"] = {
            key: metadata.get(key) for key in ("description", "columns", "observed_at", "schema_status")
        }
        result.data["annotations"] = annotations[:100]
        result.data["known_relations"] = relations[:100]
        result.data["knowledge_coverage"] = {
            "annotations_truncated": len(annotations) > 100,
            "relations_truncated": len(relations) > 100,
            "scope": "authorized_exploitable_knowledge",
            "relationship_checks_executed": False,
        }
        result.data["knowledge_dependencies"] = [
            item["dependency"]
            for item in [*annotations[:100], *relations[:100]]
            if isinstance(item.get("dependency"), dict)
        ]
        return result

    def call(self, name, arguments):
        try:
            from .sqlite_measurements import TOOLS

            if name != "profile_table" and name not in TOOLS and name != "quality_overview":
                raise _Unavailable("unknown_tool", "Unknown connector measurement tool")
            validate(arguments, _contract(name))
            requested = arguments.get("db", "dwh")
            try:
                connector = self.service.connector_registry.get(requested)
            except ValueError:
                connector = None
            if (
                name != "profile_table"
                or connector is not None
                and getattr(connector, "query_dialect", None) == "postgres"
            ):
                return self._portable_call(name, arguments)
            schema, table = arguments["schema"], arguments["table"]
            requested = arguments.get("db", "dwh")
            with closing(connect(self.service.path.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                from harness.knowledge.context import apply_context

                apply_context(db)
                view = _View(self.service, db)
                aliases = view.scope(requested, schema)
                clause, parameters = view.predicates(aliases, schema)
                rows = db.execute(
                    f"SELECT id,source FROM resources WHERE {clause} AND name=? ORDER BY source,id",
                    [*parameters, table],
                ).fetchall()
                exact = [row for row in rows if row["source"] == requested]
                if exact:
                    rows = exact
                if not rows:
                    raise _Unavailable(
                        "table_not_found", "No active observed table matches the requested profile."
                    )
                if len(rows) != 1:
                    raise _Unavailable(
                        "ambiguous_table",
                        "Several observed tables match; specify an exact db alias.",
                        candidates=sorted({row["source"] for row in rows}),
                    )
                resource, alias = rows[0]["id"], rows[0]["source"]
            connector = self.service.connector_registry.get(alias)
            if not self._native(connector):
                raise _Unavailable(
                    "profile_unavailable", "This connector does not provide the selected native profile."
                )
            with self.service.access_policy.operation((alias,)):
                profile = self.service.profile(resource)
            profile.update(
                format="connector_profile",
                tool="profile_table",
                db=alias,
                schema=schema,
                table=table,
                limitations=[
                    "Only row count and completeness are measured by this connector profile.",
                    "Distinct counts, freshness, SCD2 and referential integrity are not assessed.",
                    "A successful profile is not a complete historical SQL audit.",
                ],
                knowledge_lookup={
                    "tool": "doc_lookup",
                    "db": alias,
                    "schema_name": schema,
                    "table_name": table,
                },
            )
            return self._enrich_profile(Result(data=profile), resource)
        except (_Unavailable, AnalysisError) as exc:
            return Result(
                ok=False,
                data=getattr(exc, "partial_result", None),
                error=Failure(exc.code, str(exc), details=exc.details),
            )
        except ValidationError as exc:
            return Result(ok=False, error=Failure("invalid_arguments", str(exc)))
        except (sqlite3.Error, PermissionError) as exc:
            from harness.results.query_errors import failure_code, MESSAGES

            code = failure_code(exc)
            return Result(ok=False, error=Failure(code, MESSAGES[code]))
        except (ValueError, KeyError, TypeError):
            return Result(
                ok=False,
                error=Failure(
                    "profile_failed", "The connector profile failed or returned invalid measurements."
                ),
            )
        except StoreError:
            raise
        except Exception as error:
            from harness.results.query_errors import failure_code, MESSAGES

            code = failure_code(error)
            return Result(ok=False, error=Failure(code, MESSAGES[code]))
