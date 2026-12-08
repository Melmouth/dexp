"""One declarative spreadsheet backend used by the existing isolated file worker."""

from __future__ import annotations

from dataclasses import replace
import ast
from decimal import Decimal
from pathlib import Path

from .contracts import (
    CONTRACT_VERSION,
    DEFAULT_SEMANTICS,
    SEMANTICS_VERSIONS,
    LEGACY_TABLE_OPERATIONS,
    _advanced_predicate,
    DEFAULT_LIMITS,
    TABULAR_OPERATIONS,
    SpreadsheetError,
    contract_summary,
    contract_text,
    needs_plan,
    plan_schema,
    validate_plan,
)

__all__ = [
    "CONTRACT_VERSION",
    "SpreadsheetError",
    "execute_plan",
    "contract_summary",
    "contract_text",
    "needs_plan",
    "plan_schema",
    "validate_plan",
]
_STEP = "__data_explorer_working_table__"


def _limits(requested):
    result = dict(DEFAULT_LIMITS)
    if requested is not None:
        if not isinstance(requested, dict) or set(requested) - result.keys():
            raise SpreadsheetError("invalid_limits", "Le descripteur de limites du plan est invalide.")
        for key, value in requested.items():
            if type(value) is not int or not 1 <= value <= result[key]:
                raise SpreadsheetError(
                    "invalid_limits", "Les limites ne peuvent relever les plafonds du service."
                )
            result[key] = value
    return result


def _new_table_operation(operation):
    # A typed plan must never fall back to the historical float coercions after
    # cast/pivot/derive. Scalar-version batches retain their published coercion semantics.
    return operation["op"] in TABULAR_OPERATIONS


def _computed_operation(operation, headers):
    """Translate the old bounded arithmetic syntax without its float coercion."""
    expression = operation["expression"]
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, RecursionError):
        raise SpreadsheetError("invalid_expression", "L’expression arithmétique est invalide.") from None
    nodes = 0
    names = {ast.Add: "add", ast.Sub: "subtract", ast.Mult: "multiply", ast.Div: "divide"}

    def convert(node, depth=0):
        nonlocal nodes
        nodes += 1
        if nodes > DEFAULT_LIMITS["max_expression_nodes"] or depth > DEFAULT_LIMITS["max_expression_depth"]:
            raise SpreadsheetError(
                "spreadsheet_limit_exceeded", "L’expression arithmétique dépasse les limites admises."
            )
        if isinstance(node, ast.Name) and node.id in headers:
            return {"column": node.id}
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return (
                node.value if type(node.value) is int else Decimal(ast.get_source_segment(expression, node))
            )
        if isinstance(node, ast.BinOp) and type(node.op) in names:
            return {
                "op": names[type(node.op)],
                "args": [convert(node.left, depth + 1), convert(node.right, depth + 1)],
            }
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = convert(node.operand, depth + 1)
            return value if isinstance(node.op, ast.UAdd) else {"op": "negate", "args": [value]}
        raise SpreadsheetError(
            "invalid_expression",
            "Seule l’arithmétique +,-,*,/ sur les colonnes existantes et constantes numériques est permise.",
        )

    return {"op": "derive_column", "name": operation["name"], "expression": convert(tree.body)}


def _legacy_step(headers, rows, operation, *, source):
    """Apply the published scalar semantics and retain cell identity through edits."""
    from harness.files.errors import CliError
    from harness.files.tabular import TableData
    from .tabular import CellOrigin, ColumnOrigin, FormulaValue, RowOrigin, TabularResult
    from .provenance import SourceCellRow

    name = operation["op"]
    if name in {"filter_rows", "sort_rows", "dedupe_rows", "aggregate_rows", "add_computed_column"}:
        if any(isinstance(value, FormulaValue) for row in rows for value in row):
            raise SpreadsheetError(
                "uncalculated_formula", "Cette opération exige les valeurs calculées des formules."
            )
    table = TableData(headers, rows)
    origins = {id(row): index for index, row in enumerate(table.rows)}
    try:
        table.apply_op(operation)
    except CliError as error:
        raise SpreadsheetError(error.code, error.message) from None
    original_columns = {name: name for name in headers}
    if name == "rename_column":
        original_columns[operation["to"]] = operation["from"]
    columns = {
        column: ((ColumnOrigin(source, original_columns[column]),) if column in original_columns else ())
        for column in table.headers
    }
    row_origins, cells = [], []
    original_mapping = tuple(original_columns.get(column) for column in table.headers)
    for row in table.rows:
        position = origins.get(id(row))
        row_origins.append((RowOrigin(source, position),) if position is not None else ())
        mapped = original_mapping
        if name == "set_cell" and position == operation["row"]:
            mapped = tuple(column if current != operation["column"] else None
                           for current, column in zip(table.headers, original_mapping))
        cells.append(SourceCellRow(source, position, mapped, CellOrigin)
                     if position is not None else [()] * len(table.headers))
    return TabularResult(
        table.headers,
        table.rows,
        row_origins,
        columns,
        cells,
        {"operations": [name], "legacy_measurements": table.mesures},
    )


def _table_executor(
    headers, rows, operations, *, source, limits, semantics=DEFAULT_SEMANTICS, typed_columns=()
):
    from .tabular import DEFAULT_LIMITS as TABLE_LIMITS, TabularError, _Engine
    from .provenance import SourceCellRow, ProjectedCellRow, reference_count

    table_limits = {
        key: min(value, TABLE_LIMITS[key]) for key, value in limits.items() if key in TABLE_LIMITS
    }
    operation_index = None
    try:
        engine = _Engine(headers, rows, source, table_limits)
        current = engine.result()
        sources = {source: len(rows)}
        reports = []
        typed_columns = set(typed_columns)
        for operation_index, operation in enumerate(operations):
            name = operation["op"]
            touched = set()
            if name == "sort_rows":
                touched = {item["column"] for item in operation.get("by", [])}
            elif name == "aggregate_rows":
                touched = {item.get("column") for item in operation.get("aggregations", [])}
            elif name == "filter_rows":

                def predicate_columns(value):
                    if isinstance(value, dict):
                        if isinstance(value.get("column"), str):
                            touched.add(value["column"])
                        for child in value.values():
                            predicate_columns(child)
                    elif isinstance(value, list):
                        for child in value:
                            predicate_columns(child)

                predicate_columns(operation.get("predicate"))
            elif name == "add_computed_column":
                touched = set(current.headers)
            explicit_types = bool(touched & typed_columns) or any(
                isinstance(value, Decimal)
                for row in current.rows
                for column, value in zip(current.headers, row)
                if column in touched
            )
            advanced = (
                name == "sort_rows"
                and "nulls" in operation
                or name == "filter_rows"
                and _advanced_predicate(operation.get("predicate"))
                or name == "aggregate_rows"
                and any(
                    item.get("function") not in {"sum", "avg", "min", "max", "count"}
                    for item in operation.get("aggregations", [])
                )
            )
            legacy = (
                semantics == "legacy-v1"
                and name in LEGACY_TABLE_OPERATIONS
                and not explicit_types
                and not advanced
            )
            prepared = operation
            if operation["op"] == "append_rows":
                tables = []
                for table in operation["tables"]:
                    identity = table.get("source")
                    if identity is None:
                        index = len(sources)
                        identity = f"append:{index}"
                        while identity in sources:
                            index += 1
                            identity = f"append:{index}"
                    if identity in sources or identity == _STEP:
                        raise SpreadsheetError(
                            "invalid_table_source", "Chaque tableau ajouté doit porter une origine distincte."
                        )
                    sources[identity] = len(table["rows"])
                    tables.append(dict(table, source=identity))
                prepared = dict(operation, tables=tables)
            if operation["op"] == "add_computed_column" and not legacy:
                prepared = _computed_operation(operation, current.headers)
            projected_rows = len(current.rows) + (operation["op"] == "add_row")
            projected_columns = len(current.headers) + (
                operation["op"] in {"add_column", "add_computed_column"}
            )
            if (
                projected_rows > limits["max_rows"]
                or projected_columns > limits["max_columns"]
                or projected_rows * projected_columns > limits["max_cells"]
            ):
                raise SpreadsheetError(
                    "spreadsheet_limit_exceeded",
                    "L’opération dépasse les limites de lignes, colonnes ou cellules.",
                )
            native = not legacy and _new_table_operation(prepared)
            if native:
                # The owned engine retains original provenance across the batch.
                # Reinitializing with __working_table__ and composing every cell
                # rebuilt a full dependency matrix even for a scalar cast.
                engine.reports = []
                engine.apply(prepared)
                next_value = engine.result()
            else:
                next_value = _legacy_step(current.headers, current.rows, prepared, source=_STEP)
                positions = {name: index for index, name in enumerate(current.headers)}
                consumed = 0

                def unique(values):
                    nonlocal consumed
                    result = engine._origins(values, remaining=limits["max_provenance_refs"] - consumed)
                    consumed += len(result)
                    if consumed > limits["max_provenance_refs"]:
                        raise SpreadsheetError(
                            "spreadsheet_limit_exceeded", "La provenance du plan dépasse la limite admise."
                        )
                    return result

                row_origins = [
                    unique(
                        nested
                        for item in origin
                        for nested in (current.row_origins[item.row] if item.source == _STEP else (item,))
                    )
                    for origin in next_value.row_origins
                ]
                column_origins = {
                    name: unique(
                        nested
                        for item in origin
                        for nested in (current.column_origins[item.column] if item.source == _STEP else (item,))
                    )
                    for name, origin in next_value.column_origins.items()
                }
                cells = []
                for row in next_value.cell_origins:
                    if isinstance(row, SourceCellRow) and row.source == _STEP and row._extra is None:
                        # Compatibility edits preserve row identity. Reuse the
                        # prior cell mapping instead of expanding every origin.
                        previous = current.cell_origins[row.row]
                        indices = tuple(positions.get(column) for column in row.columns)
                        if indices == tuple(range(len(previous))):
                            mapped = previous
                        elif isinstance(previous, SourceCellRow) and previous._extra is None:
                            mapped = SourceCellRow(previous.source, previous.row,
                                tuple(previous.columns[index] if index is not None else None for index in indices),
                                previous.origin_type)
                        else:
                            mapped = ProjectedCellRow(previous, indices)
                        consumed += reference_count([mapped])
                        if consumed > limits["max_provenance_refs"]:
                            raise SpreadsheetError("spreadsheet_limit_exceeded", "La provenance du plan dépasse la limite admise.")
                        cells.append(mapped)
                    else:
                        cells.append([
                            unique(nested for item in origin for nested in (
                                current.cell_origins[item.row][positions[item.column]]
                                if item.source == _STEP else (item,)))
                            for origin in row])
                next_value = replace(next_value, row_origins=row_origins,
                                     column_origins=column_origins, cell_origins=cells)
                engine.adopt(next_value, sources)
            policy = (
                "historical_compatibility"
                if legacy
                else "explicit_types"
                if explicit_types
                else "strict_typed"
            )
            if not legacy and _new_table_operation(prepared):
                reports.extend(
                    dict(item, op=operation["op"], semantics=semantics, comparison_policy=policy)
                    for item in next_value.report["operations"]
                )
            else:
                reports.append(
                    {
                        "op": operation["op"],
                        "input_rows": len(current.rows),
                        "output_rows": len(next_value.rows),
                        "legacy_measurements": next_value.report["legacy_measurements"],
                        "semantics": semantics,
                        "comparison_policy": policy,
                    }
                )
            if name in {'aggregate_rows','pivot_table'}:
                def portable(value):
                    if isinstance(value,Decimal):return str(value)
                    if hasattr(value,'isoformat'):return value.isoformat()
                    return value
                reports[-1]['measured_result']={
                    'headers':list(next_value.headers),
                    'rows':[[portable(value) for value in row] for row in next_value.rows[:100]],
                    'row_types':[[type(value).__name__ for value in row] for row in next_value.rows[:100]],
                    'rows_total':len(next_value.rows),'complete':len(next_value.rows)<=100,
                    'scope':'executed_operation_result','remaining_rows':'output_artifact' if len(next_value.rows)>100 else None}
            if name == "cast_columns":
                typed_columns.update(item["column"] for item in operation["casts"])
            elif name in {"derive_column", "pivot_table", "unpivot_table"}:
                typed_columns.update(next_value.headers)
            elif name == "rename_column" and operation["from"] in typed_columns:
                typed_columns.remove(operation["from"])
                typed_columns.add(operation["to"])
            typed_columns.intersection_update(next_value.headers)
            current = next_value
        used = {ref for refs in current.row_origins for ref in refs}
        current.report = {
            "operations": reports,
            "semantics": semantics,
            "explicitly_typed_columns": sorted(typed_columns),
            "source_rows": sources,
            "input_rows": len(rows),
            "output_rows": len(current.rows),
            "output_columns": len(current.headers),
            "contributing_source_rows": len(used),
            "discarded_source_rows": sum(sources.values()) - len(used),
            "null_cells": sum(value is None for row in current.rows for value in row),
            "decimal_division_minimum_precision": 50,
        }
        return current
    except (TabularError, SpreadsheetError) as error:
        raise SpreadsheetError(error.code, error.message, operation_index=operation_index) from None


def _sheet_executor(sheet, headers, row_count, operation):
    from harness.files.errors import CliError
    from harness.files.workbook_style import _dispatch_sheet_ops

    try:
        _dispatch_sheet_ops(sheet, headers, row_count, [operation])
    except CliError as error:
        raise SpreadsheetError(error.code, error.message) from None


def execute_plan(
    source: Path | None,
    target: Path,
    operations: list[dict],
    *,
    sheet: str = "",
    limits: dict | None = None,
    delimiter: str | None = None,
    encoding: str = "utf-8-sig",
    semantics: str = DEFAULT_SEMANTICS,
) -> dict:
    """Validate, execute in memory, and publish one complete non-destructive result."""
    bounds = _limits(limits)
    if semantics not in SEMANTICS_VERSIONS:
        raise SpreadsheetError("invalid_semantics", "Choisissez legacy-v1 ou typed-v1 explicitement.")
    validate_plan(operations)
    if len(operations) > bounds["max_operations"]:
        raise SpreadsheetError("spreadsheet_plan_limit", "Le plan dépasse le nombre d’opérations admis.")
    from .workbook import WorkbookError, transform_workbook

    try:
        report = transform_workbook(
            source,
            target,
            operations,
            sheet=sheet,
            limits=bounds,
            table_executor=lambda headers, rows, ops, *, source, typed_columns=(): _table_executor(
                headers,
                rows,
                ops,
                source=source,
                limits=bounds,
                semantics=semantics,
                typed_columns=typed_columns,
            ),
            sheet_executor=_sheet_executor,
            delimiter=delimiter,
            encoding=encoding,
        )
    except WorkbookError as error:
        raise SpreadsheetError(error.code, error.message) from None
    return dict(
        report,
        plan_contract=CONTRACT_VERSION,
        semantics=semantics,
        typing="explicit_casts_preserve_strings_and_decimal_precision",
    )
