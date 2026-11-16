"""Declared SQLite analytical operations over one read-only connector snapshot.

This adapter expresses the named SQLite operations as validated read plans.
User SQL is handled by its dedicated guarded executor.
"""

from __future__ import annotations

from .metadata import _Unavailable


TOOLS = frozenset(
    {
        "profile_column",
        "value_distribution",
        "check_freshness",
        "find_join_columns",
        "audit_table",
        "quality_score",
        "infra_check",
        "check_nulls",
        "check_duplicates",
        "check_scd2_consistency",
        "check_cardinality",
        "check_orphans",
    }
)


from harness.analysis.settings import QualitySettingsView

QualitySettings = QualitySettingsView


from harness.connectors.sqlite_analysis import SqliteAnalysis as Analysis


def execute(session, name, arguments, alias, schema, table, resource, settings):
    analysis = Analysis(session, alias, schema, table, resource, settings)
    return execute_analysis(analysis, name, arguments)


def execute_analysis(analysis, name, arguments, *, supplied=None):
    from harness.analysis.errors import AnalysisError

    try:
        return _execute_analysis(analysis, name, arguments, supplied=supplied)
    except (_Unavailable, AnalysisError) as error:
        error.partial_result = analysis.result(name)
        raise


def _execute_analysis(analysis, name, arguments, *, supplied=None):
    text = ""
    if name == "profile_table":
        return analysis.table_profile()
    if name == "profile_column":
        analysis.profile(arguments["column"])
    elif name == "value_distribution":
        analysis.distribution(arguments["column"], arguments.get("limit", 20))
    elif name == "check_freshness":
        from dataclasses import asdict
        from harness.analysis.quality import QualityEngine, FreshnessInput

        observed = analysis.freshness(arguments.get("date_column", "_modified_date"))
        delay = observed.get("delay_hours")
        if delay is not None and delay >= 0 and observed.get("global_maximum_verified"):
            analysis.measurements["freshness_assessment"] = asdict(
                QualityEngine(analysis.settings).score_freshness(
                    FreshnessInput(delay_hours=delay),
                    db=analysis.alias,
                    schema=analysis.schema,
                    table=analysis.table,
                )
            )
        else:
            analysis.measurements["freshness_assessment"] = {
                "measured": False,
                "reason": "Timestamp interpretation, population or source clock is not established.",
            }
    elif name in {"check_nulls", "check_duplicates"}:
        columns = [value.strip() for value in arguments["columns"].split(",") if value.strip()]
        if not columns:
            raise _Unavailable("invalid_arguments", "At least one observed column is required.")
        (analysis.completeness if name == "check_nulls" else analysis.duplicates)(columns)
    elif name == "check_scd2_consistency":
        if not {"_record_start_date", "_record_end_date"} <= analysis.names:
            raise _Unavailable(
                "query_column_unknown", "This explicit SCD2 check requires both validity columns."
            )
        analysis.consistency(arguments["code_column"])
    elif name in {"check_cardinality", "check_orphans"}:
        left, right = ("source", "target") if name == "check_cardinality" else ("child", "parent")
        analysis.pair(
            name,
            arguments[left + "_column"],
            arguments[right + "_schema"],
            arguments[right + "_table"],
            arguments[right + "_column"],
        )
    elif name in {"quality_score", "audit_table"}:
        columns = None
        if name == "audit_table":
            columns = [value.strip() for value in arguments.get("columns", "").split(",") if value.strip()]
        text = analysis.quality(
            columns=columns,
            code_column=arguments.get("code_column", ""),
            audit=name == "audit_table",
            supplied=supplied,
        )
    else:
        raise _Unavailable("unknown_tool", "Unknown declared SQLite analytical operation.")
    return analysis.result(name, text)
