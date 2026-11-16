"""One semantic declaration registry for the retained facade and its aliases."""

from __future__ import annotations

from functools import lru_cache

from harness.core.semantics import CapabilitySemantics, parse_semantics, standard_semantics

_METADATA = frozenset(
    {
        "describe_schema",
        "find_columns",
        "search_columns",
        "search_columns_batch",
        "etl_get_sql",
        "etl_trace",
        "etl_inspect_processor",
        "data_lineage",
        "column_index_stats",
        "etl_search",
        "etl_lineage",
        "etl_impact",
        "etl_inspect_flow",
        "etl_search_sql",
        "etl_trace_column",
        "etl_trace_data",
        "etl_flow_status",
        "etl_snapshot_info",
        "find_join_columns",
        "etl_refresh_snapshot",
    }
)
_SQL_METADATA = frozenset(
    {
        "etl_get_sql",
        "etl_inspect_processor",
        "etl_inspect_flow",
        "etl_search_sql",
        "data_lineage",
        "etl_lineage",
        "etl_impact",
        "etl_trace_data",
        "etl_trace_column",
    }
)
_READ_KM = frozenset(
    {"doc_lookup", "doc_search", "doc_search_batch", "km_lookup", "km_list", "km_find_path", "km_stats"}
)
_PROPOSALS = frozenset({"doc_add", "km_add"})
_QUALITY = frozenset(
    {
        "check_duplicates",
        "check_nulls",
        "check_cardinality",
        "check_orphans",
        "check_scd2_consistency",
        "audit_table",
        "km_healthcheck",
        "smart_sample",
        "value_distribution",
        "check_freshness",
        "quality_score",
        "quality_overview",
    }
)


def for_name(name):
    """Compatibility declarations only; explicit plugin declarations take priority."""
    if not isinstance(name, str):
        return CapabilitySemantics()
    aliases = {
        "data_query": "data.query",
        "data_profile": "data.profile",
        "data_investigate": "data.investigate",
        "data_annotate": "data.annotate",
        "data_relate": "data.relate",
        "knowledge_propose": "knowledge.propose",
    }
    name = aliases.get(name, name)
    standard = standard_semantics(name)
    if standard is not None:
        return standard
    plain = name.removeprefix("legacy.")
    if plain in {"execute_sql", "execute_sql_batch"}:
        return CapabilitySemantics(
            role="measurement",
            family="data",
            supports=("observation", "count", "amount", "relation_effects"),
            output_contract="harness.query@1",
            observation_adapter="sql",
        )
    if plain in {"profile_table", "profile_column"}:
        return CapabilitySemantics(
            role="measurement",
            family="data",
            supports=("observation", "count", "quality"),
            output_contract="harness.profile@1",
            observation_adapter="profile",
        )
    if plain == "validate_join":
        return CapabilitySemantics(
            role="measurement",
            family="data",
            supports=("observation", "relation_effects", "quality"),
            output_contract="harness.relation@1",
            observation_adapter="relation",
        )
    if plain in _QUALITY:
        return CapabilitySemantics(
            role="measurement",
            family="data",
            supports=("observation", "freshness" if plain == "check_freshness" else "quality"),
            output_contract="harness.quality@1",
            observation_adapter="quality",
        )
    if plain.startswith("usage_"):
        return CapabilitySemantics(
            role="measurement",
            family="usage",
            supports=("observation", "amount", "count"),
            output_contract="harness.usage@1",
            observation_adapter="usage",
        )
    if plain in _METADATA:
        return CapabilitySemantics(
            role="metadata",
            family="data",
            supports=("sql_expression",) if plain in _SQL_METADATA else (),
            output_contract="harness.catalog@1",
            observation_adapter="metadata",
            discovery_only=plain
            in {
                "search_columns",
                "search_columns_batch",
                "find_columns",
                "etl_search",
                "etl_search_sql",
                "etl_snapshot_info",
                "column_index_stats",
            },
        )
    if plain in _READ_KM:
        return CapabilitySemantics(
            role="knowledge_read", family="data", output_contract="harness.knowledge@1"
        )
    if plain in _PROPOSALS:
        return CapabilitySemantics(
            role="proposal", family="data", supports=("capitalization",), output_contract="harness.proposal@1"
        )
    if plain == "demonstrability_score":
        return CapabilitySemantics(role="assessment", output_contract="harness.assessment@1")
    if plain == "export_query_to_file":
        return CapabilitySemantics(
            role="artifact",
            family="data",
            supports=("observation", "count", "amount"),
            output_contract="harness.file-result@1",
            observation_adapter="sql",
        )
    if plain in {
        "file_inspect",
        "file_read",
        "file_search",
        "file_write",
        "file_join",
        "export_query_to_file",
    }:
        return CapabilitySemantics(
            role="artifact"
            if plain in {"file_write", "file_join", "export_query_to_file"}
            else "measurement",
            family="document",
            supports=("observation", "count", "amount", "document_structure", *(
                ("relation_effects",) if plain == 'file_join' else ())),
            output_contract="harness.file-result@1",
            observation_adapter="document",
        )
    return CapabilitySemantics()


def resolve(name, declared=None):
    return parse_semantics(declared) if declared is not None else for_name(name)


def from_context(name, context):
    runtime = getattr(context, "runtime", None)
    registry = getattr(runtime, "registry", None)
    if registry is not None:
        try:
            declared = registry.get(name).semantics
        except KeyError:
            declared = None
        if declared is not None:
            return declared
    return for_name(name)


@lru_cache(maxsize=8)
def names_with_role(role):
    """Derived aliases for existing callers; no second hand-maintained map."""
    import json
    from pathlib import Path

    names = [item["name"] for item in json.loads(Path(__file__).with_name("tool-manifest.json").read_text())]
    names += [
        "data.query",
        "data.profile",
        "data.investigate",
        "data.annotate",
        "data.relate",
        "knowledge.propose",
    ]
    return frozenset(name for name in names if for_name(name).role == role)


def names_with_support(claim):
    return frozenset(
        name
        for role in {
            "other",
            "metadata",
            "measurement",
            "knowledge_read",
            "proposal",
            "assessment",
            "artifact",
        }
        for name in names_with_role(role)
        if claim in for_name(name).supports
    )
