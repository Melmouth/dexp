"""Typed SQL dispatch over registered connectors and server-owned access leases."""

from __future__ import annotations

from contextvars import copy_context
import threading
import time

from harness.results.query_errors import QueryFailure, failure_code

MAX_ROWS = 5_000_000


def validate_result(result, limit):
    if not isinstance(result, dict):
        raise QueryFailure("query_result_invalid")
    columns, rows, truncated, total = (result.get(key) for key in ("columns", "rows", "truncated", "total"))
    if (
        not isinstance(columns, list)
        or not columns
        or not all(isinstance(c, str) for c in columns)
        or not isinstance(rows, list)
        or len(rows) > limit
        or type(truncated) is not bool
        or any(not isinstance(row, (list, tuple)) or len(row) != len(columns) for row in rows)
    ):
        raise QueryFailure("query_result_invalid")
    if total is not None and (
        type(total) is not int
        or total < len(rows)
        or (truncated and total <= len(rows))
        or (not truncated and total != len(rows))
    ):
        raise QueryFailure("query_result_invalid")
    if not truncated and total is None:
        total = len(rows)
    return {"columns": columns, "rows": rows, "truncated": truncated, "total": total}


class QueryDispatcher:
    def __init__(self, service, default=None, *, timeout=180, observation_recorder=None):
        self.service, self.default = service, default
        self.deadline = time.monotonic() + timeout
        self.closed = threading.Event()
        self.observation_recorder = observation_recorder
        self._sequence = 0
        self._sequence_lock = threading.Lock()
        self._context = copy_context()

    def execute(self, request):
        # socketserver serves on new threads. Only the trusted dispatcher’s
        # captured server context supplies actor permissions; worker payloads
        # cannot choose another actor or inherit a runtime-wide activation.
        return self._context.copy().run(self._execute, request)

    def _execute(self, request):
        if self.closed.is_set() or time.monotonic() >= self.deadline:
            raise QueryFailure("query_timeout")
        if (
            isinstance(request, dict)
            and set(request) == {"operation", "source", "schema", "table", "column"}
            and request["operation"] == "column_exists"
        ):
            return self._column_exists(request)
        if not isinstance(request, dict) or set(request) != {
            "source",
            "sql",
            "parameters",
            "max_rows",
            "include_total",
        }:
            raise QueryFailure("query_protocol")
        source = request["source"]
        if source == "dwh" and "dwh" not in {c.name for c in self.service.connector_registry}:
            source = self.default
        if not isinstance(source, str) or not source:
            raise QueryFailure("query_source_unknown")
        try:
            connector = self.service.connector_registry.get(source)
        except ValueError:
            raise QueryFailure("query_source_unknown") from None
        if "query" not in connector.capabilities:
            raise QueryFailure("query_unsupported")
        limit, include_total = request["max_rows"], request["include_total"]
        if type(limit) is not int or not 1 <= limit <= MAX_ROWS or type(include_total) is not bool:
            raise QueryFailure("query_protocol")
        from harness.sql_policy import validate_readonly_sql
        from harness.connectors.contracts import metadata_contract
        from harness.connectors.relation_observations import dialect_name

        metadata_dialect = dialect_name(metadata_contract(connector).dialect)
        query_dialect = dialect_name(getattr(connector, "query_dialect", None))
        if metadata_dialect is not None and query_dialect is not None and metadata_dialect != query_dialect:
            raise QueryFailure("query_operation_unsupported")
        dialect = metadata_dialect or query_dialect
        if dialect not in ("sqlite", "postgres"):
            raise QueryFailure("query_operation_unsupported")
        sql = validate_readonly_sql(request["sql"], dialect=dialect, max_length=1_000_000)
        # The parent owns the policy and retains this lease throughout source IO.
        # Child-provided preproduction state is not an authorization source.
        with self._sequence_lock:
            query_index = self._sequence
            self._sequence += 1
        try:
            with self.service.access_policy.operation((source,)):
                timeout = max(1, min(120, int(self.deadline - time.monotonic())))
                method = getattr(connector, "query_rows", None)
                if callable(method):
                    result = method(
                        sql,
                        parameters=request["parameters"],
                        max_rows=limit,
                        timeout_seconds=timeout,
                        include_total=include_total,
                    )
                else:
                    result = connector.query(sql, parameters=request["parameters"], limit=limit)
                result = validate_result(result, limit)
        except Exception as error:
            if self.observation_recorder is not None:
                from harness.assessment.collectors import sql_observation

                self.observation_recorder(
                    sql_observation(
                        source,
                        sql,
                        request["parameters"],
                        None,
                        query_index=query_index,
                        error_code=failure_code(error),
                    )
                )
            raise
        if self.observation_recorder is not None:
            from harness.assessment.collectors import sql_observation

            self.observation_recorder(
                sql_observation(source, sql, request["parameters"], result, query_index=query_index)
            )
        return result

    def _column_exists(self, request):
        """Closed trusted metadata port, never an escape for arbitrary SQL."""
        if any(
            not isinstance(request[key], str)
            or not request[key]
            or len(request[key]) > 4096
            or "\x00" in request[key]
            for key in ("source", "schema", "table", "column")
        ):
            raise QueryFailure("query_protocol")
        alias = request["source"]
        if alias == "dwh" and "dwh" not in {item.name for item in self.service.connector_registry}:
            alias = self.default
        try:
            connector = self.service.connector_registry.get(alias)
        except ValueError:
            raise QueryFailure("query_source_unknown") from None
        if "query" not in connector.capabilities:
            raise QueryFailure("query_unsupported")
        if getattr(connector, "query_dialect", None) == "postgres":
            from harness.connectors.metadata_queries import POSTGRES_COLUMN_EXISTS

            return self._execute(
                {
                    "source": alias,
                    "sql": POSTGRES_COLUMN_EXISTS,
                    "parameters": [request["schema"], request["table"], request["column"]],
                    "max_rows": 1,
                    "include_total": True,
                }
            )
        source = getattr(connector, "source", None)
        if (
            getattr(connector, "query_dialect", None) != "sqlite"
            or getattr(source, "driver", None) != "sqlite"
        ):
            raise QueryFailure("query_operation_unsupported")
        result = {"columns": ["column_name"], "rows": [], "total": 0, "truncated": False}
        with self.service.access_policy.operation((alias,)):
            # This Source opens only its declared main database. No ATTACH,
            # schema guessing or arbitrary PRAGMA is accepted by this port.
            if request["schema"] != "main":
                return result
            statement = "SELECT name AS column_name FROM pragma_table_info(?) WHERE name=?"
            parameters = (request["table"], request["column"])
            with self._sequence_lock:
                index = self._sequence
                self._sequence += 1
            try:
                timeout = max(1, min(120, int(self.deadline - time.monotonic())))
                with source.connect(timeout_seconds=timeout) as connection:
                    rows = connection.execute(statement, parameters).fetchall()
                result["rows"] = [list(row) for row in rows]
                result["total"] = len(rows)
                result = validate_result(result, 1)
            except Exception as error:
                if self.observation_recorder is not None:
                    from harness.assessment.collectors import sql_observation

                    self.observation_recorder(
                        sql_observation(
                            alias,
                            statement,
                            parameters,
                            None,
                            query_index=index,
                            error_code=failure_code(error),
                        )
                    )
                raise
            if self.observation_recorder is not None:
                from harness.assessment.collectors import sql_observation

                self.observation_recorder(
                    sql_observation(alias, statement, parameters, result, query_index=index)
                )
        return result
