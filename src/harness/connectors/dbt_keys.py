"""Bounded dbt key declarations, retained as hypotheses rather than live schema."""
from __future__ import annotations

from harness.graph.signals import validate_public_text


MAX_HYPOTHESES = 64
MAX_KEY_COLUMNS = 32
MAX_DECLARATIONS = 1024


def tests_by_model(nodes):
    """Use exact manifest bindings; neither test names nor SQL are interpreted."""
    result = {}
    for identifier, node in sorted(nodes.items()):
        if node.get("resource_type") != "test":
            continue
        metadata = node.get("test_metadata") or {}
        if not isinstance(metadata, dict) or metadata.get("namespace") not in (None, "dbt"):
            continue
        if metadata.get("name") not in {"unique", "not_null"}:
            continue
        owner = node.get("attached_node")
        dependencies = node.get("depends_on", {}).get("nodes", [])
        if not isinstance(owner, str) or dependencies != [owner] or owner not in nodes:
            continue
        result.setdefault(owner, []).append((identifier, node))
    return result


def declared_key_hypotheses(node, tests, *, provenance_ref, observed_at):
    """Conserve explicit columns and their authority, never naming conventions.

    A filtered uniqueness test does not describe the complete dataset. Its
    hypothesis remains visible but requires scope review before use as a grain.
    Test results are deliberately not promoted to measurements of a live source.
    """
    declarations = []
    unsupported = 0

    def add(kind, columns, owner, field, *, scoped=False, unresolved_column=False):
        nonlocal unsupported
        if not isinstance(columns, list) or not columns:
            unsupported += 1
            return
        if len(columns) > MAX_KEY_COLUMNS:
            raise ValueError("dbt declared key exceeds its column bound")
        columns = [validate_public_text(value, "dbt declared key column", maximum=4096) for value in columns]
        if len(set(columns)) != len(columns):
            raise ValueError("dbt declared key columns must be unique")
        if len(declarations) >= MAX_DECLARATIONS:
            raise ValueError("dbt declared constraints exceed their bound")
        declarations.append({
            "kind": kind, "columns": columns, "status": "hypothesis",
            "authority": "declared", "physical_schema_verified": False,
            "measured": False, "business_grain_established": False,
            "scope": "unresolved_test_column" if unresolved_column else "filtered_test" if scoped else "dataset_rows",
            "requires_scope_review": scoped or unresolved_column,
            "provenance": {"method": "declared", "ref": provenance_ref + "#" + owner,
                           "declared_by": owner, "artifact_field": field, "observed_at": observed_at},
        })
        if unresolved_column:
            declarations[-1]["reason"] = "test_column_not_declared"

    identifier = node["unique_id"]
    primary = node.get("primary_key")
    if primary:
        add("primary_key", primary, identifier, "primary_key")

    def constraints(items, prefix, column=None):
        nonlocal unsupported
        if items is None:
            return
        if not isinstance(items, list) or len(items) > MAX_DECLARATIONS:
            raise ValueError("dbt constraints must be a bounded array")
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise ValueError("dbt constraint must be an object")
            kind = item.get("type")
            if kind not in {"primary_key", "unique", "not_null"}:
                unsupported += 1
                continue
            # Expressions/references are neither column lists nor executable offers.
            if item.get("expression"):
                unsupported += 1
                continue
            columns = [column] if column is not None else item.get("columns")
            add(kind, columns, identifier, prefix + "/" + str(index))

    constraints(node.get("constraints", []), "constraints")
    columns = node.get("columns") or {}
    if not isinstance(columns, dict):
        raise ValueError("dbt declared columns must be an object")
    for name, column in columns.items():
        if not isinstance(column, dict):
            raise ValueError("dbt declared column must be an object")
        constraints(column.get("constraints", []), "columns/" + name.replace("~", "~0").replace("/", "~1") + "/constraints",
                    column.get("name", name))
    for test_id, test in tests:
        metadata = test["test_metadata"]
        kwargs = metadata.get("kwargs") or {}
        if not isinstance(kwargs, dict):
            raise ValueError("dbt test arguments must be an object")
        column = test.get("column_name") or kwargs.get("column_name")
        if test.get("column_name") and kwargs.get("column_name") and test["column_name"] != kwargs["column_name"]:
            unsupported += 1
            continue
        if not column:
            unsupported += 1
            continue
        config = test.get("config") or {}
        declared_names={column.get("name", name) for name,column in columns.items()}
        add(metadata["name"], [column], test_id, "test_metadata/kwargs/column_name",
            scoped=bool(config.get("where") or kwargs.get("where")), unresolved_column=column not in declared_names)

    # Keep the original declaration refs independently addressable even when
    # dbt derives primary_key from the same unique/not_null test declarations.
    result = {}
    for field, kinds in (("key_hypotheses", {"primary_key", "unique"}),
                         ("not_null_hypotheses", {"not_null"})):
        items = [item for item in declarations if item["kind"] in kinds]
        if items:
            result[field] = items[:MAX_HYPOTHESES]
        if len(items) > MAX_HYPOTHESES:
            result["constraint_hypotheses_truncated"] = True
    if unsupported:
        result["unsupported_constraint_count"] = unsupported
    return result
