"""Physical optimizations preserve the declarative workbook's observable result."""
from datetime import date
import gc
import weakref
import zipfile

import openpyxl
from openpyxl.comments import Comment
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Font
import pytest

from harness.spreadsheets import SpreadsheetError, execute_plan
from harness.spreadsheets import planner, workbook


def _source(path, rows=None):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Detail"
    for row in rows or [["group", "amount", "sequence", "day"],
                        ["B", 3, 3, date(2026, 2, 3)],
                        ["A", 2, 2, date(2026, 2, 2)],
                        ["A", None, 1, date(2026, 2, 1)]]:
        sheet.append(row)
    sheet["A2"].font = Font(bold=True)
    sheet["A2"].comment = Comment("Retain source", "Fixture")
    sheet.conditional_formatting.add("B2:B4", CellIsRule(operator="greaterThan", formula=["0"]))
    # A values-only copy must not inherit dimensions from styled empty cells.
    sheet["G20"].font = Font(italic=True)
    book.save(path)
    book.close()


def _plan():
    return [
        {"op": "cast_columns", "sheet": "Detail", "casts": [{"column": "amount", "type": "decimal"}]},
        {"op": "copy_sheet", "sheet": "Detail", "name": "Summary", "values_only": True, "index": 0},
        {"op": "sort_rows", "sheet": "Summary", "by": [{"column": "sequence", "order": "asc"}]},
        {"op": "aggregate_rows", "sheet": "Summary", "group_by": ["group"], "aggregations": [
            {"column": "amount", "function": "sum", "as": "total"},
            {"column": "day", "function": "first", "as": "first_day"},
            {"column": "day", "function": "last", "as": "last_day"},
            {"function": "count", "as": "count"}]},
        {"op": "apply_style", "sheet": "Summary", "theme": "bleu"},
    ]


def _snapshot(path):
    book = openpyxl.load_workbook(path, rich_text=True)
    try:
        return workbook._snapshot(book)
    finally:
        book.close()


@pytest.mark.parametrize("semantics", ["typed-v1", "legacy-v1"])
def test_optimized_summary_matches_materialized_copy_and_all_logical_reports(tmp_path, monkeypatch, semantics):
    source, optimized, materialized = (tmp_path / name for name in ("source.xlsx", "optimized.xlsx", "materialized.xlsx"))
    _source(source)
    # Explicit selection is required for the source's decorated empty margin.
    plan = _plan()
    plan[0]["source_range"] = "A1:D4"
    before = source.read_bytes()
    actual = execute_plan(source, optimized, plan, semantics=semantics)
    monkeypatch.setattr(planner, "aggregate_copy", lambda *_: None)
    reference = execute_plan(source, materialized, plan, semantics=semantics)
    assert actual["execution_strategy"]["aggregate_copy_views"] == 1
    assert reference["execution_strategy"]["aggregate_copy_views"] == 0
    assert actual["operations"] == reference["operations"]
    assert actual["warnings"] == reference["warnings"]
    assert actual["sheets"] == reference["sheets"]
    assert _snapshot(optimized) == _snapshot(materialized)
    assert source.read_bytes() == before


def test_virtual_copy_respects_final_cell_budget_without_allocating_detail_copy(tmp_path, monkeypatch):
    source, target = tmp_path / "source.xlsx", tmp_path / "target.xlsx"
    book = openpyxl.Workbook()
    book.active.append(["group", "amount"])
    for index in range(100):
        book.active.append(["A", index])
    book.save(source)
    book.close()
    monkeypatch.setattr(workbook, "_copy_sheet", lambda *_a, **_kw: pytest.fail("No physical detail copy is needed"))
    report = execute_plan(source, target, [
        {"op": "copy_sheet", "name": "Summary", "values_only": True},
        {"op": "aggregate_rows", "group_by": ["group"], "aggregations": [
            {"column": "amount", "function": "sum", "as": "total"}]},
    ], limits={"max_cells": 206}, semantics="typed-v1")
    assert report["execution_strategy"]["copied_cells_avoided"] == 202
    check = openpyxl.load_workbook(target)
    try:
        assert check["Summary"]["B2"].value == 4950
        assert sum(len(sheet._cells) for sheet in check) == 206
    finally:
        check.close()


def test_final_materialized_result_is_not_exempt_from_cell_limit(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "target.xlsx"
    _source(source, [["group", "amount"], ["A", 1], ["B", 2]])
    target.write_bytes(b"previous complete publication")
    # Includes the source's decorated G20 plus the complete summary.
    with pytest.raises(SpreadsheetError) as error:
        execute_plan(source, target, [
            {"op": "copy_sheet", "name": "Summary", "values_only": True},
            {"op": "aggregate_rows", "group_by": ["group"], "aggregations": [
                {"column": "amount", "function": "sum", "as": "total"}]},
        ], limits={"max_cells": 12}, semantics="typed-v1")
    assert error.value.code == "workbook_cell_limit"
    assert target.read_bytes() == b"previous complete publication"


@pytest.mark.parametrize("mutation", ["selection", "intermediate_consumer", "preserved_copy", "later_derive"])
def test_planner_does_not_rewrite_unproven_copy_branches(mutation):
    plan = _plan()[1:4]
    if mutation == "selection":
        plan[1]["source_range"] = "A1:D4"
    elif mutation == "intermediate_consumer":
        plan.insert(1, {"op": "copy_sheet", "sheet": "Summary", "name": "Seen"})
    elif mutation == "preserved_copy":
        plan[0]["values_only"] = False
    else:
        plan.append({"op": "derive_column", "sheet": "Summary", "name": "derived", "expression": 1})
    assert planner.aggregate_copy(plan, 0) is None


def test_future_sheet_formula_dependency_uses_existing_remapping(tmp_path, monkeypatch):
    source, actual, reference = (tmp_path / name for name in ("source.xlsx", "actual.xlsx", "reference.xlsx"))
    book = openpyxl.Workbook()
    book.active.title = "Detail"
    book.active.append(["group", "amount"])
    book.active.append(["A", 2])
    book.create_sheet("Formula")["A1"] = "=Summary!B2"
    book.save(source)
    book.close()
    plan = [{"op": "copy_sheet", "sheet": "Detail", "name": "Summary", "values_only": True},
            {"op": "aggregate_rows", "group_by": ["group"], "aggregations": [
                {"column": "amount", "function": "sum", "as": "total"}]}]
    with pytest.raises(SpreadsheetError) as failure:
        execute_plan(source, actual, plan, semantics="typed-v1")
    monkeypatch.setattr(planner, "aggregate_copy", lambda *_: None)
    with pytest.raises(SpreadsheetError) as expected:
        execute_plan(source, reference, plan, semantics="typed-v1")
    assert failure.value.code == expected.value.code == "formula_dependency_conflict"
    assert failure.value.message == expected.value.message
    assert not actual.exists() and not reference.exists()


def test_copy_literal_validation_is_not_hidden_by_a_later_filter(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "target.xlsx"
    book = openpyxl.Workbook()
    book.active.append(["group", "amount"])
    book.active.append(["discard", 0.1])
    book.active.append(["keep", 2])
    book.save(source)
    book.close()
    # A hand-authored numeric XML value is readable, but not safely writable
    # under the existing exact literal policy. Filtering it must not hide that.
    with zipfile.ZipFile(source) as archive:
        entries = [(entry, archive.read(entry)) for entry in archive.namelist()]
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries:
            if name == "xl/worksheets/sheet1.xml":
                payload = payload.replace(b"<v>0.1</v>", b"<v>0.10000000000000002</v>")
            archive.writestr(name, payload)
    with pytest.raises(SpreadsheetError) as error:
        execute_plan(source, target, [
            {"op": "copy_sheet", "name": "Summary", "values_only": True},
            {"op": "filter_rows", "predicate": {"column": "group", "operator": "eq", "value": "keep"}},
            {"op": "aggregate_rows", "aggregations": [{"column": "amount", "function": "sum", "as": "total"}]},
        ], semantics="typed-v1")
    assert error.value.code == "excel_precision_limit"
    assert not target.exists()


def test_preparation_workbook_is_released_before_full_verification(tmp_path, monkeypatch):
    source, target = tmp_path / "source.xlsx", tmp_path / "target.xlsx"
    _source(source)
    references = []
    original_load = openpyxl.load_workbook
    def track(*args, **kwargs):
        gc.collect()
        if references:
            assert references[0]() is None, "The input workbook must not coexist with its verification reload"
        loaded = original_load(*args, **kwargs)
        references.append(weakref.ref(loaded))
        return loaded
    monkeypatch.setattr(openpyxl, "load_workbook", track)
    result = execute_plan(source, target, [{"op": "reorder_sheet", "index": 0}])
    assert result["serialized_verification"] == "passed"
    assert len(references) == 2


def test_failed_verification_cleans_staging_and_preserves_previous_publication(tmp_path, monkeypatch):
    source, target = tmp_path / "source.xlsx", tmp_path / "target.xlsx"
    _source(source)
    target.write_bytes(b"previous complete publication")
    def reject(*_args, **_kwargs):
        raise workbook.WorkbookError("workbook_serialization_mismatch", "Fixture mismatch")
    monkeypatch.setattr(workbook, "_verify_serialized", reject)
    with pytest.raises(SpreadsheetError, match="Fixture mismatch"):
        execute_plan(source, target, [{"op": "reorder_sheet", "index": 0}])
    assert target.read_bytes() == b"previous complete publication"
    assert not list(tmp_path.glob(".workbook-*"))


def test_identity_edits_preserve_all_cell_decorations_like_full_rewrite(tmp_path, monkeypatch):
    source, actual, reference = (tmp_path / name for name in ("source.xlsx", "actual.xlsx", "reference.xlsx"))
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["amount", "date", "text", "formula", "error"])
    sheet.append(["2.50", "2026-02-03", " trimmed ", "=1+2", "#N/A"])
    sheet["A2"].font = Font(bold=True)
    sheet["A2"].comment = Comment("Retained", "Fixture")
    sheet["A2"].hyperlink = "https://example.invalid/source"
    sheet["B2"].number_format = "@"
    book.save(source)
    book.close()
    plan = [{"op": "cast_columns", "casts": [
        {"column": "amount", "type": "decimal"}, {"column": "date", "type": "date"}]},
        {"op": "trim_cells", "columns": ["text"]}]
    actual_report = execute_plan(source, actual, plan, semantics="typed-v1")
    monkeypatch.setattr(workbook, "_preserves_cell_identity", lambda *_: False)
    reference_report = execute_plan(source, reference, plan, semantics="typed-v1")
    assert _snapshot(actual) == _snapshot(reference)
    assert actual_report["operations"] == reference_report["operations"]
    result = openpyxl.load_workbook(actual)
    try:
        assert result.active["B2"].value.date() == date(2026, 2, 3)
        assert result.active["D2"].data_type == "f"
        assert result.active["E2"].data_type == "e"
    finally:
        result.close()


def test_failed_workbook_close_cleans_staging_before_publication(tmp_path, monkeypatch):
    source, target = tmp_path / "source.xlsx", tmp_path / "target.xlsx"
    _source(source)
    target.write_bytes(b"previous complete publication")
    def cannot_close(*_):
        raise OSError("Fixture close failure")
    monkeypatch.setattr(openpyxl.Workbook, "close", cannot_close)
    with pytest.raises(OSError, match="Fixture close failure"):
        execute_plan(source, target, [{"op": "reorder_sheet", "index": 0}])
    assert target.read_bytes() == b"previous complete publication"
    assert not list(tmp_path.glob(".workbook-*"))


def test_identity_edit_keeps_literal_refusal_for_unchanged_other_column(tmp_path, monkeypatch):
    source, actual, reference = (tmp_path / name for name in ("source.xlsx", "actual.xlsx", "reference.xlsx"))
    book = openpyxl.Workbook()
    book.active.append(["unchanged", "converted"])
    book.active.append([0.1, "2"])
    book.save(source)
    book.close()
    with zipfile.ZipFile(source) as archive:
        entries = [(entry, archive.read(entry)) for entry in archive.namelist()]
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries:
            if name == "xl/worksheets/sheet1.xml":
                payload = payload.replace(b"<v>0.1</v>", b"<v>0.10000000000000002</v>")
            archive.writestr(name, payload)
    before = source.read_bytes()
    actual.write_bytes(b"previous complete publication")
    plan = [{"op": "cast_columns", "casts": [{"column": "converted", "type": "int"}]}]
    with pytest.raises(SpreadsheetError) as actual_error:
        execute_plan(source, actual, plan, semantics="typed-v1")
    monkeypatch.setattr(workbook, "_preserves_cell_identity", lambda *_: False)
    with pytest.raises(SpreadsheetError) as reference_error:
        execute_plan(source, reference, plan, semantics="typed-v1")
    assert actual_error.value.code == reference_error.value.code == "excel_precision_limit"
    assert actual_error.value.message == reference_error.value.message
    assert "Opération 1 (cast_columns)" in actual_error.value.message
    assert actual.read_bytes() == b"previous complete publication"
    assert source.read_bytes() == before and not reference.exists()
    assert not list(tmp_path.glob(".workbook-*"))


@pytest.mark.parametrize("batch", ["single", "multiple", "invalid_headers", "precise_operation"])
def test_optimized_batch_failure_keeps_exact_logical_span_and_destination(tmp_path, monkeypatch, batch):
    source, actual, reference = (tmp_path / name for name in ("source.xlsx", "actual.xlsx", "reference.xlsx"))
    book = openpyxl.Workbook()
    book.active.title = "Detail"
    for row in ([["v", "v"], [1, 2]] if batch == "invalid_headers" else [["v"], [1], [2], [2]]):
        book.active.append(row)
    book.save(source)
    book.close()
    plan = [{"op": "copy_sheet", "sheet": "Detail", "name": "Summary", "values_only": True}]
    if batch != "single":
        plan.append({"op": "filter_rows", "sheet": "Summary", "predicate": {
            "column": "absent" if batch == "precise_operation" else "v", "operator": "ge", "value": 1}})
    if batch == "multiple":
        plan.append({"op": "sort_rows", "sheet": "Summary", "by": [{"column": "v", "order": "asc"}]})
    plan.append({"op": "aggregate_rows", "sheet": "Summary", "aggregations": [
        {"column": "v", "function": "avg", "as": "average"}]})
    before = source.read_bytes()
    actual.write_bytes(b"previous complete publication")
    with pytest.raises(SpreadsheetError) as actual_error:
        execute_plan(source, actual, plan, semantics="legacy-v1")
    monkeypatch.setattr(planner, "aggregate_copy", lambda *_: None)
    with pytest.raises(SpreadsheetError) as reference_error:
        execute_plan(source, reference, plan, semantics="legacy-v1")
    assert actual_error.value.code == reference_error.value.code
    assert actual_error.value.message == reference_error.value.message
    expected_location = {"single": "Opération 2 (aggregate_rows)", "multiple": "Opérations 2 à 4",
                         "invalid_headers": "Opérations 2 à 3", "precise_operation": "Opération 2 (filter_rows)"}[batch]
    assert expected_location + ', onglet "Summary"' in actual_error.value.message
    assert actual.read_bytes() == b"previous complete publication"
    assert source.read_bytes() == before and not reference.exists()
    assert not list(tmp_path.glob(".workbook-*"))
