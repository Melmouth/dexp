"""Sanitized source-query failures shared by adapters and analytical execution."""

from __future__ import annotations

MESSAGES = {
    "query_unsupported": "This source does not support SQL queries.",
    "query_source_unknown": "The selected query source is unknown or ambiguous; use an observed source alias.",
    "query_total_unavailable": "The source returned a truncated result without an exact total; narrow the query or use a bounded export. No total was inferred.",
    "query_result_invalid": "The query source returned an invalid result or exceeded its declared row limit.",
    "query_result_too_large": "The query result exceeds the private transport budget; select fewer rows or columns.",
    "query_execution_failed": "The source query failed; no successful measurement was recorded.",
    "query_syntax_error": "The SQL syntax was rejected. Check the query and quote reserved aliases; no measurement was recorded.",
    "query_column_unknown": "A requested column is absent. Check the exact observed schema before correcting the query.",
    "query_relation_unknown": "A requested table or view is absent. Use its exact observed schema and name.",
    "query_column_ambiguous": "A column reference is ambiguous. Qualify it with the correct table alias.",
    "query_operation_unsupported": "An operation is unavailable for the supplied data types. Check the observed column types and the operation.",
    "query_type_mismatch": "The query combines incompatible data types. Check the observed types before changing conversions.",
    "query_timeout": "The query exceeded its execution deadline.",
    "query_protocol": "The private query channel failed; no query result is available.",
    "source_access_denied": "The configured source permissions or access policy do not allow this read. Check the granted database scope and any explicit source protection.",
}


class QueryFailure(RuntimeError):
    def __init__(self, code):
        self.code = code if isinstance(code, str) and code in MESSAGES else "query_protocol"
        super().__init__(MESSAGES[self.code])


def failure_code(error):
    """Classify only public driver codes; never forward exception text or SQL."""
    if isinstance(error, QueryFailure):
        return error.code
    if isinstance(error, PermissionError):
        return "source_access_denied"
    if isinstance(error, TimeoutError) or getattr(error, "code", None) == "relation_deadline_exceeded":
        return "query_timeout"
    codes = {
        "42601": "query_syntax_error",
        "42703": "query_column_unknown",
        "42P01": "query_relation_unknown",
        "42702": "query_column_ambiguous",
        "42883": "query_operation_unsupported",
        "42804": "query_type_mismatch",
        "42501": "source_access_denied",
        "57014": "query_timeout",
    }
    # A connector can wrap a driver error to keep connection details private.
    seen = set()
    for _ in range(5):
        if id(error) in seen:
            break
        seen.add(id(error))
        code = getattr(error, "pgcode", None) or getattr(error, "sqlstate", None)
        if isinstance(code, str) and code in codes:
            return codes[code]
        error = error.__cause__
        if error is None:
            break
    return "query_execution_failed"
