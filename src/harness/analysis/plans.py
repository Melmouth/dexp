"""Immutable read plans and an executor scoped to one connector snapshot.

Dependencies express data prerequisites, not model turns. Repeated semantic
reads within the same snapshot share their receipt. No process globals, source
credentials, alternate connection or automatic retry are involved.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from typing import Protocol

from harness.sql_policy import validate_readonly_sql


class ReadSession(Protocol):
    snapshot_id: str

    def query(self, sql: str, parameters=(), limit: int = 1000) -> dict: ...


@dataclass(frozen=True)
class ReadStep:
    key: str
    label: str
    sql: str
    parameters: tuple = ()
    limit: int = 1000
    depends_on: tuple[str, ...] = ()

    def __post_init__(self):
        if not isinstance(self.key, str) or not self.key or len(self.key) > 128:
            raise ValueError("A read step requires a stable key")
        if not isinstance(self.label, str) or not self.label:
            raise ValueError("A read step requires a label")
        if not isinstance(self.sql, str) or not self.sql.strip():
            raise ValueError("A read step requires a statement")
        if type(self.limit) is not int or not 1 <= self.limit <= 10000:
            raise ValueError("A read step limit must be between 1 and 10000")
        if not isinstance(self.parameters, tuple) or not isinstance(self.depends_on, tuple):
            raise ValueError("Read steps must be immutable")
        if any(not isinstance(key, str) or not key for key in self.depends_on):
            raise ValueError("Invalid read dependency")
        # Bind values are scalar; mutable containers must not change the plan
        # after validation or change the identity used for a reused receipt.
        if any(type(value) not in (str, int, float, bool, type(None)) for value in self.parameters):
            raise ValueError("Read plan parameters must be immutable JSON scalars")
        json.dumps(self.parameters, allow_nan=False)


@dataclass(frozen=True)
class ReadPlan:
    steps: tuple[ReadStep, ...]
    dialect: str
    schema_version: int = 1

    def __post_init__(self):
        if self.schema_version != 1 or self.dialect not in {"sqlite", "postgres"}:
            raise ValueError("Unsupported analytical read plan")
        if not isinstance(self.steps, tuple) or not self.steps:
            raise ValueError("An analytical plan requires immutable steps")
        keys = set()
        for step in self.steps:
            if not isinstance(step, ReadStep) or step.key in keys:
                raise ValueError("Read step keys must be unique")
            if not set(step.depends_on) <= keys:
                raise ValueError("Dependencies must precede their dependent step")
            # Validate the complete plan before the first source call.
            validate_readonly_sql(step.sql, dialect=self.dialect)
            keys.add(step.key)


class PlanExecutor:
    """Serial execution on one snapshot; independent snapshots may run in parallel.

    A database connection is not concurrently shared across threads. Failures
    remain terminal for that execution; successful preceding receipts remain
    available to callers, while dependent steps are explicitly skipped.
    """

    def __init__(self, session: ReadSession, dialect: str):
        self.session, self.dialect = session, dialect
        self._snapshot = session.snapshot_id
        self._results: dict[str, dict] = {}
        self.receipts: list[dict] = []
        self._snapshot_error: dict | None = None

    def execute(self, plan: ReadPlan) -> list[dict]:
        if plan.dialect != self.dialect or self.session.snapshot_id != self._snapshot:
            raise ValueError("An analytical executor cannot change source snapshot or dialect")
        output, completed = [], set()
        for step in plan.steps:
            if self._snapshot_error is not None:
                receipt = {
                    "key": step.key,
                    "label": step.label,
                    "status": "skipped",
                    "reason": "source_snapshot_failed",
                    "error": deepcopy(self._snapshot_error),
                    "read_snapshot": self._snapshot,
                }
            elif not set(step.depends_on) <= completed:
                receipt = {
                    "key": step.key,
                    "label": step.label,
                    "status": "skipped",
                    "reason": "prerequisite_failed",
                    "read_snapshot": self._snapshot,
                }
            else:
                identity = hashlib.sha256(
                    json.dumps(
                        [self._snapshot, self.dialect, step.sql, step.parameters, step.limit],
                        ensure_ascii=False,
                        allow_nan=False,
                        separators=(",", ":"),
                    ).encode()
                ).hexdigest()
                if identity in self._results:
                    receipt = {
                        **deepcopy(self._results[identity]),
                        "key": step.key,
                        "label": step.label,
                        "reused_within_snapshot": True,
                    }
                else:
                    try:
                        result = self.session.query(step.sql, step.parameters, limit=step.limit)
                        columns, rows = result.get("columns"), result.get("rows")
                        if (
                            not isinstance(columns, list)
                            or not all(isinstance(column, str) for column in columns)
                            or not isinstance(rows, list)
                            or len(rows) > step.limit
                            or type(result.get("truncated")) is not bool
                            or any(
                                not isinstance(row, (list, tuple)) or len(row) != len(columns) for row in rows
                            )
                        ):
                            from harness.results.query_errors import QueryFailure

                            raise QueryFailure("query_result_invalid")
                        receipt = {
                            "key": step.key,
                            "label": step.label,
                            "status": "completed",
                            "result": result,
                            "read_snapshot": self._snapshot,
                            "statement_sha256": hashlib.sha256(step.sql.encode()).hexdigest(),
                            "reused_within_snapshot": False,
                        }
                    except Exception as error:
                        from harness.core import StoreError

                        if isinstance(error, StoreError):
                            raise
                        from harness.results.query_errors import failure_code, MESSAGES

                        code = failure_code(error)
                        receipt = {
                            "key": step.key,
                            "label": step.label,
                            "status": "failed",
                            "error": {"code": code, "message": MESSAGES[code]},
                            "read_snapshot": self._snapshot,
                            "statement_sha256": hashlib.sha256(step.sql.encode()).hexdigest(),
                            "reused_within_snapshot": False,
                        }
                        self._snapshot_error = receipt["error"]
                    self._results[identity] = deepcopy(receipt)
                if receipt["status"] == "completed":
                    completed.add(step.key)
            output.append(receipt)
            self.receipts.append(deepcopy(receipt))
        return output
