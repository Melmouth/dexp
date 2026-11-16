"""Real typed transformations: no workbook, client source, model or filesystem IO."""

from datetime import date, datetime, timezone
from decimal import Decimal, getcontext

import pytest

from harness.spreadsheets.tabular import (
    CellOrigin,
    ColumnOrigin,
    FormulaValue,
    RowOrigin,
    TabularError,
    apply_operations,
)


def transform(headers, rows, *ops, **kwargs):
    return apply_operations(headers, rows, list(ops), **kwargs)


def failure(code, headers, rows, *ops, **kwargs):
    with pytest.raises(TabularError) as caught:
        transform(headers, rows, *ops, **kwargs)
    assert caught.value.code == code
    return caught.value


def test_selection_and_reordering_preserve_identifiers_cells_and_original_inputs():
    headers, rows = ["id", "amount", "note"], [["001", Decimal("12.30"), " A "], ["010", None, "B"]]
    result = transform(
        headers,
        rows,
        {"op": "select_columns", "columns": ["amount", "id"]},
        {"op": "reorder_columns", "columns": ["id", "amount"]},
        source="sheet:Achats",
    )
    assert result.headers == ["id", "amount"]
    assert result.rows == [["001", Decimal("12.30")], ["010", None]]
    assert result.cell_origins[1][0] == (CellOrigin("sheet:Achats", 1, "id"),)
    assert result.column_origins["amount"] == (ColumnOrigin("sheet:Achats", "amount"),)
    assert result.report["discarded_source_rows"] == 0
    assert rows == [["001", Decimal("12.30"), " A "], ["010", None, "B"]]
    assert headers == ["id", "amount", "note"]
    failure("schema_mismatch", headers, rows, {"op": "reorder_columns", "columns": ["id"]})


@pytest.mark.parametrize(
    "kind,value,expected",
    [
        ("str", "001", "001"),
        ("int", "001", 1),
        ("int", "-12", -12),
        ("int", Decimal("4.0"), 4),
        ("decimal", "123456789012345678901234567890.001", Decimal("123456789012345678901234567890.001")),
        ("decimal", 0.1, Decimal("0.1")),
        ("bool", "FALSE", False),
        ("bool", 1, True),
        ("date", "2026-11-11", date(2026, 11, 11)),
        ("datetime", "2026-11-11T13:00:00+00:00", datetime(2026, 11, 11, 13, tzinfo=timezone.utc)),
        ("str", date(2026, 11, 11), "2026-11-11"),
        ("decimal", None, None),
    ],
)
def test_casts_are_explicit_and_preserve_supported_precision(kind, value, expected):
    result = transform(
        ["value"], [[value]], {"op": "cast_columns", "casts": [{"column": "value", "type": kind}]}
    )
    actual = result.rows[0][0]
    assert actual == expected and type(actual) is type(expected)


@pytest.mark.parametrize(
    "kind,value",
    [
        ("int", "1.5"),
        ("int", True),
        ("decimal", "1,23"),
        ("int", " 01 "),
        ("bool", "yes"),
        ("date", "20261111"),
        ("decimal", "NaN"),
        ("date", datetime(2026, 1, 1)),
    ],
)
def test_invalid_casts_stop_without_mutating_input_and_are_localized(kind, value):
    rows = [[value]]
    error = failure(
        "invalid_cast", ["value"], rows, {"op": "cast_columns", "casts": [{"column": "value", "type": kind}]}
    )
    assert error.row == 0 and error.column == "value"
    assert rows == [[value]]


def test_cast_null_policy_is_explicit_counted_and_does_not_hide_formula_caches():
    result = transform(
        ["v"],
        [["1"], ["bad"], [None], ["2"], ["bad2"]],
        {"op": "cast_columns", "casts": [{"column": "v", "type": "int", "on_error": "null"}]},
    )
    assert result.rows == [[1], [None], [None], [2], [None]]
    report = result.report["operations"][0]
    assert report["cast_failures"] == 2 and report["failures_complete"]
    assert report["failures"] == [
        {"row": 1, "column": "v", "code": "invalid_cast"},
        {"row": 4, "column": "v", "code": "invalid_cast"},
    ]
    failure(
        "uncalculated_formula",
        ["v"],
        [[FormulaValue("=A1")]],
        {"op": "cast_columns", "casts": [{"column": "v", "type": "decimal", "on_error": "null"}]},
    )


def test_custom_date_format_is_explicit_and_invalid_calendars_fail():
    result = transform(
        ["v"],
        [["11/02/2026"]],
        {"op": "cast_columns", "casts": [{"column": "v", "type": "date", "format": "%d/%m/%Y"}]},
    )
    assert result.rows == [[date(2026, 2, 11)]]
    failure(
        "invalid_cast",
        ["v"],
        [["2026-02-30"]],
        {"op": "cast_columns", "casts": [{"column": "v", "type": "date"}]},
    )


def test_cleaning_does_not_equate_missing_empty_zero_false_and_identifiers():
    result = transform(
        ["text", "v"],
        [[" A B ", None], [" 001 ", ""], [None, 0], ["", False]],
        {"op": "trim_cells", "columns": ["text"]},
        {"op": "replace_values", "columns": ["text"], "old": " ", "new": "-", "mode": "substring"},
        {"op": "fill_nulls", "columns": ["v"], "value": 9},
        {"op": "replace_values", "columns": ["v"], "old": False, "new": "false-flag"},
    )
    assert result.rows == [["A-B", 9], ["001", ""], [None, 0], ["", "false-flag"]]
    assert [op["changed_cells"] for op in result.report["operations"]] == [2, 1, 1, 1]
    included = transform(
        ["v"],
        [[None], [""], [0], [False]],
        {"op": "fill_nulls", "columns": ["v"], "value": "missing", "include_empty": True},
    )
    assert included.rows == [["missing"], ["missing"], [0], [False]]


def test_filter_and_stable_multikey_sort_preserve_types_and_exact_removed_origins():
    result = transform(
        ["id", "n", "label"],
        [["001", 2, "first"], ["010", 1, "other"], ["002", 2, "last"], ["003", None, "missing"]],
        {
            "op": "filter_rows",
            "predicate": {
                "and": [
                    {"column": "id", "operator": "neq", "value": "010"},
                    {"column": "n", "operator": "is_not_empty"},
                ]
            },
        },
        {"op": "sort_rows", "by": [{"column": "n", "order": "desc"}]},
    )
    assert result.rows == [["001", 2, "first"], ["002", 2, "last"]]
    assert result.row_origins == [(RowOrigin("input", 0),), (RowOrigin("input", 2),)]
    assert result.report["discarded_source_rows"] == 2
    assert result.report["operations"][0]["discarded_rows"] == 2
    numeric_ids = transform(["id"], [["2"], ["10"], ["001"]], {"op": "sort_rows", "by": [{"column": "id"}]})
    assert numeric_ids.rows == [["001"], ["10"], ["2"]]
    nulls = transform(
        ["n"], [[None], [2], [1], [None]], {"op": "sort_rows", "by": [{"column": "n", "order": "desc"}]}
    )
    assert nulls.rows == [[2], [1], [None], [None]]


@pytest.mark.parametrize("operator,expected", [("eq", 1), ("in", 1), ("ne", 2)])
def test_bool_integer_and_text_are_distinct_in_filters(operator, expected):
    result = transform(
        ["v"],
        [[True], [1], ["1"]],
        {
            "op": "filter_rows",
            "predicate": {"column": "v", "operator": operator, "value": [1] if operator == "in" else 1},
        },
    )
    assert len(result.rows) == expected
    if operator != "ne":
        assert type(result.rows[0][0]) is int


def test_aggregates_keep_decimal_precision_null_denominators_and_group_identity():
    large = Decimal("123456789012345678901234567890.12345678901234567890")
    result = transform(
        ["group", "amount"],
        [["001", large], ["001", Decimal("0.00000000000000000001")], ["001", None], ["010", None]],
        {
            "op": "aggregate_rows",
            "group_by": ["group"],
            "aggregations": [
                {"column": "amount", "function": "sum", "as": "total"},
                {"function": "count", "as": "rows"},
                {"column": "amount", "function": "count_values", "as": "measured"},
            ],
        },
    )
    assert result.rows == [
        ["001", Decimal("123456789012345678901234567890.12345678901234567891"), 3, 2],
        ["010", None, 1, 0],
    ]
    assert result.report["operations"][0]["aggregations"]["total"] == {"rows": 4, "non_null": 2, "null": 2}
    assert len(result.cell_origins[0][1]) == 3
    assert len(result.row_origins[0]) == 3
    assert getcontext().prec == 28
    failure(
        "incompatible_types",
        ["amount"],
        [["12.30"]],
        {"op": "aggregate_rows", "aggregations": [{"column": "amount", "function": "sum"}]},
    )
    averaged = transform(
        ["v"],
        [[1], [2], [None]],
        {"op": "aggregate_rows", "aggregations": [{"column": "v", "function": "avg"}]},
    )
    assert averaged.rows == [[Decimal("1.5")]]
    float_sum = transform(
        ["v"],
        [[1e16], [1.0], [-1e16]],
        {"op": "aggregate_rows", "aggregations": [{"column": "v", "function": "sum"}]},
    )
    assert float_sum.rows == [[1.0]]


def test_empty_global_aggregate_and_typed_group_keys_have_explicit_semantics():
    result = transform(
        ["v"],
        [],
        {
            "op": "aggregate_rows",
            "aggregations": [
                {"column": "v", "function": "sum", "as": "total"},
                {"function": "count", "as": "rows"},
            ],
        },
    )
    assert result.rows == [[None, 0]]
    result = transform(
        ["key"],
        [[True], [1], ["1"]],
        {"op": "aggregate_rows", "group_by": ["key"], "aggregations": [{"function": "count", "as": "n"}]},
    )
    assert len(result.rows) == 3


def test_conditional_derived_columns_are_lazy_typed_and_keep_dependency_provenance():
    result = transform(
        ["amount", "qty"],
        [[Decimal("12.30"), 2], [None, 0]],
        {
            "op": "derive_column",
            "name": "unit",
            "expression": {
                "op": "if",
                "condition": {"column": "qty", "operator": "eq", "value": 0},
                "then": None,
                "else": {"op": "divide", "args": [{"column": "amount"}, {"column": "qty"}]},
            },
        },
    )
    assert result.rows == [[Decimal("12.30"), 2, Decimal("6.15")], [None, 0, None]]
    assert set(result.column_origins["unit"]) == {
        ColumnOrigin("input", "qty"),
        ColumnOrigin("input", "amount"),
    }
    assert set(result.cell_origins[0][-1]) == {
        CellOrigin("input", 0, "qty"),
        CellOrigin("input", 0, "amount"),
    }
    assert result.cell_origins[1][-1] == (CellOrigin("input", 1, "qty"),)
    failure(
        "calculation_error",
        ["v"],
        [[0]],
        {"op": "derive_column", "name": "bad", "expression": {"op": "divide", "args": [1, {"column": "v"}]}},
    )
    failure(
        "invalid_expression",
        ["v"],
        [[1]],
        {"op": "derive_column", "name": "bad", "expression": {"op": "eval", "args": ['__import__("os")']}},
    )
    literal = transform(
        ["v"], [[1]], {"op": "derive_column", "name": "text", "expression": '__import__("os")'}
    )
    assert literal.rows == [[1, '__import__("os")']]


def test_case_concat_coalesce_and_explicit_rounding_are_operational():
    result = transform(
        ["v", "name"],
        [[Decimal("1.235"), None], [Decimal("-2"), " A "]],
        {
            "op": "derive_column",
            "name": "rounded",
            "expression": {"op": "round", "args": [{"column": "v"}], "digits": 2},
        },
        {
            "op": "derive_column",
            "name": "kind",
            "expression": {
                "op": "case",
                "branches": [{"when": {"column": "v", "operator": "lt", "value": 0}, "then": "negative"}],
                "else": "positive",
            },
        },
        {
            "op": "derive_column",
            "name": "label",
            "expression": {
                "op": "concat",
                "args": ["name:", {"op": "coalesce", "args": [{"column": "name"}, "unknown"]}],
            },
        },
    )
    assert result.rows == [
        [Decimal("1.235"), None, Decimal("1.24"), "positive", "name:unknown"],
        [Decimal("-2"), " A ", Decimal("-2.00"), "negative", "name: A "],
    ]


def test_pivot_refuses_ambiguous_duplicates_then_aggregates_explicitly_and_retains_origins():
    headers = ["id", "period", "amount"]
    rows = [
        ["001", "Jan", Decimal("1.1")],
        ["001", "Jan", Decimal("2.2")],
        ["001", "Feb", None],
        ["002", "Feb", Decimal("5")],
    ]
    operation = {"op": "pivot_table", "index": ["id"], "columns": "period", "values": "amount"}
    failure("duplicate_pivot_key", headers, rows, operation)
    result = transform(headers, rows, {**operation, "function": "sum"})
    assert result.headers == ["id", "Jan", "Feb"]
    assert result.rows == [["001", Decimal("3.3"), None], ["002", None, Decimal("5")]]
    assert set(result.cell_origins[0][1]) == {
        CellOrigin("input", r, c) for r in (0, 1) for c in ("period", "amount")
    }
    assert result.report["operations"][0]["null_values"] == 1
    assert result.report["discarded_source_rows"] == 0
    failure("column_collision", headers, [["001", 1, 1], ["002", "1", 2]], operation)


def test_unpivot_has_exact_expansion_mapping_null_policy_and_cells():
    result = transform(
        ["id", "Jan", "Feb"],
        [["001", Decimal("1"), None]],
        {"op": "unpivot_table", "id_columns": ["id"], "value_columns": ["Jan", "Feb"], "drop_nulls": True},
    )
    assert result.headers == ["id", "variable", "value"]
    assert result.rows == [["001", "Jan", Decimal("1")]]
    assert result.cell_origins[0] == [(CellOrigin("input", 0, "id"),), (), (CellOrigin("input", 0, "Jan"),)]
    assert result.report["operations"][0]["dropped_null_values"] == 1
    assert result.report["operations"][0]["mapping"] == [
        {"variable": "Jan", "source_column": "Jan"},
        {"variable": "Feb", "source_column": "Feb"},
    ]
    assert result.report["contributing_source_rows"] == 1


def test_consolidation_reorders_named_columns_validates_types_and_explicitly_unions_schema():
    result = transform(
        ["id", "amount"],
        [["001", Decimal("1.2")]],
        {
            "op": "append_rows",
            "tables": [{"source": "second", "headers": ["amount", "id"], "rows": [[Decimal("2.3"), "002"]]}],
        },
    )
    assert result.rows == [["001", Decimal("1.2")], ["002", Decimal("2.3")]]
    assert result.cell_origins[1][0] == (CellOrigin("second", 0, "id"),)
    assert result.report["source_rows"] == {"input": 1, "second": 1}
    assert result.report["operations"][0]["appended_rows"] == 1
    failure(
        "schema_mismatch",
        ["id"],
        [["001"]],
        {"op": "append_rows", "tables": [{"headers": ["id"], "rows": [[1]]}]},
    )
    union = transform(
        ["id"],
        [["001"]],
        {
            "op": "append_rows",
            "schema": "union",
            "tables": [{"headers": ["id", "amount"], "rows": [["002", Decimal("3")]]}],
        },
    )
    assert union.rows == [["001", None], ["002", Decimal("3")]]
    assert union.cell_origins[0][1] == ()
    failure(
        "schema_mismatch",
        ["id"],
        [["001"]],
        {"op": "append_rows", "tables": [{"source": "input", "headers": ["id"], "rows": [["002"]]}]},
    )


def test_uncalculated_formulas_are_structurally_preserved_but_never_claimed_as_values():
    formula = FormulaValue("=A2*2")
    result = transform(["v", "id"], [[formula, "001"]], {"op": "select_columns", "columns": ["id", "v"]})
    assert result.rows == [["001", formula]]
    for operation in [
        {"op": "filter_rows", "predicate": {"column": "v", "operator": "is_null"}},
        {"op": "sort_rows", "by": [{"column": "v"}]},
        {"op": "aggregate_rows", "aggregations": [{"column": "v", "function": "sum"}]},
        {
            "op": "derive_column",
            "name": "calculated",
            "expression": {"op": "add", "args": [{"column": "v"}, 1]},
        },
    ]:
        failure("uncalculated_formula", ["v"], [[formula]], operation)


@pytest.mark.parametrize(
    "headers,rows,code",
    [
        (["id", "id"], [[1, 2]], "invalid_table"),
        (["id"], [[1, 2]], "invalid_table"),
        (["v"], [[float("nan")]], "invalid_table"),
        (["v"], [[Decimal("Infinity")]], "invalid_table"),
        (["v"], [[{}]], "invalid_table"),
    ],
)
def test_malformed_tables_do_not_enter_transformations(headers, rows, code):
    failure(code, headers, rows)


def test_limits_are_enforced_before_expansions_and_expressions_are_bounded():
    failure("spreadsheet_limit_exceeded", ["id"], [[1], [2]], limits={"max_rows": 1})
    failure(
        "spreadsheet_limit_exceeded",
        ["id", "A", "B"],
        [[1, 2, 3]],
        {"op": "unpivot_table", "id_columns": ["id"], "value_columns": ["A", "B"]},
        limits={"max_cells": 5},
    )
    expression = {"column": "id"}
    for _ in range(20):
        expression = {"op": "abs", "args": [expression]}
    failure(
        "spreadsheet_limit_exceeded",
        ["id"],
        [[1]],
        {"op": "derive_column", "name": "deep", "expression": expression},
    )
    failure(
        "invalid_operation", ["id"], [[1]], {"op": "select_columns", "columns": ["id"], "python": "print(1)"}
    )
    failure(
        "incompatible_types",
        ["v"],
        [[Decimal("1")], [1.0]],
        {"op": "aggregate_rows", "aggregations": [{"column": "v", "function": "sum"}]},
    )


def test_combined_pipeline_partitions_inputs_and_exposes_exact_denominators():
    result = transform(
        ["id", "region", "amount"],
        [["001", " Est ", "1.20"], ["002", "Est", "bad"], ["003", "Ouest", "2.30"]],
        {"op": "trim_cells", "columns": ["region"]},
        {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal", "on_error": "null"}]},
        {"op": "filter_rows", "predicate": {"column": "region", "operator": "eq", "value": "Est"}},
        {
            "op": "aggregate_rows",
            "group_by": ["region"],
            "aggregations": [
                {"column": "amount", "function": "sum", "as": "amount"},
                {"function": "count", "as": "rows"},
            ],
        },
    )
    assert result.rows == [["Est", Decimal("1.20"), 2]]
    assert result.report["contributing_source_rows"] == 2
    assert result.report["discarded_source_rows"] == 1
    assert result.report["operations"][1]["cast_failures"] == 1
    assert result.report["operations"][-1]["aggregations"]["amount"] == {"rows": 2, "non_null": 1, "null": 1}


def test_pivot_missing_coordinates_and_null_denominators_are_not_zero():
    result = transform(
        ["id", "period", "v"],
        [["001", "A", None], ["002", "B", 4]],
        {"op": "pivot_table", "index": ["id"], "columns": "period", "values": "v", "function": "count"},
    )
    assert result.rows == [["001", 1, None], ["002", None, 1]]
    report = result.report["operations"][0]
    assert report["input_values"] == 2 and report["observed_values"] == 1
    assert report["null_values"] == 1 and report["missing_coordinates"] == 2
    failure(
        "column_collision",
        ["id", "period", "v"],
        [["001", None, 1], ["002", "<null>", 2]],
        {"op": "pivot_table", "index": ["id"], "columns": "period", "values": "v"},
    )


def test_unpivot_preflights_actual_non_null_expansion_and_accounts_fully_dropped_rows():
    result = transform(
        ["id", "A", "B"],
        [["001", None, None], ["002", None, 2]],
        {"op": "unpivot_table", "id_columns": ["id"], "value_columns": ["A", "B"], "drop_nulls": True},
        limits={"max_rows": 2},
    )
    assert result.rows == [["002", "B", 2]]
    assert result.report["discarded_source_rows"] == 1
    assert result.report["operations"][0]["expanded_rows"] == 4
    assert result.report["operations"][0]["dropped_null_values"] == 3


def test_cast_failure_details_are_bounded_but_failure_counts_are_exact():
    result = transform(
        ["v"],
        [["bad"]] * 120,
        {"op": "cast_columns", "casts": [{"column": "v", "type": "decimal", "on_error": "null"}]},
    )
    report = result.report["operations"][0]
    assert report["cast_failures"] == 120 and len(report["failures"]) == 100
    assert report["failures_complete"] is False
    assert result.report["null_cells"] == 120


@pytest.mark.parametrize(
    "operation,code",
    [
        ({"op": []}, "invalid_operation"),
        ({"op": "derive_column", "name": "missing"}, "invalid_expression"),
        ({"op": "filter_rows", "predicate": {"column": "v", "operator": []}}, "invalid_expression"),
        ({"op": "aggregate_rows", "aggregations": [{"function": []}]}, "invalid_operation"),
        (
            {"op": "cast_columns", "casts": [{"column": "v", "type": "int", "format": "%Y"}]},
            "invalid_operation",
        ),
        (
            {
                "op": "derive_column",
                "name": "round",
                "expression": {"op": "round", "args": [1], "digits": True},
            },
            "invalid_expression",
        ),
        ({"op": "append_rows", "tables": [{"source": [], "headers": ["v"], "rows": []}]}, "schema_mismatch"),
    ],
)
def test_adversarial_operations_raise_named_errors_instead_of_python_type_failures(operation, code):
    failure(code, ["v"], [[1]], operation)


def test_typed_append_and_all_expansion_limits_are_checked():
    failure(
        "schema_mismatch",
        ["v"],
        [[True]],
        {"op": "append_rows", "tables": [{"headers": ["v"], "rows": [[1]]}]},
    )
    failure(
        "spreadsheet_limit_exceeded",
        ["v"],
        [[1]],
        {"op": "append_rows", "tables": [{"headers": ["v"], "rows": [[2], [3]]}]},
        limits={"max_rows": 2},
    )
    failure(
        "spreadsheet_limit_exceeded",
        ["id", "period", "v"],
        [[1, "A", 1], [2, "B", 2], [3, "C", 3]],
        {"op": "pivot_table", "index": ["id"], "columns": "period", "values": "v"},
        limits={"max_cells": 10},
    )
    failure(
        "spreadsheet_limit_exceeded",
        ["v"],
        [[1], [2]],
        {
            "op": "aggregate_rows",
            "aggregations": [
                {"column": "v", "function": "sum", "as": "one"},
                {"column": "v", "function": "sum", "as": "two"},
            ],
        },
        limits={"max_provenance_refs": 3},
    )


def test_failed_batch_never_modifies_operations_or_inputs():
    operations = [
        {"op": "trim_cells", "columns": ["v"]},
        {"op": "cast_columns", "casts": [{"column": "v", "type": "int"}]},
    ]
    rows = [[" bad "]]
    with pytest.raises(TabularError):
        apply_operations(["v"], rows, operations)
    assert rows == [[" bad "]]
    assert operations[0] == {"op": "trim_cells", "columns": ["v"]}
    assert operations[1] == {"op": "cast_columns", "casts": [{"column": "v", "type": "int"}]}


def test_arithmetic_overflow_and_textual_numbers_fail_explicitly_without_null_fallback():
    failure(
        "calculation_error",
        ["v"],
        [[1e308]],
        {
            "op": "derive_column",
            "name": "large",
            "expression": {"op": "multiply", "args": [{"column": "v"}, 2]},
        },
    )
    failure(
        "incompatible_types",
        ["v"],
        [["001"]],
        {"op": "derive_column", "name": "n", "expression": {"op": "add", "args": [{"column": "v"}, 1]}},
    )
    result = transform(
        ["v"],
        [[0], [False], [""], [None]],
        {
            "op": "derive_column",
            "name": "value",
            "expression": {"op": "coalesce", "args": [{"column": "v"}, "fallback"]},
        },
    )
    assert result.rows == [[0, 0], [False, False], ["", ""], [None, "fallback"]]
