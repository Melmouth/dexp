"""Bounded, declarative table transformations, independent of storage and models.

Values retain their types: a CSV identifier remains a string until an explicit
cast. None alone is null by default. FormulaValue denotes an Excel formula whose
cached value is unavailable; structural operations preserve it, calculations fail.
Row indices in provenance are zero based, excluding the header.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from collections.abc import Sequence
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal, DecimalException, ROUND_HALF_EVEN, localcontext
from functools import cmp_to_key
import math
import re
from typing import Any

from .provenance import (
    SourceCellRow, ProvenanceLimitError, compact_unique, reference_count, select_cell_row,
)


class TabularError(ValueError):
    def __init__(self, code: str, message: str, *, row=None, column=None, operation_index=None):
        if row is not None:
            message += f" Data row {row + 1}" + (f", column {column!r}." if column is not None else ".")
        super().__init__(message)
        self.code, self.message = code, message
        self.row, self.column = row, column
        self.operation_index = operation_index


@dataclass(frozen=True)
class FormulaValue:
    expression: str

    def __post_init__(self):
        if (
            not isinstance(self.expression, str)
            or not self.expression.startswith("=")
            or len(self.expression) > 32767
        ):
            _error("invalid_table", "A typed formula requires a bounded Excel expression.")


@dataclass(frozen=True)
class RowOrigin:
    source: str
    row: int


@dataclass(frozen=True)
class ColumnOrigin:
    source: str
    column: str


@dataclass(frozen=True)
class CellOrigin:
    source: str
    row: int
    column: str


@dataclass
class TabularResult:
    headers: list[str]
    rows: list[list[Any]]
    row_origins: Sequence[Sequence[RowOrigin]]
    column_origins: dict[str, Sequence[ColumnOrigin]]
    cell_origins: Sequence[Sequence[Sequence[CellOrigin]]]
    report: dict

    def as_dict(self):
        """Python values remain typed, including Decimal and dates."""
        return {
            "headers": list(self.headers),
            "rows": [[asdict(value) if isinstance(value, FormulaValue) else deepcopy(value) for value in row]
                     for row in self.rows],
            "row_origins": [tuple(asdict(value) for value in row) for row in self.row_origins],
            "column_origins": {key: tuple(asdict(value) for value in origins)
                               for key, origins in self.column_origins.items()},
            "cell_origins": [[tuple(asdict(value) for value in cell) for cell in row]
                             for row in self.cell_origins],
            "report": deepcopy(self.report),
        }


OPERATIONS = frozenset(
    {
        "select_columns",
        "reorder_columns",
        "cast_columns",
        "trim_cells",
        "replace_values",
        "fill_nulls",
        "filter_rows",
        "sort_rows",
        "aggregate_rows",
        "pivot_table",
        "unpivot_table",
        "derive_column",
        "append_rows",
    }
)
DEFAULT_LIMITS = {
    "max_rows": 100_000,
    "max_columns": 1024,
    "max_cells": 1_000_000,
    "max_operations": 100,
    "max_expression_depth": 16,
    "max_expression_nodes": 1000,
    "max_provenance_refs": 4_000_000,
}
_NUMERIC = (int, float, Decimal)
_AGGREGATES = frozenset({"sum", "avg", "min", "max", "count", "count_values", "first", "last"})


def _error(code, message, *, row=None, column=None):
    raise TabularError(code, message, row=row, column=column)


def _unique(values):
    return tuple(dict.fromkeys(values))


def _scalar(value):
    if value is None or type(value) in (str, bool, int) or isinstance(value, (date, FormulaValue)):
        return value
    if isinstance(value, Decimal) and value.is_finite() or type(value) is float and math.isfinite(value):
        return value
    _error("invalid_table", "A cell must contain a finite scalar, date or typed formula.")


def _formula(value):
    if isinstance(value, FormulaValue):
        _error("uncalculated_formula", "This operation requires a calculated formula value.")
    return value


def _family(value):
    _formula(value)
    if value is None:
        return "null"
    if type(value) is bool:
        return "bool"
    if isinstance(value, _NUMERIC):
        return "number"
    if isinstance(value, datetime):
        return "datetime"
    if isinstance(value, date):
        return "date"
    if isinstance(value, str):
        return "str"
    _error("incompatible_types", "This cell type is not comparable.")


def _typed_key(value):
    return (_family(value), value)


def _equal(left, right):
    return _family(left) == _family(right) and left == right


def _compare(left, right):
    family = _family(left)
    if family != _family(right) or family == "null":
        _error("incompatible_types", "Comparison requires values of compatible explicit types.")
    if family == "number" and (
        isinstance(left, Decimal)
        and type(right) is float
        or isinstance(right, Decimal)
        and type(left) is float
    ):
        _error("incompatible_types", 'For an exact Decimal threshold use {"typed_value":{"type":"decimal","value":"0.01"}}. Cast source columns before arithmetic; casting them again does not change a predicate literal.')
    try:
        return (left > right) - (left < right)
    except TypeError:
        _error("incompatible_types", "Date/time values must use compatible timezone semantics.")


def _numeric(values):
    for value in values:
        _formula(value)
        if type(value) is bool or not isinstance(value, _NUMERIC):
            _error(
                "incompatible_types", "Arithmetic requires numeric cells; cast textual numbers explicitly."
            )
    if any(isinstance(v, Decimal) for v in values) and any(type(v) is float for v in values):
        _error("incompatible_types", "Cast floating-point and Decimal values to one explicit numeric type.")
    decimals = [value.as_tuple() for value in values if isinstance(value, Decimal)]
    integer_digits = max(
        [max(1, (abs(v).bit_length() * 30103) // 100000 + 1) for v in values if type(v) is int]
        + [max(0, len(v.digits) + v.exponent) for v in decimals]
        + [1]
    )
    fraction_digits = max([max(0, -v.exponent) for v in decimals] + [0])
    precision = max(50, 2 * (integer_digits + fraction_digits) + len(str(len(values))) + 16)
    if precision > 10_000:
        _error("spreadsheet_limit_exceeded", "Decimal precision exceeds the calculation limit.")
    return precision


def _calculate(kind, values, *, digits=0):
    if any(v is None for v in values):
        for value in values:
            _formula(value)
        return None
    precision = _numeric(values)
    try:
        with localcontext() as ctx:
            ctx.prec = precision
            if kind == "add":
                value = math.fsum(values) if any(type(v) is float for v in values) else sum(values)
            elif kind == "subtract":
                value = values[0] - values[1]
            elif kind == "multiply":
                value = values[0] * values[1]
            elif kind == "divide":
                if values[1] == 0:
                    _error("calculation_error", "Division by zero is not a missing value.")
                value = (
                    Decimal(values[0]) / Decimal(values[1])
                    if all(type(v) is int for v in values)
                    else values[0] / values[1]
                )
            elif kind == "negate":
                value = -values[0]
            elif kind == "abs":
                value = abs(values[0])
            elif kind == "round":
                if type(digits) is not int or abs(digits) > 1000:
                    _error("invalid_expression", "Rounding digits must be an integer between -1000 and 1000.")
                value = (
                    values[0].quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_EVEN)
                    if isinstance(values[0], Decimal)
                    else round(values[0], digits)
                )
            else:
                _error("invalid_expression", "Unknown arithmetic operator.")
            if (
                type(value) is float
                and not math.isfinite(value)
                or isinstance(value, Decimal)
                and not value.is_finite()
            ):
                _error("calculation_error", "The calculation cannot produce a finite value.")
            return _scalar(value)
    except TabularError:
        raise
    except (ArithmeticError, DecimalException, ValueError, OverflowError):
        _error(
            "calculation_error", "The calculation cannot produce a finite value at the supported precision."
        )


def _cast(value, kind, format=None):
    _formula(value)
    if value is None:
        return None
    try:
        if kind == "str":
            return value.isoformat() if isinstance(value, date) else str(value)
        if kind == "int":
            if type(value) is bool:
                raise ValueError
            if type(value) is int:
                return value
            if isinstance(value, str):
                if not re.fullmatch(r"[+-]?[0-9]+", value):
                    raise ValueError
                return int(value)
            if isinstance(value, (Decimal, float)) and value == int(value):
                return int(value)
            raise ValueError
        if kind == "decimal":
            if type(value) is bool or isinstance(value, date):
                raise ValueError
            if isinstance(value, str) and not re.fullmatch(
                r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value
            ):
                raise ValueError
            result = value if isinstance(value, Decimal) else Decimal(str(value))
            if not result.is_finite():
                raise ValueError
            return result
        if kind == "bool":
            if type(value) is bool:
                return value
            if type(value) is int and value in (0, 1):
                return bool(value)
            if isinstance(value, str) and value.casefold() in ("true", "false"):
                return value.casefold() == "true"
            raise ValueError
        if kind in ("date", "datetime"):
            if kind == "date" and type(value) is date or kind == "datetime" and isinstance(value, datetime):
                return value
            if not isinstance(value, str):
                raise ValueError
            if format is not None:
                parsed = datetime.strptime(value, format)
                return parsed.date() if kind == "date" else parsed
            if kind == "date":
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                    raise ValueError
                return date.fromisoformat(value)
            if "T" not in value and " " not in value:
                raise ValueError
            return datetime.fromisoformat(value)
    except (ValueError, TypeError, ArithmeticError):
        _error("invalid_cast", f"This value cannot be converted to {kind} without loss.")
    _error("invalid_operation", "Unknown explicit cast type.")


def _literal_value(value):
    """Exact decimal and temporal JSON literals require explicit type tags."""
    if not isinstance(value, dict):
        return _scalar(value)
    if set(value) != {"typed_value"} or not isinstance(value["typed_value"], dict):
        _error("invalid_expression", "A typed value requires the closed typed_value descriptor.")
    descriptor = value["typed_value"]
    if (
        set(descriptor) != {"type", "value"}
        or descriptor.get("type") not in {"date", "datetime", "decimal"}
        or not isinstance(descriptor.get("value"), str)
        or not 1 <= len(descriptor["value"]) <= 80
    ):
        _error("invalid_expression", "Only explicit date, datetime and decimal typed values are supported.")
    return _cast(descriptor["value"], descriptor["type"])


class _TraceRow:
    """Track only columns actually inspected by a lazy conditional expression."""

    def __init__(self, row):
        self.row, self.seen = row, []

    def __getitem__(self, index):
        if index not in self.seen:
            self.seen.append(index)
        return self.row[index]


class _Engine:
    def __init__(self, headers, rows, source, limits):
        self.limits = dict(DEFAULT_LIMITS)
        if limits is not None:
            if not isinstance(limits, dict) or set(limits) - set(DEFAULT_LIMITS):
                _error("invalid_operation", "Unknown table limit.")
            for name, value in limits.items():
                if type(value) is not int or value < 1 or value > DEFAULT_LIMITS[name]:
                    _error(
                        "invalid_operation", "Limits must be positive integers within the service ceilings."
                    )
            self.limits.update(limits)
        self._headers(headers)
        if not isinstance(source, str) or not source or len(source) > 512:
            _error("invalid_table", "An explicit bounded source identity is required.")
        if not isinstance(rows, (list, tuple)):
            _error("invalid_table", "Rows must be a materialized bounded sequence.")
        if (
            len(rows) > self.limits["max_rows"]
            or len(headers) > self.limits["max_columns"]
            or len(rows) * len(headers) > self.limits["max_cells"]
        ):
            _error("spreadsheet_limit_exceeded", "The input exceeds its row, column or cell limit.")
        self.headers = list(headers)
        self.rows = []
        for i, row in enumerate(rows):
            if not isinstance(row, (list, tuple)) or len(row) != len(headers):
                _error("invalid_table", "Every row must match the complete header.", row=i)
            self.rows.append([_scalar(value) for value in row])
        self.origins = [(RowOrigin(source, i),) for i in range(len(rows))]
        self.columns = {column: (ColumnOrigin(source, column),) for column in headers}
        source_columns = tuple(headers)
        self.cells = [SourceCellRow(source, i, source_columns, CellOrigin) for i in range(len(rows))]
        self.sources = {source: len(rows)}
        self.reports = []
        self._adopted_values = False
        self.check()

    def adopt(self, result, sources):
        """Resume an owned compatibility step without rematerializing its cells."""
        self.headers, self.rows = result.headers, result.rows
        self.origins, self.columns, self.cells = result.row_origins, result.column_origins, result.cell_origins
        self.sources, self.reports = dict(sources), []
        self._adopted_values = True
        self.check()

    def _headers(self, headers):
        if (
            not isinstance(headers, (list, tuple))
            or any(not isinstance(v, str) or not v or len(v) > 1024 for v in headers)
            or len(set(headers)) != len(headers)
        ):
            _error("invalid_table", "Headers must be unique, nonempty, bounded strings.")

    def check(self):
        if len(self.rows) > self.limits["max_rows"] or len(self.headers) > self.limits["max_columns"]:
            _error("spreadsheet_limit_exceeded", "The table exceeds its row or column limit.")
        if len(self.rows) * len(self.headers) > self.limits["max_cells"]:
            _error("spreadsheet_limit_exceeded", "The table exceeds its cell limit.")
        refs = (
            reference_count(self.cells)
            + sum(len(origin) for origin in self.origins)
            + sum(len(origin) for origin in self.columns.values())
        )
        if refs > self.limits["max_provenance_refs"]:
            _error("spreadsheet_limit_exceeded", "Cell provenance exceeds its declared limit.")

    def _origins(self, values, *, remaining=None):
        ceiling = self.limits["max_provenance_refs"]
        maximum = ceiling if remaining is None else min(remaining, ceiling)
        try:
            return compact_unique(values, maximum=maximum)
        except ProvenanceLimitError:
            self.provenance_limit(ceiling + 1)

    def provenance_limit(self, count):
        if count > self.limits["max_provenance_refs"]:
            _error("spreadsheet_limit_exceeded", "Cell provenance exceeds its declared limit.")

    def index(self, column):
        if not isinstance(column, str) or column not in self.headers:
            _error("unknown_column", f"Unknown column: {column!r}.", column=column)
        return self.headers.index(column)

    def indices(self, columns, *, empty=False):
        if (
            not isinstance(columns, list)
            or not empty
            and not columns
            or any(not isinstance(column, str) for column in columns)
            or len(set(columns)) != len(columns)
        ):
            _error("invalid_operation", "Columns must be an explicit list without duplicates.")
        return [self.index(column) for column in columns]

    def fields(self, operation, allowed):
        if not isinstance(operation, dict) or set(operation) - {"op", "sheet", *allowed}:
            _error("invalid_operation", "An operation contains unknown fields.")

    def predicate(self, expression):
        self._bound(expression)
        if not isinstance(expression, dict):
            _error("invalid_expression", "A predicate must be declarative.")
        if set(expression) == {"and"} or set(expression) == {"or"}:
            key = next(iter(expression))
            values = expression[key]
            if not isinstance(values, list) or not values:
                _error("invalid_expression", "A boolean group requires one or more predicates.")
            parts = [self.predicate(value) for value in values]
            return lambda row: all(fn(row) for fn in parts) if key == "and" else any(fn(row) for fn in parts)
        if set(expression) == {"not"}:
            predicate = self.predicate(expression["not"])
            return lambda row: not predicate(row)
        if set(expression) - {"column", "operator", "value"} or not {"column", "operator"} <= set(expression):
            _error("invalid_expression", "A comparison requires column and operator.")
        idx = self.index(expression["column"])
        operator, expected = expression["operator"], expression.get("value")
        if not isinstance(operator, str):
            _error("invalid_expression", "A comparison operator must be text.")
        operator = {"neq": "ne", "gte": "ge", "lte": "le"}.get(operator, operator)
        choices = {
            "eq",
            "ne",
            "lt",
            "le",
            "gt",
            "ge",
            "in",
            "not_in",
            "contains",
            "starts_with",
            "ends_with",
            "is_null",
            "not_null",
            "is_empty",
            "is_not_empty",
        }
        if operator not in choices:
            _error("invalid_expression", "Unknown comparison operator.")
        if operator in ("in", "not_in"):
            if not isinstance(expected, list):
                _error("invalid_expression", "Membership values must be an explicit list.")
            expected = [_literal_value(value) for value in expected]
        elif operator not in ("is_null", "not_null", "is_empty", "is_not_empty"):
            if "value" not in expression:
                _error("invalid_expression", "This comparison requires a value.")
            expected = _literal_value(expected)

        def evaluate(row):
            value = _formula(row[idx])
            if operator == "is_null":
                return value is None
            if operator == "not_null":
                return value is not None
            if operator in ("is_empty", "is_not_empty"):
                empty = value is None or value == ""
                return empty if operator == "is_empty" else not empty
            if operator in ("eq", "ne"):
                matched = _equal(value, expected)
                return matched if operator == "eq" else not matched
            if operator in ("in", "not_in"):
                matched = any(_equal(value, v) for v in expected)
                return matched if operator == "in" else not matched
            if value is None or expected is None:
                return False
            if operator in ("contains", "starts_with", "ends_with"):
                if not isinstance(value, str) or not isinstance(expected, str):
                    _error("incompatible_types", "Text predicates require text on both sides.")
                return (
                    expected in value
                    if operator == "contains"
                    else value.startswith(expected)
                    if operator == "starts_with"
                    else value.endswith(expected)
                )
            comparison = _compare(value, expected)
            return {"lt": comparison < 0, "le": comparison <= 0, "gt": comparison > 0, "ge": comparison >= 0}[
                operator
            ]

        def located(row):
            try:
                return evaluate(row)
            except TabularError as error:
                raise TabularError(error.code, error.message, column=expression["column"]) from None

        return located

    def _bound(self, value):
        count = 0

        def walk(node, depth):
            nonlocal count
            count += 1
            if count > self.limits["max_expression_nodes"] or depth > self.limits["max_expression_depth"]:
                _error(
                    "spreadsheet_limit_exceeded",
                    "The declarative expression exceeds its depth or node limit.",
                )
            if isinstance(node, dict):
                for child in node.values():
                    walk(child, depth + 1)
            elif isinstance(node, list):
                for child in node:
                    walk(child, depth + 1)

        walk(value, 0)

    def expression(self, value):
        self._bound(value)
        if not isinstance(value, dict):
            literal = _scalar(value)
            return lambda row: literal, ()
        if set(value) == {"typed_value"}:
            literal = _literal_value(value)
            return lambda row: literal, ()
        if set(value) == {"literal"}:
            literal = _scalar(value["literal"])
            return lambda row: literal, ()
        if set(value) == {"column"}:
            idx = self.index(value["column"])
            return lambda row: _formula(row[idx]), (idx,)
        kind = value.get("op")
        if not isinstance(kind, str):
            _error("invalid_expression", "An expression operator must be text.")
        if kind == "if":
            if set(value) != {"op", "condition", "then", "else"}:
                _error("invalid_expression", "A conditional requires condition, then and else.")
            predicate = self.predicate(value["condition"])
            then, then_refs = self.expression(value["then"])
            other, other_refs = self.expression(value["else"])
            refs = self.predicate_columns(value["condition"])
            return lambda row: then(row) if predicate(row) else other(row), _unique(
                (*refs, *then_refs, *other_refs)
            )
        if kind == "case":
            if (
                set(value) != {"op", "branches", "else"}
                or not isinstance(value["branches"], list)
                or not value["branches"]
            ):
                _error("invalid_expression", "A case requires nonempty branches and an else value.")
            cases, refs = [], []
            for branch in value["branches"]:
                if not isinstance(branch, dict) or set(branch) != {"when", "then"}:
                    _error("invalid_expression", "A case branch requires when and then.")
                predicate = self.predicate(branch["when"])
                fn, columns = self.expression(branch["then"])
                cases.append((predicate, fn))
                refs.extend((*self.predicate_columns(branch["when"]), *columns))
            other, columns = self.expression(value["else"])
            refs.extend(columns)

            def evaluate(row):
                for predicate, fn in cases:
                    if predicate(row):
                        return fn(row)
                return other(row)

            return evaluate, _unique(refs)
        if set(value) - {"op", "args", "digits"} or kind not in {
            "add",
            "subtract",
            "multiply",
            "divide",
            "negate",
            "abs",
            "round",
            "concat",
            "coalesce",
        }:
            _error("invalid_expression", "Only advertised declarative expressions are accepted.")
        args = value.get("args")
        expected = {"subtract": 2, "multiply": 2, "divide": 2, "negate": 1, "abs": 1, "round": 1}.get(kind)
        if not isinstance(args, list) or not args or expected is not None and len(args) != expected:
            _error("invalid_expression", "The expression has an invalid number of arguments.")
        compiled = [self.expression(child) for child in args]
        refs = _unique(idx for _, columns in compiled for idx in columns)

        def evaluate(row):
            if kind == "coalesce":
                for fn, _ in compiled:
                    candidate = fn(row)
                    if candidate is not None:
                        return candidate
                return None
            values = [fn(row) for fn, _ in compiled]
            if kind == "concat":
                if any(v is None for v in values):
                    return None
                if any(not isinstance(v, str) for v in values):
                    _error("incompatible_types", "Concatenation requires explicit text values.")
                return "".join(values)
            return _calculate(kind, values, digits=value.get("digits", 0))

        return evaluate, refs

    def predicate_columns(self, expression):
        if "column" in expression:
            return (self.index(expression["column"]),)
        if "not" in expression:
            return self.predicate_columns(expression["not"])
        key = "and" if "and" in expression else "or"
        return _unique(idx for child in expression[key] for idx in self.predicate_columns(child))

    def select(self, indices):
        self.headers = [self.headers[i] for i in indices]
        self.rows = [[row[i] for i in indices] for row in self.rows]
        self.cells = [select_cell_row(row, indices) for row in self.cells]
        self.columns = {column: self.columns[column] for column in self.headers}

    def aggregate(self, rows, indices, function):
        if function == "count":
            return len(rows), len(rows)
        values = [_formula(self.rows[row][indices]) for row in rows]
        present = [value for value in values if value is not None]
        if function == "count_values":
            return len(present), len(present)
        if not present:
            return None, 0
        if function in ("first", "last"):
            return values[0 if function == "first" else -1], len(present)
        if function in ("min", "max"):
            ordered = sorted(present, key=cmp_to_key(_compare))
            return ordered[0 if function == "min" else -1], len(present)
        if function in ("sum", "avg"):
            total = _calculate("add", present)
            return (_calculate("divide", [total, len(present)]) if function == "avg" else total), len(present)
        _error("invalid_operation", "Unknown aggregation function.")

    def grouped(self, indices):
        groups = {}
        for row_id, row in enumerate(self.rows):
            key = tuple(_typed_key(row[i]) for i in indices)
            groups.setdefault(key, []).append(row_id)
        return list(groups.values())

    def apply(self, op):
        if self._adopted_values:
            # Compatibility edits can introduce values that the native typed
            # engine rejects. Preserve its former input-validation boundary,
            # including failures before a filter could hide an invalid cell.
            self._headers(self.headers)
            for index, row in enumerate(self.rows):
                if len(row) != len(self.headers):
                    _error("invalid_table", "Every row must match the complete header.", row=index)
                for value in row:
                    _scalar(value)
            self._adopted_values = False
        kind = op.get("op") if isinstance(op, dict) else None
        if not isinstance(kind, str) or kind not in OPERATIONS:
            _error("invalid_operation", "This tabular operation is not supported.")
        before = len(self.rows)
        details = {}
        if kind in ("select_columns", "reorder_columns"):
            self.fields(op, {"columns"})
            indices = self.indices(op.get("columns"))
            if kind == "reorder_columns" and set(indices) != set(range(len(self.headers))):
                _error("schema_mismatch", "Reordering must specify every existing column exactly once.")
            self.select(indices)
        elif kind == "cast_columns":
            self.fields(op, {"casts"})
            casts = op.get("casts")
            if not isinstance(casts, list) or not casts:
                _error("invalid_operation", "Casts must be an explicit nonempty list.")
            failures, count = [], 0
            seen = set()
            for cast in casts:
                if not isinstance(cast, dict) or set(cast) - {"column", "type", "format", "on_error"}:
                    _error("invalid_operation", "A cast contains unknown fields.")
                idx = self.index(cast.get("column"))
                if idx in seen or cast.get("type") not in (
                    "str",
                    "int",
                    "decimal",
                    "date",
                    "datetime",
                    "bool",
                ):
                    _error("invalid_operation", "Each column has one explicit supported cast.")
                seen.add(idx)
                if cast.get("format") is not None and (
                    cast["type"] not in ("date", "datetime")
                    or not isinstance(cast["format"], str)
                    or not cast["format"]
                ):
                    _error(
                        "invalid_operation", "A cast format is supported only for explicit date/time parsing."
                    )
                policy = cast.get("on_error", "raise")
                if policy not in ("raise", "null"):
                    _error("invalid_operation", "Cast error policy must be raise or null.")
                for row_id, row in enumerate(self.rows):
                    try:
                        row[idx] = _cast(row[idx], cast["type"], cast.get("format"))
                    except TabularError as error:
                        # Missing formula caches are not malformed literals and
                        # cannot be reclassified as null by a cast policy.
                        if error.code != "invalid_cast" or policy == "raise":
                            raise TabularError(
                                error.code, error.message, row=row_id, column=cast["column"]
                            ) from None
                        row[idx] = None
                        count += 1
                        if len(failures) < 100:
                            failures.append({"row": row_id, "column": cast["column"], "code": error.code})
            details.update(cast_failures=count, failures=failures, failures_complete=count == len(failures))
        elif kind in ("trim_cells", "replace_values", "fill_nulls"):
            allowed = (
                {"columns", "chars"}
                if kind == "trim_cells"
                else {"columns", "old", "new", "mode"}
                if kind == "replace_values"
                else {"columns", "value", "include_empty"}
            )
            self.fields(op, allowed)
            indices = self.indices(op.get("columns"))
            changed = 0
            if kind == "replace_values":
                if not {"old", "new"} <= set(op) or op.get("mode", "exact") not in ("exact", "substring"):
                    _error("invalid_operation", "Replacement requires old, new and a supported mode.")
                _scalar(op["old"])
                _scalar(op["new"])
            if kind == "fill_nulls":
                if "value" not in op or type(op.get("include_empty", False)) is not bool:
                    _error("invalid_operation", "Filling requires a value and explicit empty-string policy.")
                _scalar(op["value"])
            if kind == "trim_cells" and op.get("chars") is not None and not isinstance(op["chars"], str):
                _error("invalid_operation", "Trim characters must be text.")
            for row_id, row in enumerate(self.rows):
                for idx in indices:
                    value = _formula(row[idx])
                    new = value
                    if kind == "trim_cells" and value is not None:
                        if not isinstance(value, str):
                            _error(
                                "incompatible_types",
                                "Trim requires text cells.",
                                row=row_id,
                                column=self.headers[idx],
                            )
                        new = value.strip(op.get("chars"))
                    elif kind == "replace_values":
                        if op.get("mode", "exact") == "exact":
                            if _equal(value, op["old"]):
                                new = op["new"]
                        elif value is not None:
                            if not all(isinstance(v, str) for v in (value, op["old"], op["new"])):
                                _error("incompatible_types", "Substring replacement requires text.")
                            new = value.replace(op["old"], op["new"])
                    elif kind == "fill_nulls" and (value is None or op.get("include_empty") and value == ""):
                        new = op["value"]
                    changed += int(type(value) is not type(new) or value != new)
                    row[idx] = new
            details["changed_cells"] = changed
        elif kind == "filter_rows":
            self.fields(op, {"predicate"})
            predicate = self.predicate(op.get("predicate"))
            selected = []
            for i, row in enumerate(self.rows):
                try:
                    if predicate(row):
                        selected.append(i)
                except TabularError as error:
                    raise TabularError(error.code, error.message, row=i, column=error.column) from None
            self.rows = [self.rows[i] for i in selected]
            self.cells = [self.cells[i] for i in selected]
            self.origins = [self.origins[i] for i in selected]
            details["discarded_rows"] = before - len(selected)
        elif kind == "sort_rows":
            self.fields(op, {"by", "nulls"})
            by, nulls = op.get("by"), op.get("nulls", "last")
            if not isinstance(by, list) or not by or nulls not in ("first", "last"):
                _error("invalid_operation", "Sorting requires explicit keys and null placement.")
            positions = list(range(before))
            for spec in reversed(by):
                if (
                    not isinstance(spec, dict)
                    or set(spec) - {"column", "order"}
                    or spec.get("order", "asc") not in ("asc", "desc")
                ):
                    _error("invalid_operation", "A sort key requires a column and asc or desc order.")
                idx = self.index(spec.get("column"))

                def checked_value(position):
                    try:
                        return _formula(self.rows[position][idx])
                    except TabularError as error:
                        raise TabularError(
                            error.code, error.message, row=position, column=self.headers[idx]
                        ) from None

                missing = [i for i in positions if checked_value(i) is None]
                present = [i for i in positions if self.rows[i][idx] is not None]

                def compare_rows(a, b):
                    try:
                        return _compare(self.rows[a][idx], self.rows[b][idx])
                    except TabularError as error:
                        raise TabularError(
                            error.code, error.message, row=a, column=self.headers[idx]
                        ) from None

                present.sort(key=cmp_to_key(compare_rows), reverse=spec.get("order", "asc") == "desc")
                positions = missing + present if nulls == "first" else present + missing
            self.rows = [self.rows[i] for i in positions]
            self.cells = [self.cells[i] for i in positions]
            self.origins = [self.origins[i] for i in positions]
        elif kind == "derive_column":
            self.fields(op, {"name", "expression"})
            if "expression" not in op:
                _error("invalid_expression", "A derived column requires an explicit expression.")
            if (
                len(self.headers) + 1 > self.limits["max_columns"]
                or len(self.rows) * (len(self.headers) + 1) > self.limits["max_cells"]
            ):
                _error("spreadsheet_limit_exceeded", "The derived column exceeds its column or cell limit.")
            name = op.get("name")
            self._headers([name])
            if name in self.headers:
                _error("column_collision", "A derived column cannot overwrite an existing column.")
            fn, refs = self.expression(op.get("expression"))
            provenance_count = reference_count(self.cells)
            for row_id, row in enumerate(self.rows):
                traced = _TraceRow(row)
                try:
                    result = _scalar(fn(traced))
                except TabularError as error:
                    raise TabularError(error.code, error.message, row=row_id, column=name) from None
                cell = self._origins(ref for idx in traced.seen for ref in self.cells[row_id][idx])
                provenance_count += len(cell)
                self.provenance_limit(provenance_count)
                self.cells[row_id].append(cell)
                row.append(result)
            self.columns[name] = self._origins(ref for idx in refs for ref in self.columns[self.headers[idx]])
            self.headers.append(name)
            details["null_results"] = sum(row[-1] is None for row in self.rows)
        elif kind == "aggregate_rows":
            details.update(self.aggregate_table(op))
        elif kind == "pivot_table":
            details.update(self.pivot(op))
        elif kind == "unpivot_table":
            details.update(self.unpivot(op))
        elif kind == "append_rows":
            details.update(self.append(op))
        else:
            _error("invalid_operation", "This tabular operation is not supported.")
        self.check()
        self.reports.append({"op": kind, "input_rows": before, "output_rows": len(self.rows), **details})

    def aggregate_table(self, op):
        self.fields(op, {"group_by", "aggregations"})
        by = op.get("group_by", [])
        groups = self.indices(by, empty=True)
        aggregations = op.get("aggregations")
        if not isinstance(aggregations, list) or not aggregations:
            _error("invalid_operation", "Aggregations must be a nonempty list.")
        specs, names = [], list(by)
        for spec in aggregations:
            if not isinstance(spec, dict) or set(spec) - {"column", "function", "as"}:
                _error("invalid_operation", "An aggregation contains unknown fields.")
            function = spec.get("function")
            if (
                not isinstance(function, str)
                or function not in _AGGREGATES
                or function != "count"
                and not spec.get("column")
            ):
                _error("invalid_operation", "An aggregation requires a supported function and column.")
            idx = self.index(spec["column"]) if spec.get("column") else None
            name = spec.get("as") or (function + "_" + spec["column"] if idx is not None else function)
            names.append(name)
            specs.append((idx, function, name))
        self._headers(names)
        if len(names) > self.limits["max_columns"]:
            _error("spreadsheet_limit_exceeded", "Aggregation exceeds its column limit.")
        rows, cells, origins = [], [], []
        counts = {name: {"rows": 0, "non_null": 0, "null": 0} for _, _, name in specs}
        grouped = self.grouped(groups)
        if not grouped and not groups:
            grouped = [[]]
        if len(grouped) * len(names) > self.limits["max_cells"]:
            _error("spreadsheet_limit_exceeded", "Aggregation exceeds its cell limit.")
        provenance_count = 0
        for group in grouped:
            row = [self.rows[group[0]][i] for i in groups]
            cell = [self._origins(ref for r in group for ref in self.cells[r][i]) for i in groups]
            for idx, function, name in specs:
                value, non_null = self.aggregate(group, idx, function)
                row.append(value)
                cell.append(
                    self._origins(
                        ref
                        for r in group
                        for i in (range(len(self.headers)) if idx is None else [idx])
                        for ref in self.cells[r][i]
                    )
                )
                counts[name]["rows"] += len(group)
                counts[name]["non_null"] += non_null
                counts[name]["null"] += len(group) - non_null
                self.provenance_limit(provenance_count + sum(len(refs) for refs in cell))
            provenance_count += sum(len(refs) for refs in cell)
            rows.append(row)
            cells.append(cell)
            origins.append(self._origins(ref for r in group for ref in self.origins[r]))
        columns = {name: self.columns[name] for name in by}
        for idx, _, name in specs:
            columns[name] = self._origins(
                ref
                for i in (range(len(self.headers)) if idx is None else [idx])
                for ref in self.columns[self.headers[i]]
            )
        self.headers, self.rows, self.cells, self.origins, self.columns = names, rows, cells, origins, columns
        return {"aggregations": counts, "groups": len(rows)}

    def pivot(self, op):
        self.fields(op, {"index", "columns", "values", "function", "fill_value", "prefix"})
        index = op.get("index", [])
        ids = self.indices(index, empty=True)
        category, value_idx = self.index(op.get("columns")), self.index(op.get("values"))
        if category in ids or value_idx in ids or category == value_idx:
            _error("schema_mismatch", "Pivot roles must refer to distinct columns.")
        function = op.get("function", "error")
        if not isinstance(function, str) or function not in _AGGREGATES | {"error"}:
            _error("invalid_operation", "Unknown pivot aggregation.")
        prefix = op.get("prefix", "")
        if not isinstance(prefix, str):
            _error("invalid_operation", "A pivot prefix must be text.")
        if "fill_value" in op:
            _scalar(op["fill_value"])
        categories, labels = {}, []
        for row in self.rows:
            value = row[category]
            key = _typed_key(value)
            if key not in categories:
                label = prefix + ("<null>" if value is None else str(value))
                if not label or label in index or label in labels:
                    _error(
                        "column_collision",
                        "Pivot values produce ambiguous column labels; use distinct categories or a prefix.",
                    )
                categories[key] = len(labels)
                labels.append(label)
        if len(index) + len(labels) > self.limits["max_columns"]:
            _error("spreadsheet_limit_exceeded", "The pivot exceeds its column limit.")
        result_rows, result_cells, result_origins = [], [], []
        source_rows = len(self.rows)
        source_nulls = sum(row[value_idx] is None for row in self.rows)
        missing_coordinates = 0
        groups = self.grouped(ids)
        if len(groups) * (len(index) + len(labels)) > self.limits["max_cells"]:
            _error("spreadsheet_limit_exceeded", "The pivot exceeds its cell limit.")
        provenance_count = 0
        for group in groups:
            buckets = {}
            for r in group:
                buckets.setdefault(_typed_key(self.rows[r][category]), []).append(r)
            row = [self.rows[group[0]][i] for i in ids]
            cells = [self._origins(ref for r in group for ref in self.cells[r][i]) for i in ids]
            for key in categories:
                members = buckets.get(key, [])
                if function == "error" and len(members) > 1:
                    _error(
                        "duplicate_pivot_key", "Duplicate pivot coordinates require an explicit aggregation."
                    )
                if not members:
                    value = op.get("fill_value")
                    missing_coordinates += 1
                elif function == "error":
                    value = self.rows[members[0]][value_idx]
                    _formula(value)
                else:
                    value, _ = self.aggregate(members, value_idx, function)
                row.append(value)
                cells.append(
                    self._origins(ref for r in members for i in (category, value_idx) for ref in self.cells[r][i])
                )
                self.provenance_limit(provenance_count + sum(len(refs) for refs in cells))
            provenance_count += sum(len(refs) for refs in cells)
            result_rows.append(row)
            result_cells.append(cells)
            result_origins.append(self._origins(ref for r in group for ref in self.origins[r]))
        columns = {name: self.columns[name] for name in index}
        for label in labels:
            columns[label] = _unique(
                (*self.columns[self.headers[category]], *self.columns[self.headers[value_idx]])
            )
        self.headers, self.rows, self.cells = [*index, *labels], result_rows, result_cells
        self.origins, self.columns = result_origins, columns
        return {
            "groups": len(result_rows),
            "pivot_columns": labels,
            "observed_values": source_rows - source_nulls,
            "aggregation": function,
            "input_values": source_rows,
            "null_values": source_nulls,
            "missing_coordinates": missing_coordinates,
        }

    def unpivot(self, op):
        self.fields(op, {"id_columns", "value_columns", "variable_name", "value_name", "drop_nulls"})
        id_names, value_names = op.get("id_columns", []), op.get("value_columns")
        ids, values = self.indices(id_names, empty=True), self.indices(value_names)
        if set(ids) & set(values):
            _error("schema_mismatch", "Unpivot identifier and value columns must be disjoint.")
        variable, output = op.get("variable_name", "variable"), op.get("value_name", "value")
        names = [*id_names, variable, output]
        self._headers(names)
        if type(op.get("drop_nulls", False)) is not bool:
            _error("invalid_operation", "drop_nulls must be an explicit boolean.")
        size = len(self.rows) * len(values)
        produced = (
            sum(row[idx] is not None for row in self.rows for idx in values) if op.get("drop_nulls") else size
        )
        if produced > self.limits["max_rows"] or produced * len(names) > self.limits["max_cells"]:
            _error("spreadsheet_limit_exceeded", "The unpivot expansion exceeds its row or cell limit.")
        rows, cells, origins, dropped = [], [], [], 0
        provenance_count = 0
        for r, row in enumerate(self.rows):
            for idx in values:
                if row[idx] is None and op.get("drop_nulls"):
                    dropped += 1
                    continue
                rows.append([*[row[i] for i in ids], self.headers[idx], row[idx]])
                cell = [*[self.cells[r][i] for i in ids], (), self.cells[r][idx]]
                provenance_count += sum(len(refs) for refs in cell)
                self.provenance_limit(provenance_count)
                cells.append(cell)
                origins.append(self.origins[r])
        columns = {name: self.columns[name] for name in id_names}
        columns[variable] = columns[output] = self._origins(
            ref for idx in values for ref in self.columns[self.headers[idx]]
        )
        self.headers, self.rows, self.cells, self.origins, self.columns = names, rows, cells, origins, columns
        return {
            "expanded_rows": size,
            "dropped_null_values": dropped,
            "mapping": [{"variable": name, "source_column": name} for name in value_names],
        }

    def append(self, op):
        self.fields(op, {"tables", "schema"})
        tables, policy = op.get("tables"), op.get("schema", "strict")
        if (
            not isinstance(tables, list)
            or not tables
            or len(tables) > 100
            or policy not in ("strict", "union")
        ):
            _error("invalid_operation", "Append requires tables and strict or union schema policy.")
        added = 0
        for table in tables:
            if not isinstance(table, dict) or set(table) - {"headers", "rows", "source"}:
                _error("invalid_operation", "An appended table requires headers, rows and optional source.")
            source = table.get("source", f"append:{len(self.sources)}")
            if not isinstance(source, str) or not source or source in self.sources:
                _error("schema_mismatch", "Appended source identities must be distinct.")
            other = _Engine(table.get("headers"), table.get("rows"), source, self.limits)
            if policy == "strict" and set(other.headers) != set(self.headers):
                _error("schema_mismatch", "Strict append requires exactly the same named columns. "
                       "For a new worksheet, use create_sheet with headers and rows; "
                       "use schema='union' only when adding columns is intended.")
            projected_columns = len(set(self.headers) | set(other.headers))
            if (
                len(self.rows) + len(other.rows) > self.limits["max_rows"]
                or projected_columns > self.limits["max_columns"]
                or (len(self.rows) + len(other.rows)) * projected_columns > self.limits["max_cells"]
            ):
                _error("spreadsheet_limit_exceeded", "The append exceeds its row, column or cell limit.")
            self.provenance_limit(
                reference_count(self.cells)
                + reference_count(other.cells)
            )
            for column in set(self.headers) & set(other.headers):
                left, right = self.index(column), other.index(column)

                def families(rows, index):
                    return {
                        "formula" if isinstance(row[index], FormulaValue) else _family(row[index])
                        for row in rows
                        if row[index] is not None
                    }

                existing, incoming = families(self.rows, left), families(other.rows, right)
                if existing and incoming and not incoming <= existing:
                    _error(
                        "schema_mismatch",
                        "Appended columns require compatible explicit value types.",
                        column=column,
                    )
            if policy == "union":
                for column in other.headers:
                    if column not in self.headers:
                        self.headers.append(column)
                        self.columns[column] = ()
                        for row, cells in zip(self.rows, self.cells):
                            row.append(None)
                            cells.append(())
            positions = {column: i for i, column in enumerate(other.headers)}
            for row, cells, origins in zip(other.rows, other.cells, other.origins):
                self.rows.append([row[positions[c]] if c in positions else None for c in self.headers])
                self.cells.append([cells[positions[c]] if c in positions else () for c in self.headers])
                self.origins.append(origins)
            for column in other.headers:
                self.columns[column] = self._origins((*self.columns[column], *other.columns[column]))
            self.sources.update(other.sources)
            added += len(other.rows)
            self.check()
        return {"appended_rows": added, "schema_policy": policy}

    def result(self):
        used = set(ref for row in self.origins for ref in row)
        total = sum(self.sources.values())
        return TabularResult(
            self.headers,
            self.rows,
            self.origins,
            self.columns,
            self.cells,
            {
                "source_rows": dict(self.sources),
                "input_rows": next(iter(self.sources.values())),
                "output_rows": len(self.rows),
                "output_columns": len(self.headers),
                "contributing_source_rows": len(used),
                "discarded_source_rows": total - len(used),
                "null_cells": sum(value is None for row in self.rows for value in row),
                "decimal_division_minimum_precision": 50,
                "operations": self.reports,
            },
        )


def apply_operations(headers, rows, operations, *, source="input", limits=None):
    """Apply a complete batch atomically to copies, returning typed data and lineage.

    No expression string is executed. Invalid casts stop the batch unless the
    cast explicitly requests on_error='null', whose failures are counted/reported.
    Decimal sums/products preserve required precision; recurring division/averages
    use at least 50 significant digits. Floating/Decimal arithmetic requires casts.
    """
    engine = _Engine(headers, rows, source, limits)
    if not isinstance(operations, list) or len(operations) > engine.limits["max_operations"]:
        _error("spreadsheet_limit_exceeded", "The batch exceeds its operation limit.")
    for index, operation in enumerate(operations):
        try:
            engine.apply(operation)
        except TabularError as error:
            error.operation_index = index
            raise
    return engine.result()
