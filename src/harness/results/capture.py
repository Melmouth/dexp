"""Trusted calculation receipts for the retained tools.

Captures are scoped to one runtime operation. Optional local presentation is
never parsed into measurements.
Each producer records its native values before presentation or text limits.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from copy import deepcopy
from threading import RLock
from .values import json_value, typed_rows


_CURRENT = ContextVar("result_capture", default=None)
_ITEM = ContextVar("result_capture_item", default=())


def active():
    return _CURRENT.get()


@contextmanager
def item_scope(*path):
    token = _ITEM.set((*_ITEM.get(), *path))
    try:
        yield
    finally:
        _ITEM.reset(token)


def _path_key(path):
    return tuple((0, value) if isinstance(value, int) else (1, str(value)) for value in path)


def record(kind, value):
    capture = active()
    if capture is not None:
        capture.record(kind, value)


def _safe_health(value):
    """Redact known exception diagnostics, retaining actual business verdicts."""
    value = deepcopy(value)
    for row in value if isinstance(value, list) else []:
        if not isinstance(row, dict):
            continue
        if row.get("status") == "error":
            row["reason"] = "The relationship check could not complete."
        checks = row.get("checks")
        if isinstance(checks, dict):
            for check in checks.values():
                if isinstance(check, dict) and check.get("error") is True:
                    for key in ("detail", "reason", "message"):
                        if key in check:
                            check[key] = "The source check could not complete."
    return value


def unavailable(code, message):
    capture = active()
    if capture is not None:
        capture.failure(code, message, unavailable=True)


def failure(code, message):
    capture = active()
    if capture is not None:
        capture.failure(code, message)


def sql_block(label, sql, db, columns, rows, total, *, error=None):
    capture = active()
    if capture is not None:
        capture.sql_block(label, sql, db, columns, rows, total, error=error)


FAMILIES = {
    "search_columns": "search",
    "search_columns_batch": "search",
    "column_index_stats": "search",
    "doc_search": "knowledge",
    "doc_search_batch": "knowledge",
    "demonstrability_score": "assessment",
    "perf_report": "performance",
}


class CaptureLimitError(ValueError):
    code = "result_storage_limit"


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"))


def family_for(name):
    if name in FAMILIES:
        return FAMILIES[name]
    if name.startswith("usage_"):
        return "usage"
    if name.startswith("cost_"):
        return "cost"
    if name.startswith("preprod_"):
        return "access"
    if name.startswith(("km_", "doc_")):
        return "knowledge"
    if name.startswith("quality_"):
        return "quality"
    return "query"


class Capture:
    def __init__(self, tool, arguments, *, max_bytes=64 * 1024 * 1024, composed=False):
        if type(max_bytes) is not int or not 1024 <= max_bytes <= 128 * 1024 * 1024:
            raise ValueError("Invalid compatibility capture storage bound")
        self.tool, self.arguments = tool, dict(arguments)
        self._lock = RLock()
        self.records, self.blocks, self.errors = [], [], []
        self.max_bytes, self._bytes = max_bytes, 0
        if type(composed) is not bool:
            raise ValueError("Capture composition must be a trusted boolean")
        self.composed = composed

    def _retain(self, value):
        size = _size(value)
        if self._bytes + size > self.max_bytes:
            self.errors.append(
                (
                    tuple(_ITEM.get()),
                    {
                        "code": "result_storage_limit",
                        "message": "The calculation result exceeds the configured storage capacity.",
                    },
                    False,
                )
            )
            raise CaptureLimitError("The calculation result exceeds the configured storage capacity.")
        self._bytes += size

    def record(self, kind, value):
        if kind == "health":
            value = _safe_health(value)
        native = json_value(value)
        with self._lock:
            self._retain(native)
            self.records.append((tuple(_ITEM.get()), kind, native))

    def failure(self, code, message, *, unavailable=False):
        with self._lock:
            self.errors.append((tuple(_ITEM.get()), {"code": code, "message": message}, unavailable))

    def sql_block(self, label, sql, db, columns, rows, total, *, error=None):
        total = total if type(total) is int and total >= 0 else None
        block = {
            "label": label,
            "status": "failed" if error else "completed",
            "columns": list(columns),
            "rows": json_value(rows),
            "total": total,
            "truncated": total is not None and total > len(rows),
            "db": db,
            "source": db,
            "statement_sha256": sha256(sql.encode("utf-8")).hexdigest(),
        }
        block.update(typed_rows(columns, rows))
        if error is not None:
            # Exception text can contain credentials or private query values.
            code = getattr(error, "code", None)
            block["error"] = {
                "code": code if isinstance(code, str) else "query_execution_failed",
                "message": "The source query could not complete.",
            }
        with self._lock:
            self._retain(block)
            self.blocks.append((tuple(_ITEM.get()), block))

    def result(self, *, text, preprod_active, assessment_window=None):
        with self._lock:
            if len(text.encode("utf-8")) > self.max_bytes:
                self.errors.append(
                    (
                        (),
                        {
                            "code": "result_storage_limit",
                            "message": "The historical presentation exceeds the configured storage capacity.",
                        },
                        False,
                    )
                )
                text = ""
            ordered = sorted(enumerate(self.blocks), key=lambda value: (_path_key(value[1][0]), value[0]))
            blocks = [
                dict(block, index=index, item_path=list(path))
                for index, (_, (path, block)) in enumerate(ordered)
            ]
            records = sorted(enumerate(self.records), key=lambda value: (_path_key(value[1][0]), value[0]))
            errors = list(self.errors)
        data = {}
        limitations, scopes = [], []
        for _, (path, kind, value) in records:
            if kind == "limitations":
                limitations.extend(value)
            elif kind == "scope":
                scopes.append(dict(value, item_path=list(path)))
            elif kind in ("search", "annotation_search"):
                data.setdefault("searches", []).append(dict(value, item_path=list(path)))
            elif kind in ("quality_report", "quality_overview"):
                data.setdefault("reports", []).extend(value if isinstance(value, list) else [value])
            elif kind == "knowledge_rows":
                data.setdefault("records", []).append(value)
            elif kind == "conventions":
                data.setdefault("conventions", []).append(dict(value, item_path=list(path)))
            elif kind == "access":
                data.update(value)
            elif kind == "paths" and isinstance(value, dict):
                data["paths"] = value.get("paths", [])
                data["path_search"] = {key: item for key, item in value.items() if key != "paths"}
            elif kind == "mutation" and family_for(self.tool) == "quality":
                data["configuration"] = value
            else:
                data[kind] = value
        if assessment_window is not None:
            data.setdefault("report", {})
        succeeded = any(block["status"] == "completed" for block in blocks)
        failed = any(block["status"] == "failed" for block in blocks) or bool(errors)
        if failed:
            useful_records = any(
                kind not in ("conventions", "limitations", "scope") for _, (_, kind, _) in records
            )
            status = (
                "partial"
                if succeeded or useful_records
                else ("unavailable" if errors and all(x[2] for x in errors) else "failed")
            )
        else:
            status = "completed"
        if status != "completed":
            # Legacy renderers may include a driver's exception text. The old
            # worker suppressed that text on failure; typed partial receipts
            # must preserve successful data without widening error disclosure.
            text = ""
        family = family_for(self.tool)
        measured_registry = (
            family == "usage"
            and any(key in data for key in ("aggregate", "sessions", "comparison"))
            or family == "performance"
            and "report" in data
        )
        result = {
            "format": "tool_result",
            "schema_version": 1,
            "tool": self.tool,
            "family": family_for(self.tool),
            "status": status,
            "data": data,
            "blocks": blocks,
            "meta": {
                "executed": bool(blocks) or measured_registry,
                "limitations": list(dict.fromkeys(limitations)),
                "coverage": {
                    "returned_rows": sum(len(block["rows"]) for block in blocks),
                    "truncated": any(block["truncated"] for block in blocks)
                    or any(item.get("truncated") is True for item in data.get("searches", [])),
                },
                "claim_availability": {
                    "schema_version": 1,
                    "claims": {"observation": succeeded or measured_registry},
                },
                "scope": {
                    "arguments": json_value(self.arguments),
                    **({"observations": scopes} if scopes else {}),
                },
                "preprod_active": preprod_active,
            },
            "text": text,
        }
        if errors:
            result["meta"]["errors"] = [dict(error, item_path=list(path)) for path, error, _ in errors]
        if assessment_window is not None:
            result["assessment_window"] = assessment_window
        # Count the actual canonical representation, including field names,
        # metadata and the optional historical view. Component estimates alone
        # do not bound their assembled JSON document.
        if _size(result) > self.max_bytes:
            raise CaptureLimitError(
                "The complete calculation receipt exceeds the configured storage capacity."
            )
        return result

    @contextmanager
    def scope(self):
        token = _CURRENT.set(self)
        try:
            yield self
        finally:
            _CURRENT.reset(token)


class ContextThreadPoolExecutor(ThreadPoolExecutor):
    """Independent read tasks inherit only their submitting server context."""

    def submit(self, function, /, *args, **kwargs):
        context = copy_context()
        return super().submit(context.run, function, *args, **kwargs)
