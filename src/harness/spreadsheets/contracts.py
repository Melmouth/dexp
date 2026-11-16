"""Closed, versioned plans carried by the existing file_write JSON arguments.

Discovery is stdlib-only. The optional JSON Schema validator is imported only
when a new spreadsheet plan is actually prepared or executed.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math


CONTRACT_VERSION = "spreadsheet-plan-1"
SEMANTICS_VERSIONS = ("legacy-v1", "typed-v1")
DEFAULT_SEMANTICS = "legacy-v1"
DEFAULT_LIMITS = {
    "max_operations": 100,
    "max_rows": 100_000,
    "max_columns": 1024,
    "max_cells": 500_000,
    "max_sheets": 100,
    "max_groups": 100,
    "max_formulas": 100_000,
    "max_expression_depth": 16,
    "max_expression_nodes": 1000,
    "max_provenance_refs": 4_000_000,
    "max_bytes": 30 * 1024 * 1024,
    "max_uncompressed_bytes": 128 * 1024 * 1024,
}
LEGACY_TABLE_OPERATIONS = frozenset(
    {
        "set_cell",
        "add_row",
        "delete_row",
        "add_column",
        "delete_column",
        "rename_column",
        "filter_rows",
        "sort_rows",
        "dedupe_rows",
        "add_computed_column",
        "aggregate_rows",
    }
)
LEGACY_SHEET_OPERATIONS = frozenset(
    {
        "apply_style",
        "add_chart",
        "add_conditional_format",
        "add_data_validation",
        "set_cell_comment",
    }
)
TABULAR_OPERATIONS = frozenset(
    {
        "select_columns",
        "reorder_columns",
        "cast_columns",
        "trim_cells",
        "replace_values",
        "fill_nulls",
        "pivot_table",
        "unpivot_table",
        "derive_column",
        "append_rows",
        "filter_rows",
        "sort_rows",
        "aggregate_rows",
    }
)
WORKBOOK_OPERATIONS = frozenset(
    {
        "partition_sheets",
        "create_sheet",
        "rename_sheet",
        "copy_sheet",
        "delete_sheet",
        "reorder_sheet",
        "consolidate_sheets",
        "format_cells",
        "set_column_width",
        "freeze_panes",
        "autofilter",
        "write_formula",
        "merge_cells",
        "unmerge_cells",
        "add_table",
        "remove_table",
    }
)
NEW_OPERATIONS = (TABULAR_OPERATIONS - LEGACY_TABLE_OPERATIONS) | WORKBOOK_OPERATIONS
SUPPORTED_OPERATIONS = LEGACY_TABLE_OPERATIONS | LEGACY_SHEET_OPERATIONS | NEW_OPERATIONS


class SpreadsheetError(ValueError):
    def __init__(self, code, message, *, operation_index=None):
        super().__init__(message)
        self.code, self.message = code, message
        self.operation_index = operation_index


def _object(properties, required=()):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _string(maximum=4096):
    return {"type": "string", "minLength": 1, "maxLength": maximum}


def _array(items, *, minimum=0, maximum=16_384):
    return {"type": "array", "items": items, "minItems": minimum, "maxItems": maximum}


def _choice(*values):
    return {"type": "string", "enum": list(values)}


def _operation(name, fields, required=()):
    selection = {}
    if name in LEGACY_TABLE_OPERATIONS | TABULAR_OPERATIONS | {"partition_sheets"}:
        selection = {
            "source_range": _string(70),
            "header_row": {"type": "integer", "minimum": 1, "maximum": 1_048_576},
            "table_name": _string(255),
        }
    result = _object({"op": {"const": name}, "sheet": _string(31), **selection, **fields}, ("op", *required))
    if selection:
        result["not"] = {"required": ["source_range", "table_name"]}
    return result


def plan_schema():
    scalar = {"type": ["string", "number", "boolean", "null"]}
    names = _array(_string(), maximum=16_384)
    number = {"type": "number"}
    integer = {"type": "integer", "minimum": 0}
    boolean = {"type": "boolean"}
    expression = {"$ref": "#/$defs/expression"}
    predicate = {"$ref": "#/$defs/predicate"}
    temporal_literal = _object(
        {
            "typed_value": _object(
                {"type": _choice("date", "datetime", "decimal"), "value": _string(80)}, ("type", "value")
            )
        },
        ("typed_value",),
    )
    temporal_literal["description"] = (
        'Valeur exacte explicite. Pour comparer une colonne decimal, utiliser '
        '{"typed_value":{"type":"decimal","value":"0.01"}}, jamais un nombre JSON flottant. '
        'Le cast de la colonne ne convertit pas le seuil de comparaison.'
    )
    predicate_scalar = {"anyOf": [scalar, temporal_literal]}
    scalar_or_list = {"anyOf": [predicate_scalar, _array(predicate_scalar)]}
    address = dict(_string(32), pattern=r"^\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6}$")
    span = dict(
        _string(70), pattern=r"^\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6}(?::\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6})?$"
    )
    color = dict(_string(9), pattern=r"^#?(?:[a-fA-F0-9]{6}|[a-fA-F0-9]{8})$")
    aggregation = _object(
        {
            "column": _string(),
            "function": _choice("sum", "avg", "min", "max", "count", "count_values", "first", "last"),
            "as": _string(),
        },
        ("function",),
    )
    definitions = {
        "expression": {
            "anyOf": [
                scalar,
                temporal_literal,
                _object({"literal": scalar}, ("literal",)),
                _object({"column": _string()}, ("column",)),
                _object(
                    {
                        "op": _choice(
                            "add",
                            "subtract",
                            "multiply",
                            "divide",
                            "negate",
                            "abs",
                            "round",
                            "concat",
                            "coalesce",
                        ),
                        "args": _array(expression, minimum=1, maximum=64),
                        "digits": {"type": "integer", "minimum": -308, "maximum": 308},
                    },
                    ("op", "args"),
                ),
                _object(
                    {"op": {"const": "if"}, "condition": predicate, "then": expression, "else": expression},
                    ("op", "condition", "then", "else"),
                ),
                _object(
                    {
                        "op": {"const": "case"},
                        "branches": _array(
                            _object({"when": predicate, "then": expression}, ("when", "then")),
                            minimum=1,
                            maximum=100,
                        ),
                        "else": expression,
                    },
                    ("op", "branches", "else"),
                ),
            ]
        },
        "predicate": {
            "anyOf": [
                _object(
                    {
                        "column": _string(),
                        "operator": _choice(
                            "eq",
                            "neq",
                            "ne",
                            "gt",
                            "gte",
                            "ge",
                            "lt",
                            "lte",
                            "le",
                            "in",
                            "not_in",
                            "contains",
                            "starts_with",
                            "ends_with",
                            "is_empty",
                            "is_not_empty",
                            "is_null",
                            "not_null",
                        ),
                        "value": scalar_or_list,
                    },
                    ("column", "operator"),
                ),
                _object({"and": _array(predicate, minimum=1, maximum=100)}, ("and",)),
                _object({"or": _array(predicate, minimum=1, maximum=100)}, ("or",)),
                _object({"not": predicate}, ("not",)),
            ]
        },
    }
    operations = [
        _operation(
            "set_cell", {"row": integer, "column": _string(), "value": scalar}, ("row", "column", "value")
        ),
        _operation(
            "add_row",
            {"values": {"type": "object", "additionalProperties": scalar}, "index": integer},
            ("values",),
        ),
        _operation("delete_row", {"row": integer}, ("row",)),
        _operation("add_column", {"name": _string(), "default": scalar}, ("name",)),
        _operation("delete_column", {"name": _string()}, ("name",)),
        _operation("rename_column", {"from": _string(), "to": _string()}, ("from", "to")),
        _operation("filter_rows", {"predicate": predicate}, ("predicate",)),
        _operation(
            "sort_rows",
            {
                "by": _array(
                    _object({"column": _string(), "order": _choice("asc", "desc")}, ("column",)), minimum=1
                ),
                "nulls": _choice("first", "last"),
            },
            ("by",),
        ),
        _operation("dedupe_rows", {"columns": names, "keep": _choice("first", "last")}),
        _operation(
            "add_computed_column", {"name": _string(), "expression": _string(8192)}, ("name", "expression")
        ),
        _operation(
            "aggregate_rows",
            {"group_by": names, "aggregations": _array(aggregation, minimum=1)},
            ("aggregations",),
        ),
        _operation(
            "apply_style",
            {
                "theme": _choice("rouge", "vert", "bleu", "jaune", "violet", "orange"),
                "title": {"type": "string", "maxLength": 4096},
                "freeze_header": boolean,
                "zebra": boolean,
                "autofit": boolean,
            },
        ),
        _operation(
            "add_chart",
            {
                "type": _choice("bar", "line", "pie"),
                "value_columns": _array(_string(), minimum=1),
                "category_column": _string(),
                "title": _string(),
                "anchor": address,
            },
            ("value_columns",),
        ),
        _operation(
            "add_conditional_format",
            {
                "column": _string(),
                "rule": _choice("color_scale", "greater_than", "less_than", "equal", "data_bar"),
                "value": scalar,
                "min_color": color,
                "mid_color": color,
                "max_color": color,
                "fill_color": color,
            },
            ("column",),
        ),
        _operation(
            "add_data_validation",
            {"column": _string(), "values": _array(scalar, minimum=1)},
            ("column", "values"),
        ),
        _operation(
            "set_cell_comment",
            {"row": integer, "column": _string(), "text": _string(), "author": _string()},
            ("row", "column", "text"),
        ),
        _operation("select_columns", {"columns": names}, ("columns",)),
        _operation("reorder_columns", {"columns": names}, ("columns",)),
        _operation(
            "cast_columns",
            {
                "casts": _array(
                    _object(
                        {
                            "column": _string(),
                            "type": _choice("str", "int", "decimal", "date", "datetime", "bool"),
                            "format": _string(255),
                            "on_error": _choice("raise", "null"),
                        },
                        ("column", "type"),
                    ),
                    minimum=1,
                )
            },
            ("casts",),
        ),
        _operation(
            "trim_cells", {"columns": names, "chars": {"type": "string", "maxLength": 4096}}, ("columns",)
        ),
        _operation(
            "replace_values",
            {"columns": names, "old": scalar, "new": scalar, "mode": _choice("exact", "substring")},
            ("columns", "old", "new"),
        ),
        _operation(
            "fill_nulls", {"columns": names, "value": scalar, "include_empty": boolean}, ("columns", "value")
        ),
        _operation(
            "pivot_table",
            {
                "index": names,
                "columns": _string(),
                "values": _string(),
                "function": _choice(
                    "error", "sum", "avg", "min", "max", "count", "count_values", "first", "last"
                ),
                "fill_value": scalar,
                "prefix": {"type": "string", "maxLength": 4096},
            },
            ("index", "columns", "values"),
        ),
        _operation(
            "unpivot_table",
            {
                "id_columns": names,
                "value_columns": _array(_string(), minimum=1),
                "variable_name": _string(),
                "value_name": _string(),
                "drop_nulls": boolean,
            },
            ("id_columns", "value_columns"),
        ),
        _operation("derive_column", {"name": _string(), "expression": expression}, ("name", "expression")),
        _operation(
            "append_rows",
            {
                "tables": _array(
                    _object(
                        {"headers": names, "rows": _array(_array(scalar)), "source": _string()},
                        ("headers", "rows"),
                    ),
                    minimum=1,
                    maximum=100,
                ),
                "schema": _choice("strict", "union"),
            },
            ("tables",),
        ),
        _operation(
            "partition_sheets",
            {
                "by": _array(_string(), minimum=1),
                "name_column": _string(),
                "summary_name": _string(31),
                "keep_source": boolean,
                "totals": names,
            },
            ("by",),
        ),
        dict(
            _operation("create_sheet", {
                "name": _string(31), "index": integer,
                "headers": dict(_array(_string(1024), minimum=1, maximum=DEFAULT_LIMITS["max_columns"]),
                                uniqueItems=True),
                "rows": _array(_array(scalar, maximum=DEFAULT_LIMITS["max_columns"]),
                               maximum=DEFAULT_LIMITS["max_rows"]),
            }, ("name",)),
            dependentRequired={"rows": ["headers"]},
            description=("Créer un onglet vide, ou initialiser sa table avec headers et rows. "
                         "Chaque ligne doit correspondre exactement aux en-têtes. "
                         "Les chaînes, même commençant par =, restent du texte."),
        ),
        _operation("rename_sheet", {"name": _string(31)}, ("name",)),
        _operation("copy_sheet", {"name": _string(31), "index": integer,
            "values_only": {"type": "boolean", "description": "Copier uniquement les valeurs pour une feuille de calcul dérivée ; refuse les formules sans valeur mesurée. La feuille source reste intacte."}}, ("name",)),
        _operation("delete_sheet", {}),
        _operation("reorder_sheet", {"index": integer}, ("index",)),
        _operation(
            "consolidate_sheets",
            {
                "sheets": _array(_string(31), minimum=1, maximum=100),
                "destination": _string(31),
                "schema_mode": _choice("strict", "union"),
                "source_column": _string(),
            },
            ("sheets", "destination"),
        ),
        _operation(
            "format_cells",
            {
                "range": span,
                "number_format": _string(255),
                "font": _object({"bold": boolean, "italic": boolean, "color": color}),
                "fill": color,
                "alignment": _choice("left", "center", "right"),
                "wrap": boolean,
            },
            ("range",),
        ),
        _operation(
            "set_column_width",
            {
                "columns": dict(_array(_string(), minimum=1), description=(
                    "Noms exacts des en-têtes (ex. Impact, Traitement), pas les lettres Excel E, F. "
                    "Une lettre n'est acceptée que si elle est réellement le nom d'un en-tête.")),
                "width": {"type": "number", "minimum": 0.1, "maximum": 255},
            },
            ("columns", "width"),
        ),
        _operation("freeze_panes", {"cell": address}, ("cell",)),
        _operation("autofilter", {"range": span, "enabled": boolean}),
        _operation("write_formula", {"cell": address, "formula": _string(8192)}, ("cell", "formula")),
        _operation("merge_cells", {"range": span}, ("range",)),
        _operation("unmerge_cells", {"range": span}, ("range",)),
        _operation("add_table", {"name": _string(255), "range": span, "style": _string(255)}, ("name",)),
        _operation("remove_table", {"name": _string(255)}, ("name",)),
    ]
    for operation in operations:
        if operation["properties"]["op"]["const"] == "append_rows":
            operation["description"] = (
                "Ajouter des lignes à une table existante. strict exige les mêmes en-têtes ; "
                "union ajoute explicitement des colonnes. Pour un nouvel onglet, initialiser "
                "headers et rows dans create_sheet avant les ajouts stricts."
            )
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "urn:data-explorer:spreadsheet-plan:1",
        "title": CONTRACT_VERSION,
        "type": "array",
        "minItems": 1,
        "maxItems": DEFAULT_LIMITS["max_operations"],
        "items": {"oneOf": operations},
        "$defs": definitions,
        "examples": [[
            {"op": "create_sheet", "name": "Synthese", "headers": ["Categorie", "Montant"],
             "rows": [["A", "0.10"], ["B", "0.20"]]},
            {"op": "cast_columns", "sheet": "Synthese", "casts": [{"column": "Montant", "type": "decimal"}]},
            {"op": "derive_column", "sheet": "Synthese", "name": "Seuil_depasse",
             "expression": {"op": "if", "condition": {"column": "Montant", "operator": "gt",
                "value": {"typed_value": {"type": "decimal", "value": "0.15"}}},
                "then": True, "else": False}},
            {"op": "set_column_width", "sheet": "Synthese", "columns": ["Categorie"], "width": 24},
        ]],
    }


def needs_plan(operations):
    """Leave historical-only operations on their unchanged execution path."""
    return any(
        isinstance(op, dict)
        and (
            op.get("op") in NEW_OPERATIONS
            or bool({"sheet", "source_range", "header_row", "table_name"} & op.keys())
            or op.get("op") == "filter_rows"
            and _advanced_predicate(op.get("predicate"))
            or op.get("op") == "sort_rows"
            and "nulls" in op
            or op.get("op") == "aggregate_rows"
            and any(
                isinstance(item, dict) and item.get("function") not in {"sum", "avg", "min", "max", "count"}
                for item in op.get("aggregations", [])
            )
        )
        for op in operations
    )


def _advanced_predicate(value, depth=0):
    if not isinstance(value, dict):
        return False
    if "not" in value or depth > 1:
        return True
    if (
        isinstance(value.get("value"), dict)
        or isinstance(value.get("value"), list)
        and any(isinstance(item, dict) for item in value["value"])
    ):
        return True
    if "operator" in value:
        return value["operator"] not in {
            "eq",
            "neq",
            "gt",
            "gte",
            "lt",
            "lte",
            "contains",
            "in",
            "is_empty",
            "is_not_empty",
        }
    return any(
        _advanced_predicate(item, depth + 1)
        for key in ("and", "or")
        if isinstance(value.get(key), list)
        for item in value[key]
    )


def validate_plan(operations):
    stack, count = [(operations, 0)], 0
    while stack:
        value, depth = stack.pop()
        count += 1
        if depth > 64 or count > 2_000_000:
            raise SpreadsheetError(
                "spreadsheet_plan_limit", "Le plan dépasse les limites de profondeur ou de taille."
            )
        if isinstance(value, float) and not math.isfinite(value):
            raise SpreadsheetError("invalid_spreadsheet_plan", "Les nombres non finis ne sont pas admis.")
        if isinstance(value, dict):
            stack.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, (list, tuple)):
            stack.extend((item, depth + 1) for item in value)
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        raise SpreadsheetError(
            "dependency_missing", "La validation des plans de classeur est indisponible."
        ) from None
    failure = next(Draft202012Validator(plan_schema()).iter_errors(operations), None)
    if failure is not None:
        index = next((item for item in failure.path if isinstance(item, int)), None)
        position = f" à l’opération {index + 1}" if index is not None else ""
        raise SpreadsheetError(
            "invalid_spreadsheet_plan",
            "Le plan ne correspond pas au contrat fermé"
            + position
            + ". Consultez le contrat de file_write.ops_json.",
        )
    return operations


def contract_text():
    return json.dumps(plan_schema(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def contract_summary():
    return {
        "version": CONTRACT_VERSION,
        "semantics_versions": list(SEMANTICS_VERSIONS),
        "default_semantics": DEFAULT_SEMANTICS,
        "semantics_argument": "semantics",
        "typing": "explicit_casts_preserve_strings_and_decimal_precision",
        "operations": sorted(SUPPORTED_OPERATIONS),
        "schema_tool": "file_write",
        "schema_argument": "ops_json",
        "discovery_tool": "harness_capabilities",
        "discovery_arguments": {"names": ["file_write"], "details": True},
        "discovery_contract_field": "items[].operation_contracts.ops_json",
        "schema_sha256": hashlib.sha256(contract_text().encode()).hexdigest(),
        "limits": deepcopy(DEFAULT_LIMITS),
        "calculation": "formulas_written_not_calculated",
        "execution": "bounded_declarative_atomic_plan",
    }
