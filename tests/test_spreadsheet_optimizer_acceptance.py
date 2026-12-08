"""Independent end-to-end recipes for bounded spreadsheet plan optimization."""

from collections import defaultdict
from decimal import Decimal
import hashlib
import json
import sys
from time import perf_counter

import openpyxl
import pytest

from harness.files.service import call
from harness.spreadsheets import SpreadsheetError, execute_plan


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _save(path, headers, rows, *, title="Detail"):
    book = openpyxl.Workbook(write_only=True)
    sheet = book.create_sheet(title)
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    book.save(path)
    book.close()


def _dashboard_plan():
    operations = [
        {"op": "rename_sheet", "sheet": "Raw", "name": "Detail"},
        {"op": "cast_columns", "sheet": "Detail", "casts": [
            {"column": "amount", "type": "decimal"}, {"column": "units", "type": "int"},
            {"column": "rate", "type": "decimal"}, {"column": "fee", "type": "decimal"}]},
    ]
    for index in range(6):
        name = f"Summary {index}"
        operations.extend([
            {"op": "copy_sheet", "sheet": "Detail", "name": name, "values_only": True},
            {"op": "filter_rows", "sheet": name,
             "predicate": {"column": "segment", "operator": "eq", "value": f"S{index}"}},
            {"op": "aggregate_rows", "sheet": name, "group_by": ["team"], "aggregations": [
                {"column": "amount", "function": "sum", "as": "Amount"},
                {"column": "units", "function": "sum", "as": "Units"},
                {"column": "rate", "function": "avg", "as": "Rate"},
                {"column": "fee", "function": "sum", "as": "Fee"},
                {"function": "count", "as": "Lines"},
                {"column": "id", "function": "first", "as": "First"},
                {"column": "id", "function": "last", "as": "Last"},
                {"column": "amount", "function": "count_values", "as": "Known amounts"}]},
            {"op": "sort_rows", "sheet": name, "by": [{"column": "team", "order": "asc"}]},
            {"op": "apply_style", "sheet": name, "theme": "bleu"},
            {"op": "format_cells", "sheet": name, "range": "B2:E6", "number_format": "0.00"},
            {"op": "add_chart", "sheet": name, "category_column": "team", "value_columns": ["Amount"],
             "anchor": "K2", "title": "Amounts by team"},
        ])
    operations.extend([
        {"op": "create_sheet", "name": "Read me", "headers": ["Item", "Meaning"],
         "rows": [["Scope", "All source rows remain in Detail"], ["Amounts", "Nulls remain unknown"]]},
        {"op": "apply_style", "sheet": "Read me", "theme": "bleu"},
        {"op": "set_column_width", "sheet": "Read me", "columns": ["Meaning"], "width": 48},
        {"op": "apply_style", "sheet": "Detail", "theme": "bleu", "autofit": False},
        {"op": "format_cells", "sheet": "Detail", "range": "D2:G19532", "number_format": "0.00"},
        {"op": "autofilter", "sheet": "Detail", "enabled": True},
        {"op": "freeze_panes", "sheet": "Detail", "cell": "D2"},
        {"op": "reorder_sheet", "sheet": "Read me", "index": 0},
        {"op": "set_column_width", "sheet": "Detail", "columns": ["id"], "width": 18},
    ])
    assert len(operations) == 53
    return operations


@pytest.mark.skipif(sys.platform != "linux", reason="The real document worker is qualified under Linux RLIMIT_AS")
def test_full_dashboard_plan_through_file_service_preserves_every_row_under_worker_limits(tmp_path, record_property):
    """Run the actual file_write -> isolated CLI path, including its 60 s timeout."""
    row_count = 19_531
    headers = ["id", "team", "segment", "amount", "units", "rate", "fee",
               *[f"extra_{column}" for column in range(15)]]
    source, target = tmp_path / "detail.xlsx", tmp_path / "dashboard.xlsx"
    expected = defaultdict(list)

    def rows():
        for index in range(row_count):
            amount = None if index % 13 == 0 else Decimal(index % 101 + 1) / 100
            fee = Decimal(index % 9) + Decimal("0.25")
            item = [f"{index:012d}", f"T{index % 5}", f"S{index % 6}",
                    str(amount) if amount is not None else None,
                    str(index % 7 + 1), "0.20", str(fee),
                    *[f"value-{column}-{index % 31}" for column in range(15)]]
            expected[(index % 6, index % 5)].append((item[0], amount, index % 7 + 1, fee))
            yield item

    _save(source, headers, rows(), title="Raw")
    original = _digest(source)
    plan = _dashboard_plan()
    start = perf_counter()
    result = call("file_write", {"path": str(source), "output": str(target),
        "ops_json": json.dumps(plan), "semantics": "typed-v1"}, tmp_path)
    record_property("whole_file_service_seconds", round(perf_counter() - start, 4))
    assert result.ok, result.error
    assert result.data["meta"]["serialized_verification"] == "passed"
    assert result.data["meta"]["executed_operations"] == plan
    assert result.data["source_files"][0]["sha256"] == original
    assert _digest(source) == original

    book = openpyxl.load_workbook(target, data_only=False)
    try:
        assert book.sheetnames == ["Read me", "Detail", *[f"Summary {index}" for index in range(6)]]
        detail = book["Detail"]
        assert detail.max_row == row_count + 1 and detail.max_column == 22
        assert detail.freeze_panes == "D2" and detail.auto_filter.ref == "A1:V19532"
        assert detail.column_dimensions["A"].width == 18
        for index, values in enumerate(detail.iter_rows(min_row=2, values_only=True)):
            assert values[0] == f"{index:012d}"
            assert values[1:3] == (f"T{index % 5}", f"S{index % 6}")
            assert (None if values[3] is None else Decimal(str(values[3]))) == (
                None if index % 13 == 0 else Decimal(index % 101 + 1) / 100)
            assert values[4] == index % 7 + 1
            assert Decimal(str(values[5])) == Decimal("0.2")
            assert Decimal(str(values[6])) == Decimal(index % 9) + Decimal("0.25")
            assert values[7:] == tuple(f"value-{column}-{index % 31}" for column in range(15))
        for index in range(6):
            summary = book[f"Summary {index}"]
            assert len(summary._charts) == 1 and summary["A1"].font.bold
            chart = summary._charts[0]
            assert len(chart.ser) == 1
            series = chart.ser[0]
            assert series.cat.numRef.f == f"'Summary {index}'!$A$2:$A$6"
            assert series.val.numRef.f == f"'Summary {index}'!$B$2:$B$6"
            assert series.tx.strRef.f == f"'Summary {index}'!B1"
            assert chart.anchor._from.col == 10 and chart.anchor._from.row == 1
            values = list(summary.values)
            assert values[0] == ("team", "Amount", "Units", "Rate", "Fee", "Lines", "First", "Last", "Known amounts")
            for team, row in enumerate(values[1:]):
                members = expected[(index, team)]
                assert row[0] == f"T{team}"
                assert Decimal(str(row[1])) == sum((r[1] for r in members if r[1] is not None), Decimal(0))
                assert row[2] == sum(r[2] for r in members)
                assert Decimal(str(row[3])) == Decimal("0.2")
                assert Decimal(str(row[4])) == sum((r[3] for r in members), Decimal(0))
                assert row[5:] == (len(members), members[0][0], members[-1][0],
                                   sum(r[1] is not None for r in members))
            assert len(values) == 6
    finally:
        book.close()


def test_cast_failure_before_filtered_row_is_not_removed_by_branch_optimization(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "target.xlsx"
    _save(source, ["keep", "amount"], [[False, "not a number"], [True, "1.20"]])
    original = _digest(source)
    target.write_bytes(b"existing published document")
    with pytest.raises(SpreadsheetError) as caught:
        execute_plan(source, target, [
            {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]},
            {"op": "copy_sheet", "name": "Summary", "values_only": True},
            {"op": "filter_rows", "predicate": {"column": "keep", "operator": "eq", "value": True}},
            {"op": "aggregate_rows", "aggregations": [{"column": "amount", "function": "sum", "as": "Total"}]},
        ], semantics="typed-v1")
    assert caught.value.code == "invalid_cast"
    assert "Opération 1" in caught.value.message
    assert target.read_bytes() == b"existing published document" and _digest(source) == original


def test_source_formula_without_cached_value_cannot_be_aggregated_as_text(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "target.xlsx"
    _save(source, ["group", "amount"], [["A", "=1+1"], ["A", 2]])
    original = _digest(source)
    with pytest.raises(SpreadsheetError) as caught:
        execute_plan(source, target, [
            {"op": "copy_sheet", "name": "Summary", "values_only": True},
            {"op": "aggregate_rows", "group_by": ["group"],
             "aggregations": [{"column": "amount", "function": "sum", "as": "Total"}]},
        ], semantics="typed-v1")
    assert caught.value.code == "formula_value_required"
    assert not target.exists() and _digest(source) == original


@pytest.mark.parametrize("group_by", [[], ["group"]])
def test_empty_filtered_summary_keeps_count_and_null_semantics(tmp_path, group_by):
    source, target = tmp_path / "source.xlsx", tmp_path / "target.xlsx"
    _save(source, ["group", "amount"], [["A", 1], ["B", None]])
    result = execute_plan(source, target, [
        {"op": "copy_sheet", "name": "Summary", "values_only": True},
        {"op": "filter_rows", "predicate": {"column": "group", "operator": "eq", "value": "missing"}},
        {"op": "aggregate_rows", "group_by": group_by, "aggregations": [
            {"column": "amount", "function": "sum", "as": "Total"},
            {"function": "count", "as": "Lines"}]},
    ], semantics="typed-v1")
    assert result["serialized_verification"] == "passed"
    book = openpyxl.load_workbook(target)
    try:
        expected = [("group", "Total", "Lines")] if group_by else [("Total", "Lines"), (None, 0)]
        assert list(book["Summary"].values) == expected
        assert list(book["Detail"].values) == [("group", "amount"), ("A", 1), ("B", None)]
    finally:
        book.close()


def test_final_summary_cells_still_count_against_workbook_limit(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "target.xlsx"
    _save(source, ["group", "amount"], [["A", 1], ["B", 2]])
    target.write_bytes(b"prior result")
    with pytest.raises(SpreadsheetError) as caught:
        execute_plan(source, target, [
            {"op": "copy_sheet", "name": "Summary", "values_only": True},
            {"op": "aggregate_rows", "group_by": ["group"],
             "aggregations": [{"column": "amount", "function": "sum", "as": "Total"}]},
        ], semantics="typed-v1", limits={"max_cells": 10})
    assert caught.value.code == "workbook_cell_limit"
    assert target.read_bytes() == b"prior result"


def test_source_mutation_between_summaries_is_visible_only_to_later_branch(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "target.xlsx"
    _save(source, ["group", "amount"], [["A", 1], ["A", 2]])
    original = _digest(source)
    aggregate = {"op": "aggregate_rows", "group_by": ["group"],
                 "aggregations": [{"column": "amount", "function": "sum", "as": "Total"}]}
    execute_plan(source, target, [
        {"op": "copy_sheet", "sheet": "Detail", "name": "Earlier", "values_only": True},
        dict(aggregate, sheet="Earlier"),
        {"op": "set_cell", "sheet": "Detail", "row": 0, "column": "amount", "value": 100},
        {"op": "copy_sheet", "sheet": "Detail", "name": "Later", "values_only": True},
        dict(aggregate, sheet="Later"),
    ], semantics="typed-v1")
    book = openpyxl.load_workbook(target)
    try:
        assert list(book["Earlier"].values) == [("group", "Total"), ("A", 3)]
        assert list(book["Later"].values) == [("group", "Total"), ("A", 102)]
        assert list(book["Detail"].values) == [("group", "amount"), ("A", 100), ("A", 2)]
    finally:
        book.close()
    assert _digest(source) == original


def test_copy_consumed_before_aggregation_keeps_its_unaggregated_values(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "target.xlsx"
    _save(source, ["group", "amount"], [["A", 1], ["A", 2]])
    execute_plan(source, target, [
        {"op": "copy_sheet", "sheet": "Detail", "name": "Stage", "values_only": True},
        {"op": "copy_sheet", "sheet": "Stage", "name": "Kept", "values_only": True},
        {"op": "aggregate_rows", "sheet": "Stage", "group_by": ["group"],
         "aggregations": [{"column": "amount", "function": "sum", "as": "Total"}]},
    ], semantics="typed-v1")
    book = openpyxl.load_workbook(target)
    try:
        assert list(book["Kept"].values) == [("group", "amount"), ("A", 1), ("A", 2)]
        assert list(book["Stage"].values) == [("group", "Total"), ("A", 3)]
    finally:
        book.close()


def test_sort_before_aggregation_preserves_order_sensitive_measures(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "target.xlsx"
    _save(source, ["id", "group", "amount"], [["003", "A", 3], ["002", "A", None], ["001", "A", 1]])
    execute_plan(source, target, [
        {"op": "copy_sheet", "name": "Summary", "values_only": True},
        {"op": "sort_rows", "by": [{"column": "id", "order": "asc"}]},
        {"op": "aggregate_rows", "group_by": ["group"], "aggregations": [
            {"column": "id", "function": "first", "as": "First"},
            {"column": "id", "function": "last", "as": "Last"},
            {"column": "amount", "function": "count_values", "as": "Known"},
            {"function": "count", "as": "Lines"}]},
    ], semantics="typed-v1")
    book = openpyxl.load_workbook(target)
    try:
        assert list(book["Summary"].values) == [("group", "First", "Last", "Known", "Lines"),
                                               ("A", "001", "003", 2, 3)]
    finally:
        book.close()


def test_composed_provenance_keeps_exact_contributors_after_cast_filter_derive_sort_and_group():
    from copy import deepcopy

    from harness.spreadsheets import _table_executor
    from harness.spreadsheets.contracts import DEFAULT_LIMITS
    from harness.spreadsheets.tabular import CellOrigin, ColumnOrigin, RowOrigin

    headers = ["id", "group", "amount"]
    rows = [["first", "A", "0.10"], ["drop", "A", "bad"],
            ["last", "A", "0.20"], ["other", "B", "2.00"]]
    before = deepcopy(rows)
    result = _table_executor(headers, rows, [
        {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal", "on_error": "null"}]},
        {"op": "filter_rows", "predicate": {"column": "amount", "operator": "is_not_empty"}},
        {"op": "derive_column", "name": "double", "expression": {"op": "multiply", "args": [{"column": "amount"}, 2]}},
        {"op": "sort_rows", "by": [{"column": "id", "order": "desc"}]},
        {"op": "aggregate_rows", "group_by": ["group"], "aggregations": [
            {"column": "double", "function": "sum", "as": "Total"},
            {"function": "count", "as": "Lines"}]},
    ], source="local:input", limits=DEFAULT_LIMITS, semantics="typed-v1")
    assert rows == before and headers == ["id", "group", "amount"]
    assert result.headers == ["group", "Total", "Lines"]
    assert result.rows == [["B", Decimal("4.00"), 1], ["A", Decimal("0.60"), 2]]
    assert result.row_origins == [(RowOrigin("local:input", 3),),
                                  (RowOrigin("local:input", 2), RowOrigin("local:input", 0))]
    assert result.column_origins["Total"] == (ColumnOrigin("local:input", "amount"),)
    assert result.cell_origins[1][1] == (CellOrigin("local:input", 2, "amount"),
                                        CellOrigin("local:input", 0, "amount"))
    expected_count_origins = {CellOrigin("local:input", row, column)
                              for row in (0, 2) for column in headers}
    assert set(result.cell_origins[1][2]) == expected_count_origins
    assert result.report["contributing_source_rows"] == 3
    assert result.report["discarded_source_rows"] == 1
    assert result.report["operations"][0]["cast_failures"] == 1
    assert result.as_dict()["rows"] == result.rows
