"""Named SQL tools over the guarded connector dispatcher, without a worker server."""

from __future__ import annotations

from harness.results.capture import ContextThreadPoolExecutor
from copy import deepcopy
from datetime import date
import hashlib

from harness.core import Failure, Result, StoreError
from harness.results.query_errors import QueryFailure, failure_code, MESSAGES
from harness.sql_policy import validate_readonly_sql
from harness.connectors.query_execution import QueryDispatcher
from harness.results.values import typed_rows


class CanonicalQueries:
    def __init__(self, service, *, timeout=180):
        self.service, self.timeout = service, timeout

    @staticmethod
    def handles(name):
        return name in {"execute_sql", "execute_sql_batch", "smart_sample"}

    def _statement(self, item, default, index):
        if not isinstance(item, dict) or set(item) - {"sql", "db", "label"}:
            raise ValueError("A query requires sql, with optional db and label")
        source = item.get("db", default)
        try:
            connector = self.service.connector_registry.get(source)
        except ValueError:
            raise QueryFailure("query_source_unknown") from None
        if "query" not in connector.capabilities:
            raise QueryFailure("query_unsupported")
        dialect = getattr(connector, "query_dialect", None)
        if dialect not in {"postgres", "sqlite"}:
            raise QueryFailure("query_operation_unsupported")
        label = item.get("label", f"Requête {index + 1}")
        if not isinstance(label, str) or not label or len(label) > 1024:
            raise ValueError("Invalid query label")
        sql = validate_readonly_sql(item.get("sql"), dialect=dialect, max_length=1_000_000)
        return {"source": source, "sql": sql, "label": label}

    def _sample(self, arguments):
        from harness.data.sources import resource_id

        alias, schema, table = arguments.get("db", "dwh"), arguments["schema"], arguments["table"]
        try:
            connector = self.service.connector_registry.get(alias)
        except ValueError:
            raise QueryFailure("query_source_unknown") from None
        if "relation_session" not in connector.capabilities:
            raise QueryFailure("query_operation_unsupported")
        limit = arguments.get("n", 10)
        if type(limit) is not int or limit < 1:
            raise ValueError("Sampling requires a positive integer")
        limit = min(limit, 100)
        seed = arguments.get("seed") or date.today().isoformat()
        if not isinstance(seed, str) or len(seed.encode()) > 4096:
            raise ValueError("Sampling seed exceeds its declared bound")
        with self.service.access_policy.operation((alias,)), connector.relation_session() as session:
            columns = session.columns(schema, table)
        if not columns:
            raise QueryFailure("query_relation_unknown")
        from harness.data.sampling import sample_statement

        current = any(item["name"] == "_record_end_date" for item in columns)
        sql = sample_statement(
            schema,
            table,
            [item["name"] for item in columns],
            dialect=connector.query_dialect,
            seed=seed,
            n=limit,
            where=arguments.get("where", ""),
            current=current,
        )
        return {"sql": sql, "db": alias, "label": "Échantillon"}, {
            "seed": seed,
            "sampling": "deterministic_typed_content",
            "limit": limit,
            "resource": resource_id(alias, schema, table),
            "metadata_snapshot_shared_with_rows": False,
            "population_scope": "sampled_rows",
            "current_filter_applied": current,
        }

    def call(self, name, arguments):
        args = deepcopy(arguments)
        observations = []
        try:
            scope = {"kind": "independent_read_queries", "cross_query_snapshot": False}
            if name == "smart_sample":
                item, scope = self._sample(args)
                items = [item]
            elif name == "execute_sql":
                items = [{"sql": args["sql"], "db": args.get("db", "dwh")}]
            else:
                items = args["queries"]
                if not isinstance(items, list) or not items:
                    raise ValueError("A batch requires a nonempty query list")
            statements = [
                self._statement(item, args.get("db", "dwh"), index) for index, item in enumerate(items)
            ]
            # Validate every input and lease before launching a single query.
            aliases = tuple(dict.fromkeys(item["source"] for item in statements))
            for alias in aliases:
                self.service.access_policy.require(alias)
            dispatcher = QueryDispatcher(
                self.service, args.get("db"), timeout=self.timeout, observation_recorder=observations.append
            )

            def run(index, statement):
                block = {
                    "index": index,
                    "label": statement["label"],
                    "source": statement["source"],
                    "sql": statement["sql"],
                    "statement_sha256": hashlib.sha256(statement["sql"].encode()).hexdigest(),
                }
                try:
                    result = dispatcher.execute(
                        {
                            "source": statement["source"],
                            "sql": statement["sql"],
                            "parameters": [],
                            "max_rows": 1000 if name == "smart_sample" else 500,
                            "include_total": True,
                        }
                    )
                    if result["total"] is None:
                        raise QueryFailure("query_total_unavailable")
                    return {
                        **block,
                        **result,
                        **typed_rows(result["columns"], result["rows"]),
                        "status": "completed",
                    }
                except StoreError:
                    raise
                except Exception as error:
                    code = failure_code(error)
                    return {
                        **block,
                        "status": "failed",
                        "columns": [],
                        "rows": [],
                        "total": None,
                        "truncated": False,
                        "error": {"code": code, "message": MESSAGES[code]},
                    }

            with ContextThreadPoolExecutor(max_workers=min(10, len(statements))) as executor:
                futures = [executor.submit(run, index, item) for index, item in enumerate(statements)]
                blocks = [future.result() for future in futures]
            errors = [block["error"] for block in blocks if block["status"] == "failed"]
            data = {
                "format": "tool_result",
                "schema_version": 1,
                "tool": name,
                "family": "query",
                "status": "partial"
                if errors and len(errors) < len(blocks)
                else "failed"
                if errors
                else "completed",
                "data": {},
                "blocks": blocks,
                "meta": {
                    "executed": True,
                    "coverage": {
                        "requested_queries": len(blocks),
                        "completed_queries": len(blocks) - len(errors),
                    },
                    "claim_availability": {"schema_version": 1, "claims": {"observation": not bool(errors)}},
                    "scope": scope,
                    "limitations": ["Independent batch statements do not share a cross-source transaction."]
                    if len(blocks) > 1
                    else [],
                    "errors": errors,
                },
                "_assessment_observations": observations,
                "_execution_receipts": [
                    {
                        "sql": block["sql"],
                        "returned_rows": len(block["rows"]),
                        "truncated": block["truncated"],
                    }
                    for block in blocks
                    if block["status"] == "completed"
                ],
            }
            return Result(
                ok=not errors,
                data=data,
                error=Failure(errors[0]["code"], errors[0]["message"]) if errors else None,
            )
        except QueryFailure as error:
            return Result(ok=False, error=Failure(error.code, str(error)))
        except (ValueError, KeyError, TypeError):
            return Result(
                ok=False,
                error=Failure(
                    "invalid_arguments",
                    "Select valid read-only SQL, an exact source and the published query contract.",
                ),
            )
